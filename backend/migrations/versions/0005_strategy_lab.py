"""M6 additive strategy-lab / paper-execution storage; existing tables and rows are untouched."""
from alembic import op
from backend.execution_storage import TABLES

revision = '0005_strategy_lab'
down_revision = '0004_market_regimes'


def upgrade():
    for table in TABLES:
        table.create(op.get_bind(), checkfirst=True)


def downgrade():
    for table in reversed(TABLES):
        table.drop(op.get_bind(), checkfirst=True)
