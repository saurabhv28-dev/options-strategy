"""M9 performance review storage (additive tables).

- review_reports: one end-of-day hindsight report per session (the full report JSON is kept as written).
- review_findings: every finding of every report, with a stable key so repeats across sessions can be counted.
- review_decisions: what the user decided about a finding key (IMPLEMENTED or DISMISSED). Nothing is changed automatically.
"""
import sqlalchemy as sa
from backend.db import metadata

UTCDT = sa.DateTime(timezone=True)

reports = sa.Table(
    'review_reports', metadata,
    sa.Column('id', sa.String(36), primary_key=True),
    sa.Column('session_date', sa.Date, nullable=False, unique=True),
    sa.Column('created_at', UTCDT, nullable=False),
    sa.Column('trigger', sa.String(12), nullable=False),      # AUTO | MANUAL
    sa.Column('status', sa.String(12), nullable=False),       # OK | PARTIAL
    sa.Column('engine_version', sa.String(40), nullable=False),
    sa.Column('summary', sa.JSON, nullable=False),
    sa.Column('record', sa.JSON, nullable=False),
)

findings = sa.Table(
    'review_findings', metadata,
    sa.Column('id', sa.String(36), primary_key=True),
    sa.Column('report_id', sa.ForeignKey('review_reports.id'), nullable=False, index=True),
    sa.Column('session_date', sa.Date, nullable=False),
    sa.Column('key', sa.String(80), nullable=False),
    sa.Column('area', sa.String(16), nullable=False),
    sa.Column('severity', sa.String(8), nullable=False),      # INFO | WATCH | ACTION
    sa.Column('title', sa.String(200), nullable=False),
    sa.Column('record', sa.JSON, nullable=False),
    sa.Index('ix_review_findings_key', 'key', 'session_date'),
)

decisions = sa.Table(
    'review_decisions', metadata,
    sa.Column('key', sa.String(80), primary_key=True),
    sa.Column('status', sa.String(12), nullable=False),       # IMPLEMENTED | DISMISSED
    sa.Column('note', sa.String(500)),
    sa.Column('at', UTCDT, nullable=False),
    sa.Column('session_date', sa.Date),                      # the report the decision was made from
    sa.CheckConstraint("status IN ('IMPLEMENTED','DISMISSED')", name='ck_review_decisions_status'),
)

REVIEW_TABLES = (reports, findings, decisions)
