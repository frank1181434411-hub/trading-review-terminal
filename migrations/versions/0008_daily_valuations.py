from alembic import op

revision = "0008"
down_revision = "0007"


def upgrade():
    op.execute("""CREATE TABLE daily_valuations (
        account_id INTEGER NOT NULL REFERENCES accounts,
        day TEXT NOT NULL, currency TEXT NOT NULL, zone TEXT NOT NULL,
        start_ms INTEGER NOT NULL, end_ms INTEGER NOT NULL CHECK(end_ms>start_ms),
        opening_balance TEXT, closing_balance TEXT, opening_unrealized TEXT, closing_unrealized TEXT,
        opening_equity TEXT, closing_equity TEXT, realized TEXT, mtm TEXT,
        net_cash TEXT, other_equity TEXT, reconciliation TEXT, issues TEXT NOT NULL CHECK(json_valid(issues)),
        PRIMARY KEY(account_id,day)
    ) WITHOUT ROWID""")
    op.execute("CREATE INDEX daily_valuations_by_day ON daily_valuations(day, account_id)")
    op.execute("""CREATE TABLE cash_corrections (
        id INTEGER PRIMARY KEY, timestamp_utc_ms INTEGER NOT NULL, reason TEXT NOT NULL,
        previous TEXT NOT NULL CHECK(json_valid(previous)), revised TEXT NOT NULL CHECK(json_valid(revised))
    )""")


def downgrade():
    op.execute("DROP TABLE cash_corrections")
    op.execute("DROP TABLE daily_valuations")
