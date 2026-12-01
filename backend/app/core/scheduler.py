"""定时签到：持久化日状态、共享队列、带心跳的执行租约与短事务。"""
import copy
import json
import logging
import os
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from apscheduler.schedulers.background import BackgroundScheduler
from sqlalchemy import select
from sqlalchemy.engine import make_url

from app.core import jobs
from app.core.config import TIMEZONE, env_int, now, settings
from app.core.database import session_scope
from app.core.errors import public_error, redact
from app.core.security import decrypt_json, encrypt_json
from app.models import Account, CheckinLog, DailyRun
from app.plugins.registry import registry
from app.services.credentials import CredentialPreparationError
from app.services.friends import friend_display_names

logger = logging.getLogger(__name__)
_COMPLETED_STATUSES = ("success", "partial", "unknown")
_RESULT_STATUSES = frozenset((*_COMPLETED_STATUSES, "failed"))
_MAX_AUTO_ATTEMPTS = 3
_RETRY_BASE_MINUTES = 5
# 任务异常长时间运行时告警，仍维持租约。Python 线程不能安全地强制终止，
# 不能仅因超时便声称外部动作已停止或释放执行权。
_MAX_RUN_SECONDS = max(60, min(24 * 3600, env_int("PUNCHCARD_MAX_RUN_SECONDS", 900)))

# 一个数据目录只运行一个服务实例；锁文件保留，避免删除后不同 inode 成为两把锁。
_instance_file: int | None = None
_instance_guard = threading.Lock()


def acquire_instance_lock() -> None:
    """启动时获取平台文件锁；第二个进程拒绝启动，避免重复调度。"""
    global _instance_file
    with _instance_guard:
        if _instance_file is not None:
            raise RuntimeError("已有服务实例占用数据目录")
        database_name = make_url(settings.database_url).database
        if database_name and database_name != ":memory:":
            database_path = Path(database_name).resolve()
            path = database_path.with_name(database_path.name + ".instance.lock")
        else:
            path = settings.data_dir / ".instance.lock"
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags, 0o600)
        try:
            if os.name == "nt":
                import msvcrt

                if os.fstat(fd).st_size == 0:
                    os.write(fd, b"\x00")
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            raise RuntimeError("已有服务实例占用数据目录，或目录锁不可用") from None
        _instance_file = fd


def release_instance_lock() -> None:
    global _instance_file
    with _instance_guard:
        fd, _instance_file = _instance_file, None
        if fd is not None:
            os.close(fd)  # OS 释放文件锁


def _catch_up_delta() -> timedelta:
    minutes = settings.catch_up_minutes
    return timedelta(minutes=min(1440, minutes if minutes > 0 else 360))


def _lease_delta() -> timedelta:
    seconds = settings.run_lease_seconds
    return timedelta(seconds=min(86400, seconds if seconds > 0 else 900))


@dataclass(frozen=True)
class Lease:
    account_id: int
    run_id: str
    lease_time: datetime
    execution_date: date


@dataclass
class RunOutcome:
    log_id: int | None
    status: str
    message: str
    duration_ms: int


# 共享任务队列负责正常请求的排队互斥；此处也防止直接调用 run_checkin 重入。
_active_accounts: dict[int, float] = {}
_runs_guard = threading.Lock()


def release_account_resources(account_id: int) -> None:
    """账户资源由任务生命周期清理，无需独立锁对象。"""


def _local_active(account_id: int) -> bool:
    with _runs_guard:
        return account_id in _active_accounts


def _lease_alive(account: Account, at: datetime) -> bool:
    heartbeat = account.running_heartbeat or account.running_since
    return bool(account.running and heartbeat and heartbeat >= at - _lease_delta())


def is_account_running(account_id: int, db=None) -> bool:
    """账户是否排队、执行中或持有有效租约，用于前端操作互斥。"""
    if _local_active(account_id) or jobs.is_account_busy(account_id):
        return True
    if db is None:
        with session_scope() as session:
            acc = session.get(Account, account_id)
            return bool(acc and _lease_alive(acc, now()))
    acc = db.get(Account, account_id)
    return bool(acc and _lease_alive(acc, now()))


def _daily(db, account_id: int, execution_date: date) -> DailyRun:
    state = db.get(DailyRun, (account_id, execution_date))
    if state is None:
        state = DailyRun(
            account_id=account_id, run_date=execution_date, status="pending",
            attempts=0, skip_logged=False,
        )
        db.add(state)
    return state


def _update_daily(state: DailyRun, status: str, source: str, at: datetime) -> None:
    if status == "skipped":
        state.skip_logged = True
        return
    # 历史已知成功不被稍后的手动失败覆盖。
    rank = {"pending": 0, "failed": 1, "unknown": 2, "partial": 3, "success": 4}
    if rank.get(status, 0) >= rank.get(state.status, 0):
        state.status = status
    if source == "auto":
        state.attempts += 1
    if state.status == "failed" and source == "auto":
        state.next_retry_at = at + timedelta(
            minutes=_RETRY_BASE_MINUTES * 2 ** min(2, max(0, state.attempts - 1))
        )
    elif state.status in _COMPLETED_STATUSES:
        state.next_retry_at = None


def _has_completed_today(db, account_id: int, at: datetime) -> bool:
    state = db.get(DailyRun, (account_id, at.date()))
    return bool(state and state.status in _COMPLETED_STATUSES)


def _auto_allowed(account: Account, state: DailyRun | None, at: datetime) -> bool:
    if not account.enabled:
        return False
    if state and (
        state.status in _COMPLETED_STATUSES
        or state.attempts >= _MAX_AUTO_ATTEMPTS
        or state.next_retry_at and state.next_retry_at > at
    ):
        return False
    return _due_state(account, at, False)[0] == "due"


def _clear_lease(acc: Account) -> None:
    acc.running = False
    acc.running_since = None
    acc.running_token = None
    acc.running_source = None
    acc.running_day = None
    acc.running_heartbeat = None
    acc.running_action_started = False


def _recover_interrupted(db, acc: Account, at: datetime) -> None:
    """未知外部动作先持久化为 unknown，之后不能自动重试。"""
    if acc.running_action_started:
        run_day = acc.running_day or (acc.running_since or at).date()
        daily = _daily(db, acc.id, run_day)
        _update_daily(daily, "unknown", "manual", at)
        started_at = acc.running_since or at
        acc.last_checkin_at = max(acc.last_checkin_at or started_at, started_at)
        db.add(CheckinLog(
            account_id=acc.id, account_name=acc.name, platform=acc.platform,
            status="unknown", message="上次任务中断，无法确认外部执行结果；不自动重试",
            source=acc.running_source or "auto", execution_date=run_day, executed_at=at, duration_ms=0,
        ))
    _clear_lease(acc)


def _recover_runs(*, all_running: bool = False) -> None:
    with session_scope() as db:
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        at = now()
        for acc in db.execute(select(Account).where(Account.running.is_(True))).scalars():
            if (all_running or not _lease_alive(acc, at)) and not _local_active(acc.id):
                _recover_interrupted(db, acc, at)


def _acquire_lease(account_id: int, source: str, execution_date: date | None = None) -> Lease | None:
    """在一个写事务内完成到期/重试判断、异常恢复、租约登记。"""
    lease_time = now()
    if execution_date is not None and lease_time.date() != execution_date:
        return None  # 前一天的排队任务不会跨天开始执行
    with session_scope() as db:
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        acc = db.get(Account, account_id)
        if acc is None:
            return None
        if acc.running:
            if _lease_alive(acc, lease_time):
                return None
            _recover_interrupted(db, acc, lease_time)
            db.flush()
        daily = db.get(DailyRun, (account_id, lease_time.date()))
        if source == "auto" and not _auto_allowed(acc, daily, lease_time):
            return None
        run_id = uuid.uuid4().hex
        acc.running = True
        acc.running_since = lease_time
        acc.running_token = run_id
        acc.running_heartbeat = lease_time
        acc.running_source = source
        acc.running_day = lease_time.date()
        acc.running_action_started = False
        return Lease(account_id, run_id, lease_time, lease_time.date())


def _owns_lease(db, lease: Lease) -> bool:
    acc = db.get(Account, lease.account_id)
    return bool(acc and acc.running and acc.running_token == lease.run_id)


def _renew_lease(lease: Lease) -> bool:
    with session_scope() as db:
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        if not _owns_lease(db, lease):
            return False
        db.get(Account, lease.account_id).running_heartbeat = now()
        return True


def _heartbeat(lease: Lease, stop: threading.Event) -> None:
    interval = max(0.2, min(30.0, _lease_delta().total_seconds() / 3))
    started = time.monotonic()
    warned = False
    while not stop.wait(interval):
        if not warned and time.monotonic() - started >= _MAX_RUN_SECONDS:
            logger.warning("执行长时间未结束 account_id=%s，继续维持租约", lease.account_id)
            warned = True
        try:
            if not _renew_lease(lease):
                return
        except Exception as exc:
            logger.error("续期失败 account_id=%s type=%s", lease.account_id, type(exc).__name__)


def _release_lease(lease: Lease) -> None:
    """未持久化外部结果时保留动作标记，便于重启/超租约时恢复 unknown。"""
    try:
        with session_scope() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            if _owns_lease(db, lease):
                acc = db.get(Account, lease.account_id)
                if not acc.running_action_started:
                    _clear_lease(acc)
    except Exception as exc:
        logger.error("释放账户锁失败 account_id=%s type=%s", lease.account_id, type(exc).__name__)


def run_checkin(account_id: int, source: str = "auto", execution_date: date | None = None) -> RunOutcome | None:
    """直接执行一次签到；生产调用统一从共享队列进入。"""
    from app.services.login_sessions import login_sessions

    with jobs.account_guard(account_id):
        if login_sessions.is_active(account_id):
            return None
        with _runs_guard:
            if account_id in _active_accounts:
                return None
            _active_accounts[account_id] = time.monotonic()
    lease = None
    stop = threading.Event()
    heartbeat = None
    try:
        lease = _acquire_lease(account_id, source, execution_date)
        if lease is None:
            return None
        heartbeat = threading.Thread(target=_heartbeat, args=(lease, stop), daemon=True)
        heartbeat.start()
        return _execute(lease, source)
    finally:
        stop.set()
        if heartbeat is not None:
            heartbeat.join()
        if lease is not None:
            _release_lease(lease)
        with _runs_guard:
            _active_accounts.pop(account_id, None)


def run_checkin_job(account_id: int, source: str = "manual") -> dict:
    result = run_checkin(account_id, source)
    if result is None:
        return {"log_id": None, "status": "skipped", "message": "任务状态已变化，本次未执行"}
    return {"log_id": result.log_id, "status": result.status, "message": result.message}


def _mark_action_started(lease: Lease, source: str, snapshot: tuple) -> bool:
    """与外部动作之间不持 DB 锁；调用前持久化标记并重验最新状态。"""
    with session_scope() as db:
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        if not _owns_lease(db, lease):
            return False
        acc = db.get(Account, lease.account_id)
        if (
            acc.credentials != snapshot[3]
            or (acc.extra_config or "{}") != snapshot[4]
            or acc.schedule_time != snapshot[5]
        ):
            return False
        at = now()
        if source == "auto" and (
            at.date() != lease.execution_date
            or not _auto_allowed(acc, db.get(DailyRun, (acc.id, lease.execution_date)), at)
        ):
            return False
        acc.running_action_started = True
        return True


def _prepare_plugin_credentials(lease: Lease, snapshot: tuple, credentials: dict, hook):
    """通用可选准备钩子：持久化全部凭证，逐次校验租约与原密文。

    插件只能返回已保存（或原本已保存）的完整凭证，而不能绕过持久化。
    回调返回 True 表示事务已提交；只有提交后才能执行会吊销旧凭证的操作。
    """
    stored = copy.deepcopy(credentials)
    expected = snapshot[3]

    def persist(candidate: dict) -> bool:
        nonlocal expected, stored
        if not isinstance(candidate, dict):
            return False
        try:
            new_value = copy.deepcopy(candidate)
            serialized = json.dumps(new_value, ensure_ascii=False, allow_nan=False)
            if len(serialized.encode("utf-8")) > 256 * 1024:
                return False
            raw = expected if new_value == stored else encrypt_json(new_value)
            with session_scope() as db:
                db.connection().exec_driver_sql("BEGIN IMMEDIATE")
                if not _owns_lease(db, lease):
                    return False
                acc = db.get(Account, lease.account_id)
                if acc.credentials != expected:
                    return False
                if raw != expected:
                    acc.credentials = raw
                    db.flush()
            # 事务提交后更新 CAS 基线，不能提前承诺已持久化。
            stored, expected = new_value, raw
            return True
        except Exception as exc:
            logger.error("凭证准备写入失败 account_id=%s type=%s", lease.account_id, type(exc).__name__)
            return False

    prepared = hook(copy.deepcopy(credentials), persist)
    if not isinstance(prepared, dict) or prepared != stored:
        raise CredentialPreparationError("插件未可靠保存已更新的凭证，请重新登录或重试", retryable=False)
    # 后续签到仍须重验最新密文与任务快照。
    return copy.deepcopy(stored), (*snapshot[:3], expected, *snapshot[4:])


def _execute(lease: Lease, source: str) -> RunOutcome | None:
    started = time.monotonic()
    with session_scope() as db:
        acc = db.get(Account, lease.account_id)
        if not acc or not _owns_lease(db, lease):
            return None
        snapshot = (
            acc.id, acc.name, acc.platform, acc.credentials, acc.extra_config or "{}", acc.schedule_time,
        )
    account_id, _, platform, raw_creds, raw_extra, schedule_time = snapshot
    plugin = registry.get_enabled(platform)
    if plugin is None:
        return _record(lease, source, started, "skipped", "平台插件不可用，本次未执行", snapshot=snapshot)

    try:
        credentials, extra = decrypt_json(raw_creds), json.loads(raw_extra)
        if not isinstance(credentials, dict) or not isinstance(extra, dict):
            raise ValueError("账户配置格式错误")
    except Exception as exc:
        logger.warning("账户配置不可用 account_id=%s type=%s", account_id, type(exc).__name__)
        return _record(lease, source, started, "failed", "账户凭证或配置不可用", snapshot=snapshot)

    if registry.get_enabled(platform) is not plugin or not _mark_action_started(lease, source, snapshot):
        return None
    hook = getattr(plugin, "prepare_credentials", None)
    if callable(hook):
        try:
            credentials, snapshot = _prepare_plugin_credentials(lease, snapshot, credentials, hook)
        except CredentialPreparationError as exc:
            return _record(
                lease, source, started, exc.status, exc.public_message,
                snapshot=snapshot, suppress_retry=not exc.retryable,
            )
        except Exception as exc:
            logger.error("凭证准备异常 account_id=%s type=%s", account_id, type(exc).__name__)
            return _record(lease, source, started, "unknown", "凭证准备结果未知，已停止签到", snapshot=snapshot)
        if registry.get_enabled(platform) is not plugin or not _mark_action_started(lease, source, snapshot):
            return _record(lease, source, started, "skipped", "账户或任务状态已变化，本次未签到", snapshot=snapshot)

    details = None
    suppress_retry = False
    try:
        result = plugin.checkin(credentials, extra)
        status = str(getattr(result, "status", "") or "").strip().lower()
        if status not in _RESULT_STATUSES:
            status = "success" if bool(getattr(result, "success", False)) else "failed"
        message = redact(getattr(result, "message", "") or "", limit=2000)
        details = _target_details(
            getattr(result, "extra", None),
            friend_display_names(extra.get("friends"))
            if plugin.friends_use_ids and extra.get("targets_kind") == "id" else None,
        )
        suppress_retry = getattr(result, "retryable", True) is False
    except Exception as exc:
        # 外部调用已经开始，异常并不证明动作没有生效。
        logger.error("签到结果未知 account_id=%s type=%s", account_id, type(exc).__name__)
        _, message = public_error(exc, "签到结果未知")
        status = "unknown"
    return _record(
        lease, source, started, status, message, snapshot=snapshot,
        plugin=plugin, extra=extra, schedule_time=schedule_time, details=details, suppress_retry=suppress_retry,
    )


def _target_details(extra: object, display_names: dict[str, str] | None = None) -> str | None:
    """仅持久化通用多目标执行状态，避免任意插件数据或凭证写入日志。"""
    targets = extra.get("targets") if isinstance(extra, dict) else None
    if not isinstance(targets, list):
        return None
    safe = []
    for row in targets[:200]:
        if not isinstance(row, dict):
            continue
        target, status, detail = row.get("target"), row.get("status"), row.get("detail")
        if not isinstance(target, str) or not isinstance(status, str) or status not in _RESULT_STATUSES:
            continue
        safe.append({
            "target": redact((display_names or {}).get(target, target), limit=128), "status": status,
            "detail": redact(detail, limit=240) if isinstance(detail, str) else "",
        })
    return json.dumps(safe, ensure_ascii=False) if safe else None


def _record(
    lease: Lease, source: str, started: float, status: str, message: str, *,
    snapshot: tuple | None = None, plugin=None, extra: dict | None = None,
    schedule_time: str | None = None, details: str | None = None,
    suppress_retry: bool = False,
) -> RunOutcome:
    duration_ms = max(0, int((time.monotonic() - started) * 1000))
    updated_extra_json = None
    if status in _COMPLETED_STATUSES and plugin is not None and extra is not None:
        try:
            updated_extra = plugin.on_schedule_time_set(schedule_time, extra)
            if not isinstance(updated_extra, dict):
                raise ValueError("非法插件配置")
            updated_extra_json = json.dumps(updated_extra, ensure_ascii=False, allow_nan=False)
        except Exception as exc:
            logger.error("规划下次执行失败 account_id=%s type=%s", lease.account_id, type(exc).__name__)
    safe_message = redact(message, limit=2000)
    try:
        with session_scope() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            if not _owns_lease(db, lease):
                return RunOutcome(None, "unknown", "执行租约已失效，无法保存结果", duration_ms)
            acc = db.get(Account, lease.account_id)
            at = now()
            daily = _daily(db, acc.id, lease.execution_date)
            _update_daily(daily, status, source, at)
            if suppress_retry and daily.status == "failed":
                daily.next_retry_at = datetime.combine(
                    lease.execution_date + timedelta(days=1), datetime.min.time()
                )
            log = CheckinLog(
                account_id=acc.id, account_name=acc.name, platform=acc.platform,
                status=status, message=safe_message, source=source, duration_ms=duration_ms,
                executed_at=at, execution_date=lease.execution_date, result_details=details,
            )
            db.add(log)
            if status in _COMPLETED_STATUSES:
                acc.last_checkin_at = at
                if (
                    updated_extra_json is not None and snapshot is not None
                    and (acc.extra_config or "{}") == snapshot[4]
                    and acc.schedule_time == snapshot[5]
                ):
                    acc.extra_config = updated_extra_json
            acc.running_action_started = False
            db.flush()
            log_id = log.id
        return RunOutcome(log_id, status, safe_message, duration_ms)
    except Exception as exc:
        # 保留持久化的动作标记；后续恢复为 unknown，禁止自动重复发送。
        logger.error("保存签到结果失败 account_id=%s type=%s", lease.account_id, type(exc).__name__)
        return RunOutcome(None, "unknown", "无法保存执行结果，请检查账户日志", duration_ms)


def _write_skip_log(account_id: int, execution_date: date, message: str) -> None:
    try:
        with session_scope() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            acc = db.get(Account, account_id)
            if not acc or not acc.enabled or now().date() != execution_date:
                return
            state = _daily(db, account_id, execution_date)
            if state.skip_logged or state.status in _COMPLETED_STATUSES:
                return
            state.skip_logged = True
            db.add(CheckinLog(
                account_id=account_id, account_name=acc.name, platform=acc.platform,
                status="skipped", source="auto", message=redact(message, limit=2000),
                execution_date=execution_date,
            ))
    except Exception as exc:
        logger.error("保存跳过记录失败 account_id=%s type=%s", account_id, type(exc).__name__)


def _parse_hhmm(value: object) -> tuple[int, int] | None:
    if not isinstance(value, str):
        return None
    try:
        hour, minute = map(int, value.split(":"))
    except ValueError:
        return None
    return (hour, minute) if 0 <= hour < 24 and 0 <= minute < 60 else None


def _due_state(account: Account, at: datetime, done_today: bool) -> tuple[str, str]:
    try:
        extra = json.loads(account.extra_config or "{}")
    except (TypeError, ValueError):
        extra = {}
    effective = (extra.get("next_schedule_time") if isinstance(extra, dict) else None) or account.schedule_time
    parsed = _parse_hhmm(effective)
    if parsed is None:
        return "invalid", str(effective)
    if done_today:
        return "done", str(effective)
    target = at.replace(hour=parsed[0], minute=parsed[1], second=0, microsecond=0)
    if at < target:
        return "waiting", str(effective)
    if at - target > _catch_up_delta():
        return "missed", str(effective)
    return "due", str(effective)


class SchedulerService:
    def __init__(self) -> None:
        self._scheduler = BackgroundScheduler(timezone=TIMEZONE)
        self._started_at: datetime | None = None
        self._last_tick_at: datetime | None = None
        self._last_tick_error: str | None = None
        self._stopping = False

    @property
    def running(self) -> bool:
        return bool(self._scheduler.running)

    def status(self) -> dict:
        job = self._scheduler.get_job("checkin_tick")
        next_at = getattr(job, "next_run_time", None)
        with _runs_guard:
            ages = [time.monotonic() - started for started in _active_accounts.values()]
        return {
            "running": self.running,
            "started_at": _format_time(self._started_at),
            "next_run_at": _format_time(next_at),
            "last_tick_at": _format_time(self._last_tick_at),
            "last_tick_error": self._last_tick_error,
            "active_runs": len(ages),
            "overdue_runs": sum(age >= _MAX_RUN_SECONDS for age in ages),
            "queued_and_running_jobs": jobs.active_job_count(),
            "catch_up_minutes": int(_catch_up_delta().total_seconds() // 60),
            "lease_seconds": int(_lease_delta().total_seconds()),
            "max_concurrent_runs": jobs.worker_limit(),
        }

    def start(self) -> None:
        if self.running:
            return
        self._stopping = False
        self._last_tick_at = None
        self._last_tick_error = None
        # 此时实例锁已取得，前一个进程留下的任务已确定不再运行。
        _recover_runs(all_running=True)
        self._scheduler.add_job(
            self._tick, "interval", minutes=1, id="checkin_tick",
            coalesce=True, max_instances=1, next_run_time=datetime.now(TIMEZONE),
        )
        self._started_at = now()
        self._scheduler.start()
        logger.info("调度器已启动")

    def shutdown(self) -> None:
        self._stopping = True
        if self.running:
            self._scheduler.shutdown(wait=True)

    def _tick(self) -> None:
        if self._stopping:
            return
        try:
            self._scan_once()
            self._last_tick_error = None
        except Exception as exc:
            self._last_tick_error = type(exc).__name__
            logger.error("调度扫描失败 type=%s", type(exc).__name__)
        finally:
            self._last_tick_at = now()

    def _scan_once(self) -> None:
        tick_now = now()
        _recover_runs()
        due = []
        skipped = []
        with session_scope() as db:
            accounts = db.execute(select(Account).where(Account.enabled.is_(True))).scalars().all()
            daily = {
                s.account_id: s for s in db.execute(
                    select(DailyRun).where(DailyRun.run_date == tick_now.date())
                ).scalars()
            }
            for acc in accounts:
                if _lease_alive(acc, tick_now):
                    continue
                state = daily.get(acc.id)
                plan, effective = _due_state(acc, tick_now, bool(state and state.status in _COMPLETED_STATUSES))
                plugin_state = registry.availability(acc.platform)
                if plugin_state in ("missing", "error"):
                    if plan == "due" and not (state and state.skip_logged):
                        reason = (
                            "该平台插件缺失或未加载"
                            if plugin_state == "missing" else "该平台插件加载失败"
                        )
                        skipped.append((acc.id, f"{reason}，本次未执行；恢复插件后可重新执行"))
                    continue
                if plugin_state == "disabled":
                    continue
                if _auto_allowed(acc, state, tick_now):
                    due.append(acc.id)
                elif plan == "missed" and not (state and state.skip_logged):
                    skipped.append((
                        acc.id, f"计划时间 {effective} 已超过补执行窗口，本次跳过",
                    ))
        for account_id, message in skipped:
            _write_skip_log(account_id, tick_now.date(), message)
        for account_id in due:
            if self._stopping:
                break
            try:
                jobs.start_job("auto_checkin", account_id, run_checkin, account_id, "auto", tick_now.date())
            except jobs.JobConflict:
                continue
            except jobs.JobCapacityError:
                break  # 下一轮重验到期时间，不丢掉合法任务


def _format_time(at: datetime | None) -> str | None:
    return at.strftime("%Y-%m-%d %H:%M:%S") if at else None


scheduler_service = SchedulerService()
