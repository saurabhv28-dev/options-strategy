"""Archive WebSocket ticks and keep the minute bars used by existing backtests.

Covers both index spots, India VIX and a wide option window (nearest FEED_EXPIRIES expiries plus the next monthly, ATM ± FEED_STRIKE_RADIUS
strikes, for NIFTY and BANKNIFTY), plus anything else the app subscribes (open positions, previews). A strike that
enters the window stays recorded for the rest of the session, so a moving market does not leave gaps in a series.
Each bar keeps LTP open/high/low/close, the last best bid/ask, cumulative and per-minute volume, OI and tick count.
"""
import os
from collections import deque
from datetime import date, datetime, timedelta, timezone
from itertools import islice
from threading import Event, Thread
from uuid import uuid4
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from backend.feed_storage import feed_bars, feed_instruments, feed_ticks
from backend.market_calendar import IST
from backend.market_data import INDICES, iso, stamp

GRACE_SECONDS = 5
TICK_BATCH_SIZE = 2000
MAX_PENDING_TICKS = 100_000
UNIX_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


class FeedRecorder:
    def __init__(self, market, db, env=None):
        env = os.environ if env is None else env
        self.market, self.db = market, db
        self.enabled = env.get('FEED_RECORD_ENABLED', 'true').strip().lower() == 'true' and db is not None
        self.radius = int(env.get('FEED_STRIKE_RADIUS', '15'))
        self.expiry_count = int(env.get('FEED_EXPIRIES', '2'))
        self.bars, self.done = {}, []
        self.prev_volume = {}
        self.flushed_through = None
        self.session = None
        self.sticky = set()
        self.known = set()
        self._chains = {}
        self.bars_written = self.late_ticks = self.dropped = 0
        self.session_bars = 0
        self.last_flush_at = self.error_code = None
        self.pending_ticks = deque()
        self.tick_instruments = set()
        self.ticks_written = self.dropped_ticks = 0
        self.last_tick_flush_at = self.tick_error_code = None
        self.tick_stop = Event()
        self.tick_worker = None

    def attach(self):
        self.market.extensions['feed'] = self
        self.market.tick_hooks.append(self.on_tick)
        self.market.stream_tick_hooks.append(self.on_stream_tick)
        return self

    def start(self):
        if self.enabled and not (self.tick_worker and self.tick_worker.is_alive()):
            self.tick_stop.clear()
            self.tick_worker = Thread(target=self.run_ticks, name='feed-tick-writer', daemon=True)
            self.tick_worker.start()

    def stop(self):
        if self.tick_worker:
            self.tick_stop.set()
            self.tick_worker.join()

    def run_ticks(self):
        while not self.tick_stop.wait(1):
            self.flush_ticks()
        self.flush_ticks()

    def on_stream_tick(self, token, packet, received_at, exchange_ts):
        """Queue one decoded WebSocket packet while the collector lock is held."""
        if not self.enabled or token is None:
            return
        if len(self.pending_ticks) >= MAX_PENDING_TICKS:
            self.dropped_ticks += 1
            return
        # Kite sends a zero exchange timestamp on some initial option packets.
        if exchange_ts == UNIX_EPOCH:
            exchange_ts = None
        session = (exchange_ts or received_at).astimezone(IST).date()
        self.pending_ticks.append(dict(event_id=uuid4(), session_date=session, instrument_token=token,
                                       received_at=received_at, exchange_ts=exchange_ts, packet=packet))

    def flush_ticks(self):
        """Flush the current backlog in order, keeping uncommitted packets for retry."""
        with self.market.lock:
            remaining = len(self.pending_ticks)
        while remaining:
            with self.market.lock:
                batch = list(islice(self.pending_ticks, min(remaining, TICK_BATCH_SIZE)))
                new = {}
                for row in batch:
                    token, session = row['instrument_token'], row['session_date']
                    key = session, token
                    if key not in self.tick_instruments and key not in new and token in self.market.contracts:
                        new[key] = self.instrument(token, session)
            rows = [dict(row, packet={k: iso(stamp(v)) if isinstance(v, datetime) else v
                                      for k, v in row['packet'].items()}) for row in batch]
            try:
                with self.db.begin() as con:
                    insert = pg_insert if con.dialect.name == 'postgresql' else sqlite_insert
                    if new:
                        con.execute(insert(feed_instruments).on_conflict_do_nothing(
                            index_elements=['session_date', 'instrument_token']), list(new.values()))
                    con.execute(insert(feed_ticks).on_conflict_do_nothing(index_elements=['event_id']), rows)
            except sa.exc.SQLAlchemyError:
                with self.market.lock:
                    self.tick_error_code = 'TICK_STORAGE_UNAVAILABLE'
                return
            with self.market.lock:
                for _ in batch:
                    self.pending_ticks.popleft()
                self.tick_instruments.update(new)
                self.ticks_written += len(batch)
                self.last_tick_flush_at = iso(self.market.clock())
                self.tick_error_code = None
            remaining -= len(batch)

    # ------------------------------------------------------------ subscription
    def chain(self, index):
        """{expiry: {strike: [tokens]}} for the nearest expiries (cached per instrument master)."""
        m = self.market
        today = str(m.clock().astimezone(IST).date())
        key = (m.master_at, today)
        hit = self._chains.get(index)
        if hit and hit[0] == key:
            return hit[1]
        rows = {}
        for token, r in m.contracts.items():
            if r.get('name') == index and r.get('instrument_type') in ('CE', 'PE') and r.get('expiry') and r['expiry'] >= today:
                rows.setdefault(r['expiry'], {}).setdefault(float(r['strike']), []).append(token)
        ordered = sorted(rows)
        out = {e: rows[e] for e in ordered[:self.expiry_count]}
        # plus the first monthly (last expiry of its month) after them: the double diagonal's hedge expiry
        monthly = [e for i, e in enumerate(ordered) if i + 1 == len(ordered) or ordered[i + 1][:7] != e[:7]]
        nxt = next((e for e in monthly if out and e > max(out)), None)
        if nxt and self.expiry_count > 0:
            out[nxt] = rows[nxt]
        self._chains[index] = (key, out)
        return out

    def desired_tokens(self):
        """Called by the collector with market.lock held."""
        if not self.enabled:
            return set()
        m = self.market
        session = m.clock().astimezone(IST).date()
        if session != self.session:
            self.session, self.sticky, self.session_bars = session, set(), 0
        tokens = set(m.spots.values()) | ({m.vix_token} if m.vix_token else set())
        for index in INDICES:
            spot = (m.quotes.get(m.spots.get(index)) or {}).get('ltp')
            if not spot:
                continue
            for strikes in self.chain(index).values():
                ordered = sorted(strikes)
                if not ordered:
                    continue
                atm = min(range(len(ordered)), key=lambda i: (abs(ordered[i] - spot), ordered[i]))
                for s in ordered[max(0, atm - self.radius):atm + self.radius + 1]:
                    tokens.update(strikes[s])
        self.sticky |= tokens
        return set(self.sticky)

    # ------------------------------------------------------------ bars
    def on_tick(self, token, q):
        """market.lock held. Fold one accepted quote into the token's current minute bar."""
        if not self.enabled:
            return
        ts = stamp(q.get('exchange_ts')) or stamp(q.get('received_at'))
        if ts is None or q.get('ltp') is None:
            return
        minute = ts.replace(second=0, microsecond=0)
        if self.flushed_through is not None and minute <= self.flushed_through:
            self.late_ticks += 1
            return
        b = self.bars.get(token)
        if b is not None and b['minute'] != minute:
            if minute < b['minute']:
                self.late_ticks += 1
                return
            self.done.append(b)
            b = None
        px = float(q['ltp'])
        if b is None:
            b = self.bars[token] = dict(minute=minute, instrument_token=token, open=px, high=px, low=px, close=px, ticks=0)
        b['high'], b['low'], b['close'] = max(b['high'], px), min(b['low'], px), px
        b.update(bid=q.get('bid'), ask=q.get('ask'), volume=q.get('volume'), oi=q.get('oi'), last_exchange_ts=stamp(q.get('exchange_ts')))
        b['ticks'] += 1

    def instrument(self, token, session):
        m = self.market
        r = m.contracts.get(token, {})
        index = next((i for i, t in m.spots.items() if t == token), None)
        kind = 'INDEX' if index else 'VIX' if token == m.vix_token else r.get('instrument_type') or 'OTHER'
        return dict(session_date=session, instrument_token=token, exchange=r.get('exchange') or 'NSE', tradingsymbol=r.get('tradingsymbol') or str(token),
                    name=index or r.get('name'), kind=kind[:6], expiry=date.fromisoformat(r['expiry']) if r.get('expiry') else None,
                    strike=float(r['strike']) if r.get('strike') and kind in ('CE', 'PE') else None, lot_size=r.get('lot_size'), tick_size=r.get('tick_size'))

    def cycle(self):
        if not self.enabled:
            return
        m = self.market
        now = m.clock()
        cutoff = (now - timedelta(seconds=GRACE_SECONDS)).replace(second=0, microsecond=0)
        with m.lock:
            for token in [t for t, b in self.bars.items() if b['minute'] < cutoff]:
                self.done.append(self.bars.pop(token))
            batch, self.done = self.done, []
            closed = cutoff - timedelta(minutes=1)
            self.flushed_through = max(self.flushed_through, closed) if self.flushed_through else closed
            rows, new = [], []
            for b in batch:
                session = b['minute'].astimezone(IST).date()
                prev = self.prev_volume.get(b['instrument_token'])
                vol = b.get('volume')
                delta = vol - prev[1] if vol is not None and prev and prev[0] == session and vol >= prev[1] else None
                if vol is not None:
                    self.prev_volume[b['instrument_token']] = (session, vol)
                rows.append(dict(b, session_date=session, volume_delta=delta))
                if (session, b['instrument_token']) not in self.known:
                    new.append(self.instrument(b['instrument_token'], session))
        if not rows:
            return
        try:
            with self.db.begin() as con:
                if new:
                    have = {(r.session_date, r.instrument_token) for r in con.execute(sa.select(feed_instruments.c.session_date, feed_instruments.c.instrument_token).where(
                        feed_instruments.c.session_date.in_({n['session_date'] for n in new}), feed_instruments.c.instrument_token.in_([n['instrument_token'] for n in new])))}
                    fresh = [n for n in new if (n['session_date'], n['instrument_token']) not in have]
                    if fresh:
                        con.execute(feed_instruments.insert(), fresh)
                con.execute(feed_bars.insert(), rows)
            self.known.update((n['session_date'], n['instrument_token']) for n in new)
            self.error_code = None
        except sa.exc.IntegrityError:
            self._insert_one_by_one(rows, new)
        except sa.exc.SQLAlchemyError:
            self.dropped += len(rows)
            self.error_code = 'FEED_STORAGE_UNAVAILABLE'
            return
        self.bars_written += len(rows)
        self.session_bars += len(rows)
        self.last_flush_at = iso(now)

    def _insert_one_by_one(self, rows, new):
        for table, items in ((feed_instruments, new), (feed_bars, rows)):
            for item in items:
                try:
                    with self.db.begin() as con:
                        con.execute(table.insert().values(**item))
                except sa.exc.IntegrityError:
                    pass
        self.known.update((n['session_date'], n['instrument_token']) for n in new)

    # ------------------------------------------------------------ reads
    def status(self):
        with self.market.lock:
            open_bars, tracked = len(self.bars), len(self.sticky)
            ticks = dict(enabled=self.enabled, ticks_written=self.ticks_written, pending_ticks=len(self.pending_ticks),
                         dropped_ticks=self.dropped_ticks, last_flush_at=self.last_tick_flush_at, error_code=self.tick_error_code)
        return dict(enabled=self.enabled, interval='1m', expiries=self.expiry_count, strike_radius=self.radius, tracked_tokens=tracked,
                    open_bars=open_bars, bars_written=self.bars_written, session_bars=self.session_bars, late_ticks=self.late_ticks,
                    dropped_bars=self.dropped, last_flush_at=self.last_flush_at, error_code=self.error_code, tick_archive=ticks)

    def query_ticks(self, session, instrument_token=None, after_id=0, limit=10_000):
        t, i = feed_ticks, feed_instruments
        q = (sa.select(t.c.id, t.c.instrument_token, t.c.received_at, t.c.exchange_ts, t.c.packet,
                       i.c.tradingsymbol, i.c.name, i.c.kind, i.c.expiry, i.c.strike, i.c.lot_size)
             .select_from(t.outerjoin(i, sa.and_(i.c.session_date == t.c.session_date, i.c.instrument_token == t.c.instrument_token)))
             .where(t.c.session_date == session, t.c.id > after_id))
        if instrument_token is not None:
            q = q.where(t.c.instrument_token == instrument_token)
        with self.db.connect() as con:
            rows = con.execute(q.order_by(t.c.id).limit(limit + 1)).mappings().all()
        return [dict(r, received_at=iso(_utc(r['received_at'])), exchange_ts=iso(_utc(r['exchange_ts'])),
                     expiry=r['expiry'].isoformat() if r['expiry'] else None,
                     strike=float(r['strike']) if r['strike'] is not None else None) for r in rows[:limit]], len(rows) > limit

    def sessions(self, limit=60):
        with self.db.connect() as con:
            rows = con.execute(sa.select(feed_bars.c.session_date, sa.func.count().label('bars'), sa.func.count(sa.distinct(feed_bars.c.instrument_token)).label('instruments'),
                                         sa.func.min(feed_bars.c.minute).label('first'), sa.func.max(feed_bars.c.minute).label('last'))
                               .group_by(feed_bars.c.session_date).order_by(feed_bars.c.session_date.desc()).limit(limit)).all()
        return [dict(session_date=str(r.session_date), bars=r.bars, instruments=r.instruments, first_minute=iso(stamp(r.first) if isinstance(r.first, str) else _utc(r.first)),
                     last_minute=iso(stamp(r.last) if isinstance(r.last, str) else _utc(r.last))) for r in rows]

    def query(self, session, index=None, expiry=None, option_type=None, strike=None, limit=200000):
        i, b = feed_instruments, feed_bars
        q = (sa.select(b.c.minute, i.c.tradingsymbol, i.c.name, i.c.kind, i.c.expiry, i.c.strike, i.c.lot_size, b.c.open, b.c.high, b.c.low, b.c.close,
                       b.c.bid, b.c.ask, b.c.volume, b.c.volume_delta, b.c.oi, b.c.ticks, b.c.instrument_token)
             .select_from(b.join(i, sa.and_(i.c.session_date == b.c.session_date, i.c.instrument_token == b.c.instrument_token)))
             .where(b.c.session_date == session))
        if index:
            q = q.where(sa.or_(i.c.name == index, i.c.kind == 'VIX'))
        if expiry:
            q = q.where(sa.or_(i.c.expiry == expiry, i.c.kind.in_(('INDEX', 'VIX'))))
        if option_type:
            q = q.where(sa.or_(i.c.kind == option_type, i.c.kind.in_(('INDEX', 'VIX'))))
        if strike is not None:
            q = q.where(sa.or_(i.c.strike == strike, i.c.kind.in_(('INDEX', 'VIX'))))
        with self.db.connect() as con:
            rows = con.execute(q.order_by(b.c.minute, i.c.kind, i.c.expiry, i.c.strike).limit(limit)).all()
        num = lambda v: None if v is None else float(v)
        return [dict(minute=iso(_utc(r.minute)), tradingsymbol=r.tradingsymbol, name=r.name, kind=r.kind, expiry=str(r.expiry) if r.expiry else None,
                     strike=num(r.strike), lot_size=r.lot_size, open=num(r.open), high=num(r.high), low=num(r.low), close=num(r.close), bid=num(r.bid), ask=num(r.ask),
                     volume=r.volume, volume_delta=r.volume_delta, oi=r.oi, ticks=r.ticks, instrument_token=r.instrument_token) for r in rows]


def _utc(v):
    from datetime import timezone
    if v is None:
        return None
    return v.replace(tzinfo=timezone.utc) if v.tzinfo is None else v.astimezone(timezone.utc)
