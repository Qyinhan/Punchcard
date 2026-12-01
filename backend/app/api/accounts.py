"""账户管理 API 路由：账户的增删改查、手动签到与交互式登录会话。

本模块只做 HTTP 层的事（校验、鉴权后的调用、序列化）：
- 登录会话的生命周期与 Cookie 落库在 :mod:`app.services.login_sessions`；
- 签到执行、调度与锁在 :mod:`app.core.scheduler`；
- 后台任务状态在 :mod:`app.core.jobs`。
"""
import hashlib
import json
import logging
import re

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.auth import SESSION_COOKIE
from app.core.database import get_db, session_scope
from app.core.jobs import JobCapacityError, JobConflict, account_guard, start_job
from app.core.scheduler import is_account_running, run_checkin_job
from app.core.errors import redact
from app.core.security import encrypt_json
from app.models import Account
from app.plugins.registry import registry
from app.schemas.account import AccountCreate, AccountOut, AccountUpdate
from app.services.credentials import CredentialsUnreadable, read_credentials, require_credentials
from app.services.friends import normalize_friends, normalize_id_targets
from app.services.login_sessions import SessionConflict, SessionNotFound, SessionRateLimit, login_sessions

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/accounts", tags=["accounts"])


def _execution_block_reason(platform: str) -> str | None:
    """平台不可执行时返回可展示的原因；可执行时返回 None。

    四种状态必须区分清楚：插件缺失、插件加载失败、插件被停用、正常。
    只有 ``ok`` 才允许创建账户、登录与执行任务（fail closed）。
    """
    state = registry.availability(platform)
    if state == "ok":
        return None
    if state == "missing":
        return "该平台插件缺失或未加载，已停止调度；安装兼容插件后可恢复"
    if state == "error":
        return "该平台插件加载失败，已停止调度；请修复插件后重新扫描"
    return "该平台插件已停用"


def _get_account_or_404(db: Session, account_id: int) -> Account:
    """按 ID 取账户，不存在时抛出 404。"""
    acc = db.get(Account, account_id)
    if acc is None:
        raise HTTPException(404, "账户不存在")
    return acc


def _to_out(acc: Account) -> AccountOut:
    """把 ORM 账户转换为响应体，仅回显非敏感凭证字段。

    解密失败时不报错也不清空：``credentials_decryptable=False`` 让前端明确
    提示「已保存但无法解密」，用户不会以为凭证从未配置过。
    """
    creds, decryptable = read_credentials(acc.credentials)
    safe: dict = {}
    if decryptable:
        try:
            plugin = registry.get(acc.platform)
            non_secret = {
                f.key
                for f in plugin.credential_fields
                if not f.sensitive
                and f.type != "password"
                and f.key.lower() not in {
                    "token", "access_token", "refresh_token", "sessdata", "cookies",
                    "password", "api_key", "secret", "bili_jct", "cookie_header", "refresh_pending",
                }
            }
            safe = {k: v for k, v in creds.items() if k in non_secret}
        except ValueError:
            # 插件未加载时无法判断字段敏感性：一律不回显
            safe = {}
    # 「有凭证」指确实存有内容，而不是存了密文：新建账户时提交空凭证也会加密出
    # 非空密文，若按密文判断会让界面把「未配置」显示成「已保存」。
    # 密文无法解密时只能以密文是否存在为准（内容不可知）。
    has_credentials = bool(creds) if decryptable else bool(acc.credentials)
    try:
        extra = json.loads(acc.extra_config or "{}")
        if not isinstance(extra, dict):
            extra = {}
    except (TypeError, ValueError):
        # 旧数据或某插件写入了非法 JSON 时不能拖垮整个账户列表。
        logger.warning("账户配置解析失败 account_id=%s", acc.id)
        extra = {}
    # 老库中的任意好友对象不能未经白名单进入响应；仅清理展示，不改变原数据。
    if "friends" in extra:
        try:
            extra["friends"] = normalize_friends(extra["friends"])
        except ValueError:
            extra["friends"] = []
    return AccountOut(
        id=acc.id,
        platform=acc.platform,
        platform_name=registry.name_of(acc.platform),
        plugin_state=registry.availability(acc.platform),
        plugin_error=registry.load_failure(acc.platform),
        name=acc.name,
        enabled=acc.enabled,
        schedule_time=acc.schedule_time,
        has_credentials=has_credentials,
        credential_keys=list(safe.keys()),
        credentials=safe,
        credentials_decryptable=decryptable,
        extra_config=extra,
        last_checkin_at=acc.last_checkin_at,
        created_at=acc.created_at,
    )


@router.get("", response_model=list[AccountOut])
def list_accounts(db: Session = Depends(get_db)) -> list[AccountOut]:
    """列出全部账户（按创建时间升序）。"""
    accounts = db.execute(select(Account).order_by(Account.created_at)).scalars().all()
    return [_to_out(a) for a in accounts]


@router.post("", response_model=AccountOut, status_code=201)
def create_account(data: AccountCreate, db: Session = Depends(get_db)) -> AccountOut:
    """创建新账户：校验平台注册与凭证，并加密存储。"""
    if not registry.has(data.platform):
        raise HTTPException(400, f"未注册的平台: {data.platform}")
    blocked = _execution_block_reason(data.platform)
    if blocked is not None:
        raise HTTPException(400, blocked)
    plugin = registry.get_enabled(data.platform)
    if plugin is None:
        raise HTTPException(409, "该平台插件当前不可用")
    try:
        credentials = dict(data.credentials)
        hook = getattr(plugin, "merge_manual_credentials", None)
        if callable(hook):
            credentials = hook({}, credentials)
            if not isinstance(credentials, dict):
                raise ValueError("凭证格式无效")
        plugin.validate(credentials)
    except ValueError as exc:
        raise HTTPException(422, redact(exc))
    schedule_time = data.schedule_time or plugin.default_schedule_time
    # 统一校验最终写入的调度时间格式（插件 default_schedule_time 可能格式有误）
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", schedule_time):
        raise HTTPException(400, f"无效的调度时间格式（需为 HH:MM）: {schedule_time!r}")
    # 插件声明的配置字段：先铺默认值再校验，非法值直接拒绝
    extra_config = plugin.config_defaults()
    try:
        extra_config = _merge_extra_config(plugin, extra_config, data.extra_config or {})
        extra_config.update(plugin.validate_config(extra_config))
    except ValueError as exc:
        raise HTTPException(422, redact(exc))
    # 插件扩展：规划实际执行时间（如在 extra 中记录 next_schedule_time 防风控）
    try:
        extra_config = plugin.on_schedule_time_set(schedule_time, extra_config)
        if not isinstance(extra_config, dict):
            raise ValueError("invalid extra_config")
        extra_json = json.dumps(extra_config, ensure_ascii=False, allow_nan=False)
    except Exception as exc:
        logger.error("插件规划执行时间失败 platform=%s type=%s", data.platform, type(exc).__name__)
        raise HTTPException(500, "插件规划执行时间失败，请联系插件维护者")
    acc = Account(
        platform=data.platform,
        name=data.name,
        credentials=encrypt_json(credentials),
        extra_config=extra_json,
        enabled=data.enabled,
        schedule_time=schedule_time,
    )
    db.add(acc)
    db.commit()
    db.refresh(acc)
    return _to_out(acc)


@router.get("/{account_id}", response_model=AccountOut)
def get_account(account_id: int, db: Session = Depends(get_db)) -> AccountOut:
    """获取单个账户详情。"""
    return _to_out(_get_account_or_404(db, account_id))


def _read_extra(raw: str | None) -> dict:
    try:
        config = json.loads(raw or "{}")
        if not isinstance(config, dict):
            raise ValueError
        return config
    except (TypeError, ValueError):
        raise HTTPException(409, "已保存的账户配置格式异常，请先修复配置") from None


def _merge_extra_config(plugin, current: dict, updates: dict) -> dict:
    """ID 好友名单及目标版本标记只能由服务端维护；明确提交 targets 才产生新选择。"""
    result = {**current, **updates}
    if not plugin.friends_use_ids:
        return result
    for key in ("friends", "targets_kind"):
        if key in updates:
            raise ValueError("好友名单与目标类型只能通过同步和勾选更新")
    if "targets" in updates:
        result["targets"] = normalize_id_targets(updates["targets"], current.get("friends"))
        result["targets_kind"] = "id"
    return result


@router.put("/{account_id}", response_model=AccountOut)
def update_account(
    account_id: int, data: AccountUpdate, db: Session = Depends(get_db)
) -> AccountOut:
    """按字段合并更新，写入前核对原始快照，防止并发覆盖凭证和配置。"""
    with account_guard(account_id):
        return _update_account(account_id, data, db)


def _update_account(account_id: int, data: AccountUpdate, db: Session) -> AccountOut:
    acc = _get_account_or_404(db, account_id)
    try:
        plugin = registry.get(acc.platform)
    except ValueError:
        plugin = None
    platform_related = (
        data.credentials is not None
        or data.extra_config is not None
        or data.schedule_time is not None
    )
    if platform_related and registry.availability(acc.platform) in ("missing", "error"):
        raise HTTPException(
            409, "该平台插件当前不可用（缺失或加载失败），平台相关配置暂时无法修改；"
            "账户、凭证与历史记录均已保留",
        )
    old_credentials, old_extra, old_schedule = acc.credentials, acc.extra_config, acc.schedule_time
    conditions = [Account.id == account_id]
    changes = {}
    if data.name is not None:
        changes["name"] = data.name
    if data.credentials is not None:
        if plugin is None:
            raise HTTPException(409, "该平台插件当前不可用，无法修改凭证")
        try:
            base = {} if data.replace_credentials else require_credentials(old_credentials)
        except CredentialsUnreadable:
            raise HTTPException(
                409, "已保存的凭证无法用当前密钥解密，为避免覆盖原始数据已拒绝本次修改。"
                "请检查密钥，或明确选择整体覆盖凭证。",
            ) from None
        merged = {**base, **data.credentials}
        try:
            hook = getattr(plugin, "merge_manual_credentials", None)
            if callable(hook):
                merged = hook(dict(base), dict(data.credentials))
                if not isinstance(merged, dict):
                    raise ValueError("凭证更新结果格式无效")
            plugin.validate(merged)
        except ValueError as exc:
            raise HTTPException(422, redact(exc)) from None
        if data.replace_credentials or merged != base:
            conditions.append(Account.credentials == old_credentials)
            changes["credentials"] = encrypt_json(merged)
    if data.extra_config is not None or data.schedule_time is not None:
        if plugin is None:
            raise HTTPException(409, "该平台插件当前不可用，无法修改配置")
        current_extra = _read_extra(old_extra)
        if data.extra_config is not None:
            try:
                current_extra = _merge_extra_config(plugin, current_extra, data.extra_config)
                current_extra.update(plugin.validate_config(current_extra))
            except ValueError as exc:
                raise HTTPException(422, redact(exc)) from None
        if data.schedule_time is not None:
            changes["schedule_time"] = data.schedule_time
            try:
                current_extra = plugin.on_schedule_time_set(data.schedule_time, current_extra)
                if not isinstance(current_extra, dict):
                    raise ValueError("invalid extra_config")
            except Exception as exc:
                logger.error("插件规划执行时间失败 platform=%s type=%s", acc.platform, type(exc).__name__)
                raise HTTPException(500, "插件规划执行时间失败，请联系插件维护者") from None
            conditions.append(Account.schedule_time == old_schedule)
        conditions.append(Account.extra_config == old_extra)
        try:
            changes["extra_config"] = json.dumps(current_extra, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError):
            raise HTTPException(422, "账户配置不是有效 JSON") from None
    if data.enabled is not None:
        changes["enabled"] = data.enabled
    if changes:
        # 不保留 ORM 的旧事务快照；CAS 用于协调调度器、好友同步及登录落库写入。
        db.rollback()
        result = db.execute(update(Account).where(*conditions).values(**changes))
        if result.rowcount != 1:
            db.rollback()
            raise HTTPException(409, "账户配置已在其他操作中修改，请刷新后重试")
        db.commit()
    db.refresh(acc)
    return _to_out(acc)


@router.delete("/{account_id}", status_code=204)
def delete_account(account_id: int, db: Session = Depends(get_db)) -> None:
    """账号删除与任务入队互斥；历史日志不随账户删除。"""
    from app.core.scheduler import release_account_resources

    with account_guard(account_id):
        acc = _get_account_or_404(db, account_id)
        if is_account_running(account_id, db):
            raise HTTPException(409, "该账户正在执行任务，请等待本次执行结束后再删除")
        if login_sessions.is_active(account_id):
            raise HTTPException(409, "该账户正在登录，请先完成或取消登录")
        db.delete(acc)
        db.commit()
        release_account_resources(account_id)


@router.post("/{account_id}/checkin", status_code=202)
def trigger_checkin(account_id: int, db: Session = Depends(get_db)) -> dict:
    """手动签到与自动任务、账号删除共用互斥边界。"""
    with account_guard(account_id):
        acc = _get_account_or_404(db, account_id)
        blocked = _execution_block_reason(acc.platform)
        if blocked is not None:
            raise HTTPException(400, f"{blocked}，无法执行签到")
        if is_account_running(account_id, db) or login_sessions.is_active(account_id):
            raise HTTPException(409, "该账户正在执行任务或登录，请稍后再试")
        try:
            job_id = start_job("checkin", account_id, run_checkin_job, account_id, "manual")
        except JobConflict as exc:
            raise HTTPException(409, str(exc)) from None
        except JobCapacityError as exc:
            raise HTTPException(503, str(exc)) from None
    return {"job_id": job_id, "status": "queued"}


# ---------------- 交互式登录 ----------------

def _login_owner(request: Request) -> str:
    """不同管理员会话之间不能读取或取消彼此的交互登录。"""
    return hashlib.sha256(request.cookies.get(SESSION_COOKIE, "").encode()).hexdigest()


def _start_login_session(
    account_id: int, db: Session, owner: str, mode: str, phone: str = "",
    replace_existing: bool = True,
):
    with account_guard(account_id):
        acc = _get_account_or_404(db, account_id)
        blocked = _execution_block_reason(acc.platform)
        if blocked is not None:
            raise HTTPException(400, f"{blocked}，无法登录")
        plugin = registry.get_enabled(acc.platform)
        if plugin is None:
            raise HTTPException(409, "该平台插件当前不可用")
        if not plugin.login_supported or mode not in plugin.effective_login_modes():
            raise HTTPException(400, "该平台不支持此登录方式")
        if is_account_running(account_id, db):
            raise HTTPException(409, "该账户已有任务进行中，请稍后再登录")
        session = None
        try:
            # 多模式插件接收 mode，避免迫使旧插件改写单模式工厂。
            session = (
                plugin.create_login_session(account_id, mode=mode)
                if plugin.login_modes else plugin.create_login_session(account_id)
            )

            def begin() -> None:
                session.start()
                if mode == "qr":
                    session.show_qr()
                else:
                    session.send_code(phone)

            return login_sessions.start(
                account_id, session, owner=owner,
                credential_snapshot=acc.credentials,
                merge_credentials=getattr(plugin, "merge_login_credentials", None),
                begin=begin, replace_existing=replace_existing, mode=mode,
            )
        except (SessionConflict, SessionRateLimit) as exc:
            if session is not None:
                try:
                    session.close()
                except Exception:
                    logger.warning("关闭未注册的登录资源失败 account_id=%s", account_id)
            status = 429 if isinstance(exc, SessionRateLimit) else 409
            raise HTTPException(status, str(exc)) from None
        except Exception as exc:
            # start() 在发生异常时已关闭并保留未结束的会话名额。
            logger.error("启动登录失败 account_id=%s type=%s", account_id, type(exc).__name__)
            raise HTTPException(502, "启动登录失败，请稍后重试") from None


@router.post("/{account_id}/login")
def start_login(
    account_id: int,
    request: Request,
    payload: dict = Body(default={}),
    db: Session = Depends(get_db),
    replace_existing: bool = True,
) -> dict:
    """启动短信登录，返回本代会话 ID。"""
    phone = str((payload or {}).get("phone", "")).strip()
    if not re.fullmatch(r"[0-9]{5,20}", phone):
        raise HTTPException(400, "请填写有效的登录手机号")
    entry = _start_login_session(
        account_id, db, _login_owner(request), "geetest_sms", phone, replace_existing
    )
    return {"ok": True, "stage": "initializing", "session_id": entry.session_id}


@router.post("/{account_id}/login/qr")
def start_qr_login(
    account_id: int, request: Request, db: Session = Depends(get_db),
    replace_existing: bool = True,
) -> dict:
    entry = _start_login_session(
        account_id, db, _login_owner(request), "qr", replace_existing=replace_existing
    )
    return {"ok": True, "stage": "initializing", "session_id": entry.session_id}


@router.get("/{account_id}/login")
def login_status(account_id: int, request: Request, session_id: str | None = None) -> dict:
    """成功时先落库，再返回 saved=True；旧会话不能影响新的登录。"""
    try:
        with account_guard(account_id):
            return login_sessions.status(account_id, _login_owner(request), session_id)
    except SessionNotFound:
        raise HTTPException(404, "无登录会话") from None


def _submit_login(account_id: int, request: Request, command: str, payload: dict, session_id: str | None):
    try:
        login_sessions.submit(account_id, command, payload, _login_owner(request), session_id)
    except SessionNotFound:
        raise HTTPException(404, "无登录会话") from None
    except SessionConflict as exc:
        raise HTTPException(409, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(400, redact(exc)) from None
    except Exception as exc:
        logger.error("提交登录操作失败 account_id=%s type=%s", account_id, type(exc).__name__)
        raise HTTPException(502, "提交登录操作失败，请重试") from None
    return {"ok": True, "stage": "initializing"}


@router.post("/{account_id}/login/captcha")
def solve_captcha(account_id: int, request: Request, payload: dict = Body(default={})) -> dict:
    allowed = ("validate", "seccode", "challenge", "token")
    fields = {key: payload.get(key, "") for key in allowed}
    if any(not isinstance(value, str) or len(value) > 4096 for value in fields.values()):
        raise HTTPException(400, "人机验证参数格式无效")
    if not fields["validate"] or not fields["seccode"] or not fields["challenge"]:
        raise HTTPException(400, "缺少人机验证参数")
    return _submit_login(account_id, request, "captcha", fields, payload.get("session_id"))


@router.post("/{account_id}/login/code")
def submit_code(account_id: int, request: Request, payload: dict = Body(default={})) -> dict:
    code = str((payload or {}).get("code", "")).strip()
    if not re.fullmatch(r"[0-9]{4,12}", code):
        raise HTTPException(400, "请输入有效的验证码")
    return _submit_login(account_id, request, "code", {"code": code}, payload.get("session_id"))


@router.delete("/{account_id}/login")
def cancel_login(account_id: int, request: Request, session_id: str | None = None) -> dict:
    if not login_sessions.close(account_id, _login_owner(request), session_id):
        raise HTTPException(404, "无登录会话")
    return {"ok": True}


# ---------------- 好友同步 ----------------

@router.post("/{account_id}/sync-friends")
def start_sync_friends(account_id: int, db: Session = Depends(get_db)) -> dict:
    """同步好友与签到共用后台任务并发限制。"""
    with account_guard(account_id):
        acc = _get_account_or_404(db, account_id)
        blocked = _execution_block_reason(acc.platform)
        if blocked is not None:
            raise HTTPException(400, f"{blocked}，无法同步好友")
        plugin = registry.get_enabled(acc.platform)
        if plugin is None or not plugin.friends_supported:
            raise HTTPException(400, "该平台不支持同步好友")
        if is_account_running(account_id, db) or login_sessions.is_active(account_id):
            raise HTTPException(409, "该账户已有任务进行中，请稍后再试")
        try:
            job_id = start_job("sync_friends", account_id, _run_sync_job, account_id)
        except JobConflict as exc:
            raise HTTPException(409, str(exc)) from None
        except JobCapacityError as exc:
            raise HTTPException(503, str(exc)) from None
    return {"job_id": job_id}


def _run_sync_job(account_id: int) -> dict:
    """执行前核验插件和账户，外部调用不持有数据库或账号守卫。"""
    with session_scope() as db:
        acc = db.get(Account, account_id)
        if acc is None:
            raise RuntimeError("账户不存在")
        platform, raw = acc.platform, acc.credentials
        # 停用账户仍允许管理员读取好友用于重新配置；停用插件禁止执行。
        creds = require_credentials(raw)
    plugin = registry.get_enabled(platform)
    if plugin is None or not plugin.friends_supported:
        raise RuntimeError("该平台当前不可用，无法同步好友")
    friends = normalize_friends(plugin.list_friends(creds), require_ids=plugin.friends_use_ids)
    # 用户此时可能修改了目标好友、时间或其它配置。只合并 friends，并校验凭证未变。
    with account_guard(account_id):
        for _ in range(3):
            with session_scope() as db:
                acc = db.get(Account, account_id)
                if acc is None or acc.platform != platform or acc.credentials != raw:
                    raise RuntimeError("账户或凭证已修改，请重新同步好友")
                if registry.get_enabled(platform) is not plugin:
                    raise RuntimeError("平台状态已变化，请重新同步好友")
                previous = acc.extra_config
                extra = _read_extra(previous)
                old_friends = extra.get("friends")
                old_has_ids = isinstance(old_friends, list) and all(
                    isinstance(friend, dict) for friend in old_friends
                )
                if plugin.friends_use_ids and (
                    extra.get("targets_kind") != "id" or (extra.get("targets") and not old_has_ids)
                ):
                    # 旧昵称仍原样保留。即使它碰巧等于一个会话 ID，也必须显式重选。
                    extra["targets_kind"] = "legacy"
                extra["friends"] = friends
                db.rollback()
                result = db.execute(update(Account).where(
                    Account.id == account_id, Account.credentials == raw,
                    Account.extra_config == previous,
                ).values(extra_config=json.dumps(extra, ensure_ascii=False, allow_nan=False)))
                if result.rowcount == 1:
                    result_payload = {"friends": friends}
                    if plugin.friends_use_ids:
                        result_payload["targets_kind"] = extra["targets_kind"]
                    return result_payload
        raise RuntimeError("同步期间账户配置已变化，请重新同步")
