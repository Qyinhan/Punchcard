"""好友同步 ID 协议：白名单、旧目标显式重选以及并发写入保护。"""

import json
import threading

import pytest

from app.core.database import session_scope
from app.models import Account
from app.plugins.base import CheckinResult
from app.plugins.registry import registry
from app.services.friends import MAX_FRIENDS, normalize_friends, safe_friend_avatar
from test_accounts import _wait_job

FIRST = "0:1:1234567890123456789:2234567890123456789"
SECOND = "0:1:1234567890123456789:3234567890123456789"


def _legacy_config(account_id, extra):
    with session_scope() as db:
        db.get(Account, account_id).extra_config = json.dumps(extra, ensure_ascii=False)


def _sync(client, account_id):
    response = client.post(f"/api/accounts/{account_id}/sync-friends")
    assert response.status_code == 200, response.text
    return _wait_job(client, response.json()["job_id"])


def test_object_friends_keep_same_names_and_require_explicit_new_selection(
    admin_client, account, fake_plugin, monkeypatch,
):
    account_id = account["id"]
    url = f"/api/accounts/{account_id}"
    monkeypatch.setattr(fake_plugin, "friends_use_ids", True)
    # 旧昵称甚至恰好等于新 ID，也不代表用户选择了这个 ID。
    _legacy_config(account_id, {"friends": [FIRST, "同名好友"], "targets": [FIRST], "note": "keep"})
    fake_plugin.friends_hook = lambda _creds: [
        {"id": FIRST, "name": "同名好友", "handle": "alice", "avatar": "https://cdn.example.com/photo.png?token=hidden",
         "raw": {"cookie": "private"}},
        {"id": FIRST, "name": "重复条目"},
        {"id": SECOND, "name": "同名好友", "avatar": "http://unsafe.example.com/photo.png", "handle": 123,
         "profile": "private"},
    ]
    job = _sync(admin_client, account_id)
    assert job["status"] == "success", job
    expected = [
        {"id": FIRST, "name": "同名好友", "handle": "alice", "avatar": "https://cdn.example.com/photo.png"},
        {"id": SECOND, "name": "同名好友"},
    ]
    assert job["result"] == {"friends": expected, "targets_kind": "legacy"}
    extra = admin_client.get(url).json()["extra_config"]
    assert extra == {"friends": expected, "targets": [FIRST], "targets_kind": "legacy", "note": "keep"}
    assert "private" not in str(job) and "hidden" not in str(job)

    # 普通配置修改不得标记旧名字已经迁移。
    unrelated = admin_client.put(url, json={"extra_config": {"note": "new"}})
    assert unrelated.status_code == 200
    assert unrelated.json()["extra_config"]["targets_kind"] == "legacy"

    for payload in (
        {"targets_kind": "id"},
        {"targets": [FIRST], "targets_kind": "id"},
        {"targets": ["not-in-list"]},
        {"targets": FIRST},
        {"friends": [{"id": "new", "name": "fake"}], "targets": ["new"]},
    ):
        rejected = admin_client.put(url, json={"extra_config": payload})
        assert rejected.status_code == 422, rejected.text
    assert admin_client.get(url).json()["extra_config"]["targets_kind"] == "legacy"

    selected = admin_client.put(url, json={"extra_config": {"targets": [SECOND, FIRST, SECOND]}})
    assert selected.status_code == 200, selected.text
    assert selected.json()["extra_config"]["targets"] == [SECOND, FIRST]
    assert selected.json()["extra_config"]["targets_kind"] == "id"

    # 重新同步名单不是用户重新选择目标。
    fake_plugin.friends_hook = lambda _creds: [{"id": FIRST, "name": "已改昵称"}]
    assert _sync(admin_client, account_id)["result"]["targets_kind"] == "id"
    extra = admin_client.get(url).json()["extra_config"]
    assert extra["targets"] == [SECOND, FIRST] and extra["friends"] == [{"id": FIRST, "name": "已改昵称"}]
    cleared = admin_client.put(url, json={"extra_config": {"targets": []}})
    assert cleared.status_code == 200
    assert cleared.json()["extra_config"]["targets"] == []


def test_id_targets_must_not_be_forged_at_create(admin_client, fake_plugin, monkeypatch):
    monkeypatch.setattr(fake_plugin, "friends_use_ids", True)
    account = {"platform": "fake", "name": "new", "credentials": {"username": "u", "token": "hidden"}}
    for extra in (
        {"targets": [FIRST]},
        {"targets_kind": "id"},
        {"friends": [{"id": FIRST, "name": "fake"}], "targets": [FIRST]},
    ):
        assert admin_client.post("/api/accounts", json={**account, "extra_config": extra}).status_code == 422
    assert admin_client.post("/api/accounts", json={**account, "extra_config": {"targets": []}}).status_code == 201


@pytest.mark.parametrize("invalid", [
    ["legacy-only-name"],
    [{"id": FIRST, "name": "合法"}, "legacy"],
    [{"id": "", "name": "empty id"}],
    [{"id": FIRST, "name": "\x00"}],
    [{"id": FIRST, "name": " " * 2}],
    [{"id": FIRST, "name": "a" * 129}],
    [{"id": "a" * 129, "name": "overlong"}],
    [{"id": FIRST, "name": "a"}] * (MAX_FRIENDS + 1),
])
def test_bad_object_sync_never_replaces_old_list(admin_client, account, fake_plugin, monkeypatch, invalid):
    monkeypatch.setattr(fake_plugin, "friends_use_ids", True)
    account_id = account["id"]
    original = {"friends": [{"id": FIRST, "name": "原好友"}], "targets": [FIRST], "targets_kind": "id"}
    _legacy_config(account_id, original)
    fake_plugin.friends_hook = lambda _creds: invalid
    job = _sync(admin_client, account_id)
    assert job["status"] == "failed", job
    assert admin_client.get(f"/api/accounts/{account_id}").json()["extra_config"] == original


def test_sync_keeps_concurrent_target_change(admin_client, account, fake_plugin, monkeypatch):
    monkeypatch.setattr(fake_plugin, "friends_use_ids", True)
    account_id = account["id"]
    _legacy_config(account_id, {"friends": [{"id": FIRST, "name": "旧"}], "targets": [FIRST], "targets_kind": "legacy"})
    started, release = threading.Event(), threading.Event()

    def sync(_creds):
        started.set()
        assert release.wait(5)
        return [{"id": FIRST, "name": "新"}]

    fake_plugin.friends_hook = sync
    url = f"/api/accounts/{account_id}"
    job_id = admin_client.post(url + "/sync-friends").json()["job_id"]
    try:
        assert started.wait(3)
        update = admin_client.put(url, json={"extra_config": {"targets": [FIRST]}})
        assert update.status_code == 200 and update.json()["extra_config"]["targets_kind"] == "id"
    finally:
        release.set()
    job = _wait_job(admin_client, job_id)
    assert job["status"] == "success", job
    assert job["result"]["targets_kind"] == "id"
    assert admin_client.get(url).json()["extra_config"]["targets"] == [FIRST]


def test_scheduler_formats_friend_ids_only_for_log(admin_client, account, fake_plugin, monkeypatch):
    monkeypatch.setattr(fake_plugin, "friends_use_ids", True)
    account_id = account["id"]
    _legacy_config(account_id, {
        "friends": [{"id": FIRST, "name": "同名"}, {"id": SECOND, "name": "同名"}],
        "targets": [FIRST, SECOND], "targets_kind": "id",
    })

    def checkin(_creds, extra):
        assert extra["targets"] == [FIRST, SECOND]
        return CheckinResult(True, "done", {"targets": [
            {"target": FIRST, "status": "success", "detail": ""},
            {"target": SECOND, "status": "success", "detail": ""},
        ]})

    fake_plugin.checkin_hook = checkin
    response = admin_client.post(f"/api/accounts/{account_id}/checkin")
    job = _wait_job(admin_client, response.json()["job_id"])
    assert job["status"] == "success", job
    details = admin_client.get("/api/logs").json()["items"][0]["result_details"]
    assert [row["target"] for row in details] == [f"同名（{FIRST}）", f"同名（{SECOND}）"]


def test_legacy_friend_normalization_remains_string_list():
    assert normalize_friends(["昵称", "昵称", " 真实昵称 "]) == ["昵称", " 真实昵称 "]


@pytest.mark.parametrize("url", [
    "http://cdn.example.com/a.png", "//cdn.example.com/a.png", "https://user:pw@cdn.example.com/a.png",
    "https://127.0.0.1/a.png", "https://[::1]/a.png", "https://localhost/a.png",
    "https://service.internal/a.png", "https://cdn.example.com:444/a.png", "https://cdn.example.com/a/../b.png",
    "https://cdn.example.com/\nimg", "https://cdn.example.com/\\img", "javascript:alert(1)",
])
def test_unsafe_avatar_urls_are_dropped(url):
    assert safe_friend_avatar(url) is None


def test_friends_id_plugin_metadata_must_be_boolean_and_supported(admin_client, fake_plugin, monkeypatch):
    monkeypatch.setattr(fake_plugin, "friends_use_ids", "true")
    with pytest.raises(ValueError):
        registry._validate(fake_plugin, {})
    monkeypatch.setattr(fake_plugin, "friends_use_ids", True)
    monkeypatch.setattr(fake_plugin, "friends_supported", False)
    with pytest.raises(ValueError):
        registry._validate(fake_plugin, {})
