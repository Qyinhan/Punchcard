"""签到日志 API 路由：分页查询与条件清空。"""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.errors import redact
from app.models import CheckinLog
from app.schemas.log import LogOut, LogPage

router = APIRouter(prefix="/api/logs", tags=["logs"])


def _build_filters(
    account_id: int | None, platform: str | None, status: str | None
) -> list:
    """按可选条件构造日志查询过滤条件，供查询与清空共用。

    Args:
        account_id: 按账户过滤（可选）。
        platform: 按平台过滤（可选）。
        status: 按状态过滤（可选）。

    Returns:
        SQLAlchemy 过滤条件列表。
    """
    filters = []
    if account_id is not None:
        filters.append(CheckinLog.account_id == account_id)
    if platform:
        filters.append(CheckinLog.platform == platform)
    if status:
        filters.append(CheckinLog.status == status)
    return filters


@router.get("", response_model=LogPage)
def list_logs(
    account_id: int | None = None,
    platform: str | None = None,
    status: str | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    db: Session = Depends(get_db),
) -> LogPage:
    """分页查询日志，支持按账户 / 平台 / 状态过滤，按执行时间倒序。

    Args:
        account_id: 按账户过滤（可选）。
        platform: 按平台过滤（可选）。
        status: 按状态过滤（可选）。
        page: 页码，从 1 开始。
        page_size: 每页条数。
        db: 数据库会话（依赖注入）。

    Returns:
        分页结果 LogPage。
    """
    filters = _build_filters(account_id, platform, status)
    total = db.execute(select(func.count()).select_from(CheckinLog).where(*filters)).scalar_one()
    items = (
        db.execute(
            select(CheckinLog)
            .where(*filters)
            .order_by(CheckinLog.executed_at.desc(), CheckinLog.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    return LogPage(total=total, items=[
        LogOut.model_validate(i).model_copy(update={"message": redact(i.message, limit=2000)})
        for i in items
    ])


@router.delete("", status_code=204)
def clear_logs(
    delete_all: bool = Query(False, alias="all"),
    account_id: int | None = None,
    platform: str | None = None,
    status: str | None = None,
    db: Session = Depends(get_db),
) -> None:
    """按条件删除日志。

    清空全部历史必须显式传 ``all=true``：误触一个默认参数就抹掉所有记录的
    风险，远大于少点一次按钮带来的便利。后端没有「一键全清」的 UI 入口。

    Args:
        delete_all: 显式确认清空全部日志。
        account_id: 指定账户则只删除该账户的日志（可选）。
        platform: 按平台过滤（可选）。
        status: 按状态过滤，如 ``success`` / ``failed`` / ``skipped``（可选）。
        db: 数据库会话（依赖注入）。

    Raises:
        HTTPException: 没有任何条件且未显式确认时返回 400。
    """
    filters = _build_filters(account_id, platform, status)
    if not filters and not delete_all:
        raise HTTPException(
            400, "未指定删除范围。请提供过滤条件，或显式传 all=true 清空全部日志"
        )
    db.execute(delete(CheckinLog).where(*filters))
    db.commit()
