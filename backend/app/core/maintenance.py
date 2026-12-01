"""轻量健康检查和定期维护，不引入额外运行进程。"""
import logging
import shutil
import threading
import time
from datetime import datetime, timedelta

from sqlalchemy import delete, select

from app.core.config import DATA_DIR, env_int, now, settings
from app.core.database import session_scope
from app.core.scheduler import scheduler_service
from app.models import Account, CheckinLog

logger = logging.getLogger(__name__)

_MAINTENANCE_INTERVAL = 3600
_MAX_DELETE_ROWS = 1000
_MIB = 1024 * 1024
_maintenance_lock = threading.Lock()
_last_maintenance = -_MAINTENANCE_INTERVAL


def _disk_state() -> tuple[str, int | None]:
    """低磁盘空间不应被误报为健康；不向公网暴露具体容量。"""
    try:
        free_mb = shutil.disk_usage(DATA_DIR).free // _MIB
    except OSError:
        return "unknown", None
    if free_mb < 128:
        return "critical", free_mb
    if free_mb < 512:
        return "low", free_mb
    return "ok", free_mb


def _scheduler_state(status: dict) -> str:
    if not status.get("running"):
        return "stopped"
    if status.get("last_tick_error"):
        return "error"
    if status.get("overdue_runs"):
        return "overdue"
    # 首次扫描或启动恢复允许短暂的宽限时间。
    stamp = status.get("last_tick_at") or status.get("started_at")
    try:
        at = datetime.fromisoformat(stamp) if isinstance(stamp, str) else stamp
        if at is None or now() - at > timedelta(minutes=3):
            return "stalled"
    except (ValueError, TypeError):
        return "unknown"
    return "ok"


def runtime_status(*, check_database: bool = True) -> dict:
    """供已经鉴权的概览页面展示具体运行指标。"""
    database_ok = True
    if check_database:
        try:
            with session_scope() as db:
                # 检查真实业务表，而非始终成功的 SELECT 1。
                db.execute(select(Account.id).limit(1)).first()
        except Exception as exc:
            logger.warning("数据库健康检查失败 type=%s", type(exc).__name__)
            database_ok = False
    disk_state, free_mb = _disk_state()
    try:
        scheduler_state = _scheduler_state(scheduler_service.status())
    except Exception as exc:
        logger.warning("调度健康检查失败 type=%s", type(exc).__name__)
        scheduler_state = "unknown"
    return {
        "database_ok": database_ok,
        "scheduler_state": scheduler_state,
        "disk_state": disk_state,
        "disk_free_mb": free_mb,
    }


def get_health() -> tuple[dict, int]:
    """公开存活/就绪探针不泄露磁盘容量、路径、账户等内部信息。"""
    state = runtime_status()
    ready = (
        state["database_ok"]
        and state["scheduler_state"] == "ok"
        and state["disk_state"] in ("ok", "low")
    )
    return {"status": "ok" if ready else "degraded", "app": settings.app_name}, 200 if ready else 503


def maintenance_tick() -> None:
    """监测磁盘，按小时分批清理可选历史日志；默认保留全部执行记录。"""
    global _last_maintenance
    if not _maintenance_lock.acquire(blocking=False):
        return
    try:
        stamp = time.monotonic()
        if stamp - _last_maintenance < _MAINTENANCE_INTERVAL:
            return
        _last_maintenance = stamp
        at = now()
        disk_state, free_mb = _disk_state()
        if disk_state != "ok":
            logger.warning("数据目录磁盘状态=%s 可用空间(MiB)=%s", disk_state, free_mb)
        retention = env_int("PUNCHCARD_LOG_RETENTION_DAYS", 0)
        if not 1 <= retention <= 36500:
            return
        try:
            with session_scope() as db:
                cutoff = at.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(
                    days=retention
                )
                expired_logs = (
                    select(CheckinLog.id).where(CheckinLog.executed_at < cutoff)
                    .order_by(CheckinLog.executed_at)
                    .limit(_MAX_DELETE_ROWS)
                )
                result = db.execute(delete(CheckinLog).where(CheckinLog.id.in_(expired_logs)))
                if result.rowcount:
                    logger.info("已清理超过保留期的执行日志 %s 条", result.rowcount)
        except Exception as exc:
            logger.error("定期维护失败 type=%s", type(exc).__name__)
            # 临时锁冲突或磁盘异常时下一个周期再尝试，而非持续高频重试。
    finally:
        _maintenance_lock.release()
