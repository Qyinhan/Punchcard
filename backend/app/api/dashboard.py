"""仪表盘 API 路由：提供概览统计数据。"""
from datetime import timedelta

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import now
from app.core.database import get_db
from app.core.scheduler import scheduler_service
from app.models import Account, CheckinLog
from app.plugins.registry import registry

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])


def _count(db: Session, model, *filters) -> int:
    """统计满足条件的记录数。"""
    stmt = select(func.count()).select_from(model)
    if filters:
        stmt = stmt.where(*filters)
    return db.execute(stmt).scalar_one()


def _count_distinct_accounts(db: Session, *filters) -> int:
    """统计满足条件的日志涉及的**不同账户**数量。"""
    stmt = select(func.count(func.distinct(CheckinLog.account_id))).where(*filters)
    return db.execute(stmt).scalar_one()


@router.get("/stats")
def stats(db: Session = Depends(get_db)) -> dict:
    """汇总概览统计。

    口径区分（前端文案必须与此一致）：
    - ``today_success``：今日**成功执行次数**（同一天重复执行会各计一次）；
    - ``today_success_accounts``：今日**成功账户数**（按账户去重）；
    - ``today_partial``：今日**部分完成次数**（多目标任务只有部分成功）；
    - ``today_completed_accounts``：今日已有确定结果的账户数（成功 + 部分 + 未知，
      状态未知也算完成，避免引导用户重复执行非幂等动作）；
    - ``today_failed``：今日失败次数（不包含部分完成与跳过）；
    - ``today_skipped``：超过补执行窗口或插件不可用而被跳过的次数。

    调度状态来自调度器的真实运行状态，不是写死的常量。
    """
    account_total = _count(db, Account)
    account_enabled = _count(db, Account, Account.enabled.is_(True))
    today_start = now().replace(hour=0, minute=0, second=0, microsecond=0)
    today_total = _count(db, CheckinLog, CheckinLog.executed_at >= today_start)
    today_success = _count(
        db,
        CheckinLog,
        CheckinLog.executed_at >= today_start,
        CheckinLog.status == "success",
    )
    today_partial = _count(
        db,
        CheckinLog,
        CheckinLog.executed_at >= today_start,
        CheckinLog.status == "partial",
    )
    today_unknown = _count(
        db,
        CheckinLog,
        CheckinLog.executed_at >= today_start,
        CheckinLog.status == "unknown",
    )
    today_success_accounts = _count_distinct_accounts(
        db,
        CheckinLog.executed_at >= today_start,
        CheckinLog.status == "success",
    )
    today_completed_accounts = _count_distinct_accounts(
        db,
        CheckinLog.executed_at >= today_start,
        CheckinLog.status.in_(("success", "partial", "unknown")),
    )
    today_skipped = _count(
        db,
        CheckinLog,
        CheckinLog.executed_at >= today_start,
        CheckinLog.status == "skipped",
    )
    week_success = _count(
        db,
        CheckinLog,
        CheckinLog.executed_at >= today_start - timedelta(days=7),
        CheckinLog.status == "success",
    )
    return {
        "account_total": account_total,
        "account_enabled": account_enabled,
        "plugin_count": len(registry.all()),
        "today_total": today_total,
        "today_success": today_success,
        "today_success_accounts": today_success_accounts,
        "today_partial": today_partial,
        "today_completed_accounts": today_completed_accounts,
        "today_skipped": today_skipped,
        "today_failed": today_total - today_success - today_partial - today_unknown - today_skipped,
        "week_success": week_success,
        "scheduler": scheduler_service.status(),
    }
