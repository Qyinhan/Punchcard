"""B 站扫码登录：官方 Passport HTTP 接口，有限轮询，不需远程浏览器。"""

import base64
import io
import json
import logging
import threading
import time
from urllib.parse import urlsplit

import httpx
import qrcode
from qrcode.image.pure import PyPNGImage

from .credentials import cookies_from_jar, get_sessdata
from .login_session import _HEADERS

logger = logging.getLogger(__name__)

_GENERATE = "https://passport.bilibili.com/x/passport-login/web/qrcode/generate"
_POLL = "https://passport.bilibili.com/x/passport-login/web/qrcode/poll"
_QR_TTL_SECONDS = 180
_POLL_SECONDS = 2
_REQUEST_SECONDS = 10
_MAX_RESPONSE_BYTES = 128_000


class QRLoginSession:
    """一代二维码对应一个 worker；取消后不得回写状态或继续轮询。"""

    def __init__(self, account_id: int):
        self.account_id = account_id
        self._state: dict = {"stage": "initializing"}
        self._cancelled = threading.Event()
        self._ready = threading.Event()
        self._lock = threading.Lock()
        self._thread = threading.Thread(
            target=self._run, daemon=True, name=f"bilibili-qr-{account_id}"
        )

    def start(self) -> None:
        self._thread.start()

    def show_qr(self) -> None:
        self._ready.set()

    def close(self) -> None:
        self._cancelled.set()
        self._ready.set()
        with self._lock:
            self._state = {"stage": "failed", "error": "登录已取消"}
        if self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(timeout=0.5)

    def is_closed(self) -> bool:
        return not self._thread.is_alive()

    def status(self) -> dict:
        with self._lock:
            return dict(self._state)

    def _set_state(self, state: dict) -> None:
        with self._lock:
            if not self._cancelled.is_set():
                self._state = state

    @staticmethod
    def _qr_image(url: str) -> str:
        parts = urlsplit(url)
        if (
            parts.scheme != "https" or not parts.hostname
            or parts.username or parts.password
            or not (parts.hostname == "bilibili.com" or parts.hostname.endswith(".bilibili.com"))
            or parts.port not in (None, 443) or len(url) > 2048
        ):
            raise ValueError("二维码地址无效")
        image = qrcode.make(url, image_factory=PyPNGImage, box_size=6, border=4)
        buf = io.BytesIO()
        image.save(buf)
        return base64.b64encode(buf.getvalue()).decode("ascii")

    def _request(self, client: httpx.Client, url: str, params: dict, deadline: float) -> dict:
        """限制响应大小及请求持续时间；不跟随重定向，不显示上游响应。"""
        request_deadline = min(deadline, time.monotonic() + _REQUEST_SECONDS)
        timeout = min(_REQUEST_SECONDS, max(0.1, request_deadline - time.monotonic()))
        with client.stream("GET", url, params=params, timeout=timeout) as response:
            response.raise_for_status()
            body = bytearray()
            for chunk in response.iter_bytes():
                if self._cancelled.is_set() or time.monotonic() >= request_deadline:
                    raise TimeoutError
                if len(body) + len(chunk) > _MAX_RESPONSE_BYTES:
                    raise ValueError("扫码响应过大")
                body.extend(chunk)
        if self._cancelled.is_set() or time.monotonic() >= request_deadline:
            raise TimeoutError
        result = json.loads(body)
        if not isinstance(result, dict) or type(result.get("code")) is not int or result["code"] != 0:
            raise ValueError("扫码接口未成功响应")
        detail = result.get("data")
        if not isinstance(detail, dict):
            raise ValueError("扫码响应格式异常")
        return detail

    def _run(self) -> None:
        try:
            if not self._ready.wait(timeout=5) or self._cancelled.is_set():
                return
            deadline = time.monotonic() + _QR_TTL_SECONDS
            with httpx.Client(
                headers=_HEADERS, timeout=_REQUEST_SECONDS, follow_redirects=False, trust_env=False,
            ) as client:
                detail = self._request(client, _GENERATE, {}, deadline)
                key, url = detail.get("qrcode_key"), detail.get("url")
                if not isinstance(key, str) or not key or len(key) > 256 or not isinstance(url, str):
                    raise ValueError("扫码响应格式异常")
                image = self._qr_image(url)
                self._set_state({"stage": "qr", "qr_image": image, "scanned": False})
                while not self._cancelled.wait(_POLL_SECONDS):
                    if time.monotonic() >= deadline:
                        break
                    detail = self._request(client, _POLL, {"qrcode_key": key}, deadline)
                    code = detail.get("code")
                    if type(code) is not int:
                        raise ValueError("扫码响应格式异常")
                    if code == 86101:
                        continue
                    if code == 86090:
                        self._set_state({"stage": "qr", "scanned": True, "message": "已扫码，请在手机确认登录"})
                        continue
                    if code == 86038:
                        break
                    if code == 0:
                        cookies = cookies_from_jar(client.cookies.jar)
                        if not get_sessdata({"cookies": cookies}):
                            self._set_state({"stage": "failed", "error": "登录成功但未获取 SESSDATA，请重新扫码"})
                            return
                        token = detail.get("refresh_token")
                        self._set_state({
                            "stage": "success", "cookies": cookies,
                            "refresh_token": token if isinstance(token, str) and token else None,
                        })
                        return
                    # 未知或受限制的上游状态不继续发请求。
                    raise ValueError("不支持的扫码状态")
                self._set_state({"stage": "failed", "error": "二维码已过期，请重新扫码"})
        except Exception as exc:
            logger.warning("B站扫码失败 account_id=%s type=%s", self.account_id, type(exc).__name__)
            self._set_state({"stage": "failed", "error": "扫码登录请求失败，请重新扫码"})
