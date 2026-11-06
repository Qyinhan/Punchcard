"""账户管理 API 路由：账户的增删改查、手动签到与交互式登录会话。

本模块只做 HTTP 层的事（校验、鉴权后的调用、序列化）：
- 登录会话的生命周期与 Cookie 落库在 :mod:`app.services.login_sessions`；
- 签到执行、调度与锁在 :mod:`app.core.scheduler`；
- 后台任务状态在 :mod:`app.core.jobs`。
"""
import json
import logging
import re

from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.jobs import JobCapacityError, JobConflict, start_job
from app.core.scheduler import is_account_running, run_checkin_job
from app.core.security import encrypt_json
from app.models import Account
from app.plugins.registry import registry
from app.schemas.account import AccountCreate, AccountOut, AccountUpdate
from app.services.credentials import CredentialsUnreadable, read_credentials, require_credentials
from app.services.login_sessions import SessionConflict, SessionNotFound, login_sessions

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/accounts", tags=["accounts"])


def _get_plugin(platform: str):
    """取插件；平台未注册（如插件依赖缺失被跳过）时返回 400 而非 500。"""
    try:
        return registry.get(platform)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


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
                    "password", "api_key", "secret", "bili_jct",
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
    plugin = registry.get(data.platform)
    try:
        plugin.validate(data.credentials)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    schedule_time = data.schedule_time or plugin.default_schedule_time
    # 统一校验最终写入的调度时间格式（插件 default_schedule_time 可能格式有误）
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", schedule_time):
        raise HTTPException(400, f"无效的调度时间格式（需为 HH:MM）: {schedule_time!r}")
    # 插件声明的配置字段：先铺默认值再校验，非法值直接拒绝
    extra_config = {**plugin.config_defaults(), **dict(data.extra_config or {})}
    try:
        extra_config.update(plugin.validate_config(extra_config))
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    # 插件扩展：规划实际执行时间（如在 extra 中记录 next_schedule_time 防风控）
    try:
        extra_config = plugin.on_schedule_time_set(schedule_time, extra_config)
    except Exception:  # noqa: BLE001  插件异常不把堆栈透给前端
        logger.exception("插件规划执行时间失败 platform=%s", data.platform)
        raise HTTPException(500, "插件规划执行时间失败，请联系插件维护者")
    acc = Account(
        platform=data.platform,
        name=data.name,
        credentials=encrypt_json(data.credentials),
        extra_config=json.dumps(extra_config, ensure_ascii=False),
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


@router.put("/{account_id}", response_model=AccountOut)
def update_account(
    account_id: int, data: AccountUpdate, db: Session = Depends(get_db)
) -> AccountOut:
    """部分更新账户：凭证采用合并语义，避免部分更新时丢失其它字段。

    若既有密文无法解密，默认拒绝写入（旧密文原样保留），只有调用方显式传
    ``replace_credentials=true`` 才整体覆盖——这样「解密失败」不会被当成
    「凭证为空」而静默清空用户已保存的 Cookie。

    插件缺失或加载失败时，账户本身（名称、启停）仍可修改，但依赖插件元数据的
    凭证 / 计划时间 / 配置一律拒绝写入：此时无法校验，写入可能破坏原有配置。
    """
    acc = _get_account_or_404(db, account_id)
    plugin = registry.get(acc.platform) if registry.has(acc.platform) else None
    platform_related = (
        data.credentials is not None
        or data.extra_config is not None
        or data.schedule_time is not None
    )
    if platform_related and registry.availability(acc.platform) in ("missing", "error"):
        raise HTTPException(
            409,
            "该平台插件当前不可用（缺失或加载失败），平台相关配置暂时无法修改；"
            "账户、凭证与历史记录均已保留",
        )
    if data.name is not None:
        acc.name = data.name
    if data.credentials is not None:
        if plugin is None:  # 理论上不会发生：上面的平台状态守卫已拦截
            raise HTTPException(409, "该平台插件当前不可用，无法修改凭证")
        try:
            base = {} if data.replace_credentials else require_credentials(acc.credentials)
        except CredentialsUnreadable:
            raise HTTPException(
                409,
                "已保存的凭证无法用当前密钥解密，为避免覆盖原始数据已拒绝本次修改。"
                "请检查密钥，或明确选择整体覆盖凭证。",
            )
        merged = dict(data.credentials)
        if not data.replace_credentials:
            merged = {**base, **data.credentials}
        try:
            plugin.validate(merged)
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        acc.credentials = encrypt_json(merged)
    if data.extra_config is not None:
        if plugin is None:
            raise HTTPException(409, "该平台插件当前不可用，无法修改配置")
        current_extra = json.loads(acc.extra_config or "{}")
        merged_extra = {**current_extra, **data.extra_config}
        try:
            merged_extra.update(plugin.validate_config(merged_extra))
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        acc.extra_config = json.dumps(merged_extra, ensure_ascii=False)
    if data.enabled is not None:
        acc.enabled = data.enabled
    if data.schedule_time is not None:
        if plugin is None:
            raise HTTPException(409, "该平台插件当前不可用，无法修改计划时间")
        current_extra = json.loads(acc.extra_config or "{}")
        acc.schedule_time = data.schedule_time
        try:
            updated_extra = plugin.on_schedule_time_set(data.schedule_time, current_extra)
        except Exception:  # noqa: BLE001
            logger.exception("插件规划执行时间失败 platform=%s", acc.platform)
            raise HTTPException(500, "插件规划执行时间失败，请联系插件维护者")
        acc.extra_config = json.dumps(updated_extra, ensure_ascii=False)
    db.commit()
    db.refresh(acc)
    return _to_out(acc)


@router.delete("/{account_id}", status_code=204)
def delete_account(account_id: int, db: Session = Depends(get_db)) -> None:
    """删除账户并清理其进程内签到锁等内存资源。"""
    from app.core.scheduler import release_account_resources

    acc = _get_account_or_404(db, account_id)
    if is_account_running(account_id):
        raise HTTPException(409, "该账户正在执行签到，请等待本次执行结束后再删除")
    db.delete(acc)
    db.commit()
    release_account_resources(account_id)


@router.post("/{account_id}/checkin", status_code=202)
def trigger_checkin(account_id: int, db: Session = Depends(get_db)) -> dict:
    """手动触发一次签到，立即返回 job_id 供前端轮询。

    签到可能包含浏览器自动化（数十秒），同步等待会长期占用一个 HTTP 连接；
    这里统一走后台任务，并返回真实的结果状态而不是猜测。
    """
    acc = _get_account_or_404(db, account_id)
    blocked = _execution_block_reason(acc.platform)
    if blocked is not None:
        raise HTTPException(400, f"{blocked}，无法执行签到")
    if is_account_running(account_id):
        raise HTTPException(409, "该账户正在执行签到，请稍后再试")
    try:
        job_id = start_job("checkin", account_id, run_checkin_job, account_id, "manual")
    except JobConflict as exc:
        raise HTTPException(409, str(exc))
    except JobCapacityError as exc:
        raise HTTPException(503, str(exc))
    return {"job_id": job_id, "status": "queued"}


# ---------------- 交互式登录 ----------------

def _start_login_session(account_id: int, db: Session):
    """创建并注册登录会话；平台不支持或已有会话时返回明确错误。"""
    acc = _get_account_or_404(db, account_id)
    blocked = _execution_block_reason(acc.platform)
    if blocked is not None:
        raise HTTPException(400, f"{blocked}，无法登录")
    plugin = _get_plugin(acc.platform)
    if not plugin.login_supported:
        raise HTTPException(400, "该平台不支持自动登录")
    session = plugin.create_login_session(account_id)
    try:
        return login_sessions.start(account_id, session)
    except SessionConflict as exc:
        # 刚创建但未注册成功的会话必须关闭，否则会泄漏浏览器进程
        try:
            session.close()
        except Exception:  # noqa: BLE001
            logger.warning("关闭未注册的登录会话失败（账户 %s）", account_id)
        raise HTTPException(409, str(exc))


@router.post("/{account_id}/login")
def start_login(
    account_id: int,
    payload: dict = Body(default={}),
    db: Session = Depends(get_db),
) -> dict:
    """启动短信验证码登录会话并请求发送验证码；前端随后轮询状态。"""
    phone = str((payload or {}).get("phone", "")).strip()
    if not phone:
        raise HTTPException(400, "请填写登录手机号")
    acc = _get_account_or_404(db, account_id)
    plugin = _get_plugin(acc.platform)
    if plugin.login_mode != "geetest_sms":
        raise HTTPException(400, "该平台不支持短信验证码登录")
    entry = _start_login_session(account_id, db)
    try:
        entry.session.start()
        entry.session.send_code(phone)
    except Exception as exc:  # noqa: BLE001
        login_sessions.close(account_id)
        logger.error("启动短信登录失败 account_id=%s type=%s", account_id, type(exc).__name__)
        raise HTTPException(502, "启动登录失败，请稍后重试") from None
    return {"ok": True, "stage": "initializing"}


@router.post("/{account_id}/login/qr")
def start_qr_login(account_id: int, db: Session = Depends(get_db)) -> dict:
    """启动扫码登录：无头浏览器切到二维码，前端展示二维码并轮询状态。"""
    acc = _get_account_or_404(db, account_id)
    plugin = _get_plugin(acc.platform)
    if plugin.login_mode != "qr":
        raise HTTPException(400, "该平台不支持扫码登录")
    entry = _start_login_session(account_id, db)
    try:
        entry.session.start()
        entry.session.show_qr()
    except Exception as exc:  # noqa: BLE001
        login_sessions.close(account_id)
        logger.error("启动扫码登录失败 account_id=%s type=%s", account_id, type(exc).__name__)
        raise HTTPException(502, "启动扫码登录失败，请稍后重试") from None
    return {"ok": True, "stage": "initializing"}


@router.get("/{account_id}/login")
def login_status(account_id: int) -> dict:
    """查询登录会话状态；成功时先落库再把 ``saved=True`` 返回给前端。"""
    try:
        return login_sessions.status(account_id)
    except SessionNotFound:
        raise HTTPException(404, "无登录会话")


@router.post("/{account_id}/login/captcha")
def solve_captcha(account_id: int, payload: dict = Body(default={})) -> dict:
    """提交人机验证（抖音拖滑块 / B 站极验）结果。"""
    entry = _require_login_session(account_id)
    entry.session.solve_captcha(**(payload or {}))
    return {"ok": True, "stage": "initializing"}


@router.post("/{account_id}/login/code")
def submit_code(account_id: int, payload: dict = Body(default={})) -> dict:
    """提交短信验证码完成登录。"""
    entry = _require_login_session(account_id)
    code = str((payload or {}).get("code", "")).strip()
    if not code:
        raise HTTPException(400, "请输入验证码")
    entry.session.submit_code(code)
    return {"ok": True, "stage": "initializing"}


@router.delete("/{account_id}/login")
def cancel_login(account_id: int) -> dict:
    """取消进行中的登录会话并清理内存状态。"""
    if not login_sessions.close(account_id):
        raise HTTPException(404, "无登录会话")
    return {"ok": True}


def _require_login_session(account_id: int):
    """获取账户登录会话，不存在时抛出 404。"""
    entry = login_sessions.get(account_id)
    if entry is None:
        raise HTTPException(404, "无登录会话")
    return entry


# ---------------- 好友同步 ----------------

@router.post("/{account_id}/sync-friends")
def start_sync_friends(account_id: int, db: Session = Depends(get_db)) -> dict:
    """启动同步好友列表任务（使用已保存的凭证），返回 job_id 供轮询。"""
    acc = _get_account_or_404(db, account_id)
    blocked = _execution_block_reason(acc.platform)
    if blocked is not None:
        raise HTTPException(400, f"{blocked}，无法同步好友")
    plugin = _get_plugin(acc.platform)
    if not plugin.friends_supported:
        raise HTTPException(400, "该平台不支持同步好友")
    try:
        job_id = start_job("sync_friends", account_id, _run_sync_job, account_id)
    except JobConflict as exc:
        raise HTTPException(409, str(exc))
    except JobCapacityError as exc:
        raise HTTPException(503, str(exc))
    return {"job_id": job_id}


def _run_sync_job(account_id: int) -> dict:
    """后台执行同步好友：拉取好友列表并写入账户的 extra_config。

    Raises:
        RuntimeError: 账户不存在时抛出。
    """
    from app.core.database import session_scope

    with session_scope() as db:
        acc = db.get(Account, account_id)
        if acc is None:
            raise RuntimeError("账户不存在")
        platform = acc.platform
        # 写路径同样失败关闭：拿不到既有凭证就不去覆盖它
        creds = require_credentials(acc.credentials)
    plugin = registry.get(platform)
    friends = plugin.list_friends(creds)
    with session_scope() as db:
        acc = db.get(Account, account_id)
        if acc is not None:
            extra = json.loads(acc.extra_config or "{}")
            extra["friends"] = friends
            acc.extra_config = json.dumps(extra, ensure_ascii=False)
            db.add(acc)
    return {"friends": friends}
