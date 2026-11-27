"""M4 learning dataset (additive tables). Assessments are append-only; outcomes are attached once resolvable.

- regime_assessments: every persisted assessment (LIVE, BACKTEST, REPLAY) with its cutoff time, rule version,
  scores, labels, the full evidence and inputs, and the outcome rule fixed at assessment time.
- regime_outcomes: the actual market outcome for an assessment (RESOLVED or UNAVAILABLE with reasons).
- regime_validation_runs: one row per historical validation run (parameters, data digests, summary metrics).
- regime_session_bars: index session OHLC and front-expiry OI observed from the live feed (sessions after the
  verified history), with the source of every value. Nothing is interpolated.
"""
import sqlalchemy as sa
from backend.db import metadata

NUM = sa.Numeric(20, 10)
PRICE = sa.Numeric(16, 4)

assessments = sa.Table(
    'regime_assessments', metadata,
    sa.Column('id', sa.String(36), primary_key=True),
    sa.Column('mode', sa.String(12), nullable=False),
    sa.Column('run_id', sa.String(64), nullable=False),
    sa.Column('index_symbol', sa.String(12), nullable=False),
    sa.Column('horizon', sa.String(24), nullable=False),
    sa.Column('assessed_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('session_date', sa.Date, nullable=False),
    sa.Column('target_start', sa.String(40)),
    sa.Column('target_end', sa.String(40)),
    sa.Column('rule_version', sa.String(40), nullable=False),
    sa.Column('rules_digest', sa.String(64), nullable=False),
    sa.Column('engine_version', sa.String(40), nullable=False),
    sa.Column('direction', sa.String(24), nullable=False),
    sa.Column('conviction', sa.String(10)),
    sa.Column('bullish_score', NUM),
    sa.Column('sideways_score', NUM),
    sa.Column('bearish_score', NUM),
    sa.Column('direction_coverage', NUM),
    sa.Column('volatility_level', sa.String(24), nullable=False),
    sa.Column('volatility_trend', sa.String(24), nullable=False),
    sa.Column('reliability', sa.String(14), nullable=False),
    sa.Column('reference_price', PRICE),
    sa.Column('record', sa.JSON, nullable=False),
    sa.Column('inputs_digest', sa.String(64), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.UniqueConstraint('mode', 'run_id', 'index_symbol', 'horizon', 'assessed_at', 'rule_version', name='uq_regime_assessment'),
    sa.CheckConstraint("mode IN ('LIVE','BACKTEST','REPLAY')", name='ck_regime_mode'),
    sa.CheckConstraint("horizon IN ('INTRADAY_2_4H','NEXT_SESSION','MULTI_SESSION_3_5')", name='ck_regime_horizon'),
    sa.CheckConstraint("direction IN ('BULLISH','SIDEWAYS','BEARISH','INSUFFICIENT_EVIDENCE')", name='ck_regime_direction'),
    sa.Index('ix_regime_assessments_lookup', 'mode', 'index_symbol', 'horizon', 'assessed_at'),
)

outcomes = sa.Table(
    'regime_outcomes', metadata,
    sa.Column('assessment_id', sa.ForeignKey('regime_assessments.id'), primary_key=True),
    sa.Column('status', sa.String(12), nullable=False),
    sa.Column('resolved_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('realized_return', NUM),
    sa.Column('realized_direction', sa.String(12)),
    sa.Column('realized_vol_annualized', NUM),
    sa.Column('realized_vol_level', sa.String(12)),
    sa.Column('realized_vol_trend', sa.String(12)),
    sa.Column('direction_hit', sa.Boolean),
    sa.Column('vol_level_hit', sa.Boolean),
    sa.Column('vol_trend_hit', sa.Boolean),
    sa.Column('record', sa.JSON, nullable=False),
    sa.Column('outcome_version', sa.String(40), nullable=False),
    sa.CheckConstraint("status IN ('RESOLVED','UNAVAILABLE')", name='ck_regime_outcome_status'),
)

runs = sa.Table(
    'regime_validation_runs', metadata,
    sa.Column('run_id', sa.String(64), primary_key=True),
    sa.Column('mode', sa.String(12), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('rule_version', sa.String(40), nullable=False),
    sa.Column('status', sa.String(16), nullable=False),
    sa.Column('parameters', sa.JSON, nullable=False),
    sa.Column('summary', sa.JSON, nullable=False),
)

session_bars = sa.Table(
    'regime_session_bars', metadata,
    sa.Column('index_symbol', sa.String(12), primary_key=True),
    sa.Column('session_date', sa.Date, primary_key=True),
    sa.Column('open', PRICE),
    sa.Column('high', PRICE),
    sa.Column('low', PRICE),
    sa.Column('close', PRICE),
    sa.Column('close_status', sa.String(12)),
    sa.Column('price_source', sa.String(32)),
    sa.Column('front_expiry', sa.Date),
    sa.Column('window_strikes', sa.Integer),
    sa.Column('window_ce_oi', NUM),
    sa.Column('window_pe_oi', NUM),
    sa.Column('oi_observed_at', sa.DateTime(timezone=True)),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('details', sa.JSON, nullable=False),
    sa.CheckConstraint("close_status IS NULL OR close_status IN ('OFFICIAL','PROVISIONAL')", name='ck_regime_close_status'),
)

TABLES = (assessments, outcomes, runs, session_bars)
