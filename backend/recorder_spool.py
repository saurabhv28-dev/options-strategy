"""Durable local raw-packet spool and independent PostgreSQL batch writer."""
from contextlib import closing
from datetime import date, datetime
import json
import logging
from pathlib import Path
from queue import Empty, Full, Queue
import sqlite3
from threading import Event, Lock, Thread
from time import monotonic
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from backend.feed_recorder import FeedRecorder, UNIX_EPOCH
from backend.feed_storage import feed_bars, feed_instruments, feed_ticks
from backend.market_data import INDICES, iso, stamp
from backend.market_calendar import IST

log = logging.getLogger(__name__)
CAPTURE_CAPACITY = 100_000
SPOOL_BATCH = 2000
WEEKLY_STRIKES = 8


def _json_default(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    raise TypeError('Unsupported recorded value')


class DurableRecorder(FeedRecorder):
    def __init__(self, market, db, spool_path, batch_seconds=120, spool_bytes=8*1024**3):
        super().__init__(market, db)
        self.spool_path = Path(spool_path)
        self.spool_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.batch_seconds = batch_seconds
        self.spool_bytes = spool_bytes
        self.capture = Queue(CAPTURE_CAPACITY)
        self.capture_allowed = False
        self.spool_lock = Lock()
        self.db_wake = Event()
        self.workers = []
        self.capture_errors = None
        self.end_requested = False
        self.last_spooled = None
        self.last_committed = None
        self.spool_count = 0
        self.oldest_received = None
        self.metadata_cache = {}
        self.weekly_chains = {}
        self.weekly_chain_key = None
        self.option_tokens = set()
        self.clock = market.clock

    def connection(self):
        con = sqlite3.connect(self.spool_path, timeout=8)
        con.execute('PRAGMA synchronous=FULL')
        return con

    def start(self):
        with closing(self.connection()) as con, con:
            con.execute('PRAGMA journal_mode=WAL')
            page_size = con.execute('PRAGMA page_size').fetchone()[0]
            con.execute(f'PRAGMA max_page_count={max(1, self.spool_bytes // page_size)}')
            con.execute('CREATE TABLE IF NOT EXISTS backlog (id INTEGER PRIMARY KEY, event_id TEXT NOT NULL, '
                        'received TEXT NOT NULL, exchange TEXT, instrument TEXT NOT NULL, packet TEXT NOT NULL)')
            self.spool_count, first, last = con.execute('SELECT count(*), min(received), max(received) FROM backlog').fetchone()
            self.oldest_received = stamp(first)
            self.last_spooled = stamp(last)
        self.tick_stop.clear()
        self.db_wake.clear()
        for name, task in [('recorder-spool', self.spool_loop), ('recorder-postgres', self.persist_loop)]:
            thread = Thread(name=name, target=task, daemon=True)
            thread.start()
            self.workers.append(thread)

    def stop(self):
        self.tick_stop.set()
        self.db_wake.set()
        for thread in self.workers:
            thread.join(timeout=12)

    def desired_tokens(self):
        """Select the nearest weekly expiry and eight paired strikes per index."""
        market = self.market
        session = market.clock().astimezone(IST).date()
        if session != self.session:
            self.session, self.session_bars = session, 0
        key = (market.master_at, session)
        if key != self.weekly_chain_key:
            self.weekly_chains.clear()
            for index in INDICES:
                expiry = next((entry['expiry'] for entry in market.expiries(index)
                               if entry['expiry_family'] == 'weekly'), None)
                if expiry:
                    self.weekly_chains[index] = {
                        strike: (pair['CE'], pair['PE'])
                        for strike, pair in market.option_pairs(index, expiry).items()
                        if 'CE' in pair and 'PE' in pair
                    }
            self.weekly_chain_key = key
        tokens = set()
        if self.enabled:
            for index, chain in self.weekly_chains.items():
                spot = market.quotes.get(market.spots.get(index), {}).get('ltp')
                if spot and spot > 0:
                    closest = sorted(chain, key=lambda strike: (abs(strike - spot), strike))[:WEEKLY_STRIKES]
                    for strike in closest:
                        tokens.update(chain[strike])
        self.option_tokens = tokens
        return tokens

    def in_scope(self, token):
        return (token in self.option_tokens or token in self.market.spots.values()
                or token == self.market.vix_token)

    def on_stream_tick(self, token, packet, received_at, exchange_ts):
        if not self.enabled or not self.capture_allowed or token is None or not self.in_scope(token):
            return
        if exchange_ts == UNIX_EPOCH:
            exchange_ts = None
        session = (exchange_ts or received_at).astimezone(IST).date()
        key = (session, token)
        details = self.metadata_cache.get(key)
        if details is None:
            details = self.metadata_cache[key] = self.instrument(token, session)
        try:
            self.capture.put_nowait((received_at, exchange_ts, details, packet))
        except Full:
            self.dropped_ticks += 1

    def cycle(self):
        # PostgreSQL writes are owned by a different thread from subscriptions and SQLite capture.
        pass

    def on_tick(self, token, quote):
        if self.capture_allowed and self.in_scope(token):
            super().on_tick(token, quote)

    def drain(self):
        with self.market.lock:
            self.end_requested = True
        self.db_wake.set()

    def spool_loop(self):
        con = self.connection()
        size = con.execute('PRAGMA page_size').fetchone()[0]
        con.execute(f'PRAGMA max_page_count={max(1, self.spool_bytes // size)}')
        batch = []
        try:
            while not self.tick_stop.is_set() or not self.capture.empty() or batch:
                if not batch:
                    try:
                        batch.append(self.capture.get(timeout=.25))
                    except Empty:
                        continue
                    deadline = monotonic() + .1
                    while len(batch) < SPOOL_BATCH:
                        try:
                            batch.append(self.capture.get(timeout=max(0, deadline - monotonic())))
                        except Empty:
                            break
                try:
                    rows = [(str(uuid4()), iso(at), iso(exchange), json.dumps(instrument, default=_json_default),
                             json.dumps(packet, default=_json_default)) for at, exchange, instrument, packet in batch]
                    with self.spool_lock:
                        with con:
                            con.executemany('INSERT INTO backlog (event_id,received,exchange,instrument,packet) VALUES (?,?,?,?,?)', rows)
                        with self.market.lock:
                            self.last_spooled = batch[-1][0]
                            self.spool_count += len(batch)
                            self.oldest_received = self.oldest_received or batch[0][0]
                            self.capture_errors = None
                    batch.clear()
                except (sqlite3.Error, TypeError, ValueError) as exc:
                    self.capture_errors = 'SPOOL_' + type(exc).__name__.upper()
                    if isinstance(exc, (TypeError, ValueError)):
                        self.dropped_ticks += len(batch)
                        batch.clear()
                    elif self.tick_stop.wait(.5):
                        with self.market.lock:
                            self.dropped_ticks += len(batch) + self.capture.qsize()
                        log.error('Recorder stopped with undurable ticks')
                        return
        finally:
            con.close()

    def ensure_schema(self):
        with self.db.begin() as con:
            for table in (feed_instruments, feed_ticks, feed_bars):
                table.create(con, checkfirst=True)

    def flush_spool(self, con):
        hi = con.execute('SELECT max(id) FROM backlog').fetchone()[0]
        while hi is not None:
            rows = con.execute('SELECT id,event_id,received,exchange,instrument,packet FROM backlog '
                               'WHERE id<=? ORDER BY id LIMIT ?', (hi, SPOOL_BATCH)).fetchall()
            if not rows:
                return
            instruments, ticks = {}, []
            for _, key, received, exchange, row, packet in rows:
                instrument = json.loads(row)
                day = instrument['session_date'] = date.fromisoformat(instrument['session_date'])
                expiry = instrument['expiry']
                instrument['expiry'] = date.fromisoformat(expiry) if expiry else None
                token = instrument['instrument_token']
                instruments[day, token] = instrument
                ticks.append(dict(event_id=UUID(key), session_date=day, instrument_token=token,
                                  received_at=stamp(received), exchange_ts=stamp(exchange), packet=json.loads(packet)))
            with self.db.begin() as pg:
                insert = pg_insert if pg.dialect.name == 'postgresql' else sqlite_insert
                pg.execute(insert(feed_instruments).on_conflict_do_nothing(
                    index_elements=['session_date', 'instrument_token']), list(instruments.values()))
                pg.execute(insert(feed_ticks).on_conflict_do_nothing(index_elements=['event_id']), ticks)
            # The spool IDs are acknowledged only after commit. Retrying this batch is idempotent.
            with self.spool_lock:
                with con:
                    con.execute('DELETE FROM backlog WHERE id<=?', (rows[-1][0],))
                next_row = con.execute('SELECT received FROM backlog ORDER BY id LIMIT 1').fetchone()
                with self.market.lock:
                    self.ticks_written += len(ticks)
                    self.spool_count = max(0, self.spool_count-len(ticks))
                    self.oldest_received = stamp(next_row[0]) if next_row else None
                    self.last_committed = stamp(rows[-1][2])
                    self.last_tick_flush_at = iso(self.clock())
                    self.tick_error_code = None

    def persist_loop(self):
        con = self.connection()
        next_flush = monotonic() + self.batch_seconds
        schema_ready = False
        try:
            while not self.tick_stop.is_set():
                forced = self.db_wake.wait(1)
                self.db_wake.clear()
                try:
                    if not schema_ready:
                        self.ensure_schema()
                        schema_ready = True
                    if forced or self.end_requested or monotonic() >= next_flush:
                        self.flush_spool(con)
                        next_flush = monotonic() + self.batch_seconds
                        self.tick_error_code = None
                        with self.market.lock:
                            if not self.spool_count and self.capture.empty():
                                self.end_requested = False
                    super().cycle()
                except (sa.exc.SQLAlchemyError, sqlite3.Error):
                    self.tick_error_code = 'ARCHIVE_WRITE_UNAVAILABLE'
                    schema_ready = False
                    self.tick_stop.wait(5)
        finally:
            con.close()

    def status(self):
        base = super().status()
        with self.market.lock:
            base['tick_archive'].update(
                pending_ticks=self.spool_count + self.capture.qsize(), durable_ticks_pending=self.spool_count,
                in_memory_ticks=self.capture.qsize(), last_spooled_at=iso(self.last_spooled),
                last_committed_received_at=iso(self.last_committed), oldest_uncommitted_at=iso(self.oldest_received),
                batch_seconds=self.batch_seconds, capture_error=self.capture_errors,
                workers_alive=bool(self.workers) and all(w.is_alive() for w in self.workers))
        return base
