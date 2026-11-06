"""定时任务调度中枢。

关键约束（改这里前请先读）：

1. **短事务**：数据库会话只用于读写账户快照与日志；调用插件（HTTP / Playwright）
   时绝不持有 Session 或事务，否则一次慢网络就会把 SQLite 写锁住。
2. **租约**：每次执行写入 ``accounts.running_since`` 作为租约时间。释放与结果
   写回都以「``running_since`` 仍等于自己写入的值」为前提，因此租约过期被他人
   抢占后，旧执行者既不能解锁也不能覆盖新结果。
3. **补执行窗口**：不再要求 ``HH:MM`` 精确命中某一分钟。到点后 ``catch_up_minutes``
   内仍会执行（覆盖重启、休眠、调度延迟）；超出窗口只在当日记录一次跳过原因，
   避免把清晨的任务补发到深夜。
4. **有界并发**：外部任务走固定大小的线程池 + 名额信号量，队列满时本轮跳过，
   下一分钟再试，不会丢当天的合法任务，也不会无限制创建线程。
"""
import json
import logging
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta

from apscheduler.schedulers.background import BackgroundScheduler
from sqlalchemy import or_, select, update

from app.core.config import TIMEZONE, now, settings
from app.core.database import session_scope
from app.core.errors import public_error, redact
from app.core.security import decrypt_json
from app.models import Account, CheckinLog
from app.plugins.registry import registry

logger = logging.getLogger(__name__)

# 补执行窗口的兜底上限，防止把配置写成极值
_MAX_CATCH_UP_MINUTES = 24 * 60

# 插件可显式返回的执行状态；未知状态按 success 推断，不允许任意字符串入库
_RESULT_STATUSES = frozenset({"success", "partial", "failed", "unknown"})
# 「今日已完成」的状态：部分成功与状态未知也算完成，避免同日自动重试造成重复发送
_COMPLETED_STATUSES = ("success", "partial", "unknown")


def _catch_up_delta() -> timedelta:
    """补执行窗口时长（未配置或非法时回退到 6 小时）。"""
    minutes = settings.catch_up_minutes
    if not isinstance(minutes, int) or minutes <= 0:
        minutes = 360
    return timedelta(minutes=min(minutes, _MAX_CATCH_UP_MINUTES))


def _lease_delta() -> timedelta:
    """租约时长；超时视为执行者已崩溃，锁可被接管。"""
    seconds = settings.run_lease_seconds
    if not isinstance(seconds, int) or seconds <= 0:
        seconds = 900
    return timedelta(seconds=seconds)


@dataclass(frozen=True)
class Lease:
    """一次执行持有的锁凭据。"""

    account_id: int
    run_id: str
    lease_time: datetime


@dataclass
class RunOutcome:
    """一次执行的可序列化结果。"""

    log_id: int | None
    status: str
    message: str
    duration_ms: int


# 每账户一把进程内锁：快速拦截同一进程内的并发触发
_locks: dict[int, threading.Lock] = {}
_locks_guard = threading.Lock()
# 正在执行的账户 → 租约；用于「是否忙碌」判断与资源清理
_active_runs: dict[int, Lease] = {}
_runs_guard = threading.Lock()


def _account_lock(account_id: int) -> threading.Lock:
    """获取（必要时创建）账户对应的进程内锁。"""
    with _locks_guard:
        return _locks.setdefault(account_id, threading.Lock())


def release_account_resources(account_id: int) -> None:
    """清理账户相关的内存资源（账户删除时调用）。"""
    with _locks_guard:
        lock = _locks.get(account_id)
        # 仍在执行的锁不能移除：移除后新触发会拿到另一把锁，互斥就失效了
        if lock is not None and not lock.locked():
            _locks.pop(account_id, None)


def is_account_running(account_id: int) -> bool:
    """账户当前是否正在执行签到（进程内视角）。"""
    with _runs_guard:
        if account_id in _active_runs:
            return True
    lock = _locks.get(account_id)
    return bool(lock is not None and lock.locked())


def _day_start(at: datetime) -> datetime:
    """返回 ``at`` 所在自然日的 00:00。"""
    return at.replace(hour=0, minute=0, second=0, microsecond=0)


# ---------------- 执行 ----------------

def run_checkin(account_id: int, source: str = "auto") -> RunOutcome | None:
    """执行单次签到（定时与手动共用），返回可序列化的结果。

    双重防重入：进程内锁拦截同进程并发，数据库租约拦截跨进程并发。

    Args:
        account_id: 待签到账户 ID。
        source: ``auto`` 定时触发 / ``manual`` 手动触发。

    Returns:
        执行结果；被并发拦截、账户不存在或今日已完成时返回 None。
    """
    lock = _account_lock(account_id)
    if not lock.acquire(blocking=False):
        logger.info("账户 %s 正在签到中，跳过本次触发 (%s)", account_id, source)
        return None

    lease: Lease | None = None
    try:
        lease = _acquire_lease(account_id, source)
        if lease is None:
            return None
        with _runs_guard:
            _active_runs[account_id] = lease
        return _execute(lease, source)
    finally:
        try:
            if lease is not None:
                _release_lease(lease)
        finally:
            with _runs_guard:
                _active_runs.pop(account_id, None)
            lock.release()


def run_checkin_job(account_id: int, source: str = "manual") -> dict:
    """后台任务入口：把 :func:`run_checkin` 的结果转成前端契约。"""
    outcome = run_checkin(account_id, source)
    if outcome is None:
        return {
            "log_id": None,
            "status": "skipped",
            "message": "该账户正在执行签到或今日已完成，本次触发已跳过",
        }
    return {
        "log_id": outcome.log_id,
        "status": outcome.status,
        "message": outcome.message,
    }


def _acquire_lease(account_id: int, source: str) -> Lease | None:
    """以原子条件 UPDATE 抢占租约；失败返回 None。"""
    lease_time = now()
    cutoff = lease_time - _lease_delta()
    with session_scope() as db:
        acc = db.get(Account, account_id)
        if acc is None:
            logger.warning("账户不存在: id=%s", account_id)
            return None
        if source == "auto":
            if _has_completed_today(db, account_id, lease_time):
                logger.info("账户 %s 今日已有执行结果，跳过自动触发", account_id)
                return None
        res = db.execute(
            update(Account)
            .where(
                Account.id == account_id,
                or_(
                    Account.running.is_(False),
                    Account.running_since.is_(None),
                    Account.running_since < cutoff,
                ),
            )
            .values(running=True, running_since=lease_time)
        )
        if res.rowcount != 1:
            logger.info("账户 %s 的签到锁被其他执行者持有，跳过 (%s)", account_id, source)
            return None
        return Lease(account_id=account_id, run_id=uuid.uuid4().hex, lease_time=lease_time)


def _release_lease(lease: Lease) -> None:
    """释放自己持有的租约；租约已被接管时不做任何修改。"""
    try:
        with session_scope() as db:
            db.execute(
                update(Account)
                .where(
                    Account.id == lease.account_id,
                    Account.running.is_(True),
                    Account.running_since == lease.lease_time,
                )
                .values(running=False, running_since=None)
            )
    except Exception:  # noqa: BLE001
        logger.exception("释放账户签到锁失败 account_id=%s", lease.account_id)


def _owns_lease(db, lease: Lease) -> bool:
    """当前数据库中的锁是否仍属于本次执行。"""
    acc = db.get(Account, lease.account_id)
    if acc is None or not acc.running:
        return False
    return acc.running_since == lease.lease_time


def _has_completed_today(db, account_id: int, at: datetime) -> bool:
    """该账户在自然日内是否已有确定结果（成功 / 部分成功 / 状态未知）。"""
    row = db.execute(
        select(CheckinLog.id)
        .where(
            CheckinLog.account_id == account_id,
            CheckinLog.status.in_(_COMPLETED_STATUSES),
            CheckinLog.executed_at >= _day_start(at),
        )
        .limit(1)
    ).first()
    return row is not None


def _execute(lease: Lease, source: str) -> RunOutcome | None:
    """读取快照 → 事务外调用插件 → 短事务写回结果。"""
    started = time.time()
    # 阶段一：短事务，只读快照并判断可执行性
    try:
        with session_scope() as db:
            account = db.get(Account, lease.account_id)
            if account is None:
                logger.warning("账户不存在: id=%s", lease.account_id)
                return None
            snapshot = (
                account.id,
                account.name,
                account.platform,
                account.credentials,
                account.extra_config or "{}",
                account.schedule_time,
            )
            plugin_enabled = registry.is_enabled(account.platform)
            plugin = registry.get(account.platform) if registry.has(account.platform) else None
    except Exception:  # noqa: BLE001
        logger.exception("读取账户快照失败 account_id=%s", lease.account_id)
        return _record(
            lease, source, started, "failed", "读取账户信息失败", fallback="读取账户信息失败"
        )

    account_id, name, platform, raw_creds, raw_extra, schedule_time = snapshot
    if plugin is None:
        return _record(
            lease,
            source,
            started,
            "skipped",
            "该平台插件缺失或未加载，本次未执行；安装兼容插件后可恢复",
            snapshot=snapshot,
        )
    if not plugin_enabled:
        return _record(
            lease,
            source,
            started,
            "skipped",
            "该平台插件已停用或加载失败，本次未执行",
            snapshot=snapshot,
        )

    try:
        credentials = decrypt_json(raw_creds)
        extra = json.loads(raw_extra)
        if not isinstance(extra, dict):
            extra = {}
    except Exception:  # noqa: BLE001
        logger.warning("账户 %s 凭证解密失败", account_id)
        return _record(
            lease,
            source,
            started,
            "failed",
            "凭证解密失败，请重新配置或检查密钥",
            snapshot=snapshot,
        )

    # 阶段二：事务外执行外部调用（可能几十秒，绝不能占用数据库连接）
    try:
        result = plugin.checkin(credentials, extra)
    except Exception as exc:  # noqa: BLE001
        # HTTP 客户端异常可能携带带签名的 URL / Cookie；不记录原始堆栈文本。
        logger.error("签到异常 account_id=%s type=%s", account_id, type(exc).__name__)
        _code, message = public_error(exc, "签到执行异常")
        return _record(lease, source, started, "failed", message, snapshot=snapshot)

    success = bool(getattr(result, "success", False))
    message = redact(getattr(result, "message", "") or "", limit=2000)
    status = str(getattr(result, "status", "") or "").strip().lower()
    if status not in _RESULT_STATUSES:
        status = "success" if success else "failed"
    return _record(
        lease,
        source,
        started,
        status,
        message,
        snapshot=snapshot,
        plugin=plugin,
        extra=extra,
        schedule_time=schedule_time,
    )


def _record(
    lease: Lease,
    source: str,
    started: float,
    status: str,
    message: str,
    *,
    snapshot: tuple | None = None,
    plugin=None,
    extra: dict | None = None,
    schedule_time: str | None = None,
    fallback: str = "签到失败",
) -> RunOutcome | None:
    """在短事务里写入日志，并在仍持有租约时更新账户状态。

    只有「有确定结果」的状态（成功 / 部分成功 / 状态未知）才更新账户时间；
    失败与跳过不改变 ``last_checkin_at``，也不重排下一次执行时间。
    """
    duration_ms = int((time.time() - started) * 1000)
    # 插件回调可能执行任意代码，必须放在数据库事务之外。
    updated_extra_json: str | None = None
    if (
        status in _COMPLETED_STATUSES
        and plugin is not None
        and extra is not None
        and schedule_time is not None
    ):
        try:
            updated_extra = plugin.on_schedule_time_set(schedule_time, extra)
            if not isinstance(updated_extra, dict):
                raise ValueError("插件返回了非法配置")
            updated_extra_json = json.dumps(updated_extra, ensure_ascii=False, allow_nan=False)
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "规划下次执行时间失败 account_id=%s type=%s",
                lease.account_id, type(exc).__name__,
            )
    try:
        with session_scope() as db:
            if snapshot is None:
                account = db.get(Account, lease.account_id)
                if account is None:
                    return None
                name, platform = account.name, account.platform
            else:
                account = db.get(Account, lease.account_id)
                name, platform = snapshot[1], snapshot[2]
            log = CheckinLog(
                account_id=lease.account_id,
                account_name=name,
                platform=platform,
                status=status,
                message=redact(message, limit=2000),
                source=source,
                duration_ms=duration_ms,
            )
            db.add(log)
            if account is not None and status in _COMPLETED_STATUSES and _owns_lease(db, lease):
                account.last_checkin_at = now()
                if updated_extra_json is not None:
                    account.extra_config = updated_extra_json
                db.add(account)
            db.flush()
            log_id = log.id
        return RunOutcome(log_id=log_id, status=status, message=message, duration_ms=duration_ms)
    except Exception as exc:  # noqa: BLE001
        logger.exception("写入签到日志失败 account_id=%s", lease.account_id)
        _code, safe_message = public_error(exc, fallback)
        return RunOutcome(log_id=None, status=status, message=safe_message, duration_ms=duration_ms)


def _write_skip_log(
    account_id: int, name: str, platform: str, message: str
) -> None:
    """记录一次跳过原因（每账户每日至多一次）。"""
    try:
        with session_scope() as db:
            db.add(
                CheckinLog(
                    account_id=account_id,
                    account_name=name,
                    platform=platform,
                    status="skipped",
                    message=redact(message, limit=2000),
                    source="auto",
                    duration_ms=0,
                )
            )
    except Exception:  # noqa: BLE001
        logger.exception("写入跳过日志失败 account_id=%s", account_id)


# ---------------- 到期判断 ----------------

def _parse_hhmm(value: object) -> tuple[int, int] | None:
    """解析 ``HH:MM``；非法时返回 None（而不是抛异常打断整轮扫描）。"""
    if not isinstance(value, str):
        return None
    parts = value.split(":")
    if len(parts) != 2:
        return None
    try:
        hour, minute = int(parts[0]), int(parts[1])
    except (TypeError, ValueError):
        return None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour, minute


def _due_state(account: Account, at: datetime, done_today: bool) -> tuple[str, str]:
    """判断账户本轮是否到期。

    Returns:
        ``(状态, 有效执行时间)``；状态为 ``done`` / ``waiting`` / ``due`` /
        ``missed`` / ``invalid``。
    """
    try:
        extra = json.loads(account.extra_config or "{}")
    except (TypeError, ValueError):
        extra = {}
    if not isinstance(extra, dict):
        extra = {}
    effective = extra.get("next_schedule_time") or account.schedule_time
    parsed = _parse_hhmm(effective)
    if parsed is None:
        return "invalid", str(effective)
    if done_today:
        return "done", str(effective)
    hour, minute = parsed
    target = at.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if at < target:
        return "waiting", str(effective)
    if at - target > _catch_up_delta():
        return "missed", str(effective)
    return "due", str(effective)


# ---------------- 有界执行器 ----------------

class _BoundedRunner:
    """固定线程数 + 名额信号量的执行器。"""

    def __init__(self, workers: int, capacity: int) -> None:
        self._pool = ThreadPoolExecutor(max_workers=max(1, workers), thread_name_prefix="pc-checkin")
        self._slots = threading.BoundedSemaphore(max(1, capacity))
        self._closed = False

    def submit(self, fn, *args) -> bool:
        """提交任务；没有空余名额时返回 False（由调用方下一轮重试）。"""
        if self._closed or not self._slots.acquire(blocking=False):
            return False
        try:
            self._pool.submit(self._wrap, fn, args)
        except RuntimeError:
            self._slots.release()
            return False
        return True

    def _wrap(self, fn, args: tuple) -> None:
        try:
            fn(*args)
        except Exception:  # noqa: BLE001
            logger.exception("签到任务异常")
        finally:
            self._slots.release()

    def shutdown(self) -> None:
        """关闭线程池（不等待正在执行的任务）。"""
        self._closed = True
        self._pool.shutdown(wait=False, cancel_futures=True)


class SchedulerService:
    """全局调度器服务封装。"""

    def __init__(self) -> None:
        self._scheduler = BackgroundScheduler(timezone=TIMEZONE)
        self._runner: _BoundedRunner | None = None
        self._started_at: datetime | None = None

    @property
    def running(self) -> bool:
        """调度器是否在运行（真实状态，供界面展示）。"""
        return bool(self._scheduler.running)

    def status(self) -> dict:
        """提供可展示的调度状态；拿不到的值明确返回 None，不做假。"""
        next_run = None
        try:
            job = self._scheduler.get_job("checkin_tick")
            if job is not None and job.next_run_time is not None:
                next_run = job.next_run_time.replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:  # noqa: BLE001
            next_run = None
        with _runs_guard:
            active = len(_active_runs)
        return {
            "running": self.running,
            "started_at": self._started_at.strftime("%Y-%m-%d %H:%M:%S") if self._started_at else None,
            "next_run_at": next_run,
            "active_runs": active,
            "catch_up_minutes": int(_catch_up_delta().total_seconds() // 60),
            "lease_seconds": int(_lease_delta().total_seconds()),
            "max_concurrent_runs": settings.max_concurrent_runs,
        }

    def start(self) -> None:
        """启动每分钟扫描；启动即扫描一次，以便重启后尽快补执行。"""
        self._runner = _BoundedRunner(settings.max_concurrent_runs, capacity=32)
        self._scheduler.add_job(
            self._tick,
            "interval",
            minutes=1,
            id="checkin_tick",
            coalesce=True,
            max_instances=1,
            # 立刻来一轮：重启后的补执行不应等到下一个整分
            next_run_time=datetime.now(TIMEZONE),
        )
        self._scheduler.start()
        self._started_at = now()
        logger.info("调度器已启动")

    def shutdown(self) -> None:
        """关闭调度器与执行器（不等待正在执行的任务）。"""
        try:
            if self._scheduler.running:
                self._scheduler.shutdown(wait=False)
        finally:
            if self._runner is not None:
                self._runner.shutdown()
                self._runner = None

    def _tick(self) -> None:
        """每分钟扫描一次，找出到期账户并交给有界执行器。"""
        try:
            self._scan_once()
        except Exception:  # noqa: BLE001  单轮失败不能让调度器整体停摆
            logger.exception("调度扫描失败")

    def _scan_once(self) -> None:
        """执行一轮扫描。"""
        tick_now = now()
        due: list[int] = []
        skipped: list[tuple[int, str, str, str]] = []
        with session_scope() as db:
            accounts = db.execute(
                select(Account).where(Account.enabled.is_(True))
            ).scalars().all()
            if not accounts:
                return
            ids = [a.id for a in accounts]
            day_start = _day_start(tick_now)
            done_today = set(
                db.execute(
                    select(CheckinLog.account_id).where(
                        CheckinLog.account_id.in_(ids),
                        CheckinLog.status.in_(_COMPLETED_STATUSES),
                        CheckinLog.executed_at >= day_start,
                    )
                ).scalars()
            )
            skipped_today = set(
                db.execute(
                    select(CheckinLog.account_id).where(
                        CheckinLog.account_id.in_(ids),
                        CheckinLog.status == "skipped",
                        CheckinLog.executed_at >= day_start,
                    )
                ).scalars()
            )
            cutoff = tick_now - _lease_delta()
            for acc in accounts:
                if acc.running and acc.running_since is not None and acc.running_since >= cutoff:
                    continue  # 其他执行者仍持有有效租约
                state, effective = _due_state(acc, tick_now, acc.id in done_today)
                plugin_state = registry.availability(acc.platform)
                if plugin_state in ("missing", "error"):
                    # 插件不可用：fail closed，不执行；到点时记录一次原因，便于用户排查
                    if state == "due" and acc.id not in skipped_today:
                        reason = (
                            "该平台插件缺失或未加载，本次未执行；安装兼容插件后可恢复"
                            if plugin_state == "missing"
                            else "该平台插件加载失败，本次未执行；请修复插件后重新扫描"
                        )
                        skipped.append((acc.id, acc.name, acc.platform, reason))
                    continue
                if plugin_state == "disabled":
                    continue  # 平台插件已停用：不启动新任务
                if state == "due":
                    due.append(acc.id)
                elif state == "invalid":
                    logger.warning(
                        "账户 %s 的签到时间 %r 非法，已跳过调度", acc.id, effective
                    )
                elif state == "missed" and acc.id not in skipped_today:
                    skipped.append(
                        (
                            acc.id,
                            acc.name,
                            acc.platform,
                            f"计划时间 {effective} 已超过补执行窗口，本次跳过。"
                            "需要立即执行请使用手动签到。",
                        )
                    )

        for account_id, name, platform, message in skipped:
            _write_skip_log(account_id, name, platform, message)

        runner = self._runner
        if runner is None:
            return
        for account_id in due:
            if not runner.submit(run_checkin, account_id, "auto"):
                # 名额已满：下一轮扫描会重新判断到期，不会丢失当天的任务
                logger.info("并发名额已满，账户 %s 留待下一轮扫描", account_id)
                break


scheduler_service = SchedulerService()
