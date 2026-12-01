"""Offline maintenance tests; every DB, key and plugin lives under tmp_path."""

import os
import shutil
import sqlite3
import sys
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import backup
import release


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch):
    for name in ("PUNCHCARD_DATABASE_URL", "PUNCHCARD_SECRET_KEY", "PUNCHCARD_DATA_DIR"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture()
def data(tmp_path):
    path = tmp_path / "data"
    plugin = path / "plugins" / "fake"
    plugin.mkdir(parents=True)
    (plugin / "plugin.py").write_text("name = 'example'\n")
    key = Fernet.generate_key()
    (path / "secret.key").write_bytes(key)
    db = sqlite3.connect(path / "punchcard.db")
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA wal_autocheckpoint=0")
    db.execute("CREATE TABLE accounts (credentials TEXT NOT NULL)")
    db.execute("INSERT INTO accounts VALUES (?)", (Fernet(key).encrypt(b"{}").decode(),))
    db.commit()
    try:
        yield path, key, db
    finally:
        db.close()


def test_wal_backup_and_verification(data, tmp_path):
    path, _key, db = data
    assert (path / "punchcard.db-wal").exists()
    snapshot = backup.create_backup(path, tmp_path / "backups")
    assert backup.verify_snapshot(snapshot) == 1
    assert (snapshot / "plugins/fake/plugin.py").read_text() == "name = 'example'\n"
    assert snapshot.stat().st_mode & 0o777 == 0o700
    assert (snapshot / "secret.key").stat().st_mode & 0o777 == 0o600
    assert db.execute("SELECT count(*) FROM accounts").fetchone()[0] == 1
    (snapshot / "plugins/fake/plugin.py").write_text("changed")
    with pytest.raises(ValueError, match="校验"):
        backup.verify_snapshot(snapshot)


def test_key_mismatch_has_no_published_backup(data, tmp_path):
    path, key, db = data
    wrong = tmp_path / "wrong.key"
    wrong.write_bytes(Fernet.generate_key())
    output = tmp_path / "backups"
    with pytest.raises(ValueError, match="无法解密"):
        backup.create_backup(path, output, key_file=wrong)
    assert not list(output.iterdir())
    assert (path / "secret.key").read_bytes() == key
    assert db.execute("SELECT count(*) FROM accounts").fetchone()[0] == 1


def test_external_key_matches_environment(data, tmp_path, monkeypatch):
    path, key, _db = data
    # Runtime key override is authoritative even if stale file exists.
    (path / "secret.key").write_bytes(Fernet.generate_key())
    monkeypatch.setenv("PUNCHCARD_SECRET_KEY", key.decode())
    result = backup.create_backup(path, tmp_path / "backups")
    assert backup.verify_snapshot(result) == 1
    assert (result / "secret.key").read_bytes() == key


def test_no_copy_of_plugin_symlink(data, tmp_path):
    path, _key, _db = data
    (path / "plugins" / "bad").symlink_to(tmp_path, target_is_directory=True)
    output = tmp_path / "backups"
    with pytest.raises(ValueError, match="符号链接"):
        backup.create_backup(path, output)
    assert not list(output.iterdir())


def test_retention_keeps_unrecognized_and_invalid_snapshots(data, tmp_path):
    path, _key, _db = data
    output = tmp_path / "backups"
    copies = [backup.create_backup(path, output) for _ in range(5)]
    unknown = output / "unrelated"
    unknown.mkdir()
    invalid = copies[0]
    (invalid / "manifest.json").write_text("{}")
    backup.retain_backups(output, 2, copies[-1])
    assert unknown.exists() and invalid.exists() and copies[-1].exists()
    assert 2 <= sum(p.exists() for p in copies[1:]) <= 3


def test_current_switch_rejects_unprepared_and_regular_file(tmp_path):
    target = tmp_path / "releases" / "first"
    target.mkdir(parents=True)
    with pytest.raises(ValueError, match="prepare"):
        release.switch_current(tmp_path, target)
    (target / ".prepared").write_text("ok")
    release.switch_current(tmp_path, target)
    assert release.current_release(tmp_path) == target
    new = tmp_path / "releases" / "second"
    new.mkdir()
    (new / ".prepared").write_text("ok")
    release.switch_current(tmp_path, new)
    assert release.current_release(tmp_path) == new
    assert target.exists()
    assert not list(tmp_path.glob(".current-*"))


def test_plugin_upgrade_refuses_user_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(release, "BUNDLED", {"douyin"})
    previous = tmp_path / "old"
    target = tmp_path / "new"
    for version, content in ((previous, "old"), (target, "new")):
        directory = version / "bundled" / "douyin"
        directory.mkdir(parents=True)
        (directory / "plugin.py").write_text(content)
    data = tmp_path / "data"
    data.mkdir()
    (data / "plugins").mkdir()
    installed = data / "plugins" / "douyin"
    shutil.copytree(previous / "bundled" / "douyin", installed)
    (data / "plugins" / "custom").mkdir()
    assert release.planned_plugins(data, target, previous) == [
        (installed, target / "bundled" / "douyin")
    ]
    (installed / "plugin.py").write_text("custom")
    with pytest.raises(ValueError, match="用户修改"):
        release.planned_plugins(data, target, previous)
    assert (installed / "plugin.py").read_text() == "custom"
    assert (data / "plugins" / "custom").exists()


def test_migration_only_touches_snapshot_copy(data, tmp_path):
    path, _key, db = data
    snapshot = backup.create_backup(path, tmp_path / "backups")
    target = tmp_path / "release"
    backend = target / "backend"
    (backend / ".venv/bin").mkdir(parents=True)
    (backend / ".venv/bin/python").symlink_to(sys.executable)
    app = backend / "app/core"
    app.mkdir(parents=True)
    (app / "database.py").write_text(
        "import os, sqlite3\n"
        "def init_db():\n"
        "    db = sqlite3.connect(os.environ['PUNCHCARD_DATABASE_URL'][10:])\n"
        "    db.execute('PRAGMA user_version=1')\n"
        "    db.commit()\n    db.close()\n"
    )
    assert release.migrate_copy(target, snapshot) == (0, 1)
    assert db.execute("PRAGMA user_version").fetchone() == (0,)
    assert backup.verify_snapshot(snapshot) == 1


def test_in_place_upgrade_accepts_exact_known_releases(tmp_path, monkeypatch):
    """非版本化安装支持两个已知基线，仍不可覆盖任意编辑。"""
    import json
    monkeypatch.setattr(release, "BUNDLED", {"bilibili"})
    data = tmp_path / "data"
    installed = data / "plugins" / "bilibili"
    new = tmp_path / "release" / "bundled" / "bilibili"
    installed.mkdir(parents=True)
    new.mkdir(parents=True)
    (installed / "plugin.py").write_text("old2")
    (new / "plugin.py").write_text("new")
    baseline = {"bilibili": [{"plugin.py": "another-known-hash"}, release.tree_hashes(installed)]}
    (tmp_path / "bundled-baseline.json").write_text(json.dumps(baseline))
    monkeypatch.setattr(release, "__file__", str(tmp_path / "release.py"))
    assert release.planned_plugins(data, tmp_path / "release", None) == [(installed, new)]
    (installed / "plugin.py").write_text("user-edit")
    with pytest.raises(ValueError, match="用户修改"):
        release.planned_plugins(data, tmp_path / "release", None)
