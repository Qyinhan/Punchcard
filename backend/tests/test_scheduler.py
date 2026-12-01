"""调度正确性回归：短事务、补执行窗口、当日去重、租约归属、有界并发。"""
import threading
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.core import scheduler as sched
from app.core.config import now
from app.core.database import session_scope
from app.models import Account, CheckinLog, DailyRun
from app.plugins.base import CheckinResult


def _minutes_ago(minutes: int) -> str:
    """返回 ``minutes`` 分钟前的 HH:MM；跨到昨天时跳过用例（无法覆盖当天窗口）。"""
    target = now() - timedelta(minutes=minutes)
    if target.date() != now().date():
        pytest.skip("当前时间距零点过近，无法构造「当天已过期」的时间点")
    return target.strftime("%H:%M")


def _logs(account_id: int) -> list[CheckinLog]:
    with session_scope() as db:
        return list(
            db.execute(
                select(CheckinLog).where(CheckinLog.account_id == account_id)
            ).scalars()
        )


def _wait_for(predicate, timeout: float = 10.0) -> bool:
    """轮询等待条件成立。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


# ---------------- 到期判断（纯函数） ----------------

def test_due_state_covers_early_late_and_window():
    """到点/未到/补执行/超窗/已完成 各有明确状态。"""
    account = SimpleNamespace(extra_config="{}", schedule_time="09:00")
    at = datetime(2026, 3, 2, 9, 0)

    assert sched._due_state(account, at.replace(hour=8, minute=0), False)[0] == "waiting"
    assert sched._due_state(account, at, False)[0] == "due"
    # 迟到几分钟仍然执行（覆盖重启、调度延迟）
    assert sched._due_state(account, at.replace(minute=5), False)[0] == "due"
    # 超过 6 小时补执行窗口：不再执行，只记跳过原因
    assert sched._due_state(account, at.replace(hour=16), False)[0] == "missed"
    # 当天已完成：无论什么时间都不重复
    assert sched._due_state(account, at.replace(hour=23), True)[0] == "done"


def test_due_state_handles_invalid_and_plugin_override():
    """非法时间不触发；插件规划的 next_schedule_time 优先于基准时间。"""
    broken = SimpleNamespace(extra_config="{}", schedule_time="25:99")
    at = datetime(2026, 3, 2, 12, 0)
    assert sched._due_state(broken, at, False)[0] == "invalid"

    jittered = SimpleNamespace(
        extra_config='{"next_schedule_time": "10:30"}', schedule_time="09:00"
    )
    assert sched._due_state(jittered, at.replace(hour=9), False)[0] == "waiting"
    assert sched._due_state(jittered, at.replace(hour=10, minute=31), False)[0] == "due"


# ---------------- 执行与事务边界 ----------------

def test_plugin_call_runs_outside_db_transaction(admin_client, make_account, fake_plugin):
    """插件执行期间数据库仍可写：证明没有长事务占用连接。"""
    account = make_account(schedule_time="08:00")
    entered = threading.Event()
    release = threading.Event()

    def slow_checkin(_credentials, _extra):
        entered.set()
        assert release.wait(15), "测试未放行插件调用"
        return CheckinResult(True, "慢任务完成")

    fake_plugin.checkin_hook = slow_checkin
    worker = threading.Thread(target=sched.run_checkin, args=(account["id"], "manual"))
    worker.start()
    try:
        assert entered.wait(5), "插件未被调用"
        started = time.time()
        with session_scope() as db:
            db.add(
                CheckinLog(
                    account_id=account["id"],
                    account_name="并发写入",
                    platform="fake",
                    status="success",
                    message="插件执行期间写入",
                    source="manual",
                )
            )
        elapsed = time.time() - started
        assert elapsed < 5, f"插件执行期间数据库写入被阻塞 {elapsed:.1f}s"
    finally:
        release.set()
        worker.join(timeout=15)


def test_auto_run_skips_when_already_succeeded_today(admin_client, make_account):
    """同一自然日已成功执行过，自动触发不再重复。"""
    account = make_account()
    assert sched.run_checkin(account["id"], "manual").status == "success"
    assert sched._acquire_lease(account["id"], "auto") is None
    # 手动触发不受当日去重影响
    manual = sched._acquire_lease(account["id"], "manual")
    assert manual is not None
    sched._release_lease(manual)


def test_lease_steal_old_owner_cannot_release(admin_client, account):
    """租约被接管后，旧执行者既不能解锁也不能覆盖新结果。"""
    lease_old = sched._acquire_lease(account["id"], "manual")
    assert lease_old is not None

    # 模拟旧执行者卡死：租约时间被推到很久以前
    with session_scope() as db:
        acc = db.get(Account, account["id"])
        acc.running_since = now() - timedelta(hours=2)
        acc.running_heartbeat = acc.running_since

    lease_new = sched._acquire_lease(account["id"], "manual")
    assert lease_new is not None, "过期租约应可被接管"
    assert lease_new.lease_time != lease_old.lease_time

    with session_scope() as db:
        assert sched._owns_lease(db, lease_new) is True
        assert sched._owns_lease(db, lease_old) is False

    sched._release_lease(lease_old)
    with session_scope() as db:
        acc = db.get(Account, account["id"])
        assert acc.running is True, "旧执行者不得释放新持有者的锁"
        assert acc.running_since == lease_new.lease_time

    sched._release_lease(lease_new)
    with session_scope() as db:
        acc = db.get(Account, account["id"])
        assert acc.running is False
        assert acc.running_since is None


def test_scan_runs_due_account_and_dedupes(admin_client, make_account):
    """到点账户被执行一次；同日再次扫描不重复执行。"""
    account = make_account(schedule_time=_minutes_ago(3))

    sched.scheduler_service._scan_once()
    assert _wait_for(lambda: any(log.status == "success" for log in _logs(account["id"])))

    first_count = len(_logs(account["id"]))
    sched.scheduler_service._scan_once()
    time.sleep(0.3)
    assert len(_logs(account["id"])) == first_count


def test_missed_window_records_skip_once(admin_client, make_account, monkeypatch):
    """超出补执行窗口：只记录一次跳过原因，且不会真的执行。"""
    monkeypatch.setattr(sched, "_catch_up_delta", lambda: timedelta(minutes=1))
    account = make_account(schedule_time=_minutes_ago(20))

    sched.scheduler_service._scan_once()
    sched.scheduler_service._scan_once()

    logs = _logs(account["id"])
    assert len(logs) == 1, "跳过日志应当每日一条"
    assert logs[0].status == "skipped"
    assert "补执行窗口" in logs[0].message


def test_running_flag_blocks_manual_trigger(admin_client, make_account, fake_plugin):
    """执行中再次手动触发返回 409，而不是静默排队或重复执行。"""
    account = make_account()
    entered = threading.Event()
    release = threading.Event()

    def slow_checkin(_credentials, _extra):
        entered.set()
        assert release.wait(15)
        return CheckinResult(True, "完成")

    fake_plugin.checkin_hook = slow_checkin
    worker = threading.Thread(target=sched.run_checkin, args=(account["id"], "manual"))
    worker.start()
    try:
        assert entered.wait(5)
        response = admin_client.post(f"/api/accounts/{account['id']}/checkin")
        assert response.status_code == 409
        # 执行中不允许删除账户，避免日志指向已删除的账户
        assert admin_client.delete(f"/api/accounts/{account['id']}").status_code == 409
    finally:
        release.set()
        worker.join(timeout=15)


def test_shared_runner_rejects_when_full(admin_client, monkeypatch):
    """手动任务与自动签到共用容量，不会独立增长。"""
    from app.core import jobs
    monkeypatch.setattr(jobs, "MAX_QUEUED_JOBS", 1)
    gate = threading.Event()
    try:
        jobs.start_job("checkin", 999, gate.wait, 5)
        with pytest.raises(jobs.JobCapacityError):
            jobs.start_job("auto_checkin", 998, lambda: None)
    finally:
        gate.set()


@pytest.mark.parametrize("status", ["partial", "unknown"])
def test_partial_and_unknown_results_block_auto_retry(
    admin_client, make_account, fake_plugin, status
):
    """部分成功 / 状态未知：按真实状态记录，且当日自动任务不再重试。

    非幂等动作（发消息）一旦可能已生效，重复执行就是重复发送，所以这两种状态
    必须计入「今日已完成」。
    """
    account = make_account()
    fake_plugin.checkin_hook = lambda _c, _e: CheckinResult(True, "多数成功", status=status)

    outcome = sched.run_checkin(account["id"], "manual")
    assert outcome is not None
    assert outcome.status == status

    logs = _logs(account["id"])
    assert len(logs) == 1
    assert logs[0].status == status
    with session_scope() as db:
        acc = db.get(Account, account["id"])
        assert acc.last_checkin_at is not None

    assert sched._acquire_lease(account["id"], "auto") is None, "当日不应自动重试"


def test_uncertain_plugin_error_is_logged_without_leaking_secrets(
    admin_client, make_account, fake_plugin
):
    """外部动作后抛异常保守标记未知；凭证不出现在消息里。"""
    account = make_account()

    def failing(_credentials, _extra):
        raise RuntimeError("请求失败 token=super-secret-value url=https://x.test/a?sign=abc")

    fake_plugin.checkin_hook = failing
    outcome = sched.run_checkin(account["id"], "manual")
    assert outcome is not None
    assert outcome.status == "unknown"
    assert "super-secret-value" not in outcome.message
    assert "sign=abc" not in outcome.message

    logs = _logs(account["id"])
    assert len(logs) == 1
    assert "super-secret-value" not in logs[0].message


def test_clearing_logs_does_not_allow_repeat(admin_client, account, monkeypatch):
    at = datetime(2026, 3, 2, 9, 0)
    monkeypatch.setattr(sched, "now", lambda: at)
    aid = account["id"]
    assert sched.run_checkin(aid, "auto").status == "success"
    assert admin_client.delete("/api/logs", params={"account_id": aid}).status_code == 204
    assert not _logs(aid)
    assert sched.run_checkin(aid, "auto") is None


def test_auto_revalidates_enabled_time_and_queued_day(admin_client, make_account, monkeypatch):
    at = datetime(2026, 3, 2, 9, 0)
    monkeypatch.setattr(sched, "now", lambda: at)
    account = make_account(schedule_time="08:00", enabled=False)
    aid = account["id"]
    assert sched.run_checkin(aid, "auto") is None
    with session_scope() as db:
        acc = db.get(Account, aid)
        acc.enabled = True
        acc.schedule_time = "10:00"
    assert sched.run_checkin(aid, "auto") is None
    with session_scope() as db:
        db.get(Account, aid).schedule_time = "08:00"
    assert sched.run_checkin(aid, "auto", (at - timedelta(days=1)).date()) is None


def test_auto_retry_has_backoff_and_daily_limit(admin_client, account, fake_plugin, monkeypatch):
    at = datetime(2026, 3, 2, 8, 0)
    monkeypatch.setattr(sched, "now", lambda: at)
    aid = account["id"]
    fake_plugin.checkin_hook = lambda _c, _e: CheckinResult(False, "明确失败")
    assert sched.run_checkin(aid, "auto").status == "failed"
    assert sched.run_checkin(aid, "auto") is None
    at += timedelta(minutes=4)
    assert sched.run_checkin(aid, "auto") is None
    at += timedelta(minutes=1)
    assert sched.run_checkin(aid, "auto").status == "failed"
    at += timedelta(minutes=10)
    assert sched.run_checkin(aid, "auto").status == "failed"
    at += timedelta(minutes=30)
    assert sched.run_checkin(aid, "auto") is None
    assert len(_logs(aid)) == 3


def test_stale_owner_cannot_write_logs(admin_client, account):
    aid = account["id"]
    old = sched._acquire_lease(aid, "manual")
    assert old is not None
    with session_scope() as db:
        db.get(Account, aid).running_heartbeat = now() - timedelta(hours=2)
    new = sched._acquire_lease(aid, "manual")
    assert new is not None
    result = sched._record(old, "manual", time.monotonic(), "success", "旧任务")
    assert result.status == "unknown" and result.log_id is None
    assert not _logs(aid)
    sched._release_lease(new)


def test_crash_after_action_disables_auto_retry(admin_client, account, monkeypatch):
    at = datetime(2026, 3, 2, 8, 0)
    monkeypatch.setattr(sched, "now", lambda: at)
    aid = account["id"]
    lease = sched._acquire_lease(aid, "auto")
    assert lease is not None
    with session_scope() as db:
        acc = db.get(Account, aid)
        acc.running_action_started = True
    # 进程重启后实例锁已取得，恢复全部未完成任务。
    sched._recover_runs(all_running=True)
    assert sched.run_checkin(aid, "auto") is None
    assert [log.status for log in _logs(aid)] == ["unknown"]
    with session_scope() as db:
        assert db.get(Account, aid).running is False
        assert db.get(DailyRun, (aid, at.date())).status == "unknown"


def test_cross_midnight_status_uses_start_date(admin_client, make_account, fake_plugin, monkeypatch):
    at = datetime(2026, 3, 2, 23, 59)
    monkeypatch.setattr(sched, "now", lambda: at)
    account = make_account(schedule_time="23:59")
    aid = account["id"]
    execution_date = at.date()

    def finish_next_day(_c, _e):
        nonlocal at
        at += timedelta(minutes=2)
        return CheckinResult(True, "成功")

    fake_plugin.checkin_hook = finish_next_day
    assert sched.run_checkin(aid, "auto").status == "success"
    with session_scope() as db:
        assert db.get(DailyRun, (aid, execution_date)).status == "success"
        assert db.get(DailyRun, (aid, at.date())) is None
        assert _logs(aid)[0].execution_date == execution_date


def test_running_result_preserves_new_config(admin_client, make_account, fake_plugin):
    account = make_account(extra_config={"note": "before"})
    aid = account["id"]
    entered = threading.Event()
    release = threading.Event()

    def plugin(_c, _e):
        entered.set()
        assert release.wait(5)
        return CheckinResult(True, "ok")

    fake_plugin.checkin_hook = plugin
    thread = threading.Thread(target=sched.run_checkin, args=(aid, "manual"))
    thread.start()
    try:
        assert entered.wait(3)
        resp = admin_client.put(f"/api/accounts/{aid}", json={"extra_config": {"note": "after"}})
        assert resp.status_code == 200
    finally:
        release.set()
        thread.join(10)
    assert admin_client.get(f"/api/accounts/{aid}").json()["extra_config"]["note"] == "after"


def test_account_id_never_reused_and_logs_preserved(admin_client, make_account):
    old = make_account()
    aid = old["id"]
    assert sched.run_checkin(aid, "manual").status == "success"
    assert admin_client.delete(f"/api/accounts/{aid}").status_code == 204
    new = make_account()
    assert new["id"] > aid
    assert len(_logs(aid)) == 1


def test_active_run_renews_lease_and_prevents_takeover(admin_client, account, fake_plugin, monkeypatch):
    monkeypatch.setattr(sched.settings, "run_lease_seconds", 1)
    aid = account["id"]
    entered = threading.Event()
    release = threading.Event()

    def plugin(_c, _e):
        entered.set()
        assert release.wait(6)
        return CheckinResult(True, "ok")

    fake_plugin.checkin_hook = plugin
    worker = threading.Thread(target=sched.run_checkin, args=(aid, "manual"))
    worker.start()
    try:
        assert entered.wait(3)
        with session_scope() as db:
            initial = db.get(Account, aid).running_heartbeat
        assert initial is not None
        time.sleep(1.2)
        with session_scope() as db:
            assert db.get(Account, aid).running_heartbeat > initial
        assert sched._acquire_lease(aid, "manual") is None
    finally:
        release.set()
        worker.join(5)


def test_instance_lock_blocks_another_process(tmp_path, monkeypatch):
    import os
    import subprocess
    import sys

    db_path = tmp_path / "same.db"
    database_url = f"sqlite:///{db_path}"
    monkeypatch.setattr(sched.settings, "database_url", database_url)
    env = dict(os.environ, PUNCHCARD_DATABASE_URL=database_url)
    cmd = [
        sys.executable, "-c",
        "from app.core.scheduler import acquire_instance_lock; acquire_instance_lock()",
    ]
    sched.acquire_instance_lock()
    try:
        result = subprocess.run(cmd, env=env, capture_output=True, timeout=15)
        assert result.returncode != 0
        assert "占用数据目录" in result.stderr.decode("utf-8")
    finally:
        sched.release_instance_lock()
    result = subprocess.run(cmd, env=env, capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr.decode("utf-8")


def test_multi_target_details_are_persisted_and_allowlisted(admin_client, account, fake_plugin):
    import json

    fake_plugin.checkin_hook = lambda _c, _e: CheckinResult(
        True, "部分成功", status="partial", extra={
            "token": "dummy-secret",
            "targets": [
                {"target": "好友A", "status": "success", "extra": "should-not-persist"},
                {"target": "好友B", "status": "unknown", "detail": "token=x-secret-value"},
            ],
        },
    )
    assert sched.run_checkin(account["id"], "manual").status == "partial"
    details = _logs(account["id"])[0].result_details
    assert "dummy-secret" not in details
    assert "should-not-persist" not in details
    assert "x-secret-value" not in details
    assert [item["status"] for item in json.loads(details)] == ["success", "unknown"]


def test_plugin_explicit_non_retryable_failure_stops_automatic_retry(admin_client, make_account, fake_plugin, monkeypatch):
    at = datetime(2026, 3, 2, 8, 0)
    monkeypatch.setattr(sched, "now", lambda: at)
    account = make_account(schedule_time="08:00")
    fake_plugin.checkin_hook = lambda _c, _e: CheckinResult(False, "凭证失效", status="failed", retryable=False)
    assert sched.run_checkin(account["id"], "auto").status == "failed"
    at += timedelta(minutes=15)
    assert sched.run_checkin(account["id"], "auto") is None
    assert len(_logs(account["id"])) == 1
