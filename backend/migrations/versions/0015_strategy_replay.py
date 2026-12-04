"""Persist recorded tick replay preflight checks and results."""
from alembic import op

from backend.strategy_replay_storage import replay_jobs

revision = '0015_strategy_replay'
down_revision = '0014_exit_basis_settlement'


def upgrade():
    replay_jobs.create(op.get_bind(), checkfirst=True)


def downgrade():
    replay_jobs.drop(op.get_bind())
