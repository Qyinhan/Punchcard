"""登录会话代际、凭证并发与资源关闭回归（仅模拟平台）。"""
import importlib
import threading

import pytest

from app.core.security import decrypt_json
from app.core.database import SessionLocal
from app.models import Account
from app.services.login_sessions import LoginSessionRegistry, SessionConflict


class FakeSession:
    def __init__(self, stage="initializing"):
        self.state = {"stage": stage}
        self.closed = False
        self.code_submissions = 0

    def start(self):
        pass

    def show_qr(self):
        pass

    def submit_code(self, code):
        self.code_submissions += 1

    def status(self):
        return dict(self.state)

    def close(self):
        self.closed = True


def test_login_generation_and_owner_are_isolated(admin_client, account, fake_plugin):
    fake_plugin.session_factory = lambda _id: FakeSession("code")
    account_id = account["id"]
    url = f"/api/accounts/{account_id}/login"
    first = admin_client.post(url + "/qr").json()["session_id"]
    second = admin_client.post(url + "/qr").json()["session_id"]
    assert first != second
    assert admin_client.delete(url, params={"session_id": first}).status_code == 404
    assert admin_client.get(url, params={"session_id": first}).status_code == 404
    assert admin_client.get(url, params={"session_id": second}).status_code == 200

    # 同一个管理员的另一个登录令牌不得控制旧后台会话发起的交互登录。
    from fastapi.testclient import TestClient
    from app.main import app

    other = TestClient(app)
    try:
        assert other.post("/api/auth/login", json={
            "username": "admin", "password": "test-password-123",
        }).status_code == 200
        assert other.delete(url, params={"session_id": second}).status_code == 404
        assert other.get(url, params={"session_id": second}).status_code == 404
    finally:
        other.close()
    assert admin_client.get(url, params={"session_id": second}).status_code == 200


def test_login_credentials_cas_preserves_new_manual_update(admin_client, account, fake_plugin):
    session = FakeSession()
    fake_plugin.session_factory = lambda _id: session
    url = f"/api/accounts/{account['id']}"
    sid = admin_client.post(url + "/login/qr").json()["session_id"]
    assert admin_client.put(url, json={"credentials": {"token": "new-token"}}).status_code == 200
    session.state = {"stage": "success", "cookies": [{"name": "session", "value": "old-cookie"}]}
    state = admin_client.get(url + "/login", params={"session_id": sid}).json()
    assert state["stage"] == "failed" and not state["saved"]
    with SessionLocal() as db:
        creds = decrypt_json(db.get(Account, account["id"]).credentials)
    assert creds["token"] == "new-token"
    assert "cookies" not in creds


def test_duplicate_login_code_and_conflicting_jobs_are_rejected(admin_client, account, fake_plugin):
    session = FakeSession("qr")
    fake_plugin.session_factory = lambda _id: session
    url = f"/api/accounts/{account['id']}"
    sid = admin_client.post(url + "/login/qr").json()["session_id"]
    payload = {"code": "123456", "session_id": sid}
    assert admin_client.post(url + "/login/code", json=payload).status_code == 409
    assert admin_client.post(url + "/checkin").status_code == 409
    assert admin_client.post(url + "/sync-friends").status_code == 409
    assert admin_client.delete(url).status_code == 409
    session.state = {"stage": "code"}
    assert admin_client.post(url + "/login/code", json=payload).status_code == 200
    assert admin_client.post(url + "/login/code", json=payload).status_code == 409
    assert session.code_submissions == 1


def test_expiry_keeps_resource_slot_until_worker_really_stops():
    class AsyncSession(FakeSession):
        stopped = False

        def is_closed(self):
            return self.stopped

    registry = LoginSessionRegistry()
    session = AsyncSession()
    entry = registry.start(1, session)
    entry.created_at = -1000000000
    registry.cleanup_expired()
    assert session.closed and registry.is_active(1)
    assert registry.get(1) is None
    with pytest.raises(SessionConflict):
        registry.start(2, FakeSession())
    session.stopped = True
    assert registry.cleanup_expired() == 1
    assert registry.active_count() == 0
    registry.start(2, FakeSession())
    registry.reset()
    assert registry.active_count() == 0


def test_friend_sync_does_not_overwrite_new_credentials(admin_client, account, fake_plugin):
    started, release = threading.Event(), threading.Event()

    def sync(_creds):
        started.set()
        assert release.wait(5)
        return ["旧账号好友"]

    fake_plugin.friends_hook = sync
    url = f"/api/accounts/{account['id']}"
    job = admin_client.post(url + "/sync-friends").json()["job_id"]
    try:
        assert started.wait(3)
        assert admin_client.put(url, json={"credentials": {"token": "other-token"}}).status_code == 200
    finally:
        release.set()
    import time

    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        state = admin_client.get(f"/api/jobs/{job}").json()
        if state["status"] != "running":
            break
        time.sleep(0.05)
    assert state["status"] == "failed"
    assert "friends" not in admin_client.get(url).json()["extra_config"]


def test_bilibili_worker_is_bounded_and_cancellation_discards_late_result(monkeypatch):
    from test_plugin_contract import _load_plugin

    plugin = _load_plugin("bilibili")
    package = plugin.__class__.__module__.rsplit(".", 1)[0]
    module = importlib.import_module(package + ".login_session")
    session = module.LoginSession(1)
    started, release = threading.Event(), threading.Event()

    def request(_phone):
        started.set()
        assert release.wait(5)
        session._set_state({"stage": "success", "cookies": [{"name": "late", "value": "secret"}]})

    monkeypatch.setattr(session, "_do_send_code", request)
    session.start()
    try:
        session.send_code("13912345678")
        assert started.wait(2)
        with pytest.raises(ValueError):
            session.send_code("13912345678")
        session.close()
        assert not session.is_closed()
    finally:
        release.set()
        session._thread.join(timeout=2)
    assert session.is_closed()
    assert session.status()["stage"] == "failed"
    assert "cookies" not in session.status()


def test_current_client_disallows_implicit_replacement_and_limits_starts(admin_client, account, fake_plugin):
    from app.services.login_sessions import MAX_LOGIN_STARTS_PER_MINUTE

    fake_plugin.session_factory = lambda _id: FakeSession("qr")
    url = f"/api/accounts/{account['id']}/login"
    sid = admin_client.post(url + "/qr?replace_existing=false").json()["session_id"]
    stale_start = admin_client.post(url + "/qr?replace_existing=false")
    assert stale_start.status_code == 409
    assert admin_client.get(url, params={"session_id": sid}).status_code == 200
    assert admin_client.delete(url, params={"session_id": sid}).status_code == 200
    for _ in range(MAX_LOGIN_STARTS_PER_MINUTE - 1):
        res = admin_client.post(url + "/qr?replace_existing=false")
        assert res.status_code == 200
        assert admin_client.delete(url, params={"session_id": res.json()["session_id"]}).status_code == 200
    assert admin_client.post(url + "/qr?replace_existing=false").status_code == 429
