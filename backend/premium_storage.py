"""M3 minute premium observations (additive table; observed fields kept separate from derived ones).

One row per index / expiry / basis / minute. ROLLING_ATM rows follow the current ATM strike;
FIXED_STRIKE rows follow the contracts anchored at the session's first valid ATM observation.
Derived premiums are populated only for VALID rows; INVALID rows keep the observed inputs and
explicit reason codes. Nothing is interpolated or carried forward.
"""
import sqlalchemy as sa
from backend.db import metadata

PRICE = sa.Numeric(16, 4)
PCT = sa.Numeric(20, 12)

observations = sa.Table(
    'premium_observations', metadata,
    sa.Column('id', sa.String(36), primary_key=True),
    sa.Column('session_date', sa.Date, nullable=False),
    sa.Column('minute', sa.DateTime(timezone=True), nullable=False),
    sa.Column('sampled_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('index_symbol', sa.String(12), nullable=False),
    sa.Column('expiry', sa.Date, nullable=False),
    sa.Column('expiry_family', sa.String(10)),
    sa.Column('trading_dte', sa.Integer),
    sa.Column('basis', sa.String(16), nullable=False),
    sa.Column('strike', PRICE),
    # Observed broker inputs.
    sa.Column('spot', PRICE),
    sa.Column('ce_ltp', PRICE),
    sa.Column('pe_ltp', PRICE),
    sa.Column('ce_bid', PRICE),
    sa.Column('ce_ask', PRICE),
    sa.Column('pe_bid', PRICE),
    sa.Column('pe_ask', PRICE),
    sa.Column('spot_exchange_ts', sa.DateTime(timezone=True)),
    sa.Column('ce_exchange_ts', sa.DateTime(timezone=True)),
    sa.Column('pe_exchange_ts', sa.DateTime(timezone=True)),
    sa.Column('ce_instrument_uid', sa.String(64)),
    sa.Column('pe_instrument_uid', sa.String(64)),
    # Derived values (VALID rows only).
    sa.Column('straddle_points', PRICE),
    sa.Column('ce_pct_spot', PCT),
    sa.Column('pe_pct_spot', PCT),
    sa.Column('straddle_pct_spot', PCT),
    sa.Column('quote_skew_seconds', sa.Float),
    sa.Column('status', sa.String(10), nullable=False),
    sa.Column('reasons', sa.JSON, nullable=False),
    sa.Column('warnings', sa.JSON, nullable=False),
    sa.Column('source', sa.String(10), nullable=False),
    sa.Column('engine_version', sa.String(40), nullable=False),
    sa.UniqueConstraint('index_symbol', 'expiry', 'basis', 'minute', name='uq_premium_observation_minute'),
    sa.CheckConstraint("basis IN ('ROLLING_ATM','FIXED_STRIKE')", name='ck_premium_observation_basis'),
    sa.CheckConstraint("status IN ('VALID','INVALID')", name='ck_premium_observation_status'),
    sa.Index('ix_premium_observations_series', 'index_symbol', 'session_date', 'expiry', 'basis', 'minute'),
)
