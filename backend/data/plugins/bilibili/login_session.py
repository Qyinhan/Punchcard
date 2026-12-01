"""B 站短信验证码登录会话（纯 HTTP，无需浏览器）。

流程：
1. send_code(phone)            → 调 Bilibili captcha API，获取极验参数返给前端
2. solve_captcha(validate,...) → 前端完成极验后，调 Bilibili 发短信接口
3. submit_code(code)           → 提交短信验证码，调 Bilibili 登录接口，保存 Cookie
"""

import logging
import queue
import threading

import httpx

from .credentials import cookies_from_jar, get_sessdata

logger = logging.getLogger(__name__)

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/126.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.bilibili.com/",
    "Origin": "https://www.bilibili.com",
}

_CAPTCHA_URL = "https://passport.bilibili.com/x/passport-login/captcha"
_SMS_SEND_URL = "https://passport.bilibili.com/x/passport-login/web/sms/send"
_SMS_LOGIN_URL = "https://passport.bilibili.com/x/passport-login/web/sms/login"


class LoginSession:
    """B 站短信验证码登录会话（每个实例对应一次登录流程）。

    对外接口均为异步触发（后台线程执行），立即返回；前端通过 status() 轮询进度。
    """

    def __init__(self, account_id: int) -> None:
        self.account_id = account_id
        self._state: dict = {"stage": "initializing"}
        self._lock = threading.Lock()
        self._phone = ""
        self._captcha_key = ""
        self._captcha_token = ""
        self._commands: queue.Queue = queue.Queue(maxsize=1)
        self._cancelled = threading.Event()
        self._busy = False
        self._submitted: set[str] = set()
        self._thread = threading.Thread(
            target=self._run, daemon=True, name=f"bilibili-login-{account_id}"
        )

    def start(self) -> None:
        self._thread.start()

    def _submit(self, stage: str, command: str, fn, *args) -> None:
        with self._lock:
            if (
                self._cancelled.is_set() or self._busy
                or command in self._submitted or self._state.get("stage") != stage
            ):
                raise ValueError("当前登录阶段不能重复提交，请等待处理结果")
            self._commands.put_nowait((fn, args))
            self._submitted.add(command)
            self._busy = True
            self._state = {"stage": "initializing"}

    def send_code(self, phone: str) -> None:
        self._submit("initializing", "captcha", self._do_send_code, phone)

    def solve_captcha(self, validate: str = "", seccode: str = "",
                      challenge: str = "", token: str = "", **_) -> None:
        # 服务端获取的极验 token 不能被后续表单任意替换。
        if token != self._captcha_token:
            raise ValueError("极验会话已变化，请重新登录")
        self._submit("captcha", "sms", self._do_send_sms, validate, seccode, challenge, token)

    def submit_code(self, code: str) -> None:
        self._submit("code", "login", self._do_login, code)

    def close(self) -> None:
        self._cancelled.set()
        with self._lock:
            self._state = {"stage": "failed", "error": "登录已取消"}
        if self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(timeout=0.5)

    def is_closed(self) -> bool:
        return not self._thread.is_alive()

    def status(self) -> dict:
        with self._lock:
            return dict(self._state)

    def _run(self) -> None:
        """单一工作线程串行执行请求；取消后不再派发任务或写回状态。"""
        while not self._cancelled.is_set():
            try:
                fn, args = self._commands.get(timeout=0.2)
            except queue.Empty:
                continue
            if self._cancelled.is_set():
                break
            try:
                fn(*args)
            except Exception as exc:
                logger.warning("登录请求失败 account_id=%s type=%s", self.account_id, type(exc).__name__)
                self._set_state({"stage": "failed", "error": "登录请求失败，请重试"})
            finally:
                self._commands.task_done()
                with self._lock:
                    self._busy = False
                    terminal = self._state.get("stage") in ("success", "failed")
            if terminal:
                break

    def _set_state(self, state: dict) -> None:
        with self._lock:
            if not self._cancelled.is_set():
                self._state = state

    def _do_send_code(self, phone: str) -> None:
        """获取极验参数并保存到状态，供前端渲染滑块。"""
        phone = str(phone).strip()
        if not phone:
            self._set_state({"stage": "failed", "error": "请填写手机号"})
            return
        self._phone = phone
        try:
            with httpx.Client(timeout=15, headers=_HEADERS, trust_env=False) as client:
                resp = client.get(_CAPTCHA_URL, params={"source": "main_web"})
                resp.raise_for_status()
                data = resp.json()
            if data.get("code") != 0:
                raise RuntimeError("获取极验参数失败")
            d = data.get("data") or {}
            # Bilibili 返回字段名有两套：gee_gt/gee_challenge 或 gt/challenge
            gt = d.get("gee_gt") or d.get("gt", "")
            challenge = d.get("gee_challenge") or d.get("challenge", "")
            token = d.get("token", "")
            if not gt or not challenge:
                raise RuntimeError("极验参数缺失，请重试")
            self._captcha_token = token
            self._set_state({
                "stage": "captcha",
                "geetest": {"gt": gt, "challenge": challenge, "token": token},
            })
            logger.info("账户 %s 极验参数已获取", self.account_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("账户 %s 获取极验参数失败 type=%s", self.account_id, type(exc).__name__)
            self._set_state({"stage": "failed", "error": "获取验证码失败，请重新登录"})

    def _do_send_sms(self, validate: str, seccode: str,
                     challenge: str, token: str) -> None:
        """携带极验结果发送短信验证码。"""
        try:
            with httpx.Client(timeout=15, headers=_HEADERS, trust_env=False) as client:
                resp = client.post(
                    _SMS_SEND_URL,
                    data={
                        "cid": "86",
                        "tel": self._phone,
                        "source": "main_web",
                        "token": token,
                        "challenge": challenge,
                        "validate": validate,
                        "seccode": seccode,
                    },
                )
                resp.raise_for_status()
                data = resp.json()
            if data.get("code") != 0:
                raise RuntimeError("发送短信失败")
            self._captcha_key = ((data.get("data") or {}).get("captcha_key") or "")
            self._set_state({"stage": "code", "sent": True})
            logger.info("账户 %s 短信验证码已发送", self.account_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("账户 %s 发送短信失败 type=%s", self.account_id, type(exc).__name__)
            self._set_state({"stage": "failed", "error": "发送短信失败，请重新登录"})

    def _do_login(self, code: str) -> None:
        """提交短信验证码完成登录，成功后把 Cookie 写入状态。"""
        code = str(code).strip()
        if not code:
            self._set_state({"stage": "failed", "error": "请输入验证码"})
            return
        try:
            with httpx.Client(timeout=15, headers=_HEADERS, follow_redirects=False, trust_env=False) as client:
                resp = client.post(
                    _SMS_LOGIN_URL,
                    data={
                        "cid": "86",
                        "tel": self._phone,
                        "code": code,
                        "source": "main_web",
                        "captcha_key": self._captcha_key,
                        "keep": "true",
                    },
                )
                resp.raise_for_status()
                data = resp.json()
                cookies = cookies_from_jar(client.cookies.jar)
            if data.get("code") != 0:
                raise RuntimeError("登录失败，请检查验证码或稍后重试")
            if not get_sessdata({"cookies": cookies}):
                raise RuntimeError("登录成功但未获取到 SESSDATA，请重试")
            detail = data.get("data")
            token = detail.get("refresh_token") if isinstance(detail, dict) else None
            self._set_state({
                "stage": "success", "cookies": cookies,
                "refresh_token": token if isinstance(token, str) and token else None,
            })
            logger.info("账户 %s B站登录成功", self.account_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("账户 %s B站登录失败 type=%s", self.account_id, type(exc).__name__)
            self._set_state({"stage": "failed", "error": "登录失败，请检查验证码或重新登录"})
