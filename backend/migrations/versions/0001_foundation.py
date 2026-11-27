"""Isolated application schema; never changes Gate B tables."""
from alembic import op
from backend.db import metadata

revision = '0001_foundation'
down_revision = None

def upgrade():
    metadata.create_all(op.get_bind())

def downgrade():
    metadata.drop_all(op.get_bind())
