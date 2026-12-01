"""B 站每日任务与关注目标的模拟测试：不接触真实平台、Cookie 或浏览器。"""

import importlib
import json
from urllib.parse import parse_qs

import httpx
import pytest

from app.core.plugin_resources import browser_guard
from test_plugin_contract import _load_plugin

BV1 = "BV1xx411c7mD"
BV2 = "BV1xx411c7mE"
CSRF = "a" * 32
WBI = {
    "img_url": "https://i0.hdslb.com/bfs/wbi/7cd084941338484aae1ad9425b84077c.png",
    "sub_url": "https://i0.hdslb.com/bfs/wbi/4932caff0ff746eab6f01bf08b70ac45.png",
}
CREDS = {"cookies": json.dumps([
    {"name": "SESSDATA", "value": "fake-session", "domain": ".bilibili.com", "path": "/"},
    {"name": "bili_jct", "value": CSRF, "domain": ".bilibili.com", "path": "/"},
]), "refresh_token": "not-a-cookie"}


@pytest.fixture
def modules(monkeypatch):
    plugin = _load_plugin("bilibili")
    package = plugin.__class__.__module__.rsplit(".", 1)[0]
    daily = importlib.import_module(package + ".daily")
    http = importlib.import_module(package + ".http_client")
    watch = importlib.import_module(package + ".watch")
    return daily, http, watch


class Site:
    def __init__(self):
        self.paths = []
        self.mutations = []
        self.progress = {"login": True, "watch": False, "share": False}
        self.coin_exp = 0
        self.balance = 10
        self.owner = 321
        self.share_confirms = True
        self.coin_confirms = True
        self.coin_timeout = False
        self.coin_reject = None
        self.requests = {}

    def __call__(self, request):
        path = request.url.path
        self.paths.append(path)
        assert request.url.host == "api.bilibili.com"
        assert "fake-session" in request.headers.get("cookie", "")
        assert "not-a-cookie" not in str(request.headers)
        override = self.requests.get(path)
        if override:
            return override(request)
        if path.endswith("/nav"):
            data = {"isLogin": True, "mid": 123, "money": self.balance, "wbi_img": WBI}
        elif path.endswith("/reward"):
            data = self.progress.copy()
        elif path.endswith("/today/exp"):
            data = self.coin_exp
        elif path.endswith("/view"):
            bv = request.url.params["bvid"]
            data = {"bvid": bv, "aid": 100 if bv == BV1 else 101, "owner": {"mid": self.owner}}
        elif path.endswith("/popular"):
            data = {"list": [{"bvid": BV1}, {"bvid": BV2}]}
        elif path.endswith("/arc/search"):
            assert path == "/x/space/wbi/arc/search"
            assert int(request.url.params["wts"]) > 0
            assert len(request.url.params["w_rid"]) == 32
            assert not any(key.startswith("dm_") for key in request.url.params)
            data = {"list": {"vlist": [{"bvid": BV1}, {"bvid": BV2}]}}
        elif path.endswith("/share/add") or path.endswith("/coin/add"):
            assert request.method == "POST"
            form = parse_qs(request.content.decode())
            assert form["csrf"] == [CSRF]
            self.mutations.append((path, form))
            if path.endswith("/share/add"):
                if self.share_confirms:
                    self.progress["share"] = True
            else:
                assert form["select_like"] == ["0"]
                if self.coin_timeout:
                    raise httpx.ReadTimeout("secret-error-message", request=request)
                if self.coin_reject is not None:
                    return httpx.Response(200, json={"code": self.coin_reject})
                if self.coin_confirms:
                    self.coin_exp += 10 * int(form["multiply"][0])
            data = None
        else:
            pytest.fail(f"unexpected fake request path: {path}")
        return httpx.Response(200, json={"code": 0, "data": data})


@pytest.fixture
def site(monkeypatch, modules):
    daily, http, _ = modules
    fake = Site()

    def factory(credentials, **kwargs):
        return http.BiliClient(credentials, transport=httpx.MockTransport(fake), **kwargs)

    monkeypatch.setattr(daily, "BiliClient", factory)
    return fake


def config(**extra):
    return {"target_strategy": "bvs", "target_bvs": f"{BV1},{BV2}", **extra}


def test_default_legacy_login_only_queries(modules, site):
    daily, _, _ = modules
    r = daily.run_daily(CREDS, {})
    assert r.status == "success", r
    assert site.paths == [
        "/x/web-interface/nav", "/x/member/web/exp/reward", "/x/web-interface/coin/today/exp",
    ]
    assert not site.mutations
    assert daily.validate_daily_config({})["coin_count"] == 0


@pytest.mark.parametrize("invalid", [
    {"coin_count": 6}, {"coin_count": -1}, {"coin_count": 1.5}, {"coin_count": True},
    {"watch_enabled": "false"}, {"target_strategy": "other"},
    {"share_enabled": True, "target_strategy": "uids", "target_uids": ""},
    {"target_uids": "12,abc"}, {"target_bvs": "https://evil.invalid/"},
])
def test_config_validation(modules, invalid):
    daily, _, _ = modules
    with pytest.raises(ValueError):
        daily.validate_daily_config(invalid)


def test_uid_normalization(modules):
    daily, _, _ = modules
    result = daily.validate_daily_config({
        "coin_count": 1, "target_strategy": "uids", "target_uids": "123，321\n123"
    })
    assert result["target_uids"] == "123,321"


def test_skip_completed_task_no_target_lookup(modules, site, monkeypatch):
    daily, _, watch = modules
    site.progress.update(watch=True, share=True)
    site.coin_exp = 30
    monkeypatch.setattr(watch, "play_video", lambda *a, **k: pytest.fail("watch repeated"))
    r = daily.run_daily(CREDS, config(watch_enabled=True, share_enabled=True, coin_count=3))
    assert r.status == "success"
    assert len(site.paths) == 3
    assert not site.mutations


def test_real_action_contract_and_daily_coin_baseline(modules, site, monkeypatch):
    daily, _, watch = modules
    site.coin_exp = 10
    played = []

    def play(credentials, bv, **kwargs):
        played.append(bv)
        site.progress["watch"] = True

    monkeypatch.setattr(watch, "play_video", play)
    r = daily.run_daily(CREDS, config(watch_enabled=True, share_enabled=True, coin_count=3))
    assert r.status == "success", r
    assert played == [BV1]
    assert len(site.mutations) == 3
    assert site.coin_exp == 30
    assert len(r.extra["targets"]) == 4


def test_share_not_confirmed_stops_without_coin_write(modules, site):
    daily, _, _ = modules
    site.share_confirms = False
    r = daily.run_daily(CREDS, config(share_enabled=True, coin_count=1))
    assert r.status == "unknown"
    assert len(site.mutations) == 1
    assert r.extra["targets"][1]["status"] == "unknown"
    assert r.extra["targets"][2]["status"] == "failed"


@pytest.mark.parametrize("timed_out", [False, True])
def test_coin_unconfirmed_never_repeated(modules, site, timed_out):
    daily, _, _ = modules
    site.coin_confirms = False
    site.coin_timeout = timed_out
    r = daily.run_daily(CREDS, config(coin_count=4))
    assert r.status == "unknown"
    assert len(site.mutations) == 1
    assert "secret-error-message" not in repr(r)


def test_stop_insufficient_balance(modules, site):
    daily, _, _ = modules
    site.balance = 1
    r = daily.run_daily(CREDS, config(coin_count=3))
    assert r.status == "partial"
    assert len(site.mutations) == 1
    assert site.coin_exp == 10


def test_no_coin_to_own_account(modules, site):
    daily, _, _ = modules
    site.owner = 123
    r = daily.run_daily(CREDS, config(coin_count=1))
    assert r.status == "partial"
    assert not site.mutations


def test_uid_mismatch_never_fallback(modules, site):
    daily, _, _ = modules
    r = daily.run_daily(CREDS, {
        "coin_count": 1, "target_strategy": "uids", "target_uids": "456"
    })
    assert r.status == "partial"
    assert not site.mutations
    assert "/x/web-interface/popular" not in site.paths


def test_risk_rejected_never_retry_or_change_source(modules, site):
    daily, _, _ = modules
    site.coin_reject = -412
    r = daily.run_daily(CREDS, config(coin_count=2))
    assert r.status == "partial"
    assert len(site.mutations) == 1
    assert "/x/web-interface/popular" not in site.paths


def test_unverified_login_does_not_execute_other_tasks(modules, site):
    daily, _, _ = modules
    site.progress["login"] = False
    r = daily.run_daily(CREDS, config(share_enabled=True, coin_count=2))
    assert r.status == "unknown"
    assert not site.mutations


def test_following_uses_session_uid_and_bounded_pages(modules, site):
    daily, _, _ = modules

    def following(request):
        p = request.url.params
        assert p["vmid"] == "123"
        assert p["ps"] == "50"
        page = int(p["pn"])
        assert 1 <= page <= 10
        data = {"total": 600, "list": [
            {"mid": page * 1000 + i, "uname": f"user{i}", "face": "https://i0.hdslb.com/p.jpg"}
            for i in range(50)
        ]}
        return httpx.Response(200, json={"code": 0, "data": data})

    site.requests["/x/relation/followings"] = following
    result = daily.get_followings(CREDS)
    assert result["truncated"] and result["total"] == 600
    assert len(result["followings"]) == 500
    assert isinstance(result["followings"][0]["uid"], str)


def test_readonly_profile_progress(modules, site):
    daily, _, _ = modules
    site.coin_exp = 20
    site.progress["watch"] = True
    result = daily.query_daily_status(CREDS)
    assert result["daily_exp"] == 30
    assert result["coin_count"] == 2
    assert result["uid"] == "123"
    assert not site.mutations


def test_watch_guard_busy(modules):
    _, http, watch = modules
    import time
    assert browser_guard.acquire(blocking=False)
    try:
        with pytest.raises(http.BiliError, match="浏览器正在执行"):
            watch.play_video(CREDS, BV1, deadline=time.monotonic() + 60)
    finally:
        browser_guard.release()


def test_playback_measurement_does_not_count_seek(modules, monkeypatch):
    _, _, watch = modules
    now = [0.0]
    monkeypatch.setattr(watch.time, "monotonic", lambda: now[0])

    class Page:
        def wait_for_timeout(self, timeout):
            now[0] += timeout / 1000

    class Video:
        def __init__(self, rate):
            self.rate = rate

        def evaluate(self, script, **kwargs):
            return {
                "current": now[0] * self.rate, "duration": 1000, "rate": 1,
                "ended": False, "seeking": False, "paused": False,
            }

    assert watch._elapsed_playback(Page(), Video(1), 100)
    now[0] = 0
    assert not watch._elapsed_playback(Page(), Video(100), 100)


def test_wbi_known_public_protocol_vector(modules):
    _, http, _ = modules
    # 社区公开协议的固定测试向量；不需要访问 key URL 或真实站点。
    signed = http.sign_wbi({"foo": 114, "bar": 514, "zab": 1919810}, WBI, timestamp=1702204169)
    assert signed == "bar=514&foo=114&wts=1702204169&zab=1919810&w_rid=8f6f2b5b3d485fe1886cec6a0be8c5d4"


def test_wbi_risk_stops_without_fallback(modules, site):
    daily, _, _ = modules

    def voucher(request):
        return httpx.Response(200, json={"code": 0, "data": {"v_voucher": "private-voucher"}})

    site.requests["/x/space/wbi/arc/search"] = voucher
    r = daily.run_daily(CREDS, {"coin_count": 1, "target_strategy": "uids", "target_uids": "321"})
    assert r.status == "partial" and not site.mutations
    assert "private-voucher" not in repr(r)
    assert site.paths.count("/x/space/wbi/arc/search") == 1
    assert "/x/web-interface/popular" not in site.paths


def test_uid_source_coin_success_with_verified_owner(modules, site):
    daily, _, _ = modules
    r = daily.run_daily(CREDS, {"coin_count": 2, "target_strategy": "uids", "target_uids": "321"})
    assert r.status == "success" and len(site.mutations) == 2
    assert site.coin_exp == 20
    assert all(form["aid"] == ["100"] for _, form in site.mutations)
