"""M11: Call-income ETF accumulator tables (config, ledger, daily sweeps, SIP benchmark). Additive."""
import sqlalchemy as sa
from alembic import op
from backend.call_income_storage import CALL_INCOME_TABLES

revision = '0011_call_income_etf'
down_revision = '0010_leg_expiry'


def upgrade():
    bind = op.get_bind()
    for table in CALL_INCOME_TABLES:
        table.create(bind, checkfirst=True)


def downgrade():
    bind = op.get_bind()
    for table in reversed(CALL_INCOME_TABLES):
        table.drop(bind, checkfirst=True)
