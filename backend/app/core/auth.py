"""后台密码、会话令牌及限流。"""

import hashlib
import hmac
import ipaddress
import os
import secrets
import threading
import time
from collections import defaultdict, deque
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta

from fastapi import Request

from app.core.config import env_int, now
from app.core.database import SessionLocal

SESSION_COOKIE = "punchcard_session"
SESSION_MAX_AGE_SECONDS = max(1, min(30, env_int("PUNCHCARD_SESSION_DAYS", 7))) * 86400
MAX_SESSIONS = 10

_SCRYPT_N = 2**14
_SCRYPT_R = 8
_SCRYPT_P = 1

_LOGIN_USER_MAX = 5
_LOGIN_USER_WINDOW = 600
_LOGIN_IP_MAX = 20
_LOGIN_IP_WINDOW = 60

# 对不存在的用户同样执行一次 Scrypt，避免暴露用户名是否存在。
DUMMY_HASH = "scrypt$" + ("00" * 16) + "$" + ("00" * 32)


def hash_password(password: str) -> str:
    """用 Scrypt 对密码做加盐哈希。"""
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=32)
    return f"scrypt${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    """常量时间校验密码；格式异常一律返回 False。"""
    try:
        algo, salt_hex, hash_hex = stored.split("$")
        if algo != "scrypt":
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
        if len(salt) != 16 or len(expected) != 32:
            return False
        dk = hashlib.scrypt(
            password.encode(), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R,
            p=_SCRYPT_P, dklen=32,
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(dk, expected)


def new_session_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class PasswordChanged(RuntimeError):
    """密码已被另一操作修改，当前校验结果无效。"""


def expired_session_condition(Session):
    instant = now()
    return (
        (Session.expires_at <= instant)
        | (Session.created_at <= instant - timedelta(seconds=SESSION_MAX_AGE_SECONDS))
    )


def create_session(db, user_id: int, expected_hash: str | None = None) -> str:
    """签发会话并限制数量，与密码修改串行化。"""
    from app.models.user import Session, User

    db.rollback()
    if db.bind.dialect.name == "sqlite":
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
    user = db.get(User, user_id)
    if user is None or (expected_hash is not None and user.password_hash != expected_hash):
        db.rollback()
        raise PasswordChanged()

    db.query(Session).filter(
        Session.user_id == user_id, expired_session_condition(Session)
    ).delete(synchronize_session=False)

    old_sessions = (
        db.query(Session).filter(Session.user_id == user_id)
        .order_by(Session.created_at.desc(), Session.id.desc()).offset(MAX_SESSIONS - 1).all()
    )
    for old in old_sessions:
        db.delete(old)

    token = new_session_token()
    db.add(Session(
        token_hash=hash_token(token), user_id=user_id,
        expires_at=now() + timedelta(seconds=SESSION_MAX_AGE_SECONDS),
    ))
    db.commit()
    return token


def get_user_from_token(token: str | None):
    """按令牌查找用户；无效或过期返回 None。"""
    from app.models.user import Session, User

    if not token or len(token) != 43:
        return None
    with SessionLocal() as db:
        sess = db.query(Session).filter(Session.token_hash == hash_token(token)).first()
        if sess is None:
            return None
        instant = now()
        if (
            sess.expires_at <= instant
            or sess.created_at <= instant - timedelta(seconds=SESSION_MAX_AGE_SECONDS)
        ):
            return None
        return db.get(User, sess.user_id)


def cleanup_expired_sessions() -> None:
    """定期回收过期会话，不触碰有效会话。"""
    from app.models.user import Session

    with SessionLocal.begin() as db:
        db.query(Session).filter(expired_session_condition(Session)).delete(synchronize_session=False)


def set_session_cookie(response, token: str, secure: bool) -> None:
    response.set_cookie(
        SESSION_COOKIE, token, max_age=SESSION_MAX_AGE_SECONDS,
        httponly=True, samesite="lax", secure=secure, path="/",
    )


def clear_session_cookie(response, secure: bool = False) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/", httponly=True, samesite="lax", secure=secure)


_attempts_user: dict[str, deque[float]] = {}
_attempts_ip: dict[str, deque[float]] = {}
_pending_user: dict[str, int] = defaultdict(int)
_pending_ip: dict[str, int] = defaultdict(int)
_attempts_lock = threading.Lock()
# 4 GB 自托管服务器不应同时计算大量密码哈希。
_password_slots = threading.BoundedSemaphore(2)
_MAX_RATE_KEYS = 4096
_last_prune = 0.0


class AuthBusy(RuntimeError):
    """认证尝试过多，或服务器正在执行密码校验。"""


def _recent(d: dict[str, deque[float]], key: str, window: int, ts: float) -> int:
    times = d.get(key)
    if times is None:
        return 0
    while times and ts - times[0] >= window:
        times.popleft()
    if not times:
        d.pop(key, None)
        return 0
    return len(times)


def _prune(ts: float) -> None:
    global _last_prune
    if ts - _last_prune < 30:
        return
    for d, window in ((_attempts_user, _LOGIN_USER_WINDOW), (_attempts_ip, _LOGIN_IP_WINDOW)):
        for key in list(d):
            _recent(d, key, window, ts)
    _last_prune = ts


@dataclass
class LoginAttempt:
    success: bool = False


@contextmanager
def password_work():
    """为密码计算预留全局名额，不阻塞线程池。"""
    if not _password_slots.acquire(blocking=False):
        raise AuthBusy()
    try:
        yield
    finally:
        _password_slots.release()


@contextmanager
def login_attempt(username: str, ip: str):
    """原子预留用户名及 IP 限流名额，失败计入窗口，成功返还名额。"""
    username = username.casefold()
    ts = time.monotonic()
    with _attempts_lock:
        _prune(ts)
        if (
            _recent(_attempts_user, username, _LOGIN_USER_WINDOW, ts)
            + _pending_user.get(username, 0) >= _LOGIN_USER_MAX
            or _recent(_attempts_ip, ip, _LOGIN_IP_WINDOW, ts)
            + _pending_ip.get(ip, 0) >= _LOGIN_IP_MAX
            or (
                username not in _attempts_user and username not in _pending_user
                and len(_attempts_user) + len(_pending_user) >= _MAX_RATE_KEYS
            )
            or (
                ip not in _attempts_ip and ip not in _pending_ip
                and len(_attempts_ip) + len(_pending_ip) >= _MAX_RATE_KEYS
            )
        ):
            raise AuthBusy()
        _pending_user[username] += 1
        _pending_ip[ip] += 1
    attempt = LoginAttempt()
    try:
        with password_work():
            yield attempt
    except AuthBusy:
        # 容量不足不计入认证失败，否则容易误锁合法用户。
        attempt.success = True
        raise
    finally:
        with _attempts_lock:
            for pending, key in ((_pending_user, username), (_pending_ip, ip)):
                pending[key] -= 1
                if pending[key] == 0:
                    pending.pop(key)
            if not attempt.success:
                ts = time.monotonic()
                _attempts_user.setdefault(username, deque()).append(ts)
                _attempts_ip.setdefault(ip, deque()).append(ts)


def _trusted_peers() -> set[str]:
    peers = {"127.0.0.1", "::1"}
    peers.update(
        part.strip()
        for part in os.getenv("PUNCHCARD_TRUSTED_PROXY_IPS", "").split(",")
        if part.strip()
    )
    return peers


def request_scheme(request: Request) -> str:
    """只在可信直连代理提供明确协议时信任转发协议。"""
    peer = request.client.host if request.client else ""
    if os.getenv("PUNCHCARD_TRUSTED_PROXY") == "1" and peer in _trusted_peers():
        forwarded = request.headers.get("x-forwarded-proto", "").strip().lower()
        if forwarded in ("http", "https"):
            return forwarded
    return request.url.scheme


def client_ip(request: Request) -> str:
    """只在直连对端被信任时使用转发头，按从右到左剥离可信代理。"""
    peer = request.client.host if request.client else "unknown"
    allowed_peers = _trusted_peers()
    if os.getenv("PUNCHCARD_TRUSTED_PROXY") == "1" and peer in allowed_peers:
        chain = [part.strip() for part in request.headers.get("x-forwarded-for", "").split(",")]
        if len(chain) <= 16:
            for address in reversed(chain):
                try:
                    candidate = str(ipaddress.ip_address(address))
                except ValueError:
                    return peer
                if candidate not in allowed_peers:
                    return candidate
    return peer
