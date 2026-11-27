"""Compact derived views with versioned provenance and no source blobs."""
from alembic import op
import sqlalchemy as sa

revision = "0001_gate_b"
down_revision = None

def upgrade():
    specs = {
        "trading_session": ("trade_date",),
        "index_eod": ("trade_date","spot_sha256"),
        "source_file_manifest": ("trade_date","dataset","fingerprint"),
        "atm_pair_eod": ("trade_date","expiry_date","algorithm_version","fingerprint"),
        "benchmark_eod": ("asof_date","window","dte","family","metric","fingerprint"),
        "data_quality_issue": ("trade_date","category","fingerprint"),
    }
    for name, keys in specs.items():
        op.create_table(name,*[sa.Column(k,sa.String(100),primary_key=True) for k in keys],
                        sa.Column("record",sa.JSON(),nullable=False))
