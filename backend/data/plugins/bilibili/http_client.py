"""B 站固定站点 HTTP 客户端：限时、限响应体、保留确定/未知错误语义。"""

import hashlib
import json
import re
import time
from urllib.parse import quote, urlencode

import httpx

from .credentials import get_cookies

API = "https://api.bilibili.com"
_BLOCKED_CODES = {-101, -111, -352, -401, -403, -412, -509, -799}

# WBI Web Query 协议以公开的 nav.wbi_img 提供实时输入；仅使用协议前32位重排。
_WBI_ORDER = (
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
    27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
)


def sign_wbi(params: dict, image_keys: dict, *, timestamp: int) -> str:
    """按站点正常 Web 请求协议签名；不生成任何设备指纹或其他身份参数。"""
    keys = []
    for field in ("img_url", "sub_url"):
        url = image_keys.get(field) if isinstance(image_keys, dict) else None
        match = re.fullmatch(
            r"https://[a-zA-Z0-9.-]+\.hdslb\.com/bfs/wbi/([0-9a-fA-F]{32})\.png",
            url,
        ) if isinstance(url, str) else None
        if not match:
            raise BiliError("B站未提供有效的 WBI 签名参数")
        keys.append(match.group(1))
    original = "".join(keys)
    mixin = "".join(original[index] for index in _WBI_ORDER)
    clean = {name: re.sub(r"[!'()*]", "", str(value))
             for name, value in params.items() if name not in {"w_rid", "wts"}}
    clean["wts"] = str(timestamp)
    query = urlencode(sorted(clean.items()), quote_via=quote)
    # MD5 是此公开请求签名协议要求的编码，不用于密码或凭证存储。
    digest = hashlib.md5((query + mixin).encode(), usedforsecurity=False).hexdigest()
    return f"{query}&w_rid={digest}"


class BiliError(Exception):
    """平台安全错误（消息不包含第三方响应正文或凭证）。"""

    def __init__(self, message: str, *, code: int | None = None,
                 unknown: bool = False, blocked: bool = False):
        super().__init__(message)
        self.code = code
        self.unknown = unknown
        self.blocked = blocked


def get_cookie_values(credentials: dict) -> dict[str, str]:
    """仅提取可供 B 站 API 使用的 Cookie；不扩大 host/path 作用域。"""
    values = {}
    for cookie in get_cookies(credentials):
        domain = cookie["domain"].lstrip(".")
        if domain not in {"bilibili.com", "api.bilibili.com"} or cookie["path"] != "/":
            continue
        name, value = cookie["name"], cookie["value"]
        if name in values and values[name] != value:
            raise BiliError("Cookie 存在冲突，请重新登录")
        values[name] = value
    return values


class BiliClient:
    """每次业务独立会话；只允许固定站点接口且不跟随重定向。"""

    def __init__(self, credentials: dict, *, transport=None, budget: float = 150):
        self.cookie_values = get_cookie_values(credentials)
        if not self.cookie_values.get("SESSDATA"):
            raise BiliError("缺少有效 SESSDATA，请重新登录", code=-101, blocked=True)
        jar = httpx.Cookies()
        for cookie in get_cookies(credentials):
            domain = cookie["domain"]
            if (domain.lstrip(".") in {"bilibili.com", "api.bilibili.com"}
                    and cookie["path"] == "/"):
                jar.set(cookie["name"], cookie["value"], domain=domain, path=cookie["path"])
        self._client = httpx.Client(
            cookies=jar, timeout=10, follow_redirects=False, transport=transport, trust_env=False,
            headers={
                "User-Agent": "Mozilla/5.0",
                "Referer": "https://www.bilibili.com/",
                "Origin": "https://www.bilibili.com",
            },
        )
        self.deadline = time.monotonic() + budget
        self._remaining = 80
        self._wbi_images = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self._client.close()

    def _request(self, method: str, path: str, *, params=None, data=None, consequential=False):
        if not re.fullmatch(r"/x/[a-zA-Z0-9_/-]+", path) or "//" in path:
            raise BiliError("接口路径无效")
        remaining = self.deadline - time.monotonic()
        if remaining <= 0 or self._remaining <= 0:
            raise BiliError("达到本次任务接口调用上限")
        self._remaining -= 1
        try:
            with self._client.stream(
                method, API + path, params=params, data=data, timeout=min(remaining, 10)
            ) as response:
                status = response.status_code
                if not 200 <= status < 300:
                    raise BiliError(
                        f"B站请求未成功（HTTP {status}）",
                        unknown=consequential and (status >= 500 or 300 <= status < 400),
                        blocked=status in {401, 403, 429},
                    )
                body = bytearray()
                for chunk in response.iter_bytes():
                    if time.monotonic() > self.deadline or len(body) + len(chunk) > 2_000_000:
                        raise BiliError("接口响应超出限时或大小", unknown=consequential)
                    body.extend(chunk)
                if time.monotonic() > self.deadline:
                    raise BiliError("接口超时", unknown=consequential)
                envelope = json.loads(body)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            raise BiliError("连接B站失败") from None
        except (httpx.HTTPError, ValueError, TypeError):
            raise BiliError("接口请求中断或返回格式异常", unknown=consequential) from None
        if not isinstance(envelope, dict) or type(envelope.get("code")) is not int:
            raise BiliError("接口返回格式异常", unknown=consequential)
        code = envelope["code"]
        if code != 0:
            raise BiliError(
                f"B站接口拒绝请求（code={code}）",
                code=code, blocked=code in _BLOCKED_CODES,
                unknown=consequential and code in {-500, -503},
            )
        payload = envelope.get("data")
        if isinstance(payload, dict) and payload.get("v_voucher"):
            raise BiliError("B站要求额外验证，本次停止", blocked=True, unknown=consequential)
        return payload

    def get_json(self, path: str, *, params=None):
        return self._request("GET", path, params=params)

    def get_wbi_json(self, path: str, *, params: dict):
        if not self._wbi_images:
            raise BiliError("未获取 B 站 WBI 参数，请重新登录后再试")
        query = sign_wbi(params, self._wbi_images, timestamp=int(time.time()))
        return self.get_json(path, params=query)

    def post_json(self, path: str, *, data: dict):
        csrf = self.cookie_values.get("bili_jct")
        if not csrf or not re.fullmatch(r"[a-fA-F0-9]{32}", csrf):
            raise BiliError("缺少有效 bili_jct，请使用完整 Cookie 登录")
        return self._request("POST", path, data={**data, "csrf": csrf}, consequential=True)

    def nav(self) -> dict:
        data = self._request("GET", "/x/web-interface/nav", consequential=True)
        if not isinstance(data, dict) or type(data.get("isLogin")) is not bool:
            raise BiliError("未确认 B 站登录状态", unknown=True)
        if not data["isLogin"]:
            raise BiliError("B 站登录已过期，请重新登录", code=-101, blocked=True)
        self._wbi_images = data.get("wbi_img")
        return data
