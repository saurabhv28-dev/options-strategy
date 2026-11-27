"""M10: each leg keeps its own expiry, so one run can hold monthly hedges and weekly shorts (double diagonal).
Additive; existing legs keep NULL, which means the run's expiry."""
import sqlalchemy as sa
from alembic import op

revision = '0010_leg_expiry'
down_revision = '0009_performance_review'


def upgrade():
    have = {c['name'] for c in sa.inspect(op.get_bind()).get_columns('strategy_legs')}
    if 'expiry' not in have:      # a fresh database already has it (0005 creates the table from metadata)
        op.add_column('strategy_legs', sa.Column('expiry', sa.Date))


def downgrade():
    with op.batch_alter_table('strategy_legs') as b:
        b.drop_column('expiry')
