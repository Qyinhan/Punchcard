"""B 站资料解析及真实字段语义：仅使用模拟导航/任务响应。"""
import importlib
import sys
import types
from pathlib import Path

import httpx
import pytest

from app.core.errors import KnownPublicError


@pytest.fixture
def profile(monkeypatch):
    # 加载随附模块，不依赖系统插件目录，也不执行真实平台调用。
    path = Path(__file__).resolve().parents[1] / "data" / "plugins" / "bilibili"
    package = types.ModuleType("_test_bili_profile")
    package.__path__ = [str(path)]
    monkeypatch.setitem(sys.modules, package.__name__, package)
    module = importlib.import_module(f"{package.__name__}.profile")
    try:
        yield module
    finally:
        for name in list(sys.modules):
            if name.startswith(package.__name__ + "."):
                sys.modules.pop(name, None)


def _nav(**overrides):
    data = {
        "isLogin": True,
        "mid": 1000000000000000001,
        "uname": "测试账户",
        "face": "http://i1.hdslb.com/bfs/face/a.jpg",
        "level_info": {
            "current_level": 4, "current_min": 4500, "current_exp": 6000, "next_exp": 10800,
        },
        "money": 83.5,
        "wallet": {"bcoin_balance": 12.0, "mid": 123},
        "vip": {"status": 1, "type": 2, "due_date": 1798761600000, "secret": "do-not-return"},
        "refresh_token": "secret",
    }
    data.update(overrides)
    return data


def _install_transport(profile, monkeypatch, nav, *, reward_code=0, nav_code=0):
    requests = []

    def respond(request):
        assert request.method == "GET"
        assert request.url.host == "api.bilibili.com"
        requests.append(request.url.path)
        payload = {
            "/x/web-interface/nav": (nav_code, nav),
            "/x/member/web/exp/reward": (reward_code, {"login": True, "watch": True, "share": False, "coins_av": 20}),
            "/x/web-interface/coin/today/exp": (0, 20),
        }[request.url.path]
        return httpx.Response(200, json={"code": payload[0], "data": payload[1]})

    real_client = profile.BiliClient
    monkeypatch.setattr(
        profile, "BiliClient", lambda credentials, **kwargs: real_client(
            credentials, transport=httpx.MockTransport(respond), **kwargs
        ),
    )
    return requests


def test_profile_reads_actual_balances_levels_daily_xp_and_vip(profile, monkeypatch):
    requests = _install_transport(profile, monkeypatch, _nav())
    result = profile.query_profile(
        {"sessdata": "fake-cookie"},
        {"watch_enabled": True, "share_enabled": True, "coin_count": 3},
    )
    assert result["uid"] == "1000000000000000001"
    assert result["nickname"] == "测试账户"
    assert result["avatar"] == "https://i1.hdslb.com/bfs/face/a.jpg"
    assert result["level"] == 4 and result["current_exp"] == 6000
    assert result["next_exp"] == 10800 and result["current_min_exp"] == 4500
    assert result["remaining_exp"] == 4800 and result["daily_exp"] == 45
    assert result["estimated_days"] == 107
    assert result["coins"] == 83.5 and result["bcoin"] == 12
    assert result["vip_status"] and result["vip_type"] == 2
    assert result["vip_due_at"] == "2027-01-01T00:00:00+00:00"
    assert result["daily_tasks"] == {"login": True, "watch": True, "share": False,
                                     "coin_exp": 20, "coin_count": 2,
                                     "coin_balance": 83.5, "daily_exp": 30}
    assert requests == ["/x/web-interface/nav", "/x/member/web/exp/reward", "/x/web-interface/coin/today/exp"]
    assert "secret" not in str(result)


def test_max_level_has_no_upgrade_and_missing_balances_are_unknown(profile, monkeypatch):
    _install_transport(profile, monkeypatch, _nav(
        level_info={"current_level": 6, "current_exp": 30000, "next_exp": "--"},
        money=None,
        wallet=None,
        vip=None,
        vipStatus=0,
        vipDueDate=0,
    ))
    result = profile.query_profile({"sessdata": "fake-cookie"}, {})
    assert result["level"] == 6 and result["next_exp"] is None
    assert result["remaining_exp"] is None and result["estimated_days"] is None
    assert result["daily_exp"] == 5
    assert result["coins"] is None and result["bcoin"] is None
    assert result["vip_status"] is False and result["vip_due_at"] is None


def test_daily_query_failure_does_not_hide_known_profile(profile, monkeypatch):
    _install_transport(profile, monkeypatch, _nav(), reward_code=-412)
    result = profile.query_profile({"sessdata": "fake-cookie"}, {})
    assert result["daily_tasks"] is None
    assert result["coins"] == 83.5
    assert result["daily_exp"] == 5
    assert result["estimated_days"] == 960


def test_invalid_exp_and_configuration_no_estimate(profile, monkeypatch):
    _install_transport(profile, monkeypatch, _nav(
        level_info={"current_level": 3, "current_exp": 900, "next_exp": 800},
        money=-1,
    ))
    result = profile.query_profile({"sessdata": "fake-cookie"}, {"coin_count": 6})
    assert result["remaining_exp"] is None and result["estimated_days"] is None
    assert result["daily_exp"] is None and result["coins"] is None


def test_login_expired_is_distinct_from_platform_query_failure(profile, monkeypatch):
    _install_transport(profile, monkeypatch, _nav(), nav_code=-101)
    with pytest.raises(KnownPublicError) as error:
        profile.query_profile({"sessdata": "fake-cookie"}, {})
    assert error.value.code == "platform_login_invalid"


def test_invalid_identity_not_reported_as_success(profile, monkeypatch):
    _install_transport(profile, monkeypatch, _nav(mid=False))
    with pytest.raises(KnownPublicError) as error:
        profile.query_profile({"sessdata": "fake-cookie"}, {})
    assert error.value.code == "profile_response_invalid"
