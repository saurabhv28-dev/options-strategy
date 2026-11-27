"""M4 additive market-regime storage; existing tables and rows are untouched."""
from alembic import op
from backend.regime_storage import TABLES

revision = '0004_market_regimes'
down_revision = '0003_premium_intelligence'


def upgrade():
    for table in TABLES:
        table.create(op.get_bind(), checkfirst=True)


def downgrade():
    for table in reversed(TABLES):
        table.drop(op.get_bind(), checkfirst=True)
