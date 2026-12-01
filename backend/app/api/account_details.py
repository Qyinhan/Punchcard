"""按需查询账号资料/关注列表，复用有界任务队列及同账号互斥。"""
import json

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.core.database import get_db, session_scope
from app.core.errors import KnownPublicError
from app.core.jobs import JobCapacityError, JobConflict, account_guard, start_job
from app.core.scheduler import is_account_running
from app.models import Account
from app.plugins.registry import registry
from app.services.account_details import normalize_followings, normalize_profile
from app.services.credentials import CredentialsUnreadable, require_credentials
from app.services.login_sessions import login_sessions

router = APIRouter(prefix="/api/accounts", tags=["accounts"])
_CAPABILITIES = {"profile": ("profile_supported", "get_profile"),
                 "followings": ("following_supported", "list_followings")}


def _method(platform: str, kind: str):
    plugin = registry.get_enabled(platform)
    if plugin is None:
        raise KnownPublicError("plugin_unavailable")
    flag, method = _CAPABILITIES[kind]
    callback = getattr(plugin, method, None)
    if getattr(plugin, flag, False) is not True or not callable(callback):
        raise KnownPublicError("unsupported")
    return callback


def _load_credentials(raw: str) -> dict:
    try:
        credentials = require_credentials(raw)
    except CredentialsUnreadable:
        raise KnownPublicError("credentials_unreadable") from None
    if not credentials:
        raise KnownPublicError("credentials_missing")
    return credentials


def _run_read_job(account_id: int, kind: str) -> dict:
    with session_scope() as db:
        account = db.get(Account, account_id)
        if account is None:
            raise KnownPublicError("account_changed")
        platform, raw, raw_extra = account.platform, account.credentials, account.extra_config
    # 外部网络访问绝不能持有数据库会话或事务。
    callback = _method(platform, kind)
    credentials = _load_credentials(raw)
    if kind == "profile":
        try:
            extra = json.loads(raw_extra or "{}")
            if not isinstance(extra, dict):
                raise ValueError
        except (ValueError, TypeError):
            raise KnownPublicError("account_config_invalid") from None
        value = callback(credentials, extra)
        normalize = normalize_profile
    else:
        value = callback(credentials)
        normalize = normalize_followings
    try:
        result = normalize(value)
    except ValueError:
        raise KnownPublicError("profile_response_invalid") from None
    # 读取期间账号凭证或配置变更，弃用旧查询结果；防止显示旧用户信息。
    with session_scope() as db:
        account = db.get(Account, account_id)
        if (account is None or account.platform != platform or account.credentials != raw
                or (kind == "profile" and account.extra_config != raw_extra)):
            raise KnownPublicError("account_changed")
    return result


def _queue(account_id: int, kind: str, db: Session) -> dict:
    with account_guard(account_id):
        account = db.get(Account, account_id)
        if account is None:
            raise HTTPException(404, "账户不存在")
        try:
            _method(account.platform, kind)
            _load_credentials(account.credentials)
        except KnownPublicError as exc:
            raise HTTPException(409, exc.message) from None
        if is_account_running(account_id, db) or login_sessions.is_active(account_id):
            raise HTTPException(409, "该账户正在执行任务或登录，请稍后再试")
        try:
            job_id = start_job(kind, account_id, _run_read_job, account_id, kind)
        except JobConflict as exc:
            raise HTTPException(409, str(exc)) from None
        except JobCapacityError as exc:
            raise HTTPException(503, str(exc)) from None
    return {"job_id": job_id}


@router.post("/{account_id}/profile", status_code=202)
def profile(account_id: int, db: Session = Depends(get_db)) -> dict:
    return _queue(account_id, "profile", db)


@router.post("/{account_id}/followings", status_code=202)
def followings(account_id: int, db: Session = Depends(get_db)) -> dict:
    return _queue(account_id, "followings", db)
