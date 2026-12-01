"""B 站凭证规范化：只保存本站 Cookie 和独立的刷新令牌，不输出秘密。"""

import json
import re
from http.cookiejar import CookieJar

_COOKIE_NAME = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_MAX_COOKIE_BYTES = 128_000
_MAX_COOKIES = 128


def _domain(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("Cookie 域名格式无效")
    value = value.lower()
    host = value.removeprefix(".")
    if not re.fullmatch(r"(?:(?:[a-z0-9-]+)\.)*bilibili\.com", host):
        raise ValueError("仅支持 bilibili.com 域名的 Cookie")
    return value


def _text(value: object, label: str, limit: int, *, nonempty: bool = True) -> str:
    if (
        not isinstance(value, str)
        or (nonempty and not value)
        or len(value) > limit
        or any(ord(c) < 32 or ord(c) >= 127 or c == ";" for c in value)
    ):
        raise ValueError(f"{label} 格式无效")
    return value


def _parse_cookie_list(raw: object) -> list[dict]:
    if isinstance(raw, str):
        if len(raw) > _MAX_COOKIE_BYTES:
            raise ValueError("Cookie 总长度超过上限")
        try:
            raw = json.loads(raw)
        except (ValueError, TypeError):
            raise ValueError("Cookie JSON 格式无效") from None
    if not isinstance(raw, list) or len(raw) > _MAX_COOKIES:
        raise ValueError("Cookie 列表格式或数量无效")
    cookies: dict[tuple[str, str, str], dict] = {}
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("Cookie 条目格式无效")
        name = _text(item.get("name"), "Cookie 名称", 256)
        if not _COOKIE_NAME.fullmatch(name):
            raise ValueError("Cookie 名称格式无效")
        value = _text(item.get("value"), "Cookie 值", 4096, nonempty=False)
        domain = _domain(item.get("domain") or ".bilibili.com")
        path = _text(item.get("path") or "/", "Cookie 路径", 1024)
        if not path.startswith("/"):
            raise ValueError("Cookie 路径格式无效")
        key = (name, domain, path)
        if key in cookies and cookies[key]["value"] != value:
            raise ValueError("Cookie 含有冲突的同名条目")
        cookies[key] = {"name": name, "value": value, "domain": domain, "path": path}
    out = list(cookies.values())
    if len(json.dumps(out)) > _MAX_COOKIE_BYTES:
        raise ValueError("Cookie 总长度超过上限")
    return out


def _parse_header(raw: object) -> list[dict]:
    if not isinstance(raw, str) or len(raw) > _MAX_COOKIE_BYTES:
        raise ValueError("Cookie 请求头格式或长度无效")
    raw = raw.strip()
    if not raw:
        return []
    if raw.startswith("["):
        return _parse_cookie_list(raw)
    if "\n" in raw or "\r" in raw:
        raise ValueError("Cookie 请求头不能包含换行")
    if raw[:7].lower() == "cookie:":
        raw = raw[7:].strip()
    items = []
    for piece in raw.split(";"):
        if not piece.strip():
            continue
        name, sep, value = piece.partition("=")
        if not sep:
            raise ValueError("Cookie 应采用 name=value; name=value 格式")
        items.append({"name": name.strip(), "value": value.strip()})
    return _parse_cookie_list(items)


def _sessdata(cookies: list[dict]) -> str:
    values = {
        c["value"] for c in cookies if c["name"] == "SESSDATA"
        and c["domain"].lstrip(".") in {"bilibili.com", "api.bilibili.com"}
        and c["path"] == "/"
    }
    # 导航等 API 使用根路径，冲突的认证 Cookie 不可安全选择。
    return next(iter(values)) if len(values) == 1 else ""


def _has_sessdata(cookies: list[dict]) -> bool:
    return bool(_sessdata(cookies))


def _validate_token(token: object) -> str:
    value = _text(token, "刷新令牌", 4096, nonempty=False)
    if value and re.fullmatch(r"[A-Za-z0-9._~+/=-]{1,4096}", value) is None:
        raise ValueError("刷新令牌格式无效")
    return value


def get_cookies(credentials: dict) -> list[dict]:
    """兼容旧库中只有 SESSDATA 或旧 Cookie JSON 列表的读法。

    旧库同时保留二者时，仍优先选择有效 Cookie。无效旧值不参与请求。
    """
    try:
        raw = credentials.get("cookies")
        cookies = _parse_cookie_list(raw) if raw else []
        if _has_sessdata(cookies):
            return cookies
    except ValueError:
        pass
    try:
        value = _text(credentials.get("sessdata"), "SESSDATA", 4096).strip()
        if value:
            return _parse_cookie_list([{"name": "SESSDATA", "value": value}])
    except ValueError:
        pass
    return []


def get_sessdata(credentials: dict) -> str:
    return _sessdata(get_cookies(credentials))


def cookies_from_jar(jar: CookieJar) -> list[dict]:
    """保留本站 Cookie 的域和路径，拒绝异常的值及外站 Cookie。"""
    raw = []
    for cookie in jar:
        try:
            domain = _domain(cookie.domain)
        except ValueError:
            continue
        raw.append({"name": cookie.name, "value": cookie.value, "domain": domain, "path": cookie.path or "/"})
    return _parse_cookie_list(raw)


def _store_cookies(result: dict, cookies: list[dict]) -> None:
    if not _has_sessdata(cookies):
        raise ValueError("Cookie 缺少有效 SESSDATA")
    result.pop("sessdata", None)
    result.pop("cookie_header", None)
    result["cookies"] = json.dumps(cookies, ensure_ascii=False)


def normalize_credentials(credentials: dict) -> dict:
    """校验并规范化新写入数据；不要求未登录的新账号已有 Cookie。"""
    result = dict(credentials)
    if result.get("cookie_header"):
        _store_cookies(result, _parse_header(result["cookie_header"]))
    elif result.get("cookies"):
        cookies = _parse_cookie_list(result["cookies"])
        _store_cookies(result, cookies)
    elif result.get("sessdata"):
        value = _text(result["sessdata"], "SESSDATA", 4096).strip()
        _store_cookies(result, _parse_cookie_list([{"name": "SESSDATA", "value": value}]))
    else:
        for field in ("cookie_header", "cookies", "sessdata"):
            result.pop(field, None)
    if "refresh_token" in result:
        token = _validate_token(result["refresh_token"])
        if token:
            result["refresh_token"] = token
        else:
            result.pop("refresh_token")
    if result.get("refresh_token") and not result.get("cookies"):
        raise ValueError("刷新令牌需与登录 Cookie 一起保存")
    return result


def validate_credentials(credentials: dict) -> None:
    normalize_credentials(credentials)


def merge_manual_credentials(existing: dict, updates: dict) -> dict:
    """明确新 Cookie、SESSDATA 或刷新令牌时，使旧续期状态失效。"""
    # 自动续期中的秘密只能由后台续期动作写入。
    if "refresh_pending" in updates:
        raise ValueError("不允许手工设置内部续期状态")
    result = {**existing, **updates}
    sources = [k for k in ("cookie_header", "cookies", "sessdata") if k in updates and updates[k]]
    if len(sources) > 1:
        raise ValueError("完整 Cookie 与 SESSDATA 请选择一种导入方式")
    source = sources[0] if sources else next((k for k in ("cookie_header", "cookies", "sessdata") if k in updates), None)
    if source is not None:
        if not updates[source]:
            raise ValueError("请提供非空 Cookie，或明确使用整体覆盖凭证")
        for field in ("cookies", "cookie_header", "sessdata"):
            result.pop(field, None)
        result[source] = updates[source]
        if "refresh_token" not in updates:
            result.pop("refresh_token", None)
        result.pop("refresh_pending", None)
    if "refresh_token" in updates:
        result.pop("refresh_pending", None)
    if source is None and "refresh_token" not in updates:
        # 仅修改手机号时不重写旧 Cookie，保留旧库数据与待确认续期状态。
        return result
    return normalize_credentials(result)


def merge_login_credentials(existing: dict, cookies: list, refresh_token: str | None = None) -> dict:
    """完整替换本次登录所属的 Cookie 和令牌，不保留旧登录态。"""
    result = dict(existing)
    for field in ("refresh_token", "refresh_pending", "cookie_header", "cookies", "sessdata"):
        result.pop(field, None)
    _store_cookies(result, _parse_cookie_list(cookies))
    if refresh_token is not None:
        token = _validate_token(refresh_token)
        if token:
            result["refresh_token"] = token
    return result
