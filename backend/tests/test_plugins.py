"""插件回归：无 Web 安装/卸载入口、加载失败保留既有状态。"""
from sqlalchemy import select

from app.core.config import PLUGINS_DIR
from app.core.database import session_scope
from app.models.plugin import Plugin


def _plugin_row(platform: str) -> Plugin | None:
    with session_scope() as db:
        return db.get(Plugin, platform)


def test_plugin_list_includes_capabilities(admin_client):
    plugins = {p["platform"]: p for p in admin_client.get("/api/plugins").json()}
    assert "fake" in plugins
    fake = plugins["fake"]
    assert fake["enabled"] is True
    assert fake["login_supported"] is True
    assert fake["friends_supported"] is True
    assert [f["key"] for f in fake["credential_fields"]] == ["username", "token"]


def test_web_install_and_uninstall_routes_are_gone(admin_client):
    """ZIP 安装 / Web 卸载链路必须不存在。"""
    assert admin_client.post("/api/plugins/install").status_code in (404, 405)
    assert admin_client.delete("/api/plugins/fake").status_code in (404, 405)
    assert admin_client.get("/api/plugins/diagnostics").status_code == 200


def test_disable_is_persisted(admin_client):
    response = admin_client.put("/api/plugins/fake", json={"enabled": False})
    assert response.status_code == 200
    assert admin_client.get("/api/plugins").json()[0]["enabled"] is False
    row = _plugin_row("fake")
    assert row is not None and row.enabled is False


def test_reload_failure_keeps_plugin_and_enabled_state(admin_client):
    """插件文件临时损坏时：仍沿用旧实例，且数据库中的启停记录不丢。"""
    admin_client.put("/api/plugins/fake", json={"enabled": False})
    plugin_file = PLUGINS_DIR / "fake" / "plugin.py"
    original = plugin_file.read_text(encoding="utf-8")
    try:
        plugin_file.write_text("this is not valid python !!!", encoding="utf-8")
        reload_response = admin_client.post("/api/plugins/reload")
        assert reload_response.status_code == 200
        diagnostics = admin_client.get("/api/plugins/diagnostics").json()
        assert diagnostics["load_errors"], "加载失败应被记录并展示"

        plugins = {p["platform"]: p for p in admin_client.get("/api/plugins").json()}
        assert "fake" in plugins, "临时加载失败不能把插件从列表里抹掉"
        assert plugins["fake"]["enabled"] is False, "用户此前的停用选择必须保留"
    finally:
        plugin_file.write_text(original, encoding="utf-8")
        admin_client.post("/api/plugins/reload")

    row = _plugin_row("fake")
    assert row is not None and row.enabled is False


def test_disabled_plugin_blocks_new_accounts(admin_client):
    admin_client.put("/api/plugins/fake", json={"enabled": False})
    response = admin_client.post(
        "/api/accounts",
        json={
            "platform": "fake",
            "name": "停用后新建",
            "credentials": {"username": "u", "token": "t"},
        },
    )
    assert response.status_code == 400
    assert "停用" in response.json()["detail"]


def test_unregistered_platform_record_is_not_deleted(admin_client):
    """数据库里残留的、当前未加载的插件记录不会被扫描清理掉。"""
    with session_scope() as db:
        db.add(Plugin(platform="removed-platform", name="已移除", enabled=False))
    admin_client.post("/api/plugins/reload")
    assert _plugin_row("removed-platform") is not None
    assert not [p for p in admin_client.get("/api/plugins").json() if p["platform"] == "removed-platform"]
