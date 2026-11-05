"""后台任务状态查询 API 路由。"""
from fastapi import APIRouter, HTTPException

from app.core.jobs import get_job

router = APIRouter(prefix="/api/jobs", tags=["jobs"])


@router.get("/{job_id}")
def job_status(job_id: str) -> dict:
    """查询后台任务（签到 / 同步好友）的执行状态与结果。

    任务只存在内存中：进程重启后旧 job_id 会返回 404，调用方应把它当作
    「状态未知」并提示用户重新发起，而不是假设成功或失败。

    Args:
        job_id: 任务 ID。

    Returns:
        任务状态字典（错误信息已在服务端脱敏）。

    Raises:
        HTTPException: 任务不存在或已过期时返回 404。
    """
    job = get_job(job_id)
    if job is None:
        raise HTTPException(404, "任务不存在或已过期，请重新发起操作")
    return job.to_dict()
