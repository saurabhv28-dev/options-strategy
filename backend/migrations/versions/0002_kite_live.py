"""Additive read-only market evidence, compatible with existing flat schema."""
from alembic import op
from backend.live_storage import master_versions,snapshots,connection_events
revision='0002_kite_live'
down_revision='0001_foundation'
def upgrade():
    for t in [master_versions,snapshots,connection_events]: t.create(op.get_bind(),checkfirst=True)
def downgrade():
    for t in [connection_events,snapshots,master_versions]: t.drop(op.get_bind(),checkfirst=True)
