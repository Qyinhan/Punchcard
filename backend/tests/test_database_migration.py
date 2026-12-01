"""使用一次性数据库验证旧版数据迁移与事务回滚。"""
import sqlite3
from datetime import date

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.core.database import Base
from app.core.migrations import SCHEMA_VERSION, migrate_sqlite
from app.models import Account, CheckinLog, DailyRun


LEGACY_SCHEMA = """
CREATE TABLE accounts (
 id INTEGER PRIMARY KEY NOT NULL, platform VARCHAR(64) NOT NULL,
 name VARCHAR(128) NOT NULL, credentials TEXT NOT NULL,
 extra_config TEXT NOT NULL, enabled BOOLEAN NOT NULL,
 schedule_time VARCHAR(5) NOT NULL, last_checkin_at DATETIME,
 running BOOLEAN NOT NULL, running_since DATETIME, created_at DATETIME NOT NULL,
 updated_at DATETIME NOT NULL
);
CREATE INDEX ix_accounts_platform ON accounts(platform);
CREATE TABLE checkin_logs (
 id INTEGER PRIMARY KEY NOT NULL, account_id INTEGER NOT NULL REFERENCES accounts(id),
 account_name VARCHAR(128) NOT NULL, platform VARCHAR(64) NOT NULL,
 status VARCHAR(16) NOT NULL, message TEXT NOT NULL, source VARCHAR(16) NOT NULL,
 executed_at DATETIME NOT NULL, duration_ms INTEGER NOT NULL
);
CREATE INDEX ix_checkin_logs_account_id ON checkin_logs(account_id);
CREATE INDEX ix_checkin_logs_platform ON checkin_logs(platform);
CREATE INDEX ix_checkin_logs_status ON checkin_logs(status);
CREATE INDEX ix_checkin_logs_executed_at ON checkin_logs(executed_at);
INSERT INTO accounts VALUES
 (1, 'fake', '测试账户', 'original-ciphertext', '{"config":"keep"}', 1, '08:00',
  '2026-03-02 09:00:00', 0, NULL, '2026-03-01 00:00:00', '2026-03-01 00:00:00'),
 (2, 'fake', '日志已清理', 'ciphertext-2', '{}', 1, '08:00',
  '2026-03-03 09:00:00', 1, '2026-03-03 09:00:00', '2026-03-01 00:00:00', '2026-03-01 00:00:00');
INSERT INTO checkin_logs VALUES
 (1, 1, '测试账户', 'fake', 'success', 'done', 'auto', '2026-03-02 09:00:00', 100),
 (2, 99, '历史已删账户', 'fake', 'success', 'done', 'manual', '2026-03-02 09:00:00', 100),
 (3, 1, '旧同ID账户', 'fake', 'success', 'done', 'auto', '2026-02-02 09:00:00', 100);
"""


def _legacy_engine(tmp_path):
    path = tmp_path / "legacy.db"
    with sqlite3.connect(path) as db:
        db.executescript(LEGACY_SCHEMA)
    return create_engine(f"sqlite:///{path}")


def test_migration_preserves_ciphertext_logs_and_daily_result(tmp_path):
    engine = _legacy_engine(tmp_path)
    try:
        migrate_sqlite(engine, Base.metadata)
        migrate_sqlite(engine, Base.metadata)  # 幂等
        with Session(engine) as db:
            acc = db.get(Account, 1)
            assert acc.credentials == "original-ciphertext"
            assert acc.extra_config == '{"config":"keep"}'
            assert db.get(DailyRun, (1, date(2026, 3, 2))).status == "success"
            assert db.get(DailyRun, (1, date(2026, 2, 2))) is None
            assert db.get(DailyRun, (2, date(2026, 3, 3))).status == "unknown"
            assert db.get(Account, 2).running_action_started
            assert len(db.execute(select(CheckinLog)).scalars().all()) == 3
            db.delete(acc)
            db.commit()
            assert db.get(CheckinLog, 1).account_id == 1
            assert db.get(DailyRun, (1, date(2026, 3, 2))) is None
            new = Account(platform="fake", name="new", credentials="safe-dummy")
            db.add(new)
            db.flush()
            assert new.id > 99
        with engine.connect() as conn:
            assert conn.exec_driver_sql("PRAGMA user_version").scalar_one() == SCHEMA_VERSION
            assert not conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
    finally:
        engine.dispose()


def test_unknown_legacy_schema_rolls_back_changes(tmp_path):
    engine = _legacy_engine(tmp_path)
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql("ALTER TABLE checkin_logs ADD COLUMN unknown_custom TEXT")
        with pytest.raises(RuntimeError, match="不支持的旧版"):
            migrate_sqlite(engine, Base.metadata)
        # accounts 已经在失败前重命名；事务必须完整恢复。
        with engine.connect() as conn:
            assert conn.exec_driver_sql("PRAGMA user_version").scalar_one() == 0
            assert conn.exec_driver_sql("SELECT credentials FROM accounts WHERE id=1").scalar() == "original-ciphertext"
            assert conn.exec_driver_sql("SELECT count(*) FROM checkin_logs").scalar_one() == 3
            assert conn.exec_driver_sql("SELECT count(*) FROM sqlite_master WHERE name LIKE '%_legacy_v0'").scalar_one() == 0
    finally:
        engine.dispose()
