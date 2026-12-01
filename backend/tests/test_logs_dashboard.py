"""日志与概览统计：清空需要明确范围、指标口径准确。"""
from app.core.database import session_scope
from app.models import CheckinLog, DailyRun
from app.core.config import now


def _add_log(account_id: int, name: str, status: str, source: str = "auto") -> None:
    with session_scope() as db:
        if status in {"success", "partial", "unknown"}:
            day = db.get(DailyRun, (account_id, now().date()))
            if day is None:
                db.add(DailyRun(account_id=account_id, run_date=now().date(), status=status))
            elif day.status != "success":
                day.status = status
        db.add(
            CheckinLog(
                account_id=account_id,
                account_name=name,
                platform="fake",
                status=status,
                message=f"{status} 记录",
                source=source,
            )
        )


def test_clear_logs_requires_explicit_scope(admin_client, account):
    """没有过滤条件时必须显式确认，避免误触清空所有历史。"""
    _add_log(account["id"], account["name"], "success")

    assert admin_client.delete("/api/logs").status_code == 400
    # 有过滤条件即可删除
    response = admin_client.delete(f"/api/logs?account_id={account['id']}")
    assert response.status_code == 204
    assert admin_client.get("/api/logs").json()["total"] == 0
    assert admin_client.get("/api/dashboard/stats").json()["today_completed_accounts"] == 1

    _add_log(account["id"], account["name"], "failed")
    assert admin_client.delete("/api/logs?all=true").status_code == 204
    assert admin_client.get("/api/logs").json()["total"] == 0


def test_logs_filter_by_status(admin_client, account):
    _add_log(account["id"], account["name"], "success")
    _add_log(account["id"], account["name"], "failed")
    _add_log(account["id"], account["name"], "skipped")

    failed = admin_client.get("/api/logs?status=failed").json()
    assert failed["total"] == 1
    assert failed["items"][0]["status"] == "failed"


def test_dashboard_counts_executions_and_accounts_separately(admin_client, make_account):
    """today_success 是执行次数，today_success_accounts 是完成账户数。"""
    first = make_account(name="账户一")
    second = make_account(name="账户二")
    # 账户一今天成功两次（例如手动 + 定时），账户二成功一次，另有两次跳过
    _add_log(first["id"], first["name"], "success", "manual")
    _add_log(first["id"], first["name"], "success")
    _add_log(second["id"], second["name"], "success")
    _add_log(second["id"], second["name"], "skipped")
    _add_log(first["id"], first["name"], "skipped")

    stats = admin_client.get("/api/dashboard/stats").json()
    assert stats["account_total"] == 2
    assert stats["account_enabled"] == 2
    assert stats["today_success"] == 3
    assert stats["today_success_accounts"] == 2
    assert stats["today_skipped"] == 2
    assert stats["today_total"] == 5
    # 跳过不是失败：失败数只统计真正的失败执行
    assert stats["today_failed"] == 0
    assert stats["scheduler"]["running"] is False  # 测试中未启动后台 tick


def test_dashboard_partial_and_unknown_are_not_failed(admin_client, account):
    """部分完成与状态未知必须与失败分开计数，完成账户按有确定结果去重。"""
    _add_log(account["id"], account["name"], "partial")
    _add_log(account["id"], account["name"], "unknown")
    _add_log(account["id"], account["name"], "failed")

    stats = admin_client.get("/api/dashboard/stats").json()
    assert stats["today_partial"] == 1
    assert stats["today_failed"] == 1
    assert stats["today_total"] == 3
    assert stats["today_success_accounts"] == 0
    assert stats["today_completed_accounts"] == 1


def test_dashboard_scheduler_status_is_real(admin_client):
    """调度状态来自调度器实例，不是写死的字符串。"""
    scheduler = admin_client.get("/api/dashboard/stats").json()["scheduler"]
    assert scheduler["running"] is False
    assert scheduler["catch_up_minutes"] > 0
    assert "next_run_at" in scheduler


def test_log_target_details_are_bounded_and_redacted(admin_client, account):
    import json

    with session_scope() as db:
        db.add(CheckinLog(
            account_id=account["id"], account_name=account["name"],
            platform="fake", status="partial", message="token=hidden-value",
            result_details=json.dumps([
                {"target": "好友A", "status": "success", "detail": "cookie=hidden-value",
                 "credentials": {"token": "not-for-api"}},
                {"target": "invalid", "status": "other"},
                {"target": 123, "status": "failed"},
            ]),
        ))
    log = admin_client.get("/api/logs").json()["items"][0]
    assert log["message"] == "token=***"
    assert log["result_details"] == [
        {"target": "好友A", "status": "success", "detail": "cookie: ***"},
    ]
