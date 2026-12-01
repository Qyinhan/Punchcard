"""API 请求/响应数据模型：签到日志相关。"""
import json
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, field_validator

from app.core.errors import redact


class TargetOutcome(BaseModel):
    target: str
    status: Literal["success", "failed", "partial", "unknown"]
    detail: str = ""


class LogOut(BaseModel):
    """单条签到日志响应体。"""

    id: int
    account_id: int
    account_name: str
    platform: str
    status: str
    message: str
    source: str
    executed_at: datetime
    execution_date: date
    duration_ms: int
    result_details: list[TargetOutcome] | None = None

    @field_validator("result_details", mode="before")
    @classmethod
    def safe_details(cls, value):
        """兼容旧日志并仅输出有限的非敏感目标结果。"""
        try:
            rows = json.loads(value) if isinstance(value, str) else value
        except (TypeError, ValueError):
            return None
        if not isinstance(rows, list):
            return None
        return [
            {
                "target": redact(row["target"], 128),
                "status": row["status"],
                "detail": redact(row.get("detail", ""), 240),
            }
            for row in rows[:200]
            if isinstance(row, dict)
            and isinstance(row.get("target"), str)
            and row.get("status") in ("success", "failed", "partial", "unknown")
        ] or None

    model_config = {"from_attributes": True}


class LogPage(BaseModel):
    """日志分页响应体。"""

    total: int
    items: list[LogOut]
