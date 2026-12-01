"""SQLite 结构迁移：在同一事务中升级，保留账户密文、日志和历史 ID。"""
from sqlalchemy import inspect

SCHEMA_VERSION = 1
_ACCOUNT_COLUMNS = (
    "id", "platform", "name", "credentials", "extra_config", "enabled",
    "schedule_time", "last_checkin_at", "running", "running_since", "created_at", "updated_at",
)
_LOG_COLUMNS = (
    "id", "account_id", "account_name", "platform", "status", "message",
    "source", "executed_at", "duration_ms",
)


def _rename_legacy(conn, table: str, columns: tuple[str, ...], current_columns: set[str]) -> bool:
    inspector = inspect(conn)
    if not inspector.has_table(table):
        return False
    actual = {c["name"] for c in inspector.get_columns(table)}
    if actual == current_columns:
        return False
    if actual != set(columns):
        # 未识别的用户自定义结构不应被静默覆盖。
        raise RuntimeError(f"不支持的旧版 {table} 表结构，请先检查数据库版本")
    if conn.exec_driver_sql(
        "SELECT 1 FROM sqlite_master WHERE type='trigger' AND tbl_name=?", (table,)
    ).first():
        raise RuntimeError(f"旧版 {table} 含自定义触发器，请先检查迁移兼容性")
    indexes = inspector.get_indexes(table)
    conn.exec_driver_sql(f'ALTER TABLE "{table}" RENAME TO "{table}_legacy_v0"')
    for idx in indexes:
        name = idx["name"].replace('"', '""')
        conn.exec_driver_sql(f'DROP INDEX "{name}"')
    return True


def migrate_sqlite(engine, metadata) -> None:
    with engine.connect() as conn:
        # SQLite 外键开关只能在事务之外操作。迁移后检查完整性，失败则回滚。
        conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
        conn.commit()
        try:
            conn.exec_driver_sql("BEGIN IMMEDIATE")
            version = conn.exec_driver_sql("PRAGMA user_version").scalar_one()
            if version > SCHEMA_VERSION:
                raise RuntimeError("数据库版本高于程序支持版本，拒绝降级启动")
            if version == 0:
                accounts = _rename_legacy(
                    conn, "accounts", _ACCOUNT_COLUMNS,
                    set(metadata.tables["accounts"].columns.keys()),
                )
                logs = _rename_legacy(
                    conn, "checkin_logs", _LOG_COLUMNS,
                    set(metadata.tables["checkin_logs"].columns.keys()),
                )
                metadata.create_all(bind=conn)
                if accounts:
                    cols = ", ".join(_ACCOUNT_COLUMNS)
                    conn.exec_driver_sql(
                        f"INSERT INTO accounts ({cols}, running_action_started) "
                        f"SELECT {cols}, running FROM accounts_legacy_v0"
                    )
                if logs:
                    cols = ", ".join(_LOG_COLUMNS)
                    conn.exec_driver_sql(
                        f"INSERT INTO checkin_logs ({cols}, execution_date) "
                        f"SELECT {cols}, date(executed_at) FROM checkin_logs_legacy_v0"
                    )
                if accounts or logs:
                    # 原 SQLite ID 曾可复用，迁移后保留历史日志最大 ID，避免新账户再次关联。
                    conn.exec_driver_sql("""
                        INSERT INTO sqlite_sequence(name, seq)
                        SELECT 'accounts', 0
                        WHERE NOT EXISTS(SELECT 1 FROM sqlite_sequence WHERE name='accounts')
                    """)
                    conn.exec_driver_sql("""
                        UPDATE sqlite_sequence
                        SET seq = max(seq, coalesce((SELECT max(id) FROM accounts), 0),
                                      coalesce((SELECT max(account_id) FROM checkin_logs), 0))
                        WHERE name='accounts'
                    """)
                # 由现有执行记录回填；旧版误关联的已删除账号日志不能归给新账号。
                conn.exec_driver_sql("""
                    INSERT INTO daily_runs(account_id, run_date, status, attempts, skip_logged)
                    SELECT l.account_id, l.execution_date,
                           CASE WHEN max(l.status='success') THEN 'success'
                                WHEN max(l.status='partial') THEN 'partial'
                                WHEN max(l.status='unknown') THEN 'unknown'
                                WHEN max(l.status='failed') THEN 'failed'
                                ELSE 'pending' END,
                           sum(CASE WHEN l.source='auto' AND l.status!='skipped' THEN 1 ELSE 0 END),
                           max(l.status='skipped')
                    FROM checkin_logs l JOIN accounts a ON a.id=l.account_id
                         AND l.executed_at>=a.created_at
                    GROUP BY l.account_id, l.execution_date
                    ON CONFLICT(account_id, run_date) DO NOTHING
                """)
                # 历史日志曾可删除：账户最后执行时间仍是保守去重依据。
                conn.exec_driver_sql("""
                    INSERT INTO daily_runs(account_id, run_date, status, attempts, skip_logged)
                    SELECT id, date(last_checkin_at), 'unknown', 0, 0 FROM accounts
                    WHERE last_checkin_at IS NOT NULL
                    ON CONFLICT(account_id, run_date) DO UPDATE SET status='unknown'
                    WHERE daily_runs.status IN ('pending', 'failed')
                """)
                if logs:
                    conn.exec_driver_sql("DROP TABLE checkin_logs_legacy_v0")
                if accounts:
                    conn.exec_driver_sql("DROP TABLE accounts_legacy_v0")
                conn.exec_driver_sql(f"PRAGMA user_version={SCHEMA_VERSION}")
            # 已迁移数据库存在缺表/列时拒绝启动，而不是默默生成空业务表。
            inspector = inspect(conn)
            for table in metadata.tables.values():
                if not inspector.has_table(table.name):
                    raise RuntimeError(f"数据库缺少 {table.name} 表，请检查备份")
                actual = {c["name"] for c in inspector.get_columns(table.name)}
                if not set(table.columns.keys()) <= actual:
                    raise RuntimeError(f"数据库 {table.name} 表结构不完整，请检查备份")
            errors = conn.exec_driver_sql("PRAGMA foreign_key_check").fetchmany(1)
            if errors:
                raise RuntimeError("数据库含不一致的关联关系，本次迁移未保存")
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.exec_driver_sql("PRAGMA foreign_keys=ON")
            conn.commit()
