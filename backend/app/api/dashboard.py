"""概览：执行次数来自日志，账户每日状态来自独立运行记录。"""
from datetime import timedelta

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import now
from app.core.database import get_db
from app.core.maintenance import runtime_status
from app.core.scheduler import scheduler_service
from app.models import Account, CheckinLog, DailyRun
from app.plugins.registry import registry

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])


def _count(db: Session, model, *filters) -> int:
    return db.execute(select(func.count()).select_from(model).where(*filters)).scalar_one()


@router.get("/stats")
def stats(db: Session = Depends(get_db)) -> dict:
    """历史记录可清理，但不改变今日是否已经执行的状态。"""
    today = now().date()
    counts = dict(
        db.execute(
            select(CheckinLog.status, func.count())
            .where(CheckinLog.execution_date == today)
            .group_by(CheckinLog.status)
        ).all()
    )
    completed = (DailyRun.run_date == today, DailyRun.status.in_(("success", "partial", "unknown")))
    enabled_completed = db.execute(
        select(func.count()).select_from(DailyRun)
        .join(Account, Account.id == DailyRun.account_id)
        .where(*completed, Account.enabled.is_(True))
    ).scalar_one()
    return {
        "account_total": _count(db, Account),
        "account_enabled": _count(db, Account, Account.enabled.is_(True)),
        "plugin_count": len(registry.all()),
        "today_total": sum(counts.values()),
        "today_success": counts.get("success", 0),
        "today_success_accounts": _count(
            db, DailyRun, DailyRun.run_date == today, DailyRun.status == "success"
        ),
        "today_partial": counts.get("partial", 0),
        "today_unknown": counts.get("unknown", 0),
        "today_completed_accounts": _count(db, DailyRun, *completed),
        "today_enabled_completed_accounts": enabled_completed,
        "today_skipped": counts.get("skipped", 0),
        "today_failed": counts.get("failed", 0),
        "week_success": _count(
            db, CheckinLog, CheckinLog.execution_date >= today - timedelta(days=6),
            CheckinLog.execution_date <= today, CheckinLog.status == "success",
        ),
        "scheduler": scheduler_service.status(),
        "runtime": runtime_status(check_database=False),
    }
