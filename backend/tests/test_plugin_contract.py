"""随附平台插件契约回归：只加载模块与元信息，不执行任何平台任务。

这里用静态加载覆盖协议部分：真插件必须仍是 ``BasePlugin``
子类、平台标识稳定、字段声明可序列化、配置字段不含敏感值。
"""
import importlib.util
import json
import sys
import time
from pathlib import Path

import pytest

from app.plugins.base import BasePlugin

# 真实的随附插件目录：只读，和测试用的临时数据目录无关
BUNDLED_PLUGINS = Path(__file__).resolve().parents[1] / "data" / "plugins"


def test_bundled_platform_set():
    """发布包只包含当前支持的内置平台。"""
    assert {p.name for p in BUNDLED_PLUGINS.iterdir() if p.is_dir() and not p.name.startswith((".", "__"))} == {"douyin", "bilibili"}


def _load_plugin(dirname: str) -> BasePlugin:
    """按注册表同样的规则加载一个随附插件目录（不写入临时数据目录）。"""
    path = BUNDLED_PLUGINS / dirname
    module_name = f"contract_{dirname}_{time.time_ns()}"
    init_file = path / "__init__.py"
    if init_file.exists():
        spec = importlib.util.spec_from_file_location(
            module_name, init_file, submodule_search_locations=[str(path)]
        )
    else:
        spec = importlib.util.spec_from_file_location(module_name, path / "plugin.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module.plugin


@pytest.mark.parametrize(
    ("dirname", "platform"),
    [("douyin", "douyin"), ("bilibili", "bilibili")],
)
def test_bundled_plugin_matches_contract(dirname: str, platform: str) -> None:
    """随附插件仍符合当前插件协议。"""
    plugin = _load_plugin(dirname)

    assert isinstance(plugin, BasePlugin)
    assert plugin.platform == platform, "平台标识必须稳定，不能因展示名变化而改变"
    assert plugin.name and plugin.description
    assert plugin.credential_fields, "至少声明一个凭证字段"
    for field in plugin.credential_fields:
        assert field.key and field.label
        assert field.type in {"text", "password", "textarea", "number"}
    for field in plugin.config_fields:
        assert not field.sensitive, "配置字段以明文存储，不能声明为敏感字段"

    described = plugin.describe()
    for key in (
        "platform",
        "name",
        "description",
        "credential_fields",
        "config_fields",
        "default_schedule_time",
        "login_supported",
        "login_mode",
        "friends_supported",
        "accent_color",
    ):
        assert key in described
    # 字段元信息必须可以直接 JSON 序列化交给前端
    json.dumps(described, ensure_ascii=False)
    assert callable(plugin.checkin)
