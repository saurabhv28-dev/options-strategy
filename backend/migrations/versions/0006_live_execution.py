"""M6.1 additive real-execution audit tables (broker orders, Paper/Real switches); existing tables are untouched."""
from alembic import op
from backend.execution_storage import LIVE_TABLES

revision = '0006_live_execution'
down_revision = '0005_strategy_lab'


def upgrade():
    for table in LIVE_TABLES:
        table.create(op.get_bind(), checkfirst=True)


def downgrade():
    for table in reversed(LIVE_TABLES):
        table.drop(op.get_bind(), checkfirst=True)
