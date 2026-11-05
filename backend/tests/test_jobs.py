"""后台任务与错误脱敏回归。"""
import threading
import time

import pytest

from app.core import jobs
from app.core.errors import public_error, redact


def test_redact_hides_secrets_and_query_strings():
    """Cookie、Bearer、键值凭证与 URL 查询串都要被打码。"""
    text = (
        "Cookie: SESSDATA=abcdef1234567890; bili_jct=zzz; "
        "Authorization: Bearer abc.def.ghi "
        "url=https://api.example.com/login?sign=deadbeef&user=alice "
        "token=super-secret token"
    )
    cleaned = redact(text)
    assert "Cookie: ***" in cleaned
    assert "abcdef1234567890" not in cleaned
    assert "abc.def.ghi" not in cleaned
    assert "sign=deadbeef" not in cleaned
    assert "super-secret" not in cleaned
    assert "api.example.com" in cleaned  # 主机名保留，便于定位


def test_redact_truncates_long_text():
    assert len(redact("x" * 5000)) <= 301


def test_public_error_classifies_failures():
    assert public_error(TimeoutError("timed out"))[0] == "timeout"
    assert public_error(ConnectionError("boom"))[0] == "network"
    assert public_error(ValueError("bad"))[0] == "internal"


def _wait_job(client, job_id: str, timeout: float = 10.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] != "running":
            return job
        time.sleep(0.05)
    raise AssertionError("任务超时")


def test_job_error_is_sanitized(admin_client):
    """任务失败时前端拿到的是脱敏文案 + 错误码，不是原始异常。"""

    def explode() -> None:
        raise RuntimeError(
            "request failed Cookie: SESSDATA=abcdef1234567890 url=https://x.test/a?sign=deadbeef"
        )

    job_id = jobs.start_job("checkin", 1, explode)
    job = _wait_job(admin_client, job_id)
    assert job["status"] == "failed"
    assert job["error_code"] == "internal"
    assert "abcdef1234567890" not in (job["error"] or "")
    assert "sign=deadbeef" not in (job["error"] or "")
    assert job["error"]


def test_unknown_job_returns_404(admin_client):
    assert admin_client.get("/api/jobs/does-not-exist").status_code == 404


def test_same_account_conflict(admin_client):
    """同一账户同时只允许一个后台任务。"""
    gate = threading.Event()
    try:
        jobs.start_job("checkin", 42, gate.wait, 5)
        with pytest.raises(jobs.JobConflict):
            jobs.start_job("checkin", 42, lambda: None)
    finally:
        gate.set()
        time.sleep(0.05)


def test_queue_capacity_is_bounded(admin_client, monkeypatch):
    """超出队列上限直接拒绝，不无限堆积线程。"""
    monkeypatch.setattr(jobs, "MAX_QUEUED_JOBS", 1)
    gate = threading.Event()
    try:
        jobs.start_job("checkin", 1, gate.wait, 5)
        with pytest.raises(jobs.JobCapacityError):
            jobs.start_job("checkin", 2, lambda: None)
    finally:
        gate.set()
        time.sleep(0.05)
