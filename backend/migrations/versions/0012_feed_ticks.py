"""Add the tick-by-tick WebSocket feed archive."""
from alembic import op
from backend.feed_storage import feed_ticks

revision = '0012_feed_ticks'
down_revision = '0011_call_income_etf'


def upgrade():
    feed_ticks.create(op.get_bind(), checkfirst=True)


def downgrade():
    feed_ticks.drop(op.get_bind(), checkfirst=True)
