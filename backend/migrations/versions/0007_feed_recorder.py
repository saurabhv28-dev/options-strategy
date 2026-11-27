"""M7 additive backtest feed storage (1-minute bars and per-session contract list); existing tables are untouched."""
from alembic import op
from backend.feed_storage import FEED_TABLES

revision = '0007_feed_recorder'
down_revision = '0006_live_execution'


def upgrade():
    for table in FEED_TABLES:
        table.create(op.get_bind(), checkfirst=True)


def downgrade():
    for table in reversed(FEED_TABLES):
        table.drop(op.get_bind(), checkfirst=True)
