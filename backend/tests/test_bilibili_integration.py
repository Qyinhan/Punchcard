"""真实随附 B 站插件通过隔离注册表/API/任务队列运行，所有平台请求用替身。"""
import json
import shutil

import pytest

from app.core.config import PLUGINS_DIR
from app.core.database import session_scope
from app.core.security import decrypt_json
from app.models import Account
from app.plugins.base import CheckinResult
from app.plugins.registry import registry
from test_accounts import _wait_job
from test_plugin_contract import BUNDLED_PLUGINS


@pytest.fixture
def bili_plugin(admin_client):
    target = PLUGINS_DIR / "bilibili"
    shutil.copytree(BUNDLED_PLUGINS / "bilibili", target, ignore=shutil.ignore_patterns("__pycache__"))
    try:
        response = admin_client.post("/api/plugins/reload")
        assert response.status_code == 200, response.text
        plugin = registry.get_enabled("bilibili")
        assert plugin is not None, response.json()
        yield plugin
    finally:
        shutil.rmtree(target)
        registry.reload()


def test_registry_and_legacy_account_config(admin_client, bili_plugin):
    metadata = next(p for p in admin_client.get("/api/plugins").json() if p["platform"] == "bilibili")
    assert set(metadata["login_modes"]) == {"qr", "geetest_sms"}
    assert metadata["profile_supported"] and metadata["following_supported"]
    # 原来仅登录的账号不擅自开始观看、分享或消耗硬币。
    r = admin_client.post("/api/accounts", json={
        "platform": "bilibili", "name": "旧账户", "credentials": {"sessdata": "test-session"}
    })
    assert r.status_code == 201, r.text
    config = r.json()["extra_config"]
    assert config["watch_enabled"] is False
    assert config["share_enabled"] is False
    assert config["coin_count"] == 0
    assert "test-session" not in r.text
    assert "reserve_coins" not in config
    result = admin_client.put(f"/api/accounts/{r.json()['id']}", json={"extra_config": {"coin_count": 6}})
    assert result.status_code in (400, 422), result.text


def test_import_full_cookie_and_run_registered_job(admin_client, bili_plugin, monkeypatch):
    r = admin_client.post("/api/accounts", json={
        "platform": "bilibili", "name": "新账户",
        "credentials": {"cookie_header": "SESSDATA=private-session; bili_jct=private-csrf; DedeUserID=123"},
        "extra_config": {"coin_count": 2, "target_strategy": "uids", "target_uids": "123"},
    })
    assert r.status_code == 201, r.text
    account_id = r.json()["id"]
    assert "private-session" not in r.text and "private-csrf" not in r.text
    with session_scope() as db:
        credentials = decrypt_json(db.get(Account, account_id).credentials)
    assert "cookie_header" not in credentials
    stored = credentials["cookies"]
    cookies = json.loads(stored) if isinstance(stored, str) else stored
    assert {row["name"] for row in cookies} >= {"SESSDATA", "bili_jct", "DedeUserID"}

    def fake_checkin(creds, extra):
        assert extra["coin_count"] == 2
        assert any(row["name"] == "bili_jct" for row in json.loads(creds["cookies"]))
        return CheckinResult(True, "模拟完成", extra={"targets": [
            {"target": "登录", "status": "success", "detail": "已核验"},
            {"target": "投币", "status": "success", "detail": "模拟 2 枚"},
        ]}, status="success")

    monkeypatch.setattr(bili_plugin, "checkin", fake_checkin)
    r = admin_client.post(f"/api/accounts/{account_id}/checkin")
    assert r.status_code == 202, r.text
    job = _wait_job(admin_client, r.json()["job_id"])
    assert job["status"] == "success" and job["result"]["status"] == "success", job
    log = admin_client.get("/api/logs").json()["items"][0]
    assert len(log["result_details"]) == 2
