"""B 站 Web Cookie 续期，失败关闭、分阶段持久化。

协议参考社区公开整理的 Web 接口（非官方稳定性承诺）：
https://github.com/pskdje/bilibili-API-collect/blob/main/docs/login/cookie_refresh.md
绝不在新凭证写入成功前确认/注销旧 token，不执行验证码或风控绕过。
"""

import json
import re
import time
from html.parser import HTMLParser
from typing import Callable

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

from app.services.credentials import CredentialPreparationError
from .credentials import cookies_from_jar, get_cookies, merge_login_credentials

_PASSPORT = "https://passport.bilibili.com"
_INFO = _PASSPORT + "/x/passport-login/web/cookie/info"
_REFRESH = _PASSPORT + "/x/passport-login/web/cookie/refresh"
_CONFIRM = _PASSPORT + "/x/passport-login/web/confirm/refresh"
_CORRESPOND = "https://www.bilibili.com/correspond/1/"
# Web 协议中的固定 RSA 公钥，仅用来加密服务端 timestamp。
_PUBLIC_KEY = b"""-----BEGIN PUBLIC KEY-----
MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDLgd2OAkcGVtoE3ThUREbio0Eg
Uc/prcajMKXvkCKFCWhJYJcLkcM2DKKcSeFpD/j6Boy538YXnR6VhcuUJOhH2x71
nzPjfdTcqMz7djHum0qSZA0AyCBDABUqCrfNgCiJ00Ra7GmRj+YCK1NJEuewlb40
JNrRuoEUXpabUzGB8QIDAQAB
-----END PUBLIC KEY-----
"""
_AUTH_COOKIES = {"SESSDATA", "bili_jct", "DedeUserID", "DedeUserID__ckMd5", "sid"}
_PENDING = "refresh_pending"
_OLD = "old_token"
_MAX_RESPONSE_BYTES = 512 * 1024


def _token(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9._~+/=-]{1,4096}", value) is not None


def _cookie_values(cookies: list[dict]) -> dict[str, str]:
    """续期要求来自 .bilibili.com 根路径的无歧义登录 Cookie。"""
    values = {}
    for c in cookies:
        if c["name"] not in _AUTH_COOKIES:
            continue
        if c["domain"].lstrip(".") != "bilibili.com" or c["path"] != "/":
            # 子域/路径限定的同名认证 Cookie 会干扰某些请求；拒绝混合套件。
            raise CredentialPreparationError("B站登录 Cookie 作用域不兼容，请重新登录", retryable=False)
        if c["name"] in values and values[c["name"]] != c["value"]:
            raise CredentialPreparationError("B站登录 Cookie 存在冲突，请重新登录", retryable=False)
        values[c["name"]] = c["value"]
    if not values.get("SESSDATA") or not re.fullmatch(r"[A-Fa-f0-9]{32}", values.get("bili_jct", "")):
        raise CredentialPreparationError("B站续期需要完整登录 Cookie，请重新登录", retryable=False)
    return values


def _correspond_path(timestamp: object) -> str:
    if type(timestamp) is not int or not 10**12 <= timestamp < 10**14:
        raise CredentialPreparationError("B站续期时间戳无效")
    key = serialization.load_pem_public_key(_PUBLIC_KEY)
    return key.encrypt(
        f"refresh_{timestamp}".encode("ascii"),
        padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None),
    ).hex()


class _RefreshCsrfParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.matches = 0
        self.inside = False
        self.bad = False
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if self.inside:
            self.bad = True
        if tag == "div" and dict(attrs).get("id") == "1-name":
            self.matches += 1
            self.inside = True

    def handle_endtag(self, tag):
        if self.inside:
            if tag == "div":
                self.inside = False
            else:
                self.bad = True

    def handle_data(self, data):
        if self.inside:
            self.parts.append(data)

    def value(self) -> str:
        value = "".join(self.parts).strip()
        if self.bad or self.inside or self.matches != 1 or not _token(value):
            raise CredentialPreparationError("B站续期页面异常，请重新登录", retryable=False)
        return value


class _RefreshHTTP:
    def __init__(self, transport=None):
        self.transport = transport
        self.deadline = time.monotonic() + 45

    def request(self, method: str, url: str, cookies: list[dict], *, data=None, html=False):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise CredentialPreparationError("B站续期超时")
        mutating = method == "POST"
        jar = httpx.Cookies()
        for c in cookies:
            jar.set(c["name"], c["value"], domain=c["domain"], path=c["path"])
        try:
            # 不共享普通业务会话的 mutable jar，也不接受平台跳转或环境代理。
            with httpx.Client(
                cookies=jar, transport=self.transport, timeout=min(10, remaining),
                follow_redirects=False, trust_env=False, headers={
                    "User-Agent": "Mozilla/5.0",
                    "Referer": "https://www.bilibili.com/",
                    "Origin": "https://www.bilibili.com",
                },
            ) as client:
                with client.stream(method, url, data=data) as response:
                    status = response.status_code
                    if not 200 <= status < 300:
                        uncertain = mutating and (status >= 500 or 300 <= status < 400)
                        raise CredentialPreparationError(
                            f"B站续期请求未成功（HTTP {status}）",
                            retryable=not mutating and status >= 500, uncertain=uncertain,
                        )
                    body = bytearray()
                    for chunk in response.iter_bytes():
                        if time.monotonic() > self.deadline or len(body) + len(chunk) > _MAX_RESPONSE_BYTES:
                            raise CredentialPreparationError(
                                "B站续期响应超出限制", retryable=not mutating, uncertain=mutating,
                            )
                        body.extend(chunk)
                    if time.monotonic() > self.deadline:
                        raise CredentialPreparationError("B站续期超时", retryable=not mutating, uncertain=mutating)
                    if html:
                        parser = _RefreshCsrfParser()
                        parser.feed(body.decode("utf-8"))
                        parser.close()
                        return parser.value()
                    # 旋转凭证必须取本次 POST 的 Set-Cookie，不能读取含旧凭证的 client.jar。
                    envelope = json.loads(body)
                    new_cookies = cookies_from_jar(response.cookies.jar) if url == _REFRESH else []
        except (httpx.HTTPError, ValueError, UnicodeError, TypeError, OverflowError):
            raise CredentialPreparationError(
                "B站续期网络或响应格式异常", retryable=not mutating, uncertain=mutating,
            ) from None
        if not isinstance(envelope, dict) or type(envelope.get("code")) is not int:
            raise CredentialPreparationError("B站续期响应格式异常", retryable=not mutating, uncertain=mutating)
        code = envelope["code"]
        if code:
            # 包括风控、过期、CSRF 错误；从不自动绕过或重放被拒请求。
            raise CredentialPreparationError(
                f"B站续期接口拒绝请求（code={code}）", retryable=False,
                uncertain=mutating and code in {-500, -503},
            )
        return envelope.get("data"), new_cookies


def _get_info(http: _RefreshHTTP, cookies: list[dict]) -> dict:
    info, _ = http.request("GET", _INFO, cookies)
    if not isinstance(info, dict) or type(info.get("refresh")) is not bool:
        raise CredentialPreparationError("B站续期状态无法确认")
    return info


def _commit(persist: Callable[[dict], bool], credentials: dict, *, uncertain=False) -> None:
    if not persist(credentials):
        raise CredentialPreparationError(
            "B站续期状态写入冲突或失败，已停止操作", retryable=False, uncertain=uncertain,
        )


def prepare_credentials(credentials: dict, persist: Callable[[dict], bool], *, transport=None) -> dict:
    """在同账户执行租约中调用。persist 只在新加密凭证已提交且归属有效时返回 True。

    状态机：无 token 则兼容旧账户；正常轮询 -> rotating -> verify -> confirm -> 完成。
    rotating 是未拿到完整新凭证的未知旋转状态，不能自动重放或退回旧凭证；
    verify/confirm 则持有已经落库的新凭证，可安全继续验证/确认。
    """
    current = dict(credentials)
    token, pending = current.get("refresh_token"), current.get(_PENDING)
    if not token and _PENDING not in current:
        return current
    if not _token(token):
        raise CredentialPreparationError("B站刷新令牌无效，请重新登录", retryable=False)
    cookies = get_cookies(current)
    values = _cookie_values(cookies)
    http = _RefreshHTTP(transport)
    if _PENDING in current:
        if not isinstance(pending, dict) or not _token(pending.get(_OLD)):
            raise CredentialPreparationError("B站续期状态损坏，请重新登录", retryable=False)
        stage = pending.get("stage")
        if stage == "rotating":
            raise CredentialPreparationError(
                "上次B站续期结果未知，请重新登录，不会重放续期", retryable=False, uncertain=True,
            )
        if stage not in {"verify", "confirm"} or pending[_OLD] == token:
            raise CredentialPreparationError("B站续期状态损坏，请重新登录", retryable=False)
    else:
        info = _get_info(http, cookies)
        if not info["refresh"]:
            return current
        refresh_csrf = http.request("GET", _CORRESPOND + _correspond_path(info.get("timestamp")), cookies, html=True)
        # 下一步可能改变服务器登录状态。在发送之前先标记，崩溃后也不会重复旋转。
        current[_PENDING] = {"stage": "rotating", _OLD: token}
        _commit(persist, current)
        data, response_cookies = http.request("POST", _REFRESH, cookies, data={
            "csrf": values["bili_jct"], "refresh_csrf": refresh_csrf,
            "source": "main_web", "refresh_token": token,
        })
        try:
            new_token = data.get("refresh_token") if isinstance(data, dict) else None
            if (
                not isinstance(data, dict) or type(data.get("status")) is not int or data["status"] != 0
                or not _token(new_token) or new_token == token
            ):
                raise ValueError()
            new_values = _cookie_values(response_cookies)
            if new_values["SESSDATA"] == values["SESSDATA"]:
                raise ValueError()
            if values.get("DedeUserID") and new_values.get("DedeUserID") != values["DedeUserID"]:
                raise ValueError()
            # 仅保留非认证 Cookie；不用旧的任何登录套件条目补齐新凭证。
            new_jar = [c for c in cookies if c["name"] not in _AUTH_COOKIES] + response_cookies
            current = merge_login_credentials(current, new_jar, new_token)
            current[_PENDING] = {"stage": "verify", _OLD: token}
            cookies = get_cookies(current)
            values = _cookie_values(cookies)
        except (ValueError, CredentialPreparationError, TypeError):
            raise CredentialPreparationError(
                "B站新凭证不完整或不匹配，已停止续期，请重新登录", retryable=False, uncertain=True,
            ) from None
        # 保存完整新凭证与旧 token 前，绝不确认旧 token。此状态可在重启后验证。
        _commit(persist, current, uncertain=True)
        pending = current[_PENDING]
        stage = "verify"
    if stage == "verify":
        if _get_info(http, cookies)["refresh"]:
            raise CredentialPreparationError("B站新凭证未通过续期状态核验，请重新登录", retryable=False)
        current[_PENDING] = {"stage": "confirm", _OLD: pending[_OLD]}
        _commit(persist, current)
    # 对已持久化的 confirm 阶段，发送前仍校验账户租约/CAS；no-op 提交成功才继续。
    _commit(persist, current)
    http.request("POST", _CONFIRM, cookies, data={
        "csrf": values["bili_jct"], "refresh_token": pending[_OLD],
    })
    current.pop(_PENDING)
    _commit(persist, current, uncertain=True)
    return current
