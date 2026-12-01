from alembic import op

revision = "0001"
down_revision = None


def upgrade():
    op.execute("""CREATE TABLE accounts (
        id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, kind TEXT NOT NULL,
        initial TEXT NOT NULL, currency TEXT NOT NULL, zone TEXT NOT NULL, platform TEXT NOT NULL,
        fee TEXT NOT NULL, risk TEXT NOT NULL, notes TEXT NOT NULL, created TEXT NOT NULL
    )""")
    op.execute("""CREATE TABLE instruments (
        id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE, name TEXT NOT NULL, market TEXT NOT NULL,
        currency TEXT NOT NULL, multiplier TEXT NOT NULL, specs TEXT NOT NULL
    )""")
    op.execute("""CREATE TABLE trades (
        id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts,
        instrument_id INTEGER NOT NULL REFERENCES instruments, direction INTEGER NOT NULL CHECK(direction IN(-1,1)),
        created TEXT NOT NULL, closed TEXT, deleted INTEGER NOT NULL DEFAULT 0,
        factor TEXT NOT NULL, currency TEXT NOT NULL, initial_risk TEXT, added_risk TEXT,
        result TEXT NOT NULL DEFAULT '{}', source TEXT NOT NULL DEFAULT 'manual', external_id TEXT,
        UNIQUE(account_id,source,external_id)
    )""")
    op.execute("CREATE INDEX trades_account_close ON trades(account_id,deleted,closed,id)")
    op.execute("""CREATE TABLE executions (
        id INTEGER PRIMARY KEY, trade_id INTEGER NOT NULL REFERENCES trades ON DELETE CASCADE,
        timestamp TEXT NOT NULL, side TEXT NOT NULL CHECK(side IN('open','close')),
        qty TEXT NOT NULL, price TEXT NOT NULL, fee TEXT NOT NULL, spread TEXT NOT NULL,
        slippage TEXT NOT NULL, swap TEXT NOT NULL, adjustment TEXT NOT NULL, stop TEXT, target TEXT,
        reference TEXT, execution_type TEXT NOT NULL, notes TEXT NOT NULL, external_id TEXT,
        source TEXT NOT NULL DEFAULT 'manual', platform_pnl TEXT, UNIQUE(trade_id,source,external_id)
    )""")
    op.execute("CREATE INDEX executions_trade ON executions(trade_id,timestamp,id)")
    op.execute("""CREATE TABLE reviews (
        trade_id INTEGER NOT NULL REFERENCES trades ON DELETE CASCADE,
        stage INTEGER NOT NULL CHECK(stage BETWEEN 1 AND 4), fields TEXT NOT NULL,
        PRIMARY KEY(trade_id,stage)
    )""")
    op.execute("""CREATE TABLE cash (
        id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts,
        timestamp TEXT NOT NULL, kind TEXT NOT NULL, amount TEXT NOT NULL, transfer TEXT, notes TEXT NOT NULL,
        UNIQUE(transfer,account_id)
    )""")
    op.execute("CREATE INDEX cash_account ON cash(account_id,timestamp,id)")
    op.execute("""CREATE TABLE periods (
        account_id INTEGER NOT NULL REFERENCES accounts, kind TEXT NOT NULL, start TEXT NOT NULL,
        archived INTEGER NOT NULL DEFAULT 0, summary TEXT NOT NULL, notes TEXT NOT NULL,
        issues TEXT NOT NULL, improvement TEXT NOT NULL, PRIMARY KEY(account_id,kind,start)
    )""")
    op.execute("""CREATE TABLE definitions (
        id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, name TEXT NOT NULL,
        active INTEGER NOT NULL DEFAULT 1, config TEXT NOT NULL, UNIQUE(kind,name)
    )""")
    op.execute("""CREATE TABLE trade_values (
        trade_id INTEGER NOT NULL REFERENCES trades ON DELETE CASCADE,
        definition_id INTEGER NOT NULL REFERENCES definitions, value TEXT NOT NULL,
        PRIMARY KEY(trade_id,definition_id)
    )""")
    op.execute("""CREATE TABLE screenshots (
        id INTEGER PRIMARY KEY, trade_id INTEGER NOT NULL REFERENCES trades ON DELETE CASCADE,
        stage INTEGER NOT NULL CHECK(stage BETWEEN 1 AND 4), filename TEXT NOT NULL UNIQUE
    )""")
    op.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    op.execute("""CREATE TABLE plugin_data (
        plugin TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL, PRIMARY KEY(plugin,key)
    )""")
    op.execute("""CREATE TABLE imports (
        id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts, source TEXT NOT NULL,
        filename TEXT NOT NULL, imported TEXT NOT NULL, count INTEGER NOT NULL
    )""")
    op.execute("""CREATE TABLE ai_notes (
        id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts,
        scope TEXT NOT NULL, created TEXT NOT NULL, analysis TEXT NOT NULL
    )""")
    op.execute("""CREATE TABLE market_index (
        id INTEGER PRIMARY KEY, source TEXT NOT NULL, symbol TEXT NOT NULL, resolution TEXT NOT NULL,
        first TEXT NOT NULL, last TEXT NOT NULL, path TEXT NOT NULL UNIQUE
    )""")
