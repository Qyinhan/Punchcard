"""随附平台的纯模拟执行回归，不连接第三方网站或发送消息。"""

import importlib
import json
import sys

import httpx
import pytest

from app.core.plugin_resources import browser_guard
from test_plugin_contract import _load_plugin


@pytest.fixture
def douyin():
    plugin = _load_plugin("douyin")
    browser = importlib.import_module(plugin.__class__.__module__.rsplit(".", 1)[0] + ".browser")
    return plugin, browser


@pytest.fixture
def bilibili():
    return _load_plugin("bilibili")


def test_browser_guard_survives_plugin_reload(douyin):
    plugin, _ = douyin
    first = plugin.create_login_session(1)
    second = _load_plugin("douyin").create_login_session(2)
    first_module = importlib.import_module(first.__class__.__module__)
    second_module = importlib.import_module(second.__class__.__module__)
    assert first_module.browser_guard is second_module.browser_guard is browser_guard
    assert browser_guard.acquire(blocking=False)
    try:
        assert not second_module.browser_guard.acquire(blocking=False)
        # Run in-process while the shared slot is held. No browser can be launched.
        second._run()
        assert second.status()["stage"] == "failed"
        assert "浏览器正在执行" in second.status()["error"]
    finally:
        browser_guard.release()


def test_linux_sandbox_default(douyin, monkeypatch):
    _, browser = douyin
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("PUNCHCARD_CHROME_NO_SANDBOX", raising=False)
    assert browser._launch_kwargs()["chromium_sandbox"] is True
    assert "--no-sandbox" not in browser._launch_kwargs()["args"]
    monkeypatch.setenv("PUNCHCARD_CHROME_NO_SANDBOX", "1")
    assert browser._launch_kwargs()["chromium_sandbox"] is False
    monkeypatch.delenv("PUNCHCARD_CHROME_NO_SANDBOX")
    monkeypatch.setattr(sys, "platform", "win32")
    assert browser._launch_kwargs()["chromium_sandbox"] is False


def test_cookie_validation_discards_foreign_domains(douyin):
    plugin, _ = douyin
    cookies = [
        {"name": "sessionid", "value": "valid", "domain": ".douyin.com", "path": "/"},
        {"name": "other", "value": "secret", "domain": ".example.net", "path": "/"},
        {"name": "other", "value": "secret", "domain": "douyin.com.example.net", "path": "/"},
        {"name": "evil", "value": "injection\n", "domain": ".douyin.com", "path": "/"},
        {"name": "malformed key", "value": "secret", "domain": ".douyin.com", "path": "/"},
    ]
    assert plugin._cookies({"cookies": json.dumps(cookies)}) == cookies[:1]
    assert plugin._cookies({"cookies": '[{"name":"invalid"}'}) == []
    assert plugin._cookies({"cookies": "sessionid=fake"}) == [
        {"name": "sessionid", "value": "fake", "domain": ".douyin.com", "path": "/"}
    ]


def test_bilibili_credential_source_changes_only_on_explicit_update(bilibili):
    cookies = [{"name": "SESSDATA", "value": "new-login", "domain": ".bilibili.com"}]
    old = {
        "phone": "123",
        "sessdata": "old-manual",
        "cookies": json.dumps(cookies),
    }
    # 旧库两种凭证共存时，不猜测谁更新得更晚，保持既有 Cookie 优先语义。
    assert bilibili._get_sessdata(old) == "new-login"
    manual = bilibili.merge_manual_credentials(old, {"sessdata": "new-manual"})
    assert "sessdata" not in manual
    assert json.loads(manual["cookies"]) == [
        {"name": "SESSDATA", "value": "new-manual", "domain": ".bilibili.com", "path": "/"}
    ]
    assert manual["phone"] == "123"
    assert bilibili._get_sessdata(manual) == "new-manual"
    relogin = bilibili.merge_login_credentials(manual, cookies)
    assert "sessdata" not in relogin
    assert bilibili._get_sessdata(relogin) == "new-login"
    assert bilibili.merge_manual_credentials(relogin, {"phone": "456"})["cookies"] == relogin["cookies"]
    assert bilibili._get_sessdata({"cookies": {"bad": "shape"}}) == ""


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        ({"code": 0, "data": {"isLogin": True}}, "success"),
        ({"code": 0, "data": {"isLogin": False}}, "failed"),
        ({"code": 0, "data": {}}, "unknown"),
        ({"code": -101}, "failed"),
    ],
)
def test_bilibili_validates_login_state(bilibili, monkeypatch, response, expected):
    real_client = httpx.Client
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.path == "/x/member/web/exp/reward":
            return httpx.Response(200, json={"code": 0, "data": {"login": True, "watch": False, "share": False, "coins_av": 0}})
        if request.url.path == "/x/web-interface/coin/today/exp":
            return httpx.Response(200, json={"code": 0, "data": 0})
        return httpx.Response(200, json=response)

    def client(*args, **kwargs):
        assert kwargs["follow_redirects"] is False
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", client)
    result = bilibili.checkin({"sessdata": "fake"}, {})
    assert result.status == expected
    assert result.success == (expected == "success")
    assert len(requests) == (3 if expected == "success" else 1)
    assert requests[0].headers["cookie"] == "SESSDATA=fake"


def test_bilibili_read_timeout_is_unknown(bilibili, monkeypatch):
    real_client = httpx.Client

    def handler(request):
        raise httpx.ReadTimeout("simulated after request submission")

    monkeypatch.setattr(
        httpx, "Client",
        lambda *a, **kw: real_client(*a, **{**kw, "transport": httpx.MockTransport(handler)}),
    )
    result = bilibili.checkin({"sessdata": "fake"}, {})
    assert result.status == "unknown"
    assert not result.success
