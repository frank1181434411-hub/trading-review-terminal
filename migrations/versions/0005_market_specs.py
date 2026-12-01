from alembic import op

revision = "0005"
down_revision = "0004"


def upgrade():
    op.execute("ALTER TABLE market_index ADD COLUMN source_specs TEXT NOT NULL DEFAULT '{}'")
