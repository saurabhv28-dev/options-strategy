"""M3 additive premium observation storage; existing tables and rows are untouched."""
from alembic import op
from backend.premium_storage import observations

revision = '0003_premium_intelligence'
down_revision = '0002_kite_live'


def upgrade():
    observations.create(op.get_bind(), checkfirst=True)


def downgrade():
    observations.drop(op.get_bind(), checkfirst=True)
