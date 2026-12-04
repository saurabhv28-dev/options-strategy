"""Research results are stored separately from execution runs and the tick archive."""
import sqlalchemy as sa

from backend.db import metadata

replay_jobs = sa.Table(
    'strategy_replay_jobs', metadata,
    sa.Column('id', sa.String(36), primary_key=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, index=True),
    sa.Column('status', sa.String(24), nullable=False),
    sa.Column('settings', sa.JSON, nullable=False),
    sa.Column('coverage', sa.JSON),
    sa.Column('result', sa.JSON),
    sa.Column('error', sa.String(200)),
)
