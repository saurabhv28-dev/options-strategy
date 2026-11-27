"""Call-income ETF accumulator storage: ETF ledger, daily sweeps, SIP comparison and cash reserve."""
import sqlalchemy as sa
from backend.db import metadata

PRICE = sa.Numeric(16, 4)
UTCDT = sa.DateTime(timezone=True)

etf_config = sa.Table(
    'etf_config', metadata,
    sa.Column('key', sa.String(40), primary_key=True),
    sa.Column('value', sa.JSON, nullable=False),
    sa.Column('updated_at', UTCDT, nullable=False),
)

etf_ledger = sa.Table(
    'etf_ledger', metadata,
    sa.Column('id', sa.String(36), primary_key=True),
    sa.Column('etf_symbol', sa.String(20), nullable=False),
    sa.Column('action', sa.String(4), nullable=False),     # BUY or SELL
    sa.Column('units', PRICE, nullable=False),
    sa.Column('price_per_unit', PRICE, nullable=False),
    sa.Column('total_rupees', PRICE, nullable=False),
    sa.Column('source', sa.String(20), nullable=False),     # SWEEP, SELL_FOR_LOSS, MANUAL
    sa.Column('sweep_id', sa.String(36)),                    # links to daily_sweeps.id
    sa.Column('at', UTCDT, nullable=False),
    sa.Column('note', sa.String(200)),
    sa.CheckConstraint("action IN ('BUY','SELL')", name='ck_etf_ledger_action'),
    sa.Index('ix_etf_ledger_at', 'at'),
)

daily_sweeps = sa.Table(
    'daily_sweeps', metadata,
    sa.Column('id', sa.String(36), primary_key=True),
    sa.Column('trade_date', sa.Date, nullable=False, unique=True),
    sa.Column('gross_pnl', PRICE, nullable=False),
    sa.Column('charges', PRICE, nullable=False),
    sa.Column('net_pnl', PRICE, nullable=False),
    sa.Column('action', sa.String(12), nullable=False),     # BUY_ETF, DRAW_RESERVE, SELL_ETF, NONE
    sa.Column('amount_rupees', PRICE, nullable=False),       # how much was swept (0 when NONE)
    sa.Column('etf_units', PRICE),                           # units bought or sold (NULL when NONE)
    sa.Column('etf_price', PRICE),                           # price used
    sa.Column('reserve_before', PRICE, nullable=False),
    sa.Column('reserve_after', PRICE, nullable=False),
    sa.Column('strategy_runs', sa.JSON, nullable=False),     # [{run_id, net_pnl}]
    sa.Column('at', UTCDT, nullable=False),
    sa.Column('note', sa.String(200)),
)

sip_benchmark = sa.Table(
    'sip_benchmark', metadata,
    sa.Column('id', sa.String(36), primary_key=True),
    sa.Column('month', sa.Date, nullable=False),             # first of the month
    sa.Column('invested_rupees', PRICE, nullable=False),     # amount the SIP would invest this month
    sa.Column('etf_price', PRICE, nullable=False),
    sa.Column('units', PRICE, nullable=False),
    sa.Column('cumulative_invested', PRICE, nullable=False),
    sa.Column('cumulative_units', PRICE, nullable=False),
    sa.Column('at', UTCDT, nullable=False),
)

CALL_INCOME_TABLES = (etf_config, etf_ledger, daily_sweeps, sip_benchmark)
