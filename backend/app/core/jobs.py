"""共享、有界的后台任务队列：手动签到、自动签到及同步好友共用执行容量。"""
import logging
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from app.core.config import settings
from app.core.errors import public_error

logger = logging.getLogger(__name__)

MAX_QUEUED_JOBS = 32
JOB_TTL_SECONDS = 30 * 60
MAX_JOBS = 100


def worker_limit() -> int:
    """限制配置极值，避免线程数失控。"""
    return min(8, max(1, settings.max_concurrent_runs))


class JobConflict(RuntimeError):
    """该账户已有其他任务或登录会话。"""


class JobCapacityError(RuntimeError):
    """任务队列已满。"""


@dataclass
class Job:
    job_id: str
    kind: str
    account_id: int
    status: str = "running"
    result: Any = None
    error: str | None = None
    error_code: str | None = None
    created_at: float = field(default_factory=time.monotonic)
    finished_at: float | None = None

    def to_dict(self) -> dict:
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
# 固定数量的可重入条带锁，仅在登记或删除账户等短临界区使用。
_account_guards = tuple(threading.RLock() for _ in range(64))
_in_flight = 0
_executor: ThreadPoolExecutor | None = None
_accepting = True


@contextmanager
def account_guard(account_id: int):
    with _account_guards[account_id % len(_account_guards)]:
        yield


def _busy_locked(account_id: int) -> bool:
    return any(j.account_id == account_id and j.status == "running" for j in _jobs.values())


def is_account_busy(account_id: int) -> bool:
    with _guard:
        return _busy_locked(account_id)


def _purge_locked(at: float) -> None:
    finished = [j for j in _jobs.values() if j.status != "running"]
    for job in finished:
        if job.finished_at is not None and at - job.finished_at > JOB_TTL_SECONDS:
            _jobs.pop(job.job_id, None)
    if len(_jobs) > MAX_JOBS:
        finished = [j for j in finished if j.job_id in _jobs]
        finished.sort(key=lambda j: j.finished_at or j.created_at)
        for job in finished[:len(_jobs) - MAX_JOBS]:
            _jobs.pop(job.job_id, None)


def start_job(kind: str, account_id: int, fn: Callable, *args: Any) -> str:
    """登记任务；同账户排队、执行及交互登录互斥。队列满时立即拒绝。"""
    global _in_flight, _executor
    from app.services.login_sessions import login_sessions

    with account_guard(account_id):
        if login_sessions.is_active(account_id):
            raise JobConflict("该账户已有登录会话")
        with _guard:
            _purge_locked(time.monotonic())
            if _busy_locked(account_id):
                raise JobConflict("该账户已有任务正在运行，请稍后再试")
            if not _accepting or _in_flight >= MAX_QUEUED_JOBS:
                raise JobCapacityError("后台任务队列不可用或已满，请稍后重试")
            if _executor is None:
                _executor = ThreadPoolExecutor(max_workers=worker_limit(), thread_name_prefix="pc-job")
            job_id = uuid.uuid4().hex[:12]
            job = Job(job_id=job_id, kind=kind, account_id=account_id)
            _jobs[job_id] = job
            _in_flight += 1
            try:
                _executor.submit(_run_job, job, fn, args)
            except RuntimeError:
                _in_flight -= 1
                _jobs.pop(job_id, None)
                raise JobCapacityError("后台任务不可用，请稍后重试") from None
    return job_id


def _run_job(job: Job, fn: Callable, args: tuple) -> None:
    global _in_flight
    status = "success"
    result = None
    error_code = error = None
    try:
        result = fn(*args)
    except Exception as exc:  # noqa: BLE001
        status = "failed"
        logger.error("任务 %s（%s）失败 type=%s", job.job_id, job.kind, type(exc).__name__)
        error_code, error = public_error(exc, "任务执行失败")
    finally:
        with _guard:
            # 任务登记属于本代队列，旧线程不能修改重建后队列的计数。
            if _jobs.get(job.job_id) is job:
                job.result = result
                job.error_code, job.error = error_code, error
                job.status = status
                job.finished_at = time.monotonic()
                _in_flight -= 1


def get_job(job_id: str) -> Job | None:
    with _guard:
        _purge_locked(time.monotonic())
        return _jobs.get(job_id)


def active_job_count() -> int:
    with _guard:
        return _in_flight


def reset_jobs(wait: bool = True) -> None:
    """停止接受新任务、取消未执行任务；默认等待正在执行的任务退出。"""
    global _executor, _in_flight, _accepting
    with _guard:
        _accepting = False
        executor = _executor
    try:
        if executor is not None:
            executor.shutdown(wait=wait, cancel_futures=True)
    finally:
        with _guard:
            _executor = None
            _jobs.clear()
            _in_flight = 0
            _accepting = True
