"""插件生命周期回归：新增平台、停用、移走、加载失败与通用配置字段。

覆盖 DeepSeek.md 第 8 节的核心场景：
1. 新增平台只放一个目录即可接入（核心无平台名硬编码）；
2. 停用平台后不再自动执行，其他平台不受影响；
3. 移走插件目录后账户数据保留、标记不可执行、恢复后重新可用；
4. 单个插件加载失败不影响其他插件，且该平台不可执行（fail closed）；
5. 插件声明的配置字段由核心通用校验并落库。
"""
import shutil
import time
from datetime import timedelta
from pathlib import Path

from sqlalchemy import select

from app.core.config import PLUGINS_DIR, now
from app.core.database import session_scope
from app.core.scheduler import scheduler_service
from app.models import CheckinLog, Plugin
from app.plugins.registry import registry

NEW_PLUGIN_SOURCE = '''
"""测试用新增平台插件：只用现有表单能力，不访问网络。"""
from app.plugins.base import BasePlugin, CheckinResult, FieldSpec


class NewbiePlugin(BasePlugin):
    platform = "newbie"
    name = "新平台"
    description = "测试新增平台接入"
    credential_fields = [
        FieldSpec(key="api_key", label="API Key", type="password", required=True),
    ]
    default_schedule_time = "07:30"

    def checkin(self, credentials, extra):
        return CheckinResult(True, "newbie ok")


plugin = NewbiePlugin()
'''

PEER_PLUGIN_SOURCE = '''
from app.plugins.base import BasePlugin, CheckinResult, FieldSpec


class PeerPlugin(BasePlugin):
    platform = "peer"
    name = "并行平台"
    description = "用于验证停用一个平台不影响其他平台"
    credential_fields = [FieldSpec(key="token", label="令牌", type="password")]

    def checkin(self, credentials, extra):
        return CheckinResult(True, "peer ok")


plugin = PeerPlugin()
'''


def _write_plugin(dirname: str, source: str) -> Path:
    """在隔离的插件目录写入一个平台插件，返回目录路径。"""
    target = PLUGINS_DIR / dirname
    target.mkdir(parents=True, exist_ok=True)
    (target / "plugin.py").write_text(source, encoding="utf-8")
    return target


def _remove_dir(path: Path) -> None:
    """删除插件目录（不存在时忽略）。"""
    if path.exists():
        shutil.rmtree(path)


def _wait_for(predicate, timeout: float = 10.0) -> bool:
    """轮询等待条件成立。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def _wait_job(client, job_id: str, timeout: float = 10.0) -> dict:
    """轮询后台任务直到结束。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] != "running":
            return job
        time.sleep(0.05)
    raise AssertionError(f"任务 {job_id} 超时未结束")


def _minutes_ago(minutes: int) -> str:
    """返回 N 分钟前的 HH:MM；跨到昨天时跳过用例。"""
    target = now() - timedelta(minutes=minutes)
    if target.date() != now().date():
        import pytest

        pytest.skip("当前时间距零点过近，无法构造「当天已过期」的时间点")
    return target.strftime("%H:%M")


def _logs(account_id: int) -> list[CheckinLog]:
    with session_scope() as db:
        return list(
            db.execute(select(CheckinLog).where(CheckinLog.account_id == account_id)).scalars()
        )


def _set_schedule(account_id: int, value: str) -> None:
    """直接改库里的计划时间，避免依赖插件在线的更新接口。"""
    from app.models import Account

    with session_scope() as db:
        acc = db.get(Account, account_id)
        assert acc is not None
        acc.schedule_time = value
        acc.extra_config = "{}"


# ---------------- 新增平台 ----------------

def test_new_plugin_is_discovered_and_runs_without_core_changes(admin_client):
    """新增平台只需放入插件目录：出现在平台列表、可建账户、可执行。"""
    target = _write_plugin("newbie", NEW_PLUGIN_SOURCE)
    try:
        registry.reload()
        plugins = {item["platform"]: item for item in admin_client.get("/api/plugins").json()}
        assert "newbie" in plugins
        assert plugins["newbie"]["name"] == "新平台"
        assert [f["key"] for f in plugins["newbie"]["credential_fields"]] == ["api_key"]

        created = admin_client.post(
            "/api/accounts",
            json={
                "platform": "newbie",
                "name": "新平台账户",
                "credentials": {"api_key": "k-1"},
                "schedule_time": "07:30",
            },
        )
        assert created.status_code == 201, created.text
        account = created.json()
        assert account["plugin_state"] == "ok"
        assert account["platform_name"] == "新平台"

        response = admin_client.post(f"/api/accounts/{account['id']}/checkin")
        assert response.status_code == 202, response.text
        job = _wait_job(admin_client, response.json()["job_id"])
        assert job["status"] == "success", job
        assert job["result"]["status"] == "success"
    finally:
        _remove_dir(target)
        registry.reload()


# ---------------- 停用平台 ----------------

def test_disabled_plugin_stops_auto_runs_but_other_platforms_continue(
    admin_client, make_account
):
    """停用一个平台：它不再自动执行；另一个平台照常执行。"""
    peer_dir = _write_plugin("peer", PEER_PLUGIN_SOURCE)
    try:
        registry.reload()
        fake_account = make_account(schedule_time=_minutes_ago(1))
        peer_account = admin_client.post(
            "/api/accounts",
            json={
                "platform": "peer",
                "name": "并行账户",
                "credentials": {"token": "t"},
                "schedule_time": _minutes_ago(1),
            },
        ).json()

        assert admin_client.put("/api/plugins/fake", json={"enabled": False}).status_code == 200

        scheduler_service._scan_once()

        assert _wait_for(lambda: any(log.status == "success" for log in _logs(peer_account["id"])))
        time.sleep(0.3)
        assert _logs(fake_account["id"]) == [], "停用平台不应产生任何自动执行记录"

        # 账户仍在，界面能拿到「已停用」状态；手动执行被明确拒绝
        detail = admin_client.get(f"/api/accounts/{fake_account['id']}").json()
        assert detail["plugin_state"] == "disabled"
        refused = admin_client.post(f"/api/accounts/{fake_account['id']}/checkin")
        assert refused.status_code == 400
        assert "停用" in refused.json()["detail"]
    finally:
        admin_client.put("/api/plugins/fake", json={"enabled": True})
        _remove_dir(peer_dir)
        registry.reload()


# ---------------- 移走插件 ----------------

def test_removed_plugin_keeps_data_fails_closed_and_can_be_restored(
    admin_client, account
):
    """移走插件目录：账户与凭证保留、标记缺失、不执行；放回后恢复可用。"""
    plugin_dir = PLUGINS_DIR / "fake"
    original = (plugin_dir / "plugin.py").read_text(encoding="utf-8")
    account_id = account["id"]
    try:
        shutil.rmtree(plugin_dir)
        registry.reload()

        assert not registry.has("fake")
        detail = admin_client.get(f"/api/accounts/{account_id}").json()
        assert detail["plugin_state"] == "missing"
        # 展示名回退到数据库记录，界面不会只剩一个裸标识
        assert detail["platform_name"] == "测试平台"
        assert detail["has_credentials"] is True

        refused = admin_client.post(f"/api/accounts/{account_id}/checkin")
        assert refused.status_code == 400
        assert "缺失" in refused.json()["detail"]

        # 非平台相关字段仍可修改；依赖插件元数据的写入被拒绝
        renamed = admin_client.put(f"/api/accounts/{account_id}", json={"name": "改名后"})
        assert renamed.status_code == 200, renamed.text
        rejected = admin_client.put(
            f"/api/accounts/{account_id}", json={"credentials": {"token": "new"}}
        )
        assert rejected.status_code == 409
        assert admin_client.put(
            f"/api/accounts/{account_id}", json={"schedule_time": "09:00"}
        ).status_code == 409

        # 调度 fail closed：到期时记录一次跳过原因，而不是执行插件
        _set_schedule(account_id, _minutes_ago(1))
        scheduler_service._scan_once()
        assert _wait_for(lambda: any(log.status == "skipped" for log in _logs(account_id)))
        assert not any(log.status == "success" for log in _logs(account_id))
        assert "插件缺失" in _logs(account_id)[0].message

        # 平台页显示残留记录与账户数，便于恢复
        diagnostics = admin_client.get("/api/plugins/diagnostics").json()
        assert any(
            item["platform"] == "fake" and item["account_count"] == 1
            for item in diagnostics["orphans"]
        )
    finally:
        _write_plugin("fake", original)
        registry.reload()

    restored = admin_client.get(f"/api/accounts/{account_id}").json()
    assert restored["plugin_state"] == "ok"

    response = admin_client.post(f"/api/accounts/{account_id}/checkin")
    assert response.status_code == 202, response.text
    job = _wait_job(admin_client, response.json()["job_id"])
    assert job["result"]["status"] == "success"


# ---------------- 插件错误隔离 ----------------

def test_plugin_import_error_is_isolated_and_marked_error(admin_client, account):
    """单个插件文件损坏：标记加载失败且不可执行，其他平台与账户数据不受影响。"""
    peer_dir = _write_plugin("peer", PEER_PLUGIN_SOURCE)
    plugin_file = PLUGINS_DIR / "fake" / "plugin.py"
    original = plugin_file.read_text(encoding="utf-8")
    try:
        registry.reload()
        assert registry.availability("peer") == "ok"

        plugin_file.write_text("this is not valid python !!!", encoding="utf-8")
        registry.reload()

        assert registry.availability("fake") == "error"
        assert registry.has("fake"), "加载失败仍保留旧实例用于展示"
        assert registry.load_failure("fake"), "应记录可定位的失败原因"
        assert registry.availability("peer") == "ok", "单个插件失败不能影响其他插件"

        plugins = {item["platform"]: item for item in admin_client.get("/api/plugins").json()}
        assert plugins["fake"]["state"] == "error"
        assert plugins["fake"]["error"]

        detail = admin_client.get(f"/api/accounts/{account['id']}").json()
        assert detail["plugin_state"] == "error"
        refused = admin_client.post(f"/api/accounts/{account['id']}/checkin")
        assert refused.status_code == 400
        assert "加载失败" in refused.json()["detail"]
    finally:
        plugin_file.write_text(original, encoding="utf-8")
        _remove_dir(peer_dir)
        registry.reload()

    assert registry.availability("fake") == "ok"


def test_sensitive_config_field_is_rejected():
    """配置字段落库为明文，声明为敏感字段的插件必须被拒绝加载。"""
    from app.plugins.base import BasePlugin, CheckinResult, FieldSpec

    class BadPlugin(BasePlugin):
        platform = "bad-config"
        name = "错误配置"
        config_fields = [FieldSpec(key="secret", label="秘密", sensitive=True)]

        def checkin(self, credentials, extra):
            return CheckinResult(True, "never")

    from app.plugins.registry import PluginRegistry

    try:
        PluginRegistry._validate(BadPlugin(), {})
    except ValueError as exc:
        assert "敏感" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("敏感配置字段应被拒绝")


# ---------------- 通用配置字段 ----------------

def test_config_defaults_validation_and_merge(admin_client, make_account):
    """配置字段有默认值、类型校验与合并语义，未知键（好友等）不会被覆盖。"""
    account = make_account()
    extra = account["extra_config"]
    assert extra["note"] == ""
    assert extra["retries"] == 1
    assert extra["mode"] == "default"
    assert extra["notify"] is False
    assert extra["channels"] == []

    bad_select = admin_client.post(
        "/api/accounts",
        json={
            "platform": "fake",
            "name": "非法配置",
            "credentials": {"username": "u", "token": "t"},
            "extra_config": {"mode": "不存在的模式"},
        },
    )
    assert bad_select.status_code == 422
    assert "执行模式" in bad_select.json()["detail"]

    bad_number = admin_client.post(
        "/api/accounts",
        json={
            "platform": "fake",
            "name": "非法数字",
            "credentials": {"username": "u", "token": "t"},
            "extra_config": {"retries": "很多次"},
        },
    )
    assert bad_number.status_code == 422

    updated = admin_client.put(
        f"/api/accounts/{account['id']}",
        json={
            "extra_config": {
                "note": "备忘",
                "retries": "3",
                "notify": True,
                "channels": ["email"],
                "targets": ["好友A"],
            }
        },
    )
    assert updated.status_code == 200, updated.text
    saved = updated.json()["extra_config"]
    assert saved["note"] == "备忘"
    assert saved["retries"] == 3
    assert saved["notify"] is True
    assert saved["channels"] == ["email"]
    assert saved["targets"] == ["好友A"], "未声明的键必须保留（合并语义）"

    # 只提交部分配置时，其余键保持原值
    partial = admin_client.put(
        f"/api/accounts/{account['id']}", json={"extra_config": {"note": "改过"}}
    )
    assert partial.status_code == 200
    assert partial.json()["extra_config"]["retries"] == 3
    assert partial.json()["extra_config"]["targets"] == ["好友A"]

    cleared = admin_client.put(
        f"/api/accounts/{account['id']}", json={"extra_config": {"channels": []}}
    )
    assert cleared.status_code == 200
    assert cleared.json()["extra_config"]["channels"] == []


def test_unknown_platform_is_never_enabled():
    """未加载的平台不能被推断为已启用（fail closed）。"""
    assert registry.is_enabled("does-not-exist") is False
    assert registry.availability("does-not-exist") == "missing"


def test_existing_plugin_rows_are_not_deleted(admin_client):
    """扫描不会清理数据库中的插件记录（移走插件后仍需保留恢复线索）。"""
    with session_scope() as db:
        db.add(Plugin(platform="ghost", name="已移除平台", enabled=True))
    registry.reload()
    with session_scope() as db:
        assert db.get(Plugin, "ghost") is not None
    diagnostics = admin_client.get("/api/plugins/diagnostics").json()
    assert any(item["platform"] == "ghost" for item in diagnostics["orphans"])
