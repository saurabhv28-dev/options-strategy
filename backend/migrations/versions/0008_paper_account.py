"""M8: Zerodha charges on every leg, the paper account and saved risk limits. Additive; existing rows keep NULL charges."""
import sqlalchemy as sa
from alembic import op
from backend.execution_storage import M8_TABLES, PRICE

revision = '0008_paper_account'
down_revision = '0007_feed_recorder'


def upgrade():
    bind = op.get_bind()
    have = {c['name'] for c in sa.inspect(bind).get_columns('strategy_legs')}
    for name in ('entry_charges', 'exit_charges'):   # a fresh database already has them (0005 creates from metadata)
        if name not in have:
            op.add_column('strategy_legs', sa.Column(name, PRICE))
    for table in M8_TABLES:
        table.create(bind, checkfirst=True)


def downgrade():
    bind = op.get_bind()
    for table in reversed(M8_TABLES):
        table.drop(bind, checkfirst=True)
    with op.batch_alter_table('strategy_legs') as b:
        b.drop_column('exit_charges')
        b.drop_column('entry_charges')
