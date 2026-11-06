"""交互式登录会话的注册表与落库。

从 ``api/accounts.py`` 抽出的真实复杂度，集中处理三件容易出错的事：

1. **生命周期**：每个会话都有创建/过期时间，最多同时存在一个进行中的会话，
   过期会话在创建新会话时被清理，避免残留会话长期占用全局名额。
2. **输出白名单**：插件 ``status()`` 返回的字典可能含 ``cookies``，绝不能整包
   转给前端。这里只挑显式列出的字段，并且强制丢弃一切 Cookie 数据。
3. **至多一次且不丢数据**：保存 Cookie 是「先落库、后宣告成功」。并发轮询时
   只有一个线程真正写库；写失败保留会话以便重试，重试用尽才判失败；既有密文
   无法解密时失败关闭，绝不覆盖。
"""
import json
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.core.database import session_scope
from app.core.errors import redact
from app.core.security import encrypt_json
from app.models import Account
from app.services.credentials import CredentialsUnreadable, require_credentials

logger = logging.getLogger(__name__)

# 登录会话最长存活时间（秒）；超时自动清理，避免残留阻塞后续登录
LOGIN_SESSION_TTL_SECONDS = 10 * 60
# 保存 Cookie 的最大尝试次数（每次前端轮询算一次机会）
MAX_SAVE_ATTEMPTS = 3

# 允许透传给前端的登录状态字段（白名单）。cookies 永远不在此列。
_PUBLIC_FIELDS = ("stage", "message", "qr_image", "scanned", "sent", "device_code", "error")
# 极验只透传前端完成滑块所必需的三个值
_GEETEST_FIELDS = ("gt", "challenge", "token")


class LoginSessionProtocol(Protocol):
    """插件登录会话需要实现的最小接口。"""

    def start(self) -> None: ...

    def show_qr(self) -> None: ...

    def send_code(self, phone: str) -> None: ...

    def submit_code(self, code: str) -> None: ...

    def solve_captcha(self, **kwargs: Any) -> None: ...

    def status(self) -> dict: ...

    def close(self) -> None: ...


class SessionNotFound(LookupError):
    """该账户没有进行中的登录会话。"""


class SessionConflict(RuntimeError):
    """已有其他账户的登录会话进行中。"""


@dataclass
class LoginSessionEntry:
    """注册表中的一条登录会话记录。"""

    account_id: int
    session: LoginSessionProtocol
    created_at: float = field(default_factory=time.time)
    save_attempts: int = 0
    # 最近一次观察到的阶段；只用它做「是否终态」判断，
    # 避免在持有注册表锁时调用插件的 status()（可能触发浏览器/网络操作）。
    last_stage: str = ""

    @property
    def expires_at(self) -> float:
        """会话绝对过期时间（unix 秒）。"""
        return self.created_at + LOGIN_SESSION_TTL_SECONDS

    def is_expired(self, at: float | None = None) -> bool:
        """会话是否已过期。"""
        return (time.time() if at is None else at) >= self.expires_at

    def raw_status(self) -> dict:
        """插件原始状态（可能含敏感字段，仅服务端内部使用）。"""
        try:
            state = self.session.status()
        except Exception:  # noqa: BLE001  会话内部异常不应打断轮询
            logger.exception("读取登录会话状态失败（账户 %s）", self.account_id)
            return {"stage": "failed", "error": "登录会话状态异常，请重新发起登录"}
        return state if isinstance(state, dict) else {}

    def public_state(self, raw: dict | None = None) -> dict:
        """可返回给前端的状态：只含白名单字段，绝不含 Cookie。"""
        if raw is None:
            raw = self.raw_status()
        out: dict[str, Any] = {"account_id": self.account_id}
        for key in _PUBLIC_FIELDS:
            if key in raw:
                out[key] = (
                    redact(raw[key], limit=300)
                    if key in ("message", "error") else raw[key]
                )
        geetest = raw.get("geetest")
        if isinstance(geetest, dict):
            safe = {k: geetest[k] for k in _GEETEST_FIELDS if geetest.get(k)}
            if safe:
                out["geetest"] = safe
        stage = out.get("stage")
        self.last_stage = stage if isinstance(stage, str) else ""
        return out


def save_login_cookies(account_id: int, cookies: list) -> bool:
    """把登录得到的 Cookie 合并写入账户凭证。

    Args:
        account_id: 账户 ID。
        cookies: 登录会话产出的 Cookie 列表。

    Returns:
        是否已写入。

    Raises:
        CredentialsUnreadable: 既有凭证无法解密（调用方据此保留会话并报错）。
    """
    if not cookies:
        return False
    with session_scope() as db:
        acc = db.get(Account, account_id)
        if acc is None:
            logger.warning("保存登录 Cookie 时账户不存在 account_id=%s", account_id)
            return False
        # 写路径不做降级：拿不到既有凭证就拒绝，旧密文保持原样
        creds = require_credentials(acc.credentials)
        creds["cookies"] = json.dumps(cookies, ensure_ascii=False)
        acc.credentials = encrypt_json(creds)
        db.add(acc)
    logger.info("账户 %s 的登录 Cookie 已保存（%d 个）", account_id, len(cookies))
    return True


class LoginSessionRegistry:
    """进程内登录会话注册表（线程安全）。"""

    def __init__(self) -> None:
        self._entries: dict[int, LoginSessionEntry] = {}
        # 正在写库的账户（防止并发轮询重复保存）
        self._saving: set[int] = set()
        # 已成功保存过凭证的账户（保留到下一次开始登录才清除）
        self._saved: set[int] = set()
        self._lock = threading.Lock()

    # ---------- 生命周期 ----------

    def start(self, account_id: int, session: LoginSessionProtocol) -> LoginSessionEntry:
        """注册一个新会话，替换同账户旧会话并检查全局唯一性。

        Args:
            account_id: 账户 ID。
            session: 由插件创建、尚未启动的会话对象。

        Returns:
            已注册的会话记录。

        Raises:
            SessionConflict: 已有其他账户的会话进行中。
        """
        expired: list[LoginSessionEntry] = []
        self.cleanup_expired()
        with self._lock:
            for other_id, other in self._entries.items():
                if other_id == account_id:
                    continue
                if other.last_stage not in ("success", "failed"):
                    raise SessionConflict("已有登录会话进行中，请先完成或取消")
            old = self._entries.pop(account_id, None)
            if old is not None:
                expired.append(old)
            self._saved.discard(account_id)
            entry = LoginSessionEntry(account_id=account_id, session=session)
            self._entries[account_id] = entry
        # close() 可能涉及浏览器关闭等阻塞操作，放到锁外执行
        for stale in expired:
            _close_quietly(stale)
        return entry

    def get(self, account_id: int) -> LoginSessionEntry | None:
        """取账户当前会话；先清理过期条目，防止轮询无限延长会话寿命。"""
        self.cleanup_expired()
        with self._lock:
            return self._entries.get(account_id)

    def close(self, account_id: int) -> bool:
        """关闭并移除会话，返回是否确实存在。"""
        with self._lock:
            entry = self._entries.pop(account_id, None)
            self._saved.discard(account_id)
        if entry is None:
            return False
        _close_quietly(entry)
        return True

    def discard(self, account_id: int) -> None:
        """仅从注册表移除，不调用 close（会话已自然结束时使用）。

        已保存标记暂时保留，防止两个并发轮询均拿到同一会话时重复落库。
        下次 start() 会先清除此标记。
        """
        with self._lock:
            self._entries.pop(account_id, None)

    def reset(self) -> None:
        """清空全部会话（进程关闭/测试使用）。"""
        with self._lock:
            entries = list(self._entries.values())
            self._entries.clear()
            self._saving.clear()
            self._saved.clear()
        for entry in entries:
            _close_quietly(entry)

    def cleanup_expired(self) -> int:
        """清理超时会话，返回清理数量。"""
        expired: list[LoginSessionEntry] = []
        with self._lock:
            now = time.time()
            for aid, entry in list(self._entries.items()):
                if entry.is_expired(now):
                    expired.append(self._entries.pop(aid))
                    self._saved.discard(aid)
        for entry in expired:
            _close_quietly(entry)
            logger.info("已清理超时的登录会话（账户 %s）", entry.account_id)
        return len(expired)

    def active_count(self) -> int:
        """当前注册的会话数量（用于状态展示与测试）。"""
        with self._lock:
            return len(self._entries)

    # ---------- 状态与落库 ----------

    def status(self, account_id: int) -> dict:
        """返回可展示的状态，并在成功时把 Cookie 落库。

        Args:
            account_id: 账户 ID。

        Returns:
            ``stage`` 等白名单字段；成功但尚未保存完成时附 ``saved=False``。

        Raises:
            SessionNotFound: 无进行中的会话。
        """
        entry = self.get(account_id)
        if entry is None:
            raise SessionNotFound("无登录会话")
        # 同一次轮询只读取一次插件状态，避免两次调用之间发生阶段变化。
        raw = entry.raw_status()
        state = entry.public_state(raw)
        stage = state.get("stage")

        if stage == "failed":
            # 失败是终态：不保存任何东西，直接释放会话
            self.discard(account_id)
            _close_quietly(entry)
            return state
        if stage != "success":
            return state

        cookies = raw.get("cookies") or []
        saved, error = self._ensure_saved(entry, cookies)
        state["saved"] = saved
        if saved:
            self.discard(account_id)
            _close_quietly(entry)
        else:
            state["error"] = redact(error)
            # 保存尝试耗尽后会话已被移除：不再返回 success 阶段误导前端。
            if self.get(account_id) is None:
                state["stage"] = "failed"
        return state

    def _ensure_saved(self, entry: LoginSessionEntry, cookies: list) -> tuple[bool, str | None]:
        """至多一次地保存 Cookie；返回 ``(是否已保存, 错误文案)``。"""
        account_id = entry.account_id
        with self._lock:
            if account_id in self._saved:
                return True, None
            if self._entries.get(account_id) is not entry:
                return False, "登录会话已取消或被新会话替代"
            if account_id in self._saving:
                # 另一个轮询正在写库：不重复写，让前端稍后再轮询
                return False, "正在保存登录凭证，请稍候…"
            entry.save_attempts += 1
            attempts = entry.save_attempts
            self._saving.add(account_id)

        ok = False
        error: str | None
        try:
            if not cookies:
                error = "登录成功但未获取到凭证，请重新登录"
            else:
                error = None
                try:
                    ok = save_login_cookies(account_id, cookies)
                except CredentialsUnreadable:
                    # 失败关闭：旧密文保持原样，提示用户处理密钥问题
                    logger.error("账户 %s 的既有凭证无法解密，拒绝覆盖", account_id)
                    error = "已保存的凭证无法解密，登录结果未写入。请检查密钥或重新配置账户"
                except Exception as exc:  # noqa: BLE001
                    # 原始 DB 异常可能包含敏感数据，只记录异常类型并允许下一次轮询重试。
                    logger.error("账户 %s 保存 Cookie 失败 type=%s", account_id, type(exc).__name__)
                    error = "保存登录凭证失败，请稍后重试"
                if not ok and error is None:
                    error = "未能找到账户，登录凭证保存失败"
        finally:
            with self._lock:
                self._saving.discard(account_id)

        if ok:
            with self._lock:
                self._saved.add(account_id)
            return True, None

        if attempts >= MAX_SAVE_ATTEMPTS:
            # 重试用尽：释放会话并明确失败，避免前端无限轮询
            logger.warning("账户 %s 保存登录凭证连续失败 %s 次", account_id, attempts)
            self.discard(account_id)
            _close_quietly(entry)
            return False, error or "登录凭证保存失败，请重新登录"
        return False, error


def _close_quietly(entry: LoginSessionEntry) -> None:
    """关闭会话；异常仅记录日志。"""
    try:
        entry.session.close()
    except Exception:  # noqa: BLE001
        logger.warning("关闭登录会话失败（账户 %s）", entry.account_id)


login_sessions = LoginSessionRegistry()
