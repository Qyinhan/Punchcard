"""后台任务注册表：用于登录、同步好友、手动签到等需要交互/耗时的操作。

前端通过轮询 ``GET /api/jobs/{id}`` 获取结果。设计边界：

- **有界**：固定大小的线程池 + 队列上限，超出直接拒绝（503），不会无限创建
  daemon thread 把进程拖垮。
- **有主**：同一账户同一时刻只允许一个任务，冲突返回 409。
- **有寿命**：任务在内存中保留 ``JOB_TTL_SECONDS``，过期清理；任务与线程都不
  跨进程持久化，进程重启后旧 job_id 一律 404（前端据此显示「状态未知」，
  而不是假装成功）。
- **不泄露**：异常统一走 :func:`public_error` 脱敏，错误码与文案分开返回。
"""
import logging
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from app.core.errors import public_error

logger = logging.getLogger(__name__)

# 同时执行的任务数上限
MAX_CONCURRENT_JOBS = 4
# 排队上限（含正在执行）；超出即拒绝，保护进程资源
MAX_QUEUED_JOBS = 32
# 任务结果在内存中的保留时长
JOB_TTL_SECONDS = 30 * 60
# 保留的任务条数上限
MAX_JOBS = 100


class JobConflict(RuntimeError):
    """该账户已有任务在运行。"""


class JobCapacityError(RuntimeError):
    """任务队列已满。"""


@dataclass
class Job:
    """后台任务的状态与结果。"""

    job_id: str
    kind: str
    account_id: int
    status: str = "running"  # running / success / failed
    result: Any = None
    error: str | None = None
    error_code: str | None = None
    created_at: float = field(default_factory=time.time)
    finished_at: float | None = None

    def to_dict(self) -> dict:
        """序列化为前端契约（不含任何内部对象引用）。"""
        return {
            "job_id": self.job_id,
            "kind": self.kind,
            "account_id": self.account_id,
            "status": self.status,
            "result": self.result,
            "error": self.error,
            "error_code": self.error_code,
        }


_jobs: dict[str, Job] = {}
_guard = threading.Lock()
# 已提交但尚未结束（含排队）的任务数，用于容量控制
_in_flight = 0
_executor: ThreadPoolExecutor | None = None


def _get_executor() -> ThreadPoolExecutor:
    """惰性创建线程池，便于测试与关闭后重建。"""
    global _executor
    with _guard:
        if _executor is None:
            _executor = ThreadPoolExecutor(
                max_workers=MAX_CONCURRENT_JOBS, thread_name_prefix="pc-job"
            )
        return _executor


def _purge_locked(now: float) -> None:
    """清理过期与超量的已完成任务（必须在持有 ``_guard`` 时调用）。"""
    finished = [j for j in _jobs.values() if j.status != "running"]
    for job in finished:
        if job.finished_at is not None and now - job.finished_at > JOB_TTL_SECONDS:
            _jobs.pop(job.job_id, None)
    if len(_jobs) > MAX_JOBS:
        finished.sort(key=lambda j: j.finished_at or j.created_at)
        overflow = len(_jobs) - MAX_JOBS
        for job in finished[:overflow]:
            _jobs.pop(job.job_id, None)


def start_job(kind: str, account_id: int, fn: Callable, *args: Any) -> str:
    """启动后台任务，返回 job_id。

    Args:
        kind: 任务类型标识（``checkin`` / ``sync_friends``）。
        account_id: 归属账户 ID，用于同账户互斥。
        fn: 实际执行的函数。
        *args: 传给 ``fn`` 的位置参数。

    Returns:
        新任务的 job_id。

    Raises:
        JobConflict: 该账户已有任务在运行。
        JobCapacityError: 任务队列已满。
    """
    global _in_flight
    executor = _get_executor()
    with _guard:
        now = time.time()
        _purge_locked(now)
        if any(j.account_id == account_id and j.status == "running" for j in _jobs.values()):
            raise JobConflict("该账户已有任务正在运行，请稍后再试")
        if _in_flight >= MAX_QUEUED_JOBS:
            raise JobCapacityError("后台任务队列已满，请稍后重试")
        job_id = uuid.uuid4().hex[:12]
        _jobs[job_id] = Job(job_id=job_id, kind=kind, account_id=account_id)
        _in_flight += 1
    try:
        executor.submit(_run_job, job_id, fn, args)
    except RuntimeError:
        # 线程池已关闭（进程退出中）：回滚占位，避免计数泄漏
        with _guard:
            _in_flight -= 1
            _jobs.pop(job_id, None)
        raise JobCapacityError("后台任务不可用，请稍后重试")
    return job_id


def _run_job(job_id: str, fn: Callable, args: tuple) -> None:
    """在线程池中执行任务并回写状态。"""
    global _in_flight
    job = _jobs.get(job_id)
    try:
        if job is None:
            return
        try:
            result = fn(*args)
            job.result = result
            job.status = "success"
        except Exception as exc:  # noqa: BLE001  任务失败只回写状态，不中断进程
            logger.exception("任务 %s（%s）失败", job_id, job.kind)
            job.error_code, job.error = public_error(exc, "任务执行失败")
            job.status = "failed"
        finally:
            job.finished_at = time.time()
    finally:
        with _guard:
            # reset_jobs() 会把计数清零；这里不能减成负数，否则容量判断失效
            _in_flight = max(0, _in_flight - 1)


def get_job(job_id: str) -> Job | None:
    """按 job_id 查询任务；不存在（含重启后丢失）返回 None。"""
    with _guard:
        job = _jobs.get(job_id)
        if job is not None:
            _purge_locked(time.time())
        return _jobs.get(job_id) if job is not None else None


def reset_jobs() -> None:
    """清空任务表并关闭线程池（进程退出/测试使用）。"""
    global _executor, _in_flight
    with _guard:
        _jobs.clear()
        _in_flight = 0
        executor, _executor = _executor, None
    if executor is not None:
        executor.shutdown(wait=False, cancel_futures=True)
