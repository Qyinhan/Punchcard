"""B 站扫码及完整 Cookie 导入回归：只使用模拟 HTTP、临时数据库。"""

import base64
import importlib
import json

import httpx
import pytest

from app.core.database import session_scope
from app.core.security import decrypt_json, encrypt_json
from app.models import Account
from test_plugin_contract import _load_plugin


@pytest.fixture
def modules():
    plugin = _load_plugin("bilibili")
    package = plugin.__class__.__module__.rsplit(".", 1)[0]
    return {name: importlib.import_module(package + "." + name)
            for name in ("credentials", "qr_login", "login_session")}


def test_complete_cookie_import_and_refresh_invalidation(modules):
    creds = modules["credentials"]
    old = {
        "phone": "13000000000", "sessdata": "old",
        "refresh_token": "old-token", "refresh_pending": {"old_token": "another", "stage": "confirm"},
    }
    imported = creds.merge_manual_credentials(old, {
        "cookie_header": "Cookie: SESSDATA=abc%2Cdef; bili_jct=csrf123; DedeUserID=42; sid=a=b",
        "refresh_token": "new-token",
    })
    cookies = {c["name"]: c["value"] for c in json.loads(imported["cookies"])}
    assert cookies == {"SESSDATA": "abc%2Cdef", "bili_jct": "csrf123", "DedeUserID": "42", "sid": "a=b"}
    assert imported["phone"] == old["phone"] and imported["refresh_token"] == "new-token"
    assert not {"sessdata", "cookie_header", "refresh_pending"} & imported.keys()
    manual = creds.merge_manual_credentials(imported, {"sessdata": "fresh"})
    assert "refresh_token" not in manual and creds.get_sessdata(manual) == "fresh"
    assert creds.get_sessdata(old) == "old"
    assert creds.merge_manual_credentials(imported, {"phone": "123"})["refresh_token"] == "new-token"
    assert creds.merge_login_credentials(imported, [{"name": "SESSDATA", "value": "login"}]) == {
        "phone": old["phone"],
        "cookies": json.dumps([{"name": "SESSDATA", "value": "login", "domain": ".bilibili.com", "path": "/"}]),
    }


def test_json_cookie_import(modules):
    creds = modules["credentials"]
    imported = creds.merge_manual_credentials({}, {"cookie_header": json.dumps([
        {"name": "SESSDATA", "value": "sample", "domain": ".bilibili.com", "path": "/", "httpOnly": True},
        {"name": "bili_jct", "value": "csrf", "domain": "api.bilibili.com", "path": "/"},
    ], indent=2)})
    out = json.loads(imported["cookies"])
    assert out[1]["domain"] == "api.bilibili.com"
    assert creds.get_sessdata(imported) == "sample"
    assert "cookie_header" not in imported


@pytest.mark.parametrize("updates", [
    {"cookie_header": "bili_jct=some-csrf"},
    {"cookie_header": "SESSDATA=secret\r\nX-Test: a"},
    {"cookie_header": "SESSDATA=secret; malformed"},
    {"cookies": [{"name": "SESSDATA", "value": "secret", "domain": "evil.example"}]},
    {"cookies": [{"name": "SESSDATA", "value": "a;b"}]},
    {"refresh_token": "standalone"},
    {"refresh_pending": {"old_token": "not-allowed"}},
])
def test_invalid_import_is_rejected_without_echoing_secret(modules, updates):
    with pytest.raises(ValueError) as exc:
        modules["credentials"].merge_manual_credentials({}, updates)
    assert "secret" not in str(exc.value)


def _mock_client(monkeypatch, handler):
    real = httpx.Client

    def client(*args, **kwargs):
        assert not kwargs.get("follow_redirects")
        return real(*args, transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx, "Client", client)


def test_qr_wait_scan_success(modules, monkeypatch):
    qr = modules["qr_login"]
    monkeypatch.setattr(qr, "_POLL_SECONDS", 0.001)
    poll_codes = iter([86101, 86090, 0])

    def handler(request):
        assert request.url.host == "passport.bilibili.com"
        if request.url.path.endswith("/generate"):
            return httpx.Response(200, json={
                "code": 0, "data": {
                    "url": "https://passport.bilibili.com/h5-app/passport/login/confirm?q=sample",
                    "qrcode_key": "sample-key",
                },
            })
        assert request.url.params["qrcode_key"] == "sample-key"
        code = next(poll_codes)
        headers = [
            ("Set-Cookie", "SESSDATA=new-cookie; Domain=.bilibili.com; Path=/; Secure"),
            ("Set-Cookie", "bili_jct=csrf; Domain=.bilibili.com; Path=/; Secure"),
        ] if code == 0 else []
        return httpx.Response(200, json={
            "code": 0, "data": {"code": code, "refresh_token": "new-refresh" if code == 0 else ""}
        }, headers=headers)

    _mock_client(monkeypatch, handler)
    session = qr.QRLoginSession(1)
    states = []
    real_set = session._set_state

    def set_state(state):
        states.append(state)
        real_set(state)

    monkeypatch.setattr(session, "_set_state", set_state)
    session.start()
    session.show_qr()
    session._thread.join(timeout=2)
    assert session.is_closed()
    assert states[0]["stage"] == "qr" and not states[0]["scanned"]
    assert base64.b64decode(states[0]["qr_image"]).startswith(b"\x89PNG")
    assert states[1]["scanned"]
    result = session.status()
    assert result["stage"] == "success" and result["refresh_token"] == "new-refresh"
    assert {c["name"] for c in result["cookies"]} == {"SESSDATA", "bili_jct"}


@pytest.mark.parametrize("poll,expected", [(86038, "二维码已过期"), (0, "未获取 SESSDATA"), (99999, "扫码登录请求失败")])
def test_qr_terminal_state(modules, monkeypatch, poll, expected):
    qr = modules["qr_login"]
    monkeypatch.setattr(qr, "_POLL_SECONDS", 0.001)

    def handler(request):
        if request.url.path.endswith("/generate"):
            return httpx.Response(200, json={"code": 0, "data": {
                "url": "https://passport.bilibili.com/scan", "qrcode_key": "sample",
            }})
        return httpx.Response(200, json={"code": 0, "data": {"code": poll}})

    _mock_client(monkeypatch, handler)
    session = qr.QRLoginSession(1)
    session.start()
    session.show_qr()
    session._thread.join(timeout=2)
    assert session.is_closed() and session.status()["stage"] == "failed"
    assert expected in session.status()["error"]


def test_qr_cancel_during_request_does_not_publish_secrets(modules, monkeypatch):
    qr = modules["qr_login"]
    session = qr.QRLoginSession(1)

    def handler(request):
        session.close()
        return httpx.Response(200, json={"code": 0, "data": {
            "url": "https://passport.bilibili.com/sensitive", "qrcode_key": "secret",
        }})

    _mock_client(monkeypatch, handler)
    session.start()
    session.show_qr()
    session._thread.join(timeout=2)
    assert session.is_closed() and session.status() == {"stage": "failed", "error": "登录已取消"}


def test_sms_login_gets_refresh_token(modules, monkeypatch):
    def handler(request):
        assert request.url.host == "passport.bilibili.com"
        return httpx.Response(200, json={"code": 0, "data": {"refresh_token": "fresh"}},
            headers={"Set-Cookie": "SESSDATA=sms-cookie; Domain=.bilibili.com; Path=/; Secure"})

    _mock_client(monkeypatch, handler)
    session = modules["login_session"].LoginSession(42)
    session._do_login("123456")
    assert session.status()["stage"] == "success"
    assert session.status()["refresh_token"] == "fresh"


def test_new_login_token_saved_with_cas_and_never_exposed(admin_client, account, fake_plugin, modules, monkeypatch):
    account_id = account["id"]
    creds = modules["credentials"]
    monkeypatch.setattr(fake_plugin, "merge_login_credentials", creds.merge_login_credentials, raising=False)
    monkeypatch.setattr(fake_plugin, "login_modes", ["qr", "geetest_sms"])
    with session_scope() as db:
        row = db.get(Account, account_id)
        data = decrypt_json(row.credentials)
        row.credentials = encrypt_json({**data, "refresh_token": "old", "refresh_pending": {"stage": "confirm"}})

    class MockLogin:
        def start(self):
            pass

        def show_qr(self):
            pass

        def send_code(self, phone):
            self.phone = phone

        def status(self):
            return {"stage": "success", "cookies": [{"name": "SESSDATA", "value": "hidden-session"}],
                    "refresh_token": "hidden-refresh"}

        def close(self):
            pass

    requested = []

    def factory(_id, mode=None):
        requested.append(mode)
        return MockLogin()

    monkeypatch.setattr(fake_plugin, "create_login_session", factory)
    started = admin_client.post(f"/api/accounts/{account_id}/login", json={"phone": "13000000000"})
    assert started.status_code == 200 and requested == ["geetest_sms"]
    sid = started.json()["session_id"]
    status = admin_client.get(f"/api/accounts/{account_id}/login", params={"session_id": sid})
    assert status.status_code == 200 and status.json()["saved"] is True
    assert status.json()["mode"] == "geetest_sms"
    assert "hidden-session" not in status.text and "hidden-refresh" not in status.text
    with session_scope() as db:
        saved = decrypt_json(db.get(Account, account_id).credentials)
    assert saved["refresh_token"] == "hidden-refresh"
    assert "refresh_pending" not in saved and creds.get_sessdata(saved) == "hidden-session"

    started = admin_client.post(f"/api/accounts/{account_id}/login/qr")
    assert started.status_code == 200 and requested[-1] == "qr"
    sid = started.json()["session_id"]
    with session_scope() as db:
        row = db.get(Account, account_id)
        changed = encrypt_json({**saved, "refresh_token": "newer"})
        row.credentials = changed
    status = admin_client.get(f"/api/accounts/{account_id}/login", params={"session_id": sid})
    assert status.status_code == 200 and status.json()["stage"] == "failed"
    with session_scope() as db:
        assert db.get(Account, account_id).credentials == changed
