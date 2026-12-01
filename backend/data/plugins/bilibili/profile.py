"""B 站只读账号资料以及基于已保存每日任务配置的升级时间估算。"""
from datetime import datetime, timezone

from app.core.errors import KnownPublicError
from app.services.account_details import (
    normalize_profile, public_int, public_uid,
)

from .daily import query_daily_status
from .http_client import BiliClient, BiliError


def _dict(value):
    return value if isinstance(value, dict) else {}


def _vip_status(value):
    if type(value) in (int, bool) and value in (0, 1):
        return bool(value)
    return None


def _due_date(value):
    """B 站 nav 的 vipDueDate/vip.due_date 为 Unix 毫秒；没有到期数据时返回未知。"""
    timestamp = public_int(value)
    if timestamp is None or timestamp == 0:
        return None
    try:
        return datetime.fromtimestamp(timestamp / 1000, tz=timezone.utc).isoformat()
    except (ValueError, OSError, OverflowError):
        return None


def _planned_daily_exp(extra: dict) -> int | None:
    # 每日访问 nav 的登录任务固定安排；视频观看、分享和投币按已保存配置。
    # 仅为计划上限，不等于账号当前已取得经验，也不能预测投币余额是否充足。
    watch = extra.get("watch_enabled", False)
    share = extra.get("share_enabled", False)
    coins = public_int(extra.get("coin_count", 0), 5)
    if type(watch) is not bool or type(share) is not bool or coins is None:
        return None
    return 5 + 5 * int(watch) + 5 * int(share) + 10 * coins


def _level_info(nav: dict, extra: dict) -> dict:
    info = _dict(nav.get("level_info"))
    level = public_int(info.get("current_level"), 6)
    current = public_int(info.get("current_exp"))
    minimum = public_int(info.get("current_min"))
    next_exp = public_int(info.get("next_exp"))
    daily = _planned_daily_exp(extra)
    # 满级、平台未给出可信目标、经验与等级不一致均不伪造下一等级。
    if level == 6:
        next_exp = None
    remaining = None
    estimated = None
    if (level is not None and level < 6 and current is not None and next_exp is not None
            and current <= next_exp and (minimum is None or minimum <= current)):
        remaining = next_exp - current
        if daily is not None and daily > 0:
            estimated = (remaining + daily - 1) // daily
    return {
        "level": level, "current_exp": current, "next_exp": next_exp, "current_min_exp": minimum,
        "daily_exp": daily, "remaining_exp": remaining, "estimated_days": estimated,
    }


def query_profile(credentials: dict, extra: dict) -> dict:
    """读取导航资料及今日任务状态；后者独立失败不应阻断可用身份资料。"""
    daily = None
    try:
        with BiliClient(credentials, budget=30) as client:
            nav = client.nav()
            if not public_uid(nav.get("mid")):
                raise KnownPublicError("profile_response_invalid")
            try:
                daily = query_daily_status(credentials, client=client, nav=nav)
                if isinstance(daily, dict) and daily.get("uid") is not None:
                    if public_uid(daily["uid"]) != public_uid(nav["mid"]):
                        daily = None
            except BiliError:
                # 平台风控或任务接口不兼容时不把未知状态伪装成未完成、余额为零。
                pass
    except BiliError as exc:
        if exc.code == -101:
            raise KnownPublicError("platform_login_invalid") from None
        raise KnownPublicError("platform_query_failed") from None
    wallet, vip = _dict(nav.get("wallet")), _dict(nav.get("vip"))
    # vip.status/type/due_date 是当前嵌套结构，旧版导航响应允许使用对应顶层字段。
    vip_status = _vip_status(vip.get("status", nav.get("vipStatus")))
    vip_type = vip.get("type", nav.get("vipType"))
    vip_due = _due_date(vip.get("due_date", nav.get("vipDueDate")))
    try:
        return normalize_profile({
            "uid": nav.get("mid"), "nickname": nav.get("uname"), "avatar": nav.get("face"),
            **_level_info(nav, extra),
            "coins": nav.get("money"), "bcoin": wallet.get("bcoin_balance"),
            "vip_status": vip_status, "vip_type": vip_type, "vip_due_at": vip_due,
            "daily_tasks": daily,
        })
    except ValueError:
        raise KnownPublicError("profile_response_invalid") from None
