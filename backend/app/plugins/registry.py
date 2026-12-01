"""插件注册表：管理安装到 `data/plugins/` 的平台插件。

所有平台都以「本地插件目录」形式存在（无内置插件），可停用/启用。
- 发现：扫描 data/plugins/ 下每个含 plugin.py 或 __init__.py 的子目录
- 包结构插件（含 __init__.py）按包加载，支持内部相对导入
- 启用状态持久化到 plugins 表

安全边界：**不提供 Web 上传 ZIP 安装 / 卸载**。插件是会被执行的 Python 代码，
安装动作必须由具备服务器文件权限的管理员完成（把目录放进 data/plugins/ 后
重启或点「重新加载」）。本模块也绝不删除用户的插件目录与启用记录。
"""
import importlib.util
import json
import copy
import logging
import re
import sys
import threading
import time
from pathlib import Path

from sqlalchemy import select

from app.core.config import PLUGINS_DIR
from app.core.database import session_scope
from app.models.plugin import Plugin

from .base import CONFIG_FIELD_TYPES, CREDENTIAL_FIELD_TYPES, BasePlugin, FieldSpec

logger = logging.getLogger(__name__)

_PLUGIN_ATTR = "plugin"
_PLATFORM_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_MAX_RETIRED_MODULES = 64


class ReloadLimitError(RuntimeError):
    """重启服务后才能释放仍可能被旧执行器引用的插件模块。"""


class PluginRegistry:
    """平台插件注册表：发现、加载与启用状态持久化。

    所有对内存索引的读写都在 ``_lock`` 内完成；``reload`` 先构建一份完整的新
    快照，成功后才整体替换。加载失败时保留上一次的实例用于展示元信息，但会把该
    平台标记为不可执行（fail closed），直到目录修复并重新扫描。
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        # 数据库写入与扫描串行，但不持查询锁等待数据库，避免与调度事务形成锁环。
        self._mutation_lock = threading.Lock()
        self._retired_modules: set[str] = set()
        self._plugins: dict[str, BasePlugin] = {}
        self._enabled: dict[str, bool] = {}
        self._dirs: dict[str, Path] = {}
        self._module_names: dict[str, str] = {}
        self._descriptions: dict[str, dict] = {}
        #: 数据库中出现过的平台名（含当前目录已移除的平台），仅用于展示
        self._names: dict[str, str] = {}
        #: 本次扫描加载失败、但保留了旧实例的平台 → 错误原因（这些平台不可执行）
        self._load_failures: dict[str, str] = {}
        self._load_errors: list[dict] = []

    # ---------- 查询 ----------

    def get(self, platform: str) -> BasePlugin:
        """按平台标识获取插件实例。

        Raises:
            ValueError: 平台未注册时抛出。
        """
        with self._lock:
            plugin = self._plugins.get(platform)
        if plugin is None:
            raise ValueError(f"未注册的平台: {platform}")
        return plugin

    def all(self) -> list[BasePlugin]:
        """返回全部已注册插件实例列表（快照）。"""
        with self._lock:
            return list(self._plugins.values())

    def has(self, platform: str) -> bool:
        """判断平台是否已注册。"""
        with self._lock:
            return platform in self._plugins

    def is_enabled(self, platform: str) -> bool:
        """判断平台插件是否可执行。

        未加载、加载失败或未记录启用状态时一律视为不可执行（fail closed）：
        不能因为「没查到停用记录」就推断为已启用，否则插件目录被移走后调度仍会
        尝试执行。
        """
        return self.get_enabled(platform) is not None

    def get_enabled(self, platform: str) -> BasePlugin | None:
        """在同一个快照内校验状态、取得可执行实例。"""
        with self._lock:
            if platform in self._load_failures or not self._enabled.get(platform, False):
                return None
            return self._plugins.get(platform)

    def availability(self, platform: str) -> str:
        """平台的可执行状态：``ok`` / ``disabled`` / ``error`` / ``missing``。

        - ``missing``：插件目录不存在（不可执行，但账户与配置保留）；
        - ``error``：插件目录存在但本次加载失败（保留旧实例仅用于展示）；
        - ``disabled``：插件已加载但被管理员停用；
        - ``ok``：已加载且启用。
        """
        with self._lock:
            if platform in self._load_failures:
                return "error"
            if platform not in self._plugins:
                return "missing"
            return "ok" if self._enabled.get(platform, False) else "disabled"

    def load_failure(self, platform: str) -> str | None:
        """该平台本次扫描的加载失败原因；未失败时返回 None。"""
        with self._lock:
            return self._load_failures.get(platform)

    def name_of(self, platform: str) -> str:
        """平台展示名：优先当前插件声明，其次数据库记录，最后回退平台标识。"""
        with self._lock:
            plugin = self._plugins.get(platform)
            if plugin is not None:
                return plugin.name
            return self._names.get(platform, platform)

    def describe_all(self) -> list[dict]:
        """输出全部插件的描述信息、启用状态与可执行状态。"""
        with self._lock:
            descriptions = copy.deepcopy(self._descriptions)
            enabled = dict(self._enabled)
            failures = dict(self._load_failures)
        out = []
        for platform, item in descriptions.items():
            item["enabled"] = enabled.get(platform, False)
            item["state"] = (
                "error"
                if platform in failures
                else ("ok" if item["enabled"] else "disabled")
            )
            if platform in failures:
                item["error"] = failures[platform]
            out.append(item)
        return out

    def load_errors(self) -> list[dict]:
        """返回最近一次扫描中加载失败的插件目录与原因（供管理页展示）。"""
        with self._lock:
            return [dict(item) for item in self._load_errors]

    def plugin_dir(self) -> str:
        """插件目录的绝对路径（提示管理员把插件放到哪里）。"""
        return str(PLUGINS_DIR)

    # ---------- 发现 / 加载 ----------

    def discover(self) -> None:
        """应用启动时发现插件（上一生命周期的执行器已全部结束）。"""
        with self._mutation_lock:
            self._discover()

    def _discover(self, *, retain_previous: bool = False) -> None:
        """构建新快照，数据库提交后才替换内存索引。"""
        with self._lock:
            previous_plugins = dict(self._plugins)
            previous_dirs = dict(self._dirs)
            previous_modules = dict(self._module_names)
            previous_descriptions = dict(self._descriptions)

        if retain_previous and len(self._retired_modules) + len(previous_modules) > _MAX_RETIRED_MODULES:
            raise ReloadLimitError("插件重新扫描次数已达上限，请重启服务释放旧模块")

        # 目录 → 上次注册的平台，用于「本次加载失败时复用旧实例」
        dir_to_platform = {path: platform for platform, path in previous_dirs.items()}

        plugins: dict[str, BasePlugin] = {}
        dirs: dict[str, Path] = {}
        modules: dict[str, str] = {}
        descriptions: dict[str, dict] = {}
        failures: dict[str, str] = {}
        errors: list[dict] = []

        def _reuse_stale(sub: Path, reason: str) -> None:
            """目录本次加载失败：复用上次实例，但标记为不可执行。"""
            stale_platform = dir_to_platform.get(sub)
            if _PLATFORM_PATTERN.fullmatch(sub.name):
                failures[sub.name] = reason
            if stale_platform is None or stale_platform not in previous_plugins:
                return
            if stale_platform in plugins:
                return
            plugins[stale_platform] = previous_plugins[stale_platform]
            descriptions[stale_platform] = previous_descriptions[stale_platform]
            dirs[stale_platform] = sub
            if stale_platform in previous_modules:
                modules[stale_platform] = previous_modules[stale_platform]
            failures[stale_platform] = reason
            logger.warning(
                "插件 %s 本次加载失败，暂用上一次的实例展示；在修复前不执行任务", sub.name
            )

        for sub in sorted(PLUGINS_DIR.iterdir()):
            if not sub.is_dir() or sub.name.startswith(("__", ".")):
                continue
            plugin, module_name, error = self._load_user_dir(sub)
            if plugin is None:
                errors.append({"path": sub.name, "error": error or "插件加载失败"})
                _reuse_stale(sub, error or "插件加载失败")
                continue
            try:
                self._validate(plugin, plugins)
                if plugin.platform != sub.name:
                    raise ValueError("插件 platform 必须与目录名称相同")
                # 由基类统一描述，避免插件自行透传任意运行状态或凭证。
                descriptions[plugin.platform] = json.loads(
                    json.dumps(BasePlugin.describe(plugin), allow_nan=False)
                )
            except Exception as exc:
                # 非标准字段类型、describe() 异常等同样只影响当前平台。
                from app.core.errors import redact

                reason = redact(exc) if isinstance(exc, ValueError) else f"元信息异常（{type(exc).__name__}）"
                errors.append({"path": sub.name, "error": reason})
                logger.warning("跳过插件 %s type=%s", sub.name, type(exc).__name__)
                if module_name:
                    self._unload_module(module_name)
                _reuse_stale(sub, reason)
                continue
            plugins[plugin.platform] = plugin
            dirs[plugin.platform] = sub
            modules[plugin.platform] = module_name

        stale_modules = {
            name for name in previous_modules.values() if name not in set(modules.values())
        }

        try:
            enabled, names = self._sync_db_locked(plugins)
        except Exception:
            # 持久化失败时保留完整旧快照，不能出现已启用的新插件搭配旧状态。
            for name in set(modules.values()) - set(previous_modules.values()):
                self._unload_module(name)
            raise

        with self._lock:
            self._plugins = plugins
            self._dirs = dirs
            self._module_names = modules
            self._descriptions = descriptions
            self._load_failures = failures
            self._load_errors = errors
            self._enabled = enabled
            self._names = names

        # 旧实例可能仍在执行并进行相对导入；热扫描时保留旧代模块，限制累计代数。
        if retain_previous:
            self._retired_modules.update(stale_modules)
        else:
            for name in stale_modules | self._retired_modules:
                self._unload_module(name)
            self._retired_modules.clear()

        logger.info(
            "插件扫描完成：%s 个可用，%s 个加载失败，%s 个不可执行",
            len(plugins),
            len(errors),
            len(failures),
        )

    @staticmethod
    def _validate(plugin: BasePlugin, existing: dict[str, BasePlugin]) -> None:
        """校验插件元信息；不合法时抛 ValueError（只跳过该插件，不影响其他插件）。"""
        if not isinstance(plugin.platform, str) or not plugin.platform:
            raise ValueError(f"{type(plugin).__name__} 必须定义 platform")
        if not _PLATFORM_PATTERN.fullmatch(plugin.platform):
            raise ValueError("platform 只允许小写字母、数字、下划线和连字符，最多 64 字符")
        if plugin.platform in existing:
            raise ValueError(f"平台标识重复: {plugin.platform}")

        if not isinstance(plugin.name, str) or not plugin.name.strip() or len(plugin.name) > 128:
            raise ValueError("插件名称无效")
        if not isinstance(plugin.default_schedule_time, str) or not re.fullmatch(
            r"([01]\d|2[0-3]):[0-5]\d", plugin.default_schedule_time
        ):
            raise ValueError("插件默认执行时间无效")
        for capability in (
            "login_supported", "friends_supported", "friends_use_ids", "profile_supported", "following_supported",
        ):
            if type(getattr(plugin, capability)) is not bool:
                raise ValueError("插件能力声明必须是布尔值")
        if plugin.friends_use_ids and not plugin.friends_supported:
            raise ValueError("稳定好友 ID 需要声明好友同步能力")
        login_modes = plugin.login_modes
        if (
            not isinstance(login_modes, list)
            or any(not isinstance(mode, str) or mode not in ("qr", "geetest_sms") for mode in login_modes)
            or len(set(login_modes)) != len(login_modes)
            or not isinstance(plugin.login_mode, str)
            or plugin.login_mode not in ("", "qr", "geetest_sms")
        ):
            raise ValueError("插件登录方式声明无效")
        if login_modes and (
            not plugin.login_supported or plugin.login_mode not in login_modes
        ):
            raise ValueError("多登录方式需声明有效的默认登录方式")
        for fields in (plugin.credential_fields, plugin.config_fields):
            if not isinstance(fields, list) or any(not isinstance(spec, FieldSpec) for spec in fields):
                raise ValueError("插件字段声明必须为 FieldSpec 列表")
            if any(not isinstance(spec.key, str) or not spec.key for spec in fields):
                raise ValueError("插件字段标识无效")
            if len({spec.key for spec in fields}) != len(fields):
                raise ValueError("插件字段标识重复")

        for spec in plugin.credential_fields:
            if spec.type not in CREDENTIAL_FIELD_TYPES:
                raise ValueError(f"凭证字段 {spec.key} 的控件类型不支持: {spec.type}")
            if spec.type == "password" and not spec.sensitive:
                raise ValueError(f"密码控件 {spec.key} 必须标记为敏感字段")
            if spec.sensitive and spec.default is not None:
                raise ValueError("敏感凭证字段不得声明默认值")
        for spec in plugin.config_fields:
            if spec.type not in CONFIG_FIELD_TYPES:
                raise ValueError(f"配置字段 {spec.key} 的控件类型不支持: {spec.type}")
            if spec.sensitive:
                # extra_config 是明文存储，敏感值必须放在 credential_fields
                raise ValueError(
                    f"配置字段 {spec.key} 不能标记为敏感字段；请改用 credential_fields"
                )
            if spec.type in ("select", "multiselect"):
                if not spec.options:
                    raise ValueError(f"选项字段 {spec.key} 必须声明 options")
                if any("value" not in opt for opt in spec.options):
                    raise ValueError(f"选项字段 {spec.key} 的 options 缺少 value")
        # 校验完整描述，防止一份不可序列化的元信息拖垮平台列表接口。
        json.dumps(BasePlugin.describe(plugin), allow_nan=False)

    def _load_user_dir(self, path: Path) -> tuple[BasePlugin | None, str | None, str | None]:
        """加载单个插件目录。

        Returns:
            ``(插件实例, 模块名, 失败原因)``；成功时失败原因为 None。
        """
        # 每次加载使用唯一模块名，避免重载时命中旧模块缓存
        module_name = f"user_plugin_{path.name}_{time.time_ns()}"
        init_file = path / "__init__.py"
        try:
            if init_file.exists():
                spec = importlib.util.spec_from_file_location(
                    module_name, init_file, submodule_search_locations=[str(path)]
                )
            else:
                plugin_file = path / "plugin.py"
                if not plugin_file.exists():
                    logger.warning("用户插件目录 %s 缺少 plugin.py 或 __init__.py", path.name)
                    return None, None, "未找到 plugin.py 或 __init__.py"
                spec = importlib.util.spec_from_file_location(module_name, plugin_file)
            if spec is None or spec.loader is None:
                return None, None, "无法为插件文件建立加载器"
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            spec.loader.exec_module(module)
        except Exception as exc:  # noqa: BLE001  单个插件失败不能影响其他插件
            # 导入异常可能包含第三方请求的 Token/URL；诊断接口仅公开异常类型。
            logger.warning("加载用户插件 %s 失败: %s", path.name, type(exc).__name__)
            self._unload_module(module_name)
            return None, None, f"加载异常（{type(exc).__name__}）"
        plugin = getattr(module, _PLUGIN_ATTR, None)
        if not isinstance(plugin, BasePlugin):
            self._unload_module(module_name)
            return None, None, f"入口模块必须导出继承 BasePlugin 的 {_PLUGIN_ATTR} 实例"
        return plugin, module_name, None

    @staticmethod
    def _unload_module(module_name: str) -> None:
        """清理未成功注册的模块，避免多次扫描后残留旧代码。"""
        for name in list(sys.modules):
            if name == module_name or name.startswith(module_name + "."):
                sys.modules.pop(name, None)

    # ---------- 启停持久化 ----------

    def _upsert_plugin(self, db, platform: str, name: str, enabled: bool | None = None) -> bool:
        """按平台 upsert 一行插件记录，返回最终启用的布尔值。"""
        row = db.get(Plugin, platform)
        if row is None:
            row = Plugin(
                platform=platform,
                name=name,
                enabled=True if enabled is None else bool(enabled),
            )
            db.add(row)
        else:
            row.name = name
            if enabled is not None:
                row.enabled = bool(enabled)
        return bool(row.enabled)

    def _sync_db_locked(self, plugins: dict[str, BasePlugin]) -> tuple[dict[str, bool], dict[str, str]]:
        """把注册表与数据库同步：补全新插件记录，**不删除**任何已有记录。

        不删除是刻意的：插件目录临时移走/加载失败时，用户的启用/停用选择必须
        保留下来，等目录恢复后继续生效。

        Returns:
            ``platform -> enabled`` 的映射。
        """
        result: dict[str, bool] = {}
        names: dict[str, str] = {}
        with session_scope() as db:
            # 已有记录（含目录已移除的平台）用于展示名与「残留插件」提示
            for row in db.execute(select(Plugin)).scalars():
                names[row.platform] = row.name
            for platform, plugin in plugins.items():
                # 已有记录时 _upsert_plugin 返回数据库中的既有启停选择
                result[platform] = self._upsert_plugin(db, platform, plugin.name)
                names[platform] = plugin.name
        return result, names

    def set_enabled(self, platform: str, enabled: bool) -> None:
        """设置插件启用状态并持久化。

        Raises:
            ValueError: 平台未注册时抛出。
        """
        with self._mutation_lock:
            plugin = self.get(platform)  # 校验存在
            # 先提交持久化更改，提交失败时内存状态保持原样。
            with session_scope() as db:
                self._upsert_plugin(db, platform, plugin.name, enabled)
            with self._lock:
                self._enabled[platform] = bool(enabled)
        logger.info("插件 %s 已%s", platform, "启用" if enabled else "停用")

    def reload(self) -> None:
        """重新扫描插件目录。

        正在执行的任务持有旧插件实例的引用，替换索引不会中断它们；新任务使用新
        实例。加载失败的平台会保留旧元信息但被标记为不可执行（fail closed）。
        """
        with self._mutation_lock:
            self._discover(retain_previous=True)


registry = PluginRegistry()
