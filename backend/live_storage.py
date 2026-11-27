import sqlalchemy as sa
from backend.db import metadata
master_versions=sa.Table('instrument_master_versions',metadata,sa.Column('id',sa.String(36),primary_key=True),sa.Column('downloaded_at',sa.DateTime(timezone=True),nullable=False),sa.Column('record',sa.JSON,nullable=False))
snapshots=sa.Table('live_quote_snapshots',metadata,sa.Column('id',sa.String(36),primary_key=True),sa.Column('observed_at',sa.DateTime(timezone=True),nullable=False,index=True),sa.Column('observed',sa.JSON,nullable=False),sa.Column('derived',sa.JSON,nullable=False))
connection_events=sa.Table('kite_connection_events',metadata,sa.Column('id',sa.String(36),primary_key=True),sa.Column('record',sa.JSON,nullable=False))
