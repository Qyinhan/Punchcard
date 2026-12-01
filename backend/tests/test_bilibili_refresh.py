"""续期状态机与租约持久化回归：固定 HTTP 替身，不连接真实平台。"""
import copy
import importlib
import json
import re
from urllib.parse import parse_qs

import httpx
import pytest

from app.core import scheduler
from app.core.database import session_scope
from app.core.security import decrypt_json, encrypt_json
from app.models import Account
from app.plugins.base import CheckinResult
from app.services.credentials import CredentialPreparationError

refresh = importlib.import_module("data.plugins.bilibili.refresh")

_OLD_TOKEN = "old-token-test-only"
_NEW_TOKEN = "new-token-test-only"
_OLD_SESSION = "old-cookie-test-only"
_NEW_SESSION = "new-cookie-test-only"
_OLD_CSRF = "a" * 32
_NEW_CSRF = "b" * 32
_PENDING = "refresh_pending"


def _cookies(session, csrf, uid="123"):
    return json.dumps([
        {"name": name, "value": value, "domain": ".bilibili.com", "path": "/"}
        for name, value in {"SESSDATA": session, "bili_jct": csrf, "DedeUserID": uid}.items()
    ])


def _old_credentials():
    return {"cookies": _cookies(_OLD_SESSION, _OLD_CSRF), "refresh_token": _OLD_TOKEN, "phone": "keep"}


def _new_credentials(stage):
    return {
        "cookies": _cookies(_NEW_SESSION, _NEW_CSRF),
        "refresh_token": _NEW_TOKEN, "phone": "keep",
        _PENDING: {"old_token": _OLD_TOKEN, "stage": stage},
    }


def _cookie_headers(*, include_csrf=True, uid="123"):
    values = {"SESSDATA": _NEW_SESSION, "DedeUserID": uid}
    if include_csrf:
        values["bili_jct"] = _NEW_CSRF
    return [
        ("set-cookie", f"{name}={value}; Domain=bilibili.com; Path=/; Secure; HttpOnly")
        for name, value in values.items()
    ]


class _Scenario:
    """同时审计 HTTP 请求及模拟的可靠写入；断言不会先 confirm 后落库。"""
    def __init__(self, *, confirm_error=None, rotate_error=None, headers=None, need_refresh=True,
                 new_requires_refresh=False, persist_fails=None):
        self.confirm_error = confirm_error
        self.rotate_error = rotate_error
        self.headers = _cookie_headers() if headers is None else headers
        self.need_refresh = need_refresh
        self.new_requires_refresh = new_requires_refresh
        self.persist_fails = persist_fails
        self.db = _old_credentials()
        self.events = []
        self.transport = httpx.MockTransport(self.handle)

    def persist(self, credentials):
        stage = credentials.get(_PENDING, {}).get("stage", "done")
        self.events.append(f"persist:{stage}")
        if stage == self.persist_fails:
            return False
        self.db = copy.deepcopy(credentials)
        return True

    def handle(self, req):
        url = str(req.url)
        assert url.startswith(("https://passport.bilibili.com/", "https://www.bilibili.com/"))
        assert not req.url.query
        cookies = req.headers["Cookie"]
        if url == refresh._INFO:
            self.events.append("info")
            if _NEW_SESSION in cookies:
                assert self.db["refresh_token"] == _NEW_TOKEN
                assert self.db[_PENDING]["stage"] == "verify"
                return httpx.Response(200, json={"code": 0, "data": {"refresh": self.new_requires_refresh}})
            assert _OLD_SESSION in cookies
            return httpx.Response(200, json={
                "code": 0, "data": {"refresh": self.need_refresh, "timestamp": 1760000000000},
            })
        if url.startswith(refresh._CORRESPOND):
            self.events.append("correspond")
            assert _OLD_SESSION in cookies
            assert re.fullmatch("[a-f0-9]{256}", url.removeprefix(refresh._CORRESPOND))
            return httpx.Response(200, text='<html><div id="1-name">nonce-123</div></html>')
        assert req.method == "POST"
        form = parse_qs(req.content.decode())
        if url == refresh._REFRESH:
            self.events.append("rotate")
            assert self.db[_PENDING]["stage"] == "rotating"
            assert self.db["refresh_token"] == _OLD_TOKEN
            assert form == {
                "csrf": [_OLD_CSRF], "refresh_csrf": ["nonce-123"],
                "source": ["main_web"], "refresh_token": [_OLD_TOKEN],
            }
            if self.rotate_error:
                raise self.rotate_error
            return httpx.Response(200, headers=self.headers, json={
                "code": 0, "data": {"status": 0, "refresh_token": _NEW_TOKEN},
            })
        assert url == refresh._CONFIRM
        self.events.append("confirm")
        assert self.db[_PENDING]["stage"] == "confirm"
        assert self.db["refresh_token"] == _NEW_TOKEN
        assert _NEW_SESSION in cookies and _OLD_SESSION not in cookies
        assert form == {"csrf": [_NEW_CSRF], "refresh_token": [_OLD_TOKEN]}
        if self.confirm_error:
            raise self.confirm_error
        return httpx.Response(200, json={"code": 0})

    def run(self):
        return refresh.prepare_credentials(self.db, self.persist, transport=self.transport)


def test_legacy_without_token_does_not_call_platform():
    s = _Scenario()
    legacy = {"sessdata": _OLD_SESSION}
    assert refresh.prepare_credentials(legacy, s.persist, transport=s.transport) == legacy
    assert s.events == []


def test_cookie_info_not_due_no_writes_or_rotation():
    s = _Scenario(need_refresh=False)
    assert s.run() == _old_credentials()
    assert s.events == ["info"]


def test_rotation_persists_and_verifies_before_confirming():
    s = _Scenario()
    result = s.run()
    assert s.events == [
        "info", "correspond", "persist:rotating", "rotate", "persist:verify",
        "info", "persist:confirm", "persist:confirm", "confirm", "persist:done",
    ]
    assert result == s.db
    assert result["refresh_token"] == _NEW_TOKEN
    assert _NEW_SESSION in result["cookies"] and _OLD_SESSION not in result["cookies"]
    assert result["phone"] == "keep"
    assert _PENDING not in result and _OLD_TOKEN not in str(result)


@pytest.mark.parametrize("stage,forbidden", [
    ("rotating", "rotate"), ("verify", "confirm"), ("confirm", "confirm"),
])
def test_persist_failure_prevents_next_mutation(stage, forbidden):
    s = _Scenario(persist_fails=stage)
    with pytest.raises(CredentialPreparationError, match="写入"):
        s.run()
    assert forbidden not in s.events


def test_confirmation_failure_leaves_recoverable_pending_and_resumes():
    s = _Scenario(confirm_error=httpx.ReadTimeout("secret text"))
    with pytest.raises(CredentialPreparationError) as caught:
        s.run()
    assert caught.value.status == "unknown" and "secret text" not in str(caught.value)
    assert s.db[_PENDING] == {"old_token": _OLD_TOKEN, "stage": "confirm"}
    assert _NEW_SESSION in s.db["cookies"]
    s.confirm_error = None
    s.events.clear()
    assert _PENDING not in s.run()
    assert s.events == ["persist:confirm", "confirm", "persist:done"]


def test_unknown_rotation_result_is_not_replayed():
    s = _Scenario(rotate_error=httpx.ReadTimeout(_OLD_TOKEN))
    with pytest.raises(CredentialPreparationError) as caught:
        s.run()
    assert caught.value.status == "unknown"
    assert _OLD_TOKEN not in str(caught.value)
    assert s.db[_PENDING]["stage"] == "rotating"
    s.rotate_error = None
    s.events.clear()
    with pytest.raises(CredentialPreparationError, match="不会重放"):
        s.run()
    assert s.events == []


@pytest.mark.parametrize("headers", [_cookie_headers(include_csrf=False), _cookie_headers(uid="456")])
def test_incomplete_or_wrong_identity_response_never_confirms(headers):
    s = _Scenario(headers=headers)
    with pytest.raises(CredentialPreparationError, match="不完整或不匹配"):
        s.run()
    assert s.db[_PENDING]["stage"] == "rotating"
    assert "confirm" not in s.events


def test_new_cookie_verification_must_pass():
    s = _Scenario(new_requires_refresh=True)
    with pytest.raises(CredentialPreparationError, match="核验"):
        s.run()
    assert s.db[_PENDING]["stage"] == "verify"
    assert "confirm" not in s.events
    s.new_requires_refresh = False
    s.events.clear()
    assert _PENDING not in s.run()
    assert s.events == ["info", "persist:confirm", "persist:confirm", "confirm", "persist:done"]


def test_risk_control_response_stops_without_followups():
    events = []

    def blocked(req):
        events.append(str(req.url))
        return httpx.Response(412, text=_OLD_TOKEN)

    with pytest.raises(CredentialPreparationError) as caught:
        refresh.prepare_credentials(_old_credentials(), lambda _: False, transport=httpx.MockTransport(blocked))
    assert not caught.value.retryable
    assert _OLD_TOKEN not in str(caught.value)
    assert events == [refresh._INFO]


def test_scheduler_persists_each_stage_and_uses_final_credentials(admin_client, make_account, fake_plugin, monkeypatch):
    account_id = make_account()["id"]
    initial = _old_credentials()
    with session_scope() as db:
        db.get(Account, account_id).credentials = encrypt_json(initial)
    s = _Scenario()

    def prepare(credentials, persist):
        assert credentials == initial

        def audited_persist(candidate):
            assert persist(candidate)
            with session_scope() as db:
                raw = db.get(Account, account_id).credentials
                assert decrypt_json(raw) == candidate
                assert _OLD_TOKEN not in raw and _NEW_TOKEN not in raw
            return s.persist(candidate)

        return refresh.prepare_credentials(credentials, audited_persist, transport=s.transport)

    def checkin(credentials, _extra):
        assert credentials == s.db
        assert _PENDING not in credentials
        assert credentials["refresh_token"] == _NEW_TOKEN
        return CheckinResult(True, "安全执行")

    monkeypatch.setattr(fake_plugin, "prepare_credentials", prepare, raising=False)
    fake_plugin.checkin_hook = checkin
    assert scheduler.run_checkin(account_id, "manual").status == "success"
    assert "confirm" in s.events


def test_scheduler_credential_cas_rejects_external_change_and_no_checkin(admin_client, account, fake_plugin, monkeypatch):
    account_id = account["id"]
    new_manual = {"username": "alice", "token": "manual-update"}
    called = []

    def prepare(credentials, persist):
        with session_scope() as db:
            db.get(Account, account_id).credentials = encrypt_json(new_manual)
        assert not persist({**credentials, "token": "old-session-refresh"})
        raise CredentialPreparationError("写入冲突", retryable=False)

    monkeypatch.setattr(fake_plugin, "prepare_credentials", prepare, raising=False)
    fake_plugin.checkin_hook = lambda *_: called.append(1)
    result = scheduler.run_checkin(account_id, "manual")
    assert result.status == "failed"
    with session_scope() as db:
        assert decrypt_json(db.get(Account, account_id).credentials) == new_manual
    assert called == []


def test_scheduler_rejects_unsaved_credentials(admin_client, account, fake_plugin, monkeypatch):
    called = []
    monkeypatch.setattr(fake_plugin, "prepare_credentials", lambda creds, _persist: {**creds, "token": "never-saved"}, raising=False)
    fake_plugin.checkin_hook = lambda *_: called.append(1)
    assert scheduler.run_checkin(account["id"], "manual").status == "failed"
    assert called == []


def test_confirmation_succeeded_but_cleanup_failed_never_rolls_back():
    s = _Scenario(persist_fails="done")
    with pytest.raises(CredentialPreparationError) as caught:
        s.run()
    assert caught.value.status == "unknown"
    assert "confirm" in s.events
    # 已确认但最后清理失败时仍是“新凭证 + 待确认状态”，不恢复旧凭证。
    assert s.db[_PENDING]["stage"] == "confirm"
    assert s.db["refresh_token"] == _NEW_TOKEN and _OLD_SESSION not in s.db["cookies"]


@pytest.mark.parametrize("response", [
    httpx.Response(302, headers={"location": "https://example.org/collect"}),
    httpx.Response(200, text="<html><div id='1-name'>one</div><div id='1-name'>two</div></html>"),
])
def test_correspond_rejects_redirect_and_ambiguous_csrf(response):
    events = []

    def handle(req):
        events.append(req.method)
        if str(req.url) == refresh._INFO:
            return httpx.Response(200, json={"code": 0, "data": {"refresh": True, "timestamp": 1760000000000}})
        assert str(req.url).startswith(refresh._CORRESPOND)
        return response

    with pytest.raises(CredentialPreparationError):
        refresh.prepare_credentials(_old_credentials(), lambda _: pytest.fail("不得保存"), transport=httpx.MockTransport(handle))
    assert events == ["GET", "GET"]


def test_scheduler_credential_persist_rejects_lost_lease(admin_client, account, fake_plugin, monkeypatch):
    account_id = account["id"]
    original = {"username": "alice", "token": "secret-token"}
    observed = []

    def prepare(creds, persist):
        with session_scope() as db:
            # 模拟持有者已变化；旧 worker 不得再写新凭证。
            db.get(Account, account_id).running_token = "different-owner"
        observed.append(persist({**creds, "token": "never-saved"}))
        raise CredentialPreparationError("租约失效", retryable=False)

    monkeypatch.setattr(fake_plugin, "prepare_credentials", prepare, raising=False)
    fake_plugin.checkin_hook = lambda *_: pytest.fail("旧 worker 不得签到")
    result = scheduler.run_checkin(account_id, "manual")
    assert observed == [False] and result.status == "unknown"
    with session_scope() as db:
        assert decrypt_json(db.get(Account, account_id).credentials) == original
