"""Backtest storage for streamed packets, minute bars and per-session contracts."""
import sqlalchemy as sa
from backend.db import metadata

PRICE = sa.Numeric(16, 4)
UTCDT = sa.DateTime(timezone=True)

feed_instruments = sa.Table(
    'feed_instruments', metadata,
    sa.Column('session_date', sa.Date, primary_key=True),
    sa.Column('instrument_token', sa.BigInteger, primary_key=True),
    sa.Column('exchange', sa.String(8), nullable=False),
    sa.Column('tradingsymbol', sa.String(40), nullable=False),
    sa.Column('name', sa.String(20)),            # NIFTY / BANKNIFTY for options; index name for spot / VIX
    sa.Column('kind', sa.String(6), nullable=False),  # INDEX | VIX | CE | PE
    sa.Column('expiry', sa.Date),
    sa.Column('strike', PRICE),
    sa.Column('lot_size', sa.Integer),
    sa.Column('tick_size', PRICE),
)

feed_bars = sa.Table(
    'feed_bars', metadata,
    sa.Column('minute', UTCDT, primary_key=True),     # bar start, UTC; exchange time is used when present
    sa.Column('instrument_token', sa.BigInteger, primary_key=True),
    sa.Column('session_date', sa.Date, nullable=False),
    sa.Column('open', PRICE, nullable=False),
    sa.Column('high', PRICE, nullable=False),
    sa.Column('low', PRICE, nullable=False),
    sa.Column('close', PRICE, nullable=False),
    sa.Column('bid', PRICE),                          # best bid / ask at the last tick of the minute
    sa.Column('ask', PRICE),
    sa.Column('volume', sa.BigInteger),               # exchange cumulative day volume at the close
    sa.Column('volume_delta', sa.BigInteger),         # volume traded inside this minute (null on the first bar seen)
    sa.Column('oi', sa.BigInteger),
    sa.Column('ticks', sa.Integer, nullable=False),
    sa.Column('last_exchange_ts', UTCDT),
    sa.Index('ix_feed_bars_session', 'session_date', 'instrument_token'),
)

FEED_TABLES = (feed_instruments, feed_bars)

feed_ticks = sa.Table(
    'feed_ticks', metadata,
    sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), primary_key=True),
    sa.Column('event_id', sa.Uuid, nullable=False, unique=True),
    sa.Column('session_date', sa.Date, nullable=False),
    sa.Column('instrument_token', sa.BigInteger, nullable=False),
    sa.Column('received_at', UTCDT, nullable=False),
    sa.Column('exchange_ts', UTCDT),
    sa.Column('packet', sa.JSON, nullable=False),
    sa.Index('ix_feed_ticks_session_id', 'session_date', 'id'),
    sa.Index('ix_feed_ticks_session_token_id', 'session_date', 'instrument_token', 'id'),
)
