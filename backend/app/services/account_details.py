"""只读账号资料/关注列表输出白名单；第三方原始响应永不直接暴露。"""
import math
import re
from datetime import datetime
from urllib.parse import urlsplit

# 与主应用的 CSP img-src 使用同一名单；新增外部图床需明确审核。
AVATAR_HOSTS = ("i0.hdslb.com", "i1.hdslb.com", "i2.hdslb.com", "static.hdslb.com")
MAX_FOLLOWINGS = 500
_MAX_SAFE_INT = 9_007_199_254_740_991
_UID = re.compile(r"[1-9][0-9]{0,19}\Z")
_PATH = re.compile(r"/[A-Za-z0-9/_.@!,~-]+\Z")


def safe_avatar(value: object) -> str | None:
    """只展示官方 HTTPS 图床，丢弃 URL 查询参数与片段。"""
    if not isinstance(value, str) or len(value) > 1024 or any(c.isspace() for c in value):
        return None
    if value.startswith("//"):
        value = "https:" + value
    try:
        url = urlsplit(value)
        if (
            url.scheme not in ("http", "https") or url.hostname not in AVATAR_HOSTS
            or url.username is not None or url.port not in (None, 443)
            or not _PATH.fullmatch(url.path) or ".." in url.path.split("/")
            or url.netloc.lower() not in (url.hostname, f"{url.hostname}:443")
        ):
            return None
    except ValueError:
        return None
    return f"https://{url.hostname}{url.path}"


def public_uid(value: object) -> str | None:
    if type(value) is int and value > 0 and value < 10**20:
        value = str(value)
    return value if isinstance(value, str) and _UID.fullmatch(value) else None


def public_text(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return "".join(c for c in value[:120] if c.isprintable()).strip()


def public_int(value: object, maximum: int = _MAX_SAFE_INT) -> int | None:
    return value if type(value) is int and 0 <= value <= maximum else None


def public_number(value: object) -> int | float | None:
    if type(value) not in (int, float) or not 0 <= value <= _MAX_SAFE_INT:
        return None
    return value if math.isfinite(value) else None


def public_bool(value: object) -> bool | None:
    return value if type(value) is bool else None


def public_date(value: object) -> str | None:
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        parsed = datetime.fromisoformat(value)
        return parsed.isoformat() if parsed.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def normalize_profile(raw: object) -> dict:
    """限制字段、类型与长度；未知字段为 null，缺失基础身份时报错。"""
    if not isinstance(raw, dict):
        raise ValueError("资料格式无效")
    uid, nickname = public_uid(raw.get("uid")), public_text(raw.get("nickname"))
    if not uid or not nickname:
        raise ValueError("账号身份不可确认")
    result = {
        "uid": uid, "nickname": nickname, "avatar": safe_avatar(raw.get("avatar")),
        **{key: public_int(raw.get(key)) for key in (
            "level", "current_exp", "next_exp", "current_min_exp", "daily_exp",
            "remaining_exp", "estimated_days", "vip_type",
        )},
        "coins": public_number(raw.get("coins")),
        "bcoin": public_number(raw.get("bcoin")),
        "vip_status": public_bool(raw.get("vip_status")),
        "vip_due_at": public_date(raw.get("vip_due_at")),
        "daily_tasks": None,
    }
    daily = raw.get("daily_tasks")
    if isinstance(daily, dict):
        result["daily_tasks"] = {
            **{key: public_bool(daily.get(key)) for key in ("login", "watch", "share")},
            **{key: public_int(daily.get(key)) for key in ("coin_exp", "coin_count", "daily_exp")},
            "coin_balance": public_number(daily.get("coin_balance")),
        }
    return result


def normalize_followings(raw: object) -> dict:
    """有界、去重的关注列表，并保留明确的分页截断状态。"""
    if isinstance(raw, list):
        raw = {"followings": raw}
    if not isinstance(raw, dict) or not isinstance(raw.get("followings"), list):
        raise ValueError("关注列表格式无效")
    items = raw["followings"]
    total = public_int(raw.get("total"))
    truncated = bool(raw.get("truncated") is True or len(items) > MAX_FOLLOWINGS)
    results = []
    seen = set()
    for item in items[:MAX_FOLLOWINGS]:
        uid = public_uid(item.get("uid")) if isinstance(item, dict) else None
        if not uid or uid in seen:
            truncated = True
            continue
        seen.add(uid)
        results.append({"uid": uid, "name": public_text(item.get("name")),
                        "avatar": safe_avatar(item.get("avatar"))})
    if total is not None:
        if total < len(results):
            total = None  # 不展示互相矛盾的计数
        elif total > len(results):
            truncated = True
    return {"followings": results, "total": total, "truncated": truncated}
