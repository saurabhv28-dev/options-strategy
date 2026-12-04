"""M6 paper-execution storage (additive tables). Every fill keeps the quote basis it used."""
import sqlalchemy as sa
from backend.db import metadata

PRICE = sa.Numeric(16, 4)
UTCDT = sa.DateTime(timezone=True)

runs = sa.Table(
    'strategy_runs', metadata,
    sa.Column('id', sa.String(36), primary_key=True),
    sa.Column('strategy', sa.String(32), nullable=False),
    sa.Column('index_symbol', sa.String(12), nullable=False),
    sa.Column('expiry', sa.Date, nullable=False),
    sa.Column('mode', sa.String(8), nullable=False),
    sa.Column('status', sa.String(8), nullable=False),
    sa.Column('config', sa.JSON, nullable=False),
    sa.Column('entry_score', sa.JSON),
    sa.Column('opened_at', UTCDT, nullable=False),
    sa.Column('closed_at', UTCDT),
    sa.Column('realized_pnl', PRICE),
    sa.Column('engine_version', sa.String(40), nullable=False),
    sa.CheckConstraint("mode IN ('PAPER','LIVE')", name='ck_strategy_runs_mode'),
    sa.CheckConstraint("status IN ('OPEN','CLOSED')", name='ck_strategy_runs_status'),
    sa.Index('ix_strategy_runs_status', 'status', 'opened_at'),
)

legs = sa.Table(
    'strategy_legs', metadata,
    sa.Column('id', sa.String(36), primary_key=True),
    sa.Column('run_id', sa.ForeignKey('strategy_runs.id'), nullable=False, index=True),
    sa.Column('instrument_token', sa.BigInteger, nullable=False),
    sa.Column('tradingsymbol', sa.String(40), nullable=False),
    sa.Column('strike', PRICE, nullable=False),
    sa.Column('option_type', sa.String(2), nullable=False),
    sa.Column('side', sa.String(4), nullable=False),
    sa.Column('lots', sa.Integer, nullable=False),
    sa.Column('lot_size', sa.Integer, nullable=False),
    sa.Column('quantity', sa.Integer, nullable=False),
    sa.Column('entry_price', PRICE, nullable=False),
    sa.Column('entry_basis', sa.String(4), nullable=False),
    sa.Column('entry_at', UTCDT, nullable=False),
    sa.Column('exit_price', PRICE),
    sa.Column('exit_basis', sa.String(32)),
    sa.Column('exit_at', UTCDT),
    sa.Column('status', sa.String(8), nullable=False),
    sa.Column('segment', sa.Integer, nullable=False),
    sa.Column('opened_by', sa.String(40), nullable=False),
    sa.Column('closed_by', sa.String(40)),
    sa.Column('entry_charges', PRICE),   # M8: Zerodha charges of the opening fill (rupees); NULL on legs filled before M8
    sa.Column('exit_charges', PRICE),
    sa.Column('expiry', sa.Date),        # M10: the leg's own expiry (a double diagonal holds two); NULL = the run's expiry
    sa.CheckConstraint("side IN ('SELL','BUY')", name='ck_strategy_legs_side'),
    sa.CheckConstraint("option_type IN ('CE','PE')", name='ck_strategy_legs_type'),
    sa.CheckConstraint("status IN ('OPEN','CLOSED')", name='ck_strategy_legs_status'),
)

events = sa.Table(
    'strategy_events', metadata,
    sa.Column('id', sa.String(36), primary_key=True),
    sa.Column('run_id', sa.ForeignKey('strategy_runs.id'), nullable=False),
    sa.Column('at', UTCDT, nullable=False),
    sa.Column('kind', sa.String(32), nullable=False),
    sa.Column('status', sa.String(12)),
    sa.Column('record', sa.JSON, nullable=False),
    sa.Index('ix_strategy_events_run', 'run_id', 'at'),
)

marks = sa.Table(
    'strategy_marks', metadata,
    sa.Column('id', sa.String(36), primary_key=True),
    sa.Column('run_id', sa.ForeignKey('strategy_runs.id'), nullable=False),
    sa.Column('minute', UTCDT, nullable=False),
    sa.Column('segment', sa.Integer, nullable=False),
    sa.Column('record', sa.JSON, nullable=False),
    sa.UniqueConstraint('run_id', 'minute', name='uq_strategy_marks_minute'),
)

TABLES = (runs, legs, events, marks)

# M6.1 real (Kite) execution audit: every broker order the app sends and every Paper/Real switch.
broker_orders = sa.Table(
    'broker_orders', metadata,
    sa.Column('id', sa.String(36), primary_key=True),
    sa.Column('run_id', sa.String(36), index=True),  # no FK: a failed entry leaves orders without a run row
    sa.Column('purpose', sa.String(40), nullable=False),
    sa.Column('broker_order_id', sa.String(40)),
    sa.Column('tag', sa.String(20), nullable=False),
    sa.Column('tradingsymbol', sa.String(40), nullable=False),
    sa.Column('side', sa.String(4), nullable=False),
    sa.Column('product', sa.String(8), nullable=False),
    sa.Column('quantity', sa.Integer, nullable=False),
    sa.Column('limit_price', PRICE, nullable=False),
    sa.Column('status', sa.String(24), nullable=False),
    sa.Column('filled_quantity', sa.Integer, nullable=False),
    sa.Column('average_price', PRICE),
    sa.Column('message', sa.String(300)),
    sa.Column('placed_at', UTCDT, nullable=False),
    sa.Column('updated_at', UTCDT, nullable=False),
    sa.CheckConstraint("side IN ('SELL','BUY')", name='ck_broker_orders_side'),
)

mode_log = sa.Table(
    'execution_mode_log', metadata,
    sa.Column('id', sa.String(36), primary_key=True),
    sa.Column('at', UTCDT, nullable=False),
    sa.Column('mode', sa.String(8), nullable=False),
    sa.Column('record', sa.JSON, nullable=False),
    sa.CheckConstraint("mode IN ('PAPER','LIVE')", name='ck_execution_mode_log_mode'),
)

LIVE_TABLES = (broker_orders, mode_log)

# M8 paper account (virtual funds; a reset starts a new account and a new Paper journal) and saved risk limits.
paper_accounts = sa.Table(
    'paper_accounts', metadata,
    sa.Column('id', sa.String(36), primary_key=True),
    sa.Column('started_at', UTCDT, nullable=False),
    sa.Column('ended_at', UTCDT),
    sa.Column('capital', PRICE, nullable=False),
    sa.Column('note', sa.String(200)),
)

execution_prefs = sa.Table(
    'execution_prefs', metadata,
    sa.Column('key', sa.String(40), primary_key=True),
    sa.Column('value', sa.JSON, nullable=False),
    sa.Column('updated_at', UTCDT, nullable=False),
)

M8_TABLES = (paper_accounts, execution_prefs)
