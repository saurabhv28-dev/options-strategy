"""Application storage, deliberately separate from the validated Gate B database."""
import os
from pathlib import Path
import sqlalchemy as sa
from alembic.config import Config
from alembic import command

ROOT = Path(__file__).resolve().parents[1]
metadata = sa.MetaData()
versions = sa.Table('benchmark_versions', metadata,
    sa.Column('id', sa.String(64), primary_key=True),
    sa.Column('asof_date', sa.Date, nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('algorithm_version', sa.String(100), nullable=False),
    sa.Column('summary', sa.JSON, nullable=False))
benchmarks = sa.Table('premium_benchmarks', metadata,
    sa.Column('version_id', sa.ForeignKey('benchmark_versions.id'), primary_key=True),
    sa.Column('window', sa.String(2), primary_key=True),
    sa.Column('dte', sa.Integer, primary_key=True),
    sa.Column('family', sa.String(20), primary_key=True),
    sa.Column('metric', sa.String(30), primary_key=True),
    sa.Column('n_valid', sa.Integer, nullable=False),
    *[sa.Column(n, sa.Numeric(30, 20)) for n in ['mean','median','stddev','minimum','maximum','p10','p25','p50','p75','p90','p95']],
    sa.Column('record', sa.JSON, nullable=False),
    sa.CheckConstraint('dte BETWEEN 1 AND 5'))
sources = sa.Table('source_manifest', metadata,
    sa.Column('id', sa.String(64), primary_key=True),
    sa.Column('version_id', sa.ForeignKey('benchmark_versions.id'), nullable=False),
    sa.Column('filename', sa.String(100), nullable=False),
    sa.Column('sha256', sa.String(64), nullable=False),
    sa.Column('record_count', sa.Integer, nullable=False))
evidence = sa.Table('archive_evidence', metadata,
    sa.Column('source_id', sa.ForeignKey('source_manifest.id'), primary_key=True),
    sa.Column('row_number', sa.Integer, primary_key=True),
    sa.Column('record', sa.JSON, nullable=False))
jobs = sa.Table('import_jobs', metadata,
    sa.Column('id', sa.String(36), primary_key=True),
    sa.Column('started_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('finished_at', sa.DateTime(timezone=True)),
    sa.Column('status', sa.String(20), nullable=False),
    sa.Column('summary', sa.JSON, nullable=False))

def engine():
    return sa.create_engine(os.getenv('DATABASE_URL', 'sqlite:///' + (ROOT / 'data/application.sqlite').as_posix()), pool_pre_ping=True)

def migrate(bind, revision='head'):
    config = Config()
    config.set_main_option('script_location', str(ROOT / 'backend/migrations'))
    with bind.begin() as connection:
        config.attributes['connection'] = connection
        command.upgrade(config, revision)
