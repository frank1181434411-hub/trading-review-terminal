from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade():
    op.execute("""CREATE TABLE marks (
        trade_id INTEGER PRIMARY KEY REFERENCES trades ON DELETE CASCADE,
        price TEXT NOT NULL, timestamp TEXT NOT NULL
    )""")
