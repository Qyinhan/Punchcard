"""插件抽象基类：定义平台插件需实现的接口与字段描述结构。

新增平台时，继承 :class:`BasePlugin` 并实现 :meth:`BasePlugin.checkin`。
"""
import copy
import math
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


#: 纯文本类控件（空串是合法值）
TEXT_FIELD_TYPES = frozenset({"text", "password", "textarea"})
#: 凭证字段允许的控件类型（前端凭证区域只渲染输入类控件）
CREDENTIAL_FIELD_TYPES = TEXT_FIELD_TYPES | {"number"}
#: 配置字段允许的控件类型（不含 password：配置以明文存储，秘密只能放凭证）
CONFIG_FIELD_TYPES = frozenset(
    {"text", "textarea", "number", "switch", "select", "multiselect"}
)


@dataclass
class FieldSpec:
    """插件对外暴露的一个字段（凭证或配置项），前端据此渲染表单。

    字段类型与默认值必须可序列化：``describe()`` 会把它原样交给前端。
    ``config_fields`` 里的字段会存入账户的 ``extra_config``（明文），
    因此**不能用于密码、Cookie、Token 等秘密**；秘密请放进 ``credential_fields``。
    """

    key: str
    label: str
    type: str = "text"  # text / password / textarea / number / switch / select / multiselect
    required: bool = True
    placeholder: str = ""
    hint: str = ""
    #: 是否敏感字段；False 的凭证值会随账户接口返回（前端回显），如登录手机号
    sensitive: bool = True
    #: 配置字段默认值（可 JSON 序列化）；None 表示没有默认值
    default: Any = None
    #: 选项列表，仅 select / multiselect 使用：``[{"label": ..., "value": ...}]``
    options: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class CheckinResult:
    """一次签到执行的结果。

    ``status`` 可选值：``success`` / ``partial`` / ``failed`` / ``unknown``。
    留空时按 ``success`` 推断为成功或失败。多目标任务部分成功（``partial``）应
    显式返回 ``partial``；无法确认外部动作是否生效（如发送超时）应返回
    ``unknown``——核心据此避免同日自动重试造成重复发送。
    """

    success: bool
    message: str = ""
    extra: dict[str, Any] = field(default_factory=dict)
    status: str = ""
    # 明确的凭证缺失/平台限制不适合自动重试；旧插件保持原有默认值。
    retryable: bool = True


def _coerce_config_value(spec: FieldSpec, value: Any) -> Any:
    """把请求里的配置值规范化为字段声明要求的类型。

    Args:
        spec: 配置字段声明。
        value: 请求提交的值。

    Returns:
        规范化后的值（开关为 bool、数字为 int/float、选项为原值）。

    Raises:
        ValueError: 类型不符、选项非法或必填项为空。
    """
    kind = spec.type
    if kind == "switch":
        if isinstance(value, bool):
            return value
        if isinstance(value, int) and value in (0, 1):
            return bool(value)
        if isinstance(value, str) and value.strip().lower() in {"true", "1", "yes", "on"}:
            return True
        if isinstance(value, str) and value.strip().lower() in {"false", "0", "no", "off"}:
            return False
        raise ValueError(f"配置项需为开关值: {spec.label}")

    if kind == "number":
        if isinstance(value, bool):
            raise ValueError(f"配置项需为数字: {spec.label}")
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise ValueError(f"配置项需为数字: {spec.label}") from None
        if not math.isfinite(number):
            raise ValueError(f"配置项需为有限数字: {spec.label}")
        return int(number) if number.is_integer() else number

    allowed = [opt.get("value") for opt in spec.options]
    if kind == "select":
        if value not in allowed:
            raise ValueError(f"配置项取值不在允许范围内: {spec.label}")
        return value
    if kind == "multiselect":
        if not isinstance(value, list):
            raise ValueError(f"配置项需为多选列表: {spec.label}")
        if any(item not in allowed for item in value):
            raise ValueError(f"配置项包含不在允许范围内的取值: {spec.label}")
        return list(value)

    if not isinstance(value, str):
        raise ValueError(f"配置项需为文本: {spec.label}")
    return value


class BasePlugin(ABC):
    """所有平台插件的基类。

    子类需声明 ``platform`` / ``name`` 并实现 :meth:`checkin`；
    :meth:`validate` 可按需覆写以做更严格的校验。
    """

    #: 平台唯一标识（存库用），如 "douyin"
    platform: str = ""
    #: 展示名称，如 "抖音"
    name: str = ""
    #: 平台描述
    description: str = ""
    #: 凭证字段：新增账户时前端据此渲染表单
    credential_fields: list[FieldSpec] = []
    #: 可选配置字段（签到之外的自定义项）
    config_fields: list[FieldSpec] = []
    #: 默认每日签到时间 HH:MM
    default_schedule_time: str = "08:00"
    #: 是否支持交互式登录（如验证码登录后自动抓取 Cookie）
    login_supported: bool = False
    #: 交互式登录方式，前端据此渲染对应登录面板：
    #: "qr" 扫码登录 / "geetest_sms" 极验+短信验证码 / 空串表示无交互登录
    login_mode: str = ""
    #: 可选多登录方式；为空时兼容单一 login_mode 声明。
    login_modes: list[str] = []
    profile_supported: bool = False
    following_supported: bool = False
    #: 是否支持同步好友列表（供前端勾选目标）
    friends_supported: bool = False
    #: 好友必须由稳定 ID 标识；旧插件仍可使用昵称列表。
    friends_use_ids: bool = False
    #: 界面强调色（HEX）；留空时前端按平台标识生成配色
    accent_color: str = ""

    def validate(self, credentials: dict) -> None:
        """校验凭证完整性；不通过时抛 ValueError。

        Args:
            credentials: 解密后的凭证 dict。

        Raises:
            ValueError: 缺少必填字段时抛出。
        """
        for f in self.credential_fields:
            if f.required and not credentials.get(f.key):
                raise ValueError(f"缺少必填字段: {f.label}")

    def config_defaults(self) -> dict[str, Any]:
        """返回配置字段的默认值（只含显式声明了默认值的键）。

        Returns:
            可直接合并进 ``extra_config`` 的默认值字典。
        """
        return {
            spec.key: copy.deepcopy(spec.default)
            for spec in self.config_fields
            if spec.default is not None
        }

    def validate_config(self, config: dict) -> dict[str, Any]:
        """校验并规范化配置字段，返回**只含已声明键**的规范化值。

        未声明的键（如 ``friends`` / ``targets`` / ``next_schedule_time``）不参与
        校验，也不会出现在返回值里，由调用方保留。

        Args:
            config: 待校验的配置字典。

        Returns:
            规范化后的配置值。

        Raises:
            ValueError: 必填项缺失或取值非法。
        """
        normalized: dict[str, Any] = {}
        for spec in self.config_fields:
            if spec.key not in config:
                if spec.required:
                    raise ValueError(f"缺少必填配置: {spec.label}")
                continue
            value = config[spec.key]
            if value is None or (value == "" and spec.type not in TEXT_FIELD_TYPES):
                # 开关/数字/选项的空值视为「未设置」，避免把 "" 写进配置
                if spec.required:
                    raise ValueError(f"配置项不能为空: {spec.label}")
                continue
            if spec.required and (value == "" or value == []):
                raise ValueError(f"配置项不能为空: {spec.label}")
            normalized[spec.key] = _coerce_config_value(spec, value)
        return normalized

    def effective_login_modes(self) -> list[str]:
        """返回支持的交互登录方式，兼容旧插件的单一方式。"""
        if not self.login_supported:
            return []
        return list(self.login_modes) if self.login_modes else ([self.login_mode] if self.login_mode else [])

    def create_login_session(self, account_id: int, mode: str | None = None):
        """创建一次交互式登录会话（如抖音验证码登录）。

        仅在 ``login_supported=True`` 时被调用。

        Args:
            account_id: 所属账户 ID。

        Returns:
            实现了 start/send_code/solve_captcha/submit_code/status/close 的会话对象。
        """
        raise NotImplementedError(f"{self.__class__.__name__} 不支持交互式登录")

    def list_friends(self, credentials: dict) -> list[str] | list[dict[str, str]]:
        """基于已保存的凭证，返回好友列表。

        friends_use_ids=True 时返回包含 id、name 及可选 avatar、handle 的对象；
        id 是稳定且不透明的字符串，发送目标仍为 string[]，不使用昵称定位。

        仅在 ``friends_supported=True`` 时被调用。

        Args:
            credentials: 解密后的凭证 dict。

        Returns:
            好友对象列表，或兼容旧插件的好友昵称列表。
        """
        raise NotImplementedError(f"{self.__class__.__name__} 不支持好友列表同步")

    def on_schedule_time_set(self, schedule_time: str, extra: dict) -> dict:
        """设置账户签到时间时的回调钩子（创建/更新/自动签到完成后调用）。

        子类可覆写此方法以在 extra 中规划实际执行时间（如 extra['next_schedule_time']），
        从而实现防风控随机浮动而不修改用户设定的 schedule_time 基准时间。

        Args:
            schedule_time: 用户设定的基准每日签到时间 (HH:MM)。
            extra: 账户当前的 extra_config 字典。

        Returns:
            更新后的 extra 字典。
        """
        return extra

    @abstractmethod
    def checkin(self, credentials: dict, extra: dict) -> CheckinResult:
        """执行一次签到。

        Args:
            credentials: 解密后的凭证 dict。
            extra: 插件自定义配置 dict。

        Returns:
            签到结果 CheckinResult。
        """
        raise NotImplementedError

    def describe(self) -> dict:
        """输出插件元信息，供前端渲染与管理页面使用。

        Returns:
            包含平台标识、名称、字段定义及能力开关的 dict。
        """
        return {
            "platform": self.platform,
            "name": self.name,
            "description": self.description,
            "credential_fields": [f.__dict__ for f in self.credential_fields],
            "config_fields": [f.__dict__ for f in self.config_fields],
            "default_schedule_time": self.default_schedule_time,
            "login_supported": self.login_supported,
            "login_mode": self.login_mode,
            "login_modes": self.effective_login_modes(),
            "profile_supported": self.profile_supported,
            "following_supported": self.following_supported,
            "friends_supported": self.friends_supported,
            "friends_use_ids": self.friends_use_ids,
            "accent_color": self.accent_color,
        }
