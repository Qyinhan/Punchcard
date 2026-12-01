"""资料与关注列表 API：隔离账户、任务队列和严格输出字段。"""
import threading

from app.core import jobs
from app.core.database import session_scope
from app.core.security import encrypt_json
from app.models import Account
from app.plugins.registry import registry
from app.services.account_details import MAX_FOLLOWINGS, normalize_followings, safe_avatar
from test_jobs import _wait_job


def _enable_profile(plugin, monkeypatch, fn):
    monkeypatch.setattr(plugin, "profile_supported", True, raising=False)
    monkeypatch.setattr(plugin, "get_profile", fn, raising=False)


def _enable_followings(plugin, monkeypatch, fn):
    monkeypatch.setattr(plugin, "following_supported", True, raising=False)
    monkeypatch.setattr(plugin, "list_followings", fn, raising=False)


def test_queries_require_login(client):
    for path in ("profile", "followings"):
        assert client.post(f"/api/accounts/1/{path}").status_code == 401


def test_profile_capability_and_availability(admin_client, fake_plugin, account, monkeypatch):
    url = f"/api/accounts/{account['id']}/profile"
    assert admin_client.post(url).status_code == 409
    _enable_profile(fake_plugin, monkeypatch, lambda *_: {})
    registry.set_enabled("fake", False)
    assert admin_client.post(url).status_code == 409
    assert admin_client.post("/api/accounts/999999/profile").status_code == 404


def test_profile_is_sanitized_and_disabled_account_can_query(admin_client, fake_plugin, make_account, monkeypatch):
    account = make_account(enabled=False)

    def query(credentials, extra):
        assert credentials["token"] == "secret-token"
        assert extra["note"] == ""
        return {
            "uid": 1000000000000000001, "nickname": "测试\n用户", "avatar": "http://i0.hdslb.com/bfs/face/a.jpg?token=hidden",
            "level": 3, "current_exp": 900, "coins": 1.5, "bcoin": float("nan"),
            "vip_status": True, "vip_due_at": "2027-01-01T00:00:00+00:00",
            "daily_tasks": {"login": True, "coin_count": 1, "watch": "False", "token": credentials["token"]},
            "credentials": credentials, "raw": ["private data"],
        }

    _enable_profile(fake_plugin, monkeypatch, query)
    response = admin_client.post(f"/api/accounts/{account['id']}/profile")
    assert response.status_code == 202
    result = _wait_job(admin_client, response.json()["job_id"])
    assert result["status"] == "success"
    assert result["kind"] == "profile"
    data = result["result"]
    assert data["uid"] == "1000000000000000001"
    assert data["nickname"] == "测试用户"
    assert data["avatar"] == "https://i0.hdslb.com/bfs/face/a.jpg"
    assert data["coins"] == 1.5 and data["bcoin"] is None
    assert data["daily_tasks"]["watch"] is None
    assert data["vip_due_at"] == "2027-01-01T00:00:00+00:00"
    assert "credentials" not in data and "raw" not in data
    assert "token" not in data["daily_tasks"] and "secret-token" not in str(result)


def test_credentials_unreadable_rejected_without_replacing(admin_client, fake_plugin, account, monkeypatch):
    with session_scope() as db:
        db.get(Account, account["id"]).credentials = "invalid-ciphertext"
    _enable_profile(fake_plugin, monkeypatch, lambda *_: {})
    response = admin_client.post(f"/api/accounts/{account['id']}/profile")
    assert response.status_code == 409
    assert "解密" in response.json()["detail"]
    with session_scope() as db:
        assert db.get(Account, account["id"]).credentials == "invalid-ciphertext"


def test_query_conflict_and_credential_changed_while_reading(admin_client, fake_plugin, account, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    account_id = account["id"]

    def query(*_):
        entered.set()
        assert release.wait(5)
        return {"uid": "1", "nickname": "old"}

    _enable_profile(fake_plugin, monkeypatch, query)
    _enable_followings(fake_plugin, monkeypatch, lambda *_: [])
    try:
        response = admin_client.post(f"/api/accounts/{account_id}/profile")
        assert response.status_code == 202 and entered.wait(5)
        assert admin_client.post(f"/api/accounts/{account_id}/followings").status_code == 409
        with session_scope() as db:
            db.get(Account, account_id).credentials = encrypt_json({"username": "new", "token": "new-secret"})
    finally:
        release.set()
    job = _wait_job(admin_client, response.json()["job_id"])
    assert job["status"] == "failed" and job["result"] is None
    assert job["error_code"] == "account_changed"


def test_query_capacity_uses_shared_queue(admin_client, fake_plugin, account, monkeypatch):
    monkeypatch.setattr(jobs, "MAX_QUEUED_JOBS", 1)
    _enable_followings(fake_plugin, monkeypatch, lambda *_: [])
    release = threading.Event()
    try:
        jobs.start_job("checkin", 999, release.wait, 5)
        assert admin_client.post(f"/api/accounts/{account['id']}/followings").status_code == 503
    finally:
        release.set()


def test_followings_output_is_bounded_and_deduped(admin_client, fake_plugin, account, monkeypatch):
    def query(_):
        return {"followings": [
            {"uid": 1, "name": "A", "avatar": "https://i2.hdslb.com/bfs/x.jpg", "secret": "test"},
            {"uid": 1, "name": "Duplicate"},
            {"uid": "2", "name": "B", "avatar": "https://evil.example/test"},
        ], "total": 7, "truncated": True, "page_raw": {"token": "hidden"}}

    _enable_followings(fake_plugin, monkeypatch, query)
    response = admin_client.post(f"/api/accounts/{account['id']}/followings")
    assert response.status_code == 202
    job = _wait_job(admin_client, response.json()["job_id"])
    assert job["status"] == "success"
    assert job["result"] == {"followings": [
        {"uid": "1", "name": "A", "avatar": "https://i2.hdslb.com/bfs/x.jpg"},
        {"uid": "2", "name": "B", "avatar": None},
    ], "total": 7, "truncated": True}
    items = [{"uid": str(i + 1)} for i in range(MAX_FOLLOWINGS + 1)]
    normalized = normalize_followings(items)
    assert len(normalized["followings"]) == MAX_FOLLOWINGS
    assert normalized["truncated"] is True


def test_avatar_secrets_and_untrusted_hosts_are_not_exposed(admin_client):
    for url in (
        "https://i0.hdslb.com.attacker.test/a.jpg",
        "https://i0.hdslb.com@evil.example/a",
        "https://user:pass@i0.hdslb.com/a.jpg",
        "https://i0.hdslb.com:8443/a.jpg",
        "https://i0.hdslb.com/../a.jpg",
        "data:image/png;base64,abcd",
    ):
        assert safe_avatar(url) is None
    assert safe_avatar("//i1.hdslb.com/bfs/face/a.jpg?private=abc#token") == "https://i1.hdslb.com/bfs/face/a.jpg"
    csp = admin_client.get("/api/health").headers["content-security-policy"]
    img_src = next(part for part in csp.split("; ") if part.startswith("img-src"))
    assert "https://i1.hdslb.com" in img_src and "https://*.hdslb.com" not in img_src
