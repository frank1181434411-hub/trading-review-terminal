from alembic import op

revision = "0003"
down_revision = "0002"


def upgrade():
    op.execute("CREATE INDEX executions_timestamp ON executions(timestamp)")
    op.execute("ALTER TABLE executions ADD COLUMN tax TEXT NOT NULL DEFAULT '0'")
    op.execute("ALTER TABLE executions ADD COLUMN commission TEXT NOT NULL DEFAULT '0'")
    op.execute("ALTER TABLE trades ADD COLUMN disposition TEXT NOT NULL DEFAULT '正常'")
    op.execute("ALTER TABLE trades ADD COLUMN requested_qty TEXT")
    op.execute("ALTER TABLE trades ADD COLUMN locked_risk TEXT")
    op.execute("ALTER TABLE trades ADD COLUMN opening_equity TEXT")
    op.execute("ALTER TABLE trades ADD COLUMN basis_time TEXT")
    op.execute("""UPDATE trades SET locked_risk=CAST(json_extract(result,'$.risk') AS TEXT),
               basis_time=json_extract(result,'$.opened')
               WHERE json_valid(result) AND json_extract(result,'$.opened') IS NOT NULL""")
    op.execute("""CREATE TABLE fx_rates (
        source TEXT NOT NULL, target TEXT NOT NULL, day TEXT NOT NULL, rate TEXT NOT NULL,
        provenance TEXT NOT NULL, PRIMARY KEY(source,target,day)
    )""")
    op.execute("""CREATE TABLE daily_equity (
        account_id INTEGER NOT NULL REFERENCES accounts, day TEXT NOT NULL, currency TEXT NOT NULL,
        balance TEXT NOT NULL, floating TEXT, equity TEXT, cutoff TEXT NOT NULL,
        PRIMARY KEY(account_id,day)
    )""")
    op.execute("""CREATE TABLE mark_history (
        trade_id INTEGER NOT NULL REFERENCES trades ON DELETE CASCADE,
        timestamp TEXT NOT NULL, price TEXT NOT NULL, PRIMARY KEY(trade_id,timestamp)
    )""")
    op.execute("INSERT INTO mark_history SELECT trade_id,timestamp,price FROM marks")
