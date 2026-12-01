"""签到日志 ORM 模型：记录每次签到执行的结果。"""
from datetime import date, datetime

from sqlalchemy import Date, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.config import now
from app.core.database import Base


def _execution_date(context) -> date:
    # 显式传入历史时间（导入/测试）时保留正确的任务日期。
    executed_at = context.get_current_parameters().get("executed_at")
    return (executed_at or now()).date()


class CheckinLog(Base):
    """一次签到执行记录的持久化实体。"""

    __tablename__ = "checkin_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(Integer, index=True)  # 历史记录保留，允许账户删除
    account_name: Mapped[str] = mapped_column(String(128))
    platform: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(16), index=True)  # success / partial / failed / unknown / skipped
    message: Mapped[str] = mapped_column(Text, default="")
    # auto / manual
    source: Mapped[str] = mapped_column(String(16), default="auto")
    executed_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    execution_date: Mapped[date] = mapped_column(Date, default=_execution_date, index=True)
    result_details: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
