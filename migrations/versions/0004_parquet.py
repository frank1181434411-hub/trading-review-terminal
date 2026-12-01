from alembic import op

revision = "0004"
down_revision = "0003"


def upgrade():
    op.execute("ALTER TABLE market_index ADD COLUMN feed_verified INTEGER NOT NULL DEFAULT 0")
    op.execute("ALTER TABLE market_index ADD COLUMN price_basis TEXT NOT NULL DEFAULT 'raw'")
    op.execute("""CREATE TABLE market_shards (
        market_id INTEGER NOT NULL REFERENCES market_index ON DELETE CASCADE,
        first TEXT NOT NULL, last TEXT NOT NULL, path TEXT NOT NULL,
        bar_count INTEGER NOT NULL, PRIMARY KEY(market_id,first)
    )""")
