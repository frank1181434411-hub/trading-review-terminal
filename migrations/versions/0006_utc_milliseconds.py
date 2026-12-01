from alembic import op

from trading_terminal.timebase import known_legacy_ms

revision = "0006"
down_revision = "0005"

FIELDS = {
    "accounts": ("created",),
    "trades": ("created", "closed", "basis_time"),
    "executions": ("timestamp",),
    "cash": ("timestamp",),
    "marks": ("timestamp",),
    "mark_history": ("timestamp",),
    "imports": ("imported",),
    "ai_notes": ("created",),
    "daily_equity": ("cutoff",),
    "market_index": ("first", "last"),
    "market_shards": ("first", "last"),
}

# Primary-key descriptions remain stable even when a table is vacuumed later.
KEYS = {
    "marks": ("trade_id",),
    "mark_history": ("trade_id", "timestamp"),
    "daily_equity": ("account_id", "day"),
    "market_shards": ("market_id", "first"),
}


def upgrade():
    connection = op.get_bind()
    raw = connection.connection.driver_connection
    raw.create_function("legacy_utc_ms", 1, known_legacy_ms, deterministic=True)
    op.execute("""CREATE TABLE legacy_time_issues (
        table_name TEXT NOT NULL, column_name TEXT NOT NULL, record_key TEXT NOT NULL,
        original_text TEXT NOT NULL, reason TEXT NOT NULL,
        PRIMARY KEY(table_name,column_name,record_key)
    )""")
    try:
        for table, columns in FIELDS.items():
            key = ",".join(KEYS.get(table, ("id",)))
            for field in columns:
                canonical = field + "_utc_ms"
                op.execute(f"""ALTER TABLE {table} ADD COLUMN {canonical} INTEGER
                               CHECK ({canonical} IS NULL OR typeof({canonical})='integer')""")
                op.execute(f"""UPDATE {table} SET {canonical}=legacy_utc_ms("{field}")
                               WHERE "{field}" IS NOT NULL""")
                connection.exec_driver_sql(
                    f"""INSERT INTO legacy_time_issues
                    SELECT ?,?,json_array({key}),CAST("{field}" AS TEXT),?
                    FROM {table} WHERE "{field}" IS NOT NULL AND {canonical} IS NULL""",
                    (table, field, "缺少可信 UTC 偏移或不是可识别的旧版时间"),
                )
            dirty = ",".join(
                f'(NEW."{field}" IS NOT NULL AND NEW.{field}_utc_ms IS NULL)' for field in columns
            ).replace(",", " OR ")
            op.execute(f"""CREATE TRIGGER {table}_require_utc_insert BEFORE INSERT ON {table}
                WHEN {dirty} BEGIN SELECT RAISE(ABORT,'UTC timestamp required'); END""")
            for field in columns:
                op.execute(f"""CREATE TRIGGER {table}_{field}_require_utc_update
                    BEFORE UPDATE OF "{field}",{field}_utc_ms ON {table}
                    WHEN NEW."{field}" IS NOT NULL AND NEW.{field}_utc_ms IS NULL
                    AND (NEW."{field}" IS NOT OLD."{field}" OR OLD.{field}_utc_ms IS NOT NULL)
                    BEGIN SELECT RAISE(ABORT,'UTC timestamp required'); END""")
        op.execute("CREATE INDEX executions_utc ON executions(timestamp_utc_ms)")
        op.execute("CREATE INDEX executions_trade_utc ON executions(trade_id,timestamp_utc_ms,id)")
        op.execute("CREATE INDEX cash_account_utc ON cash(account_id,timestamp_utc_ms,id)")
        op.execute("CREATE INDEX trades_account_closed_utc ON trades(account_id,deleted,closed_utc_ms,id)")
        op.execute("CREATE INDEX mark_history_utc ON mark_history(trade_id,timestamp_utc_ms)")
        op.execute("CREATE INDEX market_shards_utc ON market_shards(market_id,first_utc_ms)")
    finally:
        raw.create_function("legacy_utc_ms", 1, None)
