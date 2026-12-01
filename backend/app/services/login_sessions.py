"""交互登录注册表：会话代际隔离、有限资源和凭证加密落库。"""
import inspect
import json
import logging
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from sqlalchemy import select, update

from app.core.database import session_scope
from app.core.errors import redact
from app.core.security import encrypt_json
from app.models import Account
from app.services.credentials import CredentialsUnreadable, require_credentials

logger = logging.getLogger(__name__)

LOGIN_SESSION_TTL_SECONDS = 10 * 60
MAX_SAVE_ATTEMPTS = 3
MAX_LOGIN_STARTS_PER_MINUTE = 8
_STAGES = {"initializing", "qr", "captcha", "code", "device_confirm", "success", "failed"}


class LoginSessionProtocol(Protocol):
    """插件登录会话需要实现的接口；操作应异步返回。"""

    def start(self) -> None: ...
    def show_qr(self) -> None: ...
    def send_code(self, phone: str) -> None: ...
    def submit_code(self, code: str) -> None: ...
    def solve_captcha(self, **kwargs: Any) -> None: ...
    def status(self) -> dict: ...
    def close(self) -> None: ...


class SessionNotFound(LookupError):
    """账户没有匹配的登录会话。"""


class SessionConflict(RuntimeError):
    """登录资源或操作阶段冲突。"""


class SessionRateLimit(RuntimeError):
    """短时间内登录启动次数过多。"""


class CredentialsChanged(RuntimeError):
    """登录过程中账户凭证已经修改。"""


@dataclass
class LoginSessionEntry:
    account_id: int
    session: LoginSessionProtocol
    owner: str = ""
    credential_snapshot: str | None = None
    merge_credentials: Callable | None = None
    mode: str = ""
    session_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    created_at: float = field(default_factory=time.monotonic)
    save_attempts: int = 0
    closing: bool = False
    # 每代会话的提交、落库和取消串行；不在注册表全局锁下调用插件或数据库。
    operation: threading.RLock = field(default_factory=threading.RLock, repr=False)
    submitted: set[str] = field(default_factory=set)

    @property
    def expires_at(self) -> float:
        return self.created_at + LOGIN_SESSION_TTL_SECONDS

    def is_expired(self, at: float | None = None) -> bool:
        return (time.monotonic() if at is None else at) >= self.expires_at

    def raw_status(self) -> dict:
        try:
            state = self.session.status()
        except Exception as exc:
            logger.warning(
                "读取登录会话失败 account_id=%s type=%s", self.account_id, type(exc).__name__
            )
            return {"stage": "failed", "error": "登录会话状态异常，请重新发起登录"}
        return state if isinstance(state, dict) else {}

    def public_state(self, raw: dict) -> dict:
        """白名单同时校验类型，禁止任意嵌套数据进入登录状态响应。"""
        stage = raw.get("stage")
        out: dict[str, Any] = {
            "account_id": self.account_id,
            "session_id": self.session_id,
            "stage": stage if isinstance(stage, str) and stage in _STAGES else "initializing",
        }
        if self.mode in ("qr", "geetest_sms"):
            out["mode"] = self.mode
        for key in ("message", "error"):
            if isinstance(raw.get(key), str):
                out[key] = redact(raw[key], limit=300)
        for key in ("scanned", "sent", "device_code"):
            if isinstance(raw.get(key), bool):
                out[key] = raw[key]
        if out["stage"] == "qr":
            qr = raw.get("qr_image")
            if isinstance(qr, str) and len(qr) <= 2 * 1024 * 1024:
                out["qr_image"] = qr
        if out["stage"] == "captcha":
            geetest = raw.get("geetest")
            if isinstance(geetest, dict):
                safe = {
                    k: geetest[k] for k in ("gt", "challenge", "token")
                    if isinstance(geetest.get(k), str) and 0 < len(geetest[k]) <= 4096
                }
                if safe:
                    out["geetest"] = safe
        return out


def save_login_cookies(
    account_id: int,
    cookies: list,
    expected: str | None = None,
    merge_credentials: Callable | None = None,
    refresh_token: str | None = None,
) -> bool:
    """合并 Cookie 并用原密文 CAS 写入，防止旧登录覆盖更新后的凭证。"""
    if not isinstance(cookies, list) or not cookies:
        return False
    if not all(isinstance(c, dict) and isinstance(c.get("name"), str) for c in cookies):
        return False
    with session_scope() as db:
        row = db.execute(select(Account.credentials).where(Account.id == account_id)).first()
        if row is None:
            return False
        raw = row[0]
        if expected is not None and raw != expected:
            raise CredentialsChanged("登录期间凭证已修改，请重新登录")
        creds = require_credentials(raw)
        if merge_credentials is None:
            creds["cookies"] = json.dumps(cookies, ensure_ascii=False)
        else:
            # 新登录插件可接收独立的刷新令牌；旧插件仍使用二参合并接口。
            kwargs: dict[str, str] = {}
            if refresh_token is not None:
                try:
                    inspect.signature(merge_credentials).bind(creds, cookies, refresh_token=refresh_token)
                except (ValueError, TypeError):
                    pass
                else:
                    kwargs["refresh_token"] = refresh_token
            creds = merge_credentials(creds, cookies, **kwargs)
            if not isinstance(creds, dict):
                raise ValueError("登录凭证合并结果无效")
        db.rollback()
        result = db.execute(
            update(Account)
            .where(Account.id == account_id, Account.credentials == raw)
            .values(credentials=encrypt_json(creds))
        )
        if result.rowcount != 1:
            raise CredentialsChanged("登录期间凭证已修改，请重新登录")
    logger.info("账户 %s 的登录 Cookie 已保存（%d 个）", account_id, len(cookies))
    return True


class LoginSessionRegistry:
    """全局只保留一个登录名额，关闭中的 worker 也占用名额。"""

    def __init__(self) -> None:
        self._entries: dict[int, LoginSessionEntry] = {}
        self._lock = threading.Lock()
        self._starts: deque[float] = deque(maxlen=MAX_LOGIN_STARTS_PER_MINUTE)

    def _allow_start_locked(self) -> None:
        cutoff = time.monotonic() - 60
        while self._starts and self._starts[0] <= cutoff:
            self._starts.popleft()
        if len(self._starts) >= MAX_LOGIN_STARTS_PER_MINUTE:
            raise SessionRateLimit("登录请求过于频繁，请稍后重试")

    def _current(self, entry: LoginSessionEntry) -> bool:
        with self._lock:
            return self._entries.get(entry.account_id) is entry and not entry.closing

    def _reap(self, entry: LoginSessionEntry) -> bool:
        # 不能在 close() 尚未返回时释放旧版插件的名额。
        with entry.operation:
            probe = getattr(entry.session, "is_closed", None)
            try:
                if callable(probe) and not probe():
                    return False
            except Exception:
                return False
            with self._lock:
                if self._entries.get(entry.account_id) is entry and entry.closing:
                    self._entries.pop(entry.account_id)
                    return True
            return False

    def _close_entry(self, entry: LoginSessionEntry) -> bool:
        with entry.operation:
            with self._lock:
                if self._entries.get(entry.account_id) is not entry:
                    return False
                if entry.closing:
                    already_closing = True
                else:
                    entry.closing = True
                    already_closing = False
            if not already_closing:
                try:
                    entry.session.close()
                except Exception as exc:
                    logger.warning(
                        "关闭登录会话失败 account_id=%s type=%s",
                        entry.account_id, type(exc).__name__,
                    )
            self._reap(entry)
            return True

    def start(
        self,
        account_id: int,
        session: LoginSessionProtocol,
        *,
        owner: str = "",
        credential_snapshot: str | None = None,
        merge_credentials: Callable | None = None,
        begin: Callable[[], None] | None = None,
        mode: str = "",
        replace_existing: bool = True,
    ) -> LoginSessionEntry:
        self.cleanup_expired()
        with self._lock:
            old = self._entries.get(account_id)
            self._allow_start_locked()
            if self._entries and (
                old is None or old.owner != owner or not replace_existing
            ):
                raise SessionConflict("已有登录会话进行中，请先完成或取消")
        if old is not None:
            self._close_entry(old)
        entry = LoginSessionEntry(
            account_id, session, owner, credential_snapshot, merge_credentials, mode
        )
        with entry.operation:
            with self._lock:
                self._allow_start_locked()
                if self._entries:
                    raise SessionConflict("上一次登录正在结束，请稍后重试")
                self._entries[account_id] = entry
                self._starts.append(time.monotonic())
            try:
                if begin is not None:
                    begin()
            except Exception:
                self._close_entry(entry)
                raise
        return entry

    def get(
        self, account_id: int, owner: str | None = None, session_id: str | None = None
    ) -> LoginSessionEntry | None:
        self.cleanup_expired()
        with self._lock:
            entry = self._entries.get(account_id)
            if entry is None or entry.closing:
                return None
            if owner is not None and entry.owner != owner:
                return None
            if session_id is not None and entry.session_id != session_id:
                return None
            return entry

    def close(
        self, account_id: int, owner: str | None = None, session_id: str | None = None
    ) -> bool:
        entry = self.get(account_id, owner, session_id)
        return entry is not None and self._close_entry(entry)

    def close_owner(self, owner: str) -> None:
        """后台会话注销后取消其对应的交互登录。"""
        with self._lock:
            entries = [e for e in self._entries.values() if e.owner == owner]
        for entry in entries:
            self._close_entry(entry)

    def reset(self) -> None:
        with self._lock:
            entries = list(self._entries.values())
            self._starts.clear()
        for entry in entries:
            self._close_entry(entry)

    def cleanup_expired(self) -> int:
        """由定时维护和请求触发，避免无人轮询时浏览器一直保留。"""
        with self._lock:
            entries = [
                e for e in self._entries.values()
                if e.closing or e.is_expired()
            ]
        count = 0
        for entry in entries:
            if entry.closing:
                count += int(self._reap(entry))
            elif self._close_entry(entry):
                count += 1
                logger.info("清理超时登录会话 account_id=%s", entry.account_id)
        return count

    def is_active(self, account_id: int) -> bool:
        """快速判断账号登录资源是否占用；包括尚未结束的 worker。"""
        with self._lock:
            return account_id in self._entries

    def active_count(self) -> int:
        with self._lock:
            return len(self._entries)

    def submit(
        self,
        account_id: int,
        command: str,
        payload: dict,
        owner: str | None = None,
        session_id: str | None = None,
    ) -> None:
        entry = self.get(account_id, owner, session_id)
        if entry is None:
            raise SessionNotFound("无登录会话")
        expected_stage = {"captcha": "captcha", "code": "code"}[command]
        with entry.operation:
            if not self._current(entry):
                raise SessionNotFound("无登录会话")
            if command in entry.submitted or entry.raw_status().get("stage") != expected_stage:
                raise SessionConflict("当前登录阶段不能重复提交，请等待处理结果")
            entry.submitted.add(command)
            try:
                if command == "captcha":
                    entry.session.solve_captcha(**payload)
                else:
                    entry.session.submit_code(payload["code"])
            except Exception:
                entry.submitted.discard(command)
                raise

    def status(
        self, account_id: int, owner: str | None = None, session_id: str | None = None
    ) -> dict:
        entry = self.get(account_id, owner, session_id)
        if entry is None:
            raise SessionNotFound("无登录会话")
        with entry.operation:
            if not self._current(entry):
                raise SessionNotFound("无登录会话")
            raw = entry.raw_status()
            state = entry.public_state(raw)
            stage = state["stage"]
            if stage == "failed":
                self._close_entry(entry)
            elif stage == "success":
                self._save(entry, raw.get("cookies"), state, raw.get("refresh_token"))
            return state

    def _save(
        self, entry: LoginSessionEntry, cookies: list, state: dict, refresh_token: str | None = None,
    ) -> None:
        # 此处持有本代 operation 锁；取消、替换及其他轮询不能跨越保存边界。
        entry.save_attempts += 1
        ok = False
        error = "登录成功但未获取到凭证，请重新登录"
        try:
            if cookies:
                ok = save_login_cookies(
                    entry.account_id, cookies, entry.credential_snapshot, entry.merge_credentials,
                    refresh_token=refresh_token,
                )
                if not ok:
                    error = "未能保存登录凭证，请重新登录"
        except CredentialsUnreadable:
            error = "已保存的凭证无法解密，登录结果未写入。请检查密钥或重新配置账户"
        except CredentialsChanged as exc:
            error = str(exc)
            entry.save_attempts = MAX_SAVE_ATTEMPTS
        except Exception as exc:
            logger.warning(
                "保存登录凭证失败 account_id=%s type=%s",
                entry.account_id, type(exc).__name__,
            )
            error = "保存登录凭证失败，请稍后重试"
        state["saved"] = ok
        if ok:
            self._close_entry(entry)
            return
        state["error"] = error
        if entry.save_attempts >= MAX_SAVE_ATTEMPTS:
            state["stage"] = "failed"
            self._close_entry(entry)


login_sessions = LoginSessionRegistry()
