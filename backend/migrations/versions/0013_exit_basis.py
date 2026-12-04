"""Store quote freshness in the existing exit fill basis."""
import sqlalchemy as sa
from alembic import op

revision = '0013_exit_basis'
down_revision = '0012_feed_ticks'


def resize_exit_basis(length):
    columns = sa.inspect(op.get_bind()).get_columns('strategy_legs')
    current = next(column['type'] for column in columns if column['name'] == 'exit_basis')
    if current.length != length:
        with op.batch_alter_table('strategy_legs') as batch:
            batch.alter_column('exit_basis', existing_type=current, type_=sa.String(length), existing_nullable=True)


def upgrade():
    resize_exit_basis(16)


def downgrade():
    resize_exit_basis(4)
