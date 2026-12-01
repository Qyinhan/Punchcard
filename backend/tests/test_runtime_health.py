"""运行健康、维护和插件扫描的隔离回归。"""
from datetime import timedelta
import shutil

from sqlalchemy import select

from app.core import maintenance
from app.core.config import PLUGINS_DIR, now
from app.core.database import session_scope
from app.models import CheckinLog
from app.plugins.registry import registry


def test_health_checks_actual_dependencies(client, monkeypatch):
    alive = {"running": True, "last_tick_at": now().isoformat(), "last_tick_error": None}
    monkeypatch.setattr(maintenance.scheduler_service, "status", lambda: alive)
    monkeypatch.setattr(maintenance, "_disk_state", lambda: ("ok", 1000))
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"

    alive["last_tick_at"] = (now() - timedelta(minutes=10)).isoformat()
    response = client.get("/api/health")
    assert response.status_code == 503
    assert response.json() == {"status": "degraded", "app": "PunchCard"}


def test_critical_disk_degrades_health(client, monkeypatch):
    monkeypatch.setattr(
        maintenance.scheduler_service, "status",
        lambda: {"running": True, "last_tick_at": now().isoformat()},
    )
    monkeypatch.setattr(maintenance, "_disk_state", lambda: ("critical", 30))
    response = client.get("/api/health")
    assert response.status_code == 503
    assert "disk_free_mb" not in response.json()


def test_log_retention_is_opt_in(admin_client, account, monkeypatch):
    at = now()
    with session_scope() as db:
        for days in [20, 0]:
            db.add(CheckinLog(
                account_id=account["id"], account_name=account["name"],
                platform="fake", status="failed", message="test",
                executed_at=at - timedelta(days=days),
            ))
    monkeypatch.delenv("PUNCHCARD_LOG_RETENTION_DAYS", raising=False)
    monkeypatch.setattr(maintenance, "_last_maintenance", -1000000)
    maintenance.maintenance_tick()
    with session_scope() as db:
        assert len(db.execute(select(CheckinLog)).scalars().all()) == 2

    monkeypatch.setenv("PUNCHCARD_LOG_RETENTION_DAYS", "7")
    monkeypatch.setattr(maintenance, "_last_maintenance", -1000000)
    maintenance.maintenance_tick()
    with session_scope() as db:
        logs = db.execute(select(CheckinLog)).scalars().all()
        assert len(logs) == 1
        assert logs[0].executed_at == at


def test_invalid_plugin_metadata_is_isolated(admin_client):
    target = PLUGINS_DIR / "bad_metadata"
    target.mkdir(exist_ok=True)
    file = target / "plugin.py"
    file.write_text(
        'from app.plugins.base import BasePlugin\n'
        'class Bad(BasePlugin):\n'
        '    platform = "bad_metadata"\n'
        '    name = "坏插件"\n'
        '    credential_fields = [None]\n'
        '    def checkin(self, credentials, extra): pass\n'
        'plugin = Bad()\n', encoding="utf-8",
    )
    try:
        response = admin_client.post("/api/plugins/reload")
        assert response.status_code == 200
        assert registry.availability("bad_metadata") == "error"
        assert registry.get_enabled("bad_metadata") is None
        assert registry.get_enabled("fake") is not None
    finally:
        shutil.rmtree(target)
        registry.reload()


def test_scan_commit_failure_does_not_publish_snapshot(admin_client, monkeypatch):
    existing = registry.get("fake")
    def fail(_plugins):
        raise RuntimeError("模拟数据库提交失败")
    monkeypatch.setattr(registry, "_sync_db_locked", fail)
    try:
        registry.reload()
    except RuntimeError:
        pass
    else:
        raise AssertionError("应拒绝本次扫描")
    assert registry.get("fake") is existing
    assert registry.is_enabled("fake")
