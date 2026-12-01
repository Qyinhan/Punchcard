"""后台鉴权：初始化、登录、登出、密码修改。"""
import logging
import os
import threading

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.auth import (
    AuthBusy, DUMMY_HASH, PasswordChanged, SESSION_COOKIE, clear_session_cookie,
    client_ip, create_session, get_user_from_token, hash_token, hash_password,
    login_attempt, password_work, request_scheme, set_session_cookie, verify_password,
)
from app.core.database import engine, get_db
from app.models.user import Session as SessionModel
from app.models.user import User

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/auth", tags=["auth"])


class SetupIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=8, max_length=128)


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class ChangePasswordIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


def _cookie_secure(request: Request) -> bool:
    return request_scheme(request) == "https" or os.getenv("PUNCHCARD_COOKIE_SECURE") == "1"


def _users_count(db: Session) -> int:
    return db.execute(select(func.count()).select_from(User)).scalar_one()


def _require_user(request: Request):
    user = getattr(request.state, "user", None) or get_user_from_token(request.cookies.get(SESSION_COOKIE))
    if user is None:
        raise HTTPException(401, "未登录或登录已过期")
    return user


def _busy() -> HTTPException:
    return HTTPException(429, "尝试次数过多或服务繁忙，请稍后再试", headers={"Retry-After": "10"})


def _close_login_owners(token_hashes: list[str]) -> None:
    from app.services.login_sessions import login_sessions

    for token_hash in token_hashes:
        try:
            login_sessions.close_owner(token_hash)
        except Exception:
            # 会话已经撤销；浏览器释放失败由周期清理继续处理。
            logger.exception("注销后清理交互登录会话失败")


def _all_session_hashes(db: Session, user_id: int) -> list[str]:
    return list(db.execute(select(SessionModel.token_hash).where(
        SessionModel.user_id == user_id
    )).scalars())


_setup_lock = threading.Lock()


@router.get("/setup-state")
def setup_state(db: Session = Depends(get_db)):
    return {"setup_required": _users_count(db) == 0}


@router.post("/setup")
def setup(data: SetupIn, request: Request, db: Session = Depends(get_db)):
    """首次创建管理员。先廉价检查，避免公开接口重复计算 Scrypt。"""
    username = data.username.strip()
    if not username or any(ord(c) < 32 or ord(c) == 127 for c in username):
        raise HTTPException(400, "用户名不能为空或含控制字符")

    with _setup_lock:
        if _users_count(db) > 0:
            raise HTTPException(403, "系统已初始化，无法重复创建管理员")
        db.rollback()
        try:
            with password_work():
                password_hash = hash_password(data.password)
        except AuthBusy:
            raise _busy() from None
        # 哈希完成后再获取写锁，并重新检查，避免多个进程并发初始化。
        if engine.dialect.name == "sqlite":
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        if _users_count(db) > 0:
            db.rollback()
            raise HTTPException(403, "系统已初始化，无法重复创建管理员")
        user = User(username=username, password_hash=password_hash)
        db.add(user)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(403, "系统已初始化，无法重复创建管理员") from None
        user_id = user.id
    token = create_session(db, user_id, expected_hash=password_hash)
    logger.info("已创建管理员账户 id=%s", user_id)
    response = Response()
    set_session_cookie(response, token, _cookie_secure(request))
    return response


@router.post("/login")
def login(data: LoginIn, request: Request, db: Session = Depends(get_db)):
    username = data.username.strip()
    ip = client_ip(request)
    try:
        with login_attempt(username, ip) as attempt:
            user = db.execute(select(User).where(User.username == username)).scalar_one_or_none()
            user_id = user.id if user else None
            stored = user.password_hash if user else DUMMY_HASH
            db.rollback()
            verified = verify_password(data.password, stored)
            if user_id is None or not verified:
                logger.warning("后台登录失败 ip=%s", ip)
                raise HTTPException(401, "用户名或密码错误")
            token = create_session(db, user_id, expected_hash=stored)
            attempt.success = True
    except AuthBusy:
        raise _busy() from None
    except PasswordChanged:
        raise HTTPException(401, "用户名或密码错误") from None

    logger.info("后台登录成功 id=%s ip=%s", user_id, ip)
    response = Response()
    set_session_cookie(response, token, _cookie_secure(request))
    return response


@router.post("/logout")
def logout(request: Request, db: Session = Depends(get_db)):
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        owner = hash_token(token)
        db.execute(delete(SessionModel).where(SessionModel.token_hash == owner))
        db.commit()
        _close_login_owners([owner])
    response = Response()
    clear_session_cookie(response, _cookie_secure(request))
    return response


@router.post("/logout-all")
def logout_all(request: Request, db: Session = Depends(get_db)):
    """立即吊销管理员所有现有会话。"""
    user = _require_user(request)
    if engine.dialect.name == "sqlite":
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
    owners = _all_session_hashes(db, user.id)
    db.execute(delete(SessionModel).where(SessionModel.user_id == user.id))
    db.commit()
    _close_login_owners(owners)
    response = Response()
    clear_session_cookie(response, _cookie_secure(request))
    return response


@router.post("/password")
def change_password(data: ChangePasswordIn, request: Request, db: Session = Depends(get_db)):
    """校验旧密码后原子更新并吊销所有旧会话，要求重新登录。"""
    user = _require_user(request)
    if data.current_password == data.new_password:
        raise HTTPException(400, "新密码不能与当前密码相同")
    try:
        with login_attempt(user.username, client_ip(request)) as attempt:
            if not verify_password(data.current_password, user.password_hash):
                raise HTTPException(400, "当前密码错误")
            attempt.success = True
            new_hash = hash_password(data.new_password)
            changed = db.execute(
                update(User).where(User.id == user.id, User.password_hash == user.password_hash)
                .values(password_hash=new_hash)
            )
            if changed.rowcount != 1:
                db.rollback()
                raise HTTPException(409, "密码已被修改，请重新登录")
            owners = _all_session_hashes(db, user.id)
            db.execute(delete(SessionModel).where(SessionModel.user_id == user.id))
            db.commit()
    except AuthBusy:
        raise _busy() from None

    _close_login_owners(owners)
    response = Response()
    clear_session_cookie(response, _cookie_secure(request))
    return response


@router.get("/me")
def me(request: Request):
    user = _require_user(request)
    return {"username": user.username}
