"""Read and assess the recorded feed used for an isolated strategy replay."""
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from itertools import groupby

import sqlalchemy as sa

from backend.diagonal_engine import KEY as DIAGONAL, default_strikes
from backend.exit_engine import SETTINGS as EXIT_SETTINGS
from backend.execution_service import db_ts
from backend.feed_storage import feed_bars, feed_instruments, feed_ticks
from backend.kite_adapter import CALLBACK, Settings
from backend.market_calendar import IST
from backend.market_data import MarketService, iso
from backend.premium_engine import PremiumEngine
from backend.strategy_engine import DEFAULTS, leg_plan, snap

INDEX = 'NIFTY'
MATERIAL_GAP_SECONDS = 30
SECOND = timedelta(seconds=1)


class ReplayDataError(Exception):
    pass


class OfflineAdapter:
    def historical(self, *args, **kwargs):
        raise ReplayDataError('Historical broker calls are unavailable in replay')


class RecordedMarket(MarketService):
    def __init__(self, archive):
        self.now = archive.open_at
        super().__init__(settings=Settings({
            'KITE_ENABLED': 'true', 'KITE_API_KEY': 'RECORDED', 'KITE_API_SECRET': 'RECORDED',
            'KITE_REDIRECT_URL': CALLBACK,
        }), adapter=OfflineAdapter(), calendar=archive.calendar, clock=lambda: self.now)
        self.authenticated, self.stream_status = True, 'CONNECTED'
        self.spots = {INDEX: archive.spot} if archive.spot is not None else {}
        self.vix_token = archive.vix
        self.selected[INDEX] = archive.settings['expiry']
        self.contracts = archive.contracts
        self.receipt_clock = {}

    def ingest_recorded(self, at, rows, inspect=None):
        self.now = at
        instant = at.isoformat()
        for packet_id, token, _, exchange, packet in rows:
            previous = self.quotes.get(token)
            self.ingest((dict(packet, instrument_token=token, exchange_timestamp=db_ts(exchange)),))
            quote = self.quotes.get(token)
            accepted = quote is not previous
            usable = False
            if accepted and quote:
                quote['replay_tick_id'] = packet_id
                usable = (quote['received_at'] == instant and quote['ltp'] > 0 and
                          (token == self.spots.get(INDEX) or token == self.vix_token or executable(quote)))
                if usable:
                    self.receipt_clock[token] = at
            if inspect:
                inspect(token, at, usable)

def executable(quote):
    return bool(quote and quote.get('bid') and quote.get('ask') and 0 < quote['bid'] <= quote['ask'])


def local_clock(day, value):
    return datetime.combine(day, value, IST).astimezone(timezone.utc)


class Archive:
    def __init__(self, bind, settings, calendar, snapshot=None, context_bind=None):
        self.bind, self.settings, self.calendar = bind, settings, calendar
        self.context_bind = context_bind if context_bind is not None else bind
        self.day = date.fromisoformat(settings['session'])
        session = calendar.sessions.get(settings['session'])
        if not session or not session['open'] or (session.get('special') and not session.get('verified_hours')):
            raise ReplayDataError('The selected date has no verified trading session')
        self.open_at = local_clock(self.day, time.fromisoformat(session['start']))
        self.end_at = local_clock(self.day, time.fromisoformat(session['end']))
        self.cutoff_at = local_clock(self.day, EXIT_SETTINGS['square_off'])
        if not self.open_at < self.cutoff_at < self.end_at:
            raise ReplayDataError('This session does not include the configured 15:15 square-off')
        self.entries = [local_clock(self.day, time.fromisoformat(entry)) for entry in settings['entries']]
        self.entry_cutoff = local_clock(self.day, EXIT_SETTINGS['no_risk_after'])
        if any(not self.open_at <= entry < self.entry_cutoff for entry in self.entries):
            raise ReplayDataError('Entry times must fall within the session and before 14:45 IST')
        with bind.connect() as con:
            hi = snapshot if snapshot is not None else con.scalar(sa.select(sa.func.max(feed_ticks.c.id)).where(feed_ticks.c.session_date == self.day))
            i = feed_instruments.c
            rows = con.execute(sa.select(feed_instruments).where(i.session_date == self.day,
                sa.or_(i.name == INDEX, i.kind == 'VIX'))).mappings().all()
            b = feed_bars.c
            self.bar_window = con.execute(sa.select(sa.func.min(b.minute), sa.func.max(b.minute))
                .select_from(feed_bars.join(feed_instruments, sa.and_(b.session_date == i.session_date, b.instrument_token == i.instrument_token)))
                .where(b.session_date == self.day, i.name == INDEX, sa.or_(i.expiry == date.fromisoformat(settings['expiry']), i.kind == 'INDEX'))).one()
        self.snapshot = hi or 0
        option_expiries = {settings['expiry'], settings.get('weekly_expiry'), settings.get('hedge_expiry')}
        self.contracts = {}
        self.tokens = []
        self.spot, self.vix = None, None
        for row in rows:
            token, kind = row['instrument_token'], row['kind']
            expiry = iso(row['expiry'])
            if kind == 'INDEX':
                self.spot = token
            elif kind == 'VIX':
                self.vix = token
            elif kind not in ('CE', 'PE') or row['strike'] is None or expiry is None:
                continue
            self.contracts[token] = dict(instrument_uid=f"{row['exchange']}:{row['tradingsymbol']}", instrument_token=token,
                tradingsymbol=row['tradingsymbol'], exchange=row['exchange'], name=row['name'], instrument_type=kind,
                expiry=expiry, strike=float(row['strike']) if row['strike'] is not None else None,
                lot_size=row['lot_size'], tick_size=float(row['tick_size'] or 0.05))
            if kind in ('INDEX', 'VIX') or expiry in option_expiries:
                self.tokens.append(token)

    def packets(self):
        t = feed_ticks.c
        query = (sa.select(t.id, t.instrument_token, t.received_at, t.exchange_ts, t.packet)
                 .where(t.session_date == self.day, t.id <= self.snapshot, t.instrument_token.in_(self.tokens),
                        t.received_at >= self.open_at, t.received_at < self.end_at)
                 .order_by(t.received_at, t.id))
        with self.bind.connect() as con:
            with con.execution_options(yield_per=2500).execute(query) as rows:
                yield from rows

    def timeline(self, market, on_clock, cancel, progress, inspect=None):
        """Keep packet arrival timestamps, issuing clock callbacks after all quotes at that instant."""
        clock = self.open_at
        for received, packets in groupby(self.packets(), key=lambda row: row.received_at):
            at = db_ts(received)
            if cancel.is_set():
                return
            while clock < at:
                market.now = clock
                if on_clock(clock):
                    return
                if clock.second == 0:
                    progress(clock)
                clock += SECOND
            market.ingest_recorded(at, packets, inspect)
        while clock < self.end_at and not cancel.is_set():
            market.now = clock
            if on_clock(clock):
                return
            if clock.second == 0:
                progress(clock)
            clock += SECOND


@dataclass
class FeedCoverage:
    symbol: str
    count: int = 0
    usable: int = 0
    first: datetime | None = None
    last: datetime | None = None
    gaps: list = field(default_factory=list)

    def add(self, at, usable):
        self.count += 1
        if not usable:
            return
        self.usable += 1
        if self.last and (at - self.last).total_seconds() > MATERIAL_GAP_SECONDS:
            self.gaps.append((self.last, at))
        if self.first is None:
            self.first = at
        self.last = at

    def report(self):
        return dict(symbol=self.symbol, packets=self.count, usable_packets=self.usable,
                    first=iso(self.first), last=iso(self.last), gap_count=len(self.gaps))


def entry_tokens(archive, market, premium, strategy):
    spot = market.quotes.get(archive.spot)
    if market.quote_status(spot) != 'LIVE':
        return None, 'SPOT_QUOTE_UNAVAILABLE'
    expiry = archive.settings['expiry']
    if strategy == DIAGONAL:
        weekly, hedge = archive.settings.get('weekly_expiry'), archive.settings.get('hedge_expiry')
        weekly_map, hedge_map = premium.strike_map(INDEX, weekly), premium.strike_map(INDEX, hedge)
        if not weekly_map or not hedge_map:
            return None, 'DIAGONAL_EXPIRIES_UNAVAILABLE'
        strikes = default_strikes(spot['ltp'], sorted(weekly_map), sorted(hedge_map), INDEX)
        tokens = [series.get(strikes[key], {}).get(kind) for series, key, kind in (
            (hedge_map, 'buy_ce', 'CE'), (weekly_map, 'sell_ce', 'CE'),
            (weekly_map, 'sell_pe', 'PE'), (hedge_map, 'buy_pe', 'PE'))]
    else:
        series = premium.strike_map(INDEX, expiry)
        if not series:
            return None, 'OPTION_CHAIN_UNAVAILABLE'
        atm = snap(sorted(series), spot['ltp'])
        tokens = [series.get(strike, {}).get(kind)
                  for _, kind, strike in leg_plan(strategy, atm, sorted(series), DEFAULTS[INDEX])]
    for token in tokens:
        q = market.quotes.get(token)
        if not executable(q) or market.quote_status(q) != 'LIVE':
            return tokens, 'ENTRY_BID_ASK_UNAVAILABLE'
    return tokens, None


def preflight(archive, cancel, progress):
    market = RecordedMarket(archive)
    premium = PremiumEngine(market, None)
    feeds = {token: FeedCoverage(archive.contracts[token]['tradingsymbol']) for token in archive.tokens}
    entries = set(archive.entries)
    cases, cutoff = [], {}

    def inspect(token, at, usable):
        feeds[token].add(at, usable)

    def on_clock(at):
        if at in entries and archive.settings['entry_mode'] == 'MATCHED':
            for strategy in archive.settings['strategies']:
                tokens, issue = entry_tokens(archive, market, premium, strategy)
                cases.append(dict(strategy=strategy, entry=iso(at), reason=issue,
                                  tokens=[token for token in tokens or [] if token in feeds]))
        if at == archive.cutoff_at:
            for token in archive.tokens:
                q = market.quotes.get(token)
                seen = market.receipt_clock.get(token)
                age = (at - seen).total_seconds() if seen else None
                status = market.quote_status(q)
                cutoff[token] = dict(status=status, received_age_seconds=age,
                                     usable=bool((token in (archive.spot, archive.vix) or executable(q)) and
                                                 age is not None and age <= MATERIAL_GAP_SECONDS))

    if archive.snapshot and archive.spot is not None:
        archive.timeline(market, on_clock, cancel, progress, inspect)
    for case in cases:
        tokens = case.pop('tokens')
        entry = datetime.fromisoformat(case['entry'])
        until = archive.end_at if case['strategy'] == DIAGONAL else archive.cutoff_at
        case['instruments'] = [feeds[token].symbol for token in tokens]
        observed = [feeds[token] for token in [archive.spot, *tokens] if token in feeds]
        case['management_gaps'] = [feed.symbol for feed in observed if
            (feed.last is None or (until - feed.last).total_seconds() > MATERIAL_GAP_SECONDS or
             any(start < until and end > entry for start, end in feed.gaps))]
        case['square_off_unavailable'] = [feeds[token].symbol for token in tokens
            if case['strategy'] != DIAGONAL and not cutoff.get(token, {}).get('usable')]
    spot = feeds.get(archive.spot)
    gaps = []
    for token, feed in feeds.items():
        for start, end in feed.gaps:
            gaps.append(dict(token=token, symbol=feed.symbol, start=iso(start), end=iso(end),
                             seconds=round((end-start).total_seconds(), 3)))
    gaps.sort(key=lambda r: (-r['seconds'], r['symbol'], r['start']))
    option_count = sum(feed.usable > 0 for token, feed in feeds.items() if archive.contracts[token]['expiry'])
    reasons = []
    if not spot or not spot.usable:
        reasons.append('NIFTY_SPOT_MISSING')
    if not option_count:
        reasons.append('OPTION_QUOTES_MISSING')
    if archive.settings['entry_mode'] == 'MATCHED' and not any(not case['reason'] for case in cases):
        reasons.append('NO_EXECUTABLE_SELECTED_ENTRY')
    ranges = [dict(feed.report(), at_square_off=cutoff.get(token), expiry=archive.contracts[token]['expiry'])
              for token, feed in feeds.items()]
    partial = bool(gaps or any(c['reason'] or c['management_gaps'] or c['square_off_unavailable'] for c in cases) or
                   (spot and spot.last and spot.last < archive.cutoff_at - SECOND * MATERIAL_GAP_SECONDS))
    return dict(snapshot=archive.snapshot, readiness='BLOCKED' if reasons else 'PARTIAL' if partial else 'READY',
        reasons=reasons, packets=sum(feed.count for feed in feeds.values()), first_tick=iso(min(
            (f.first for f in feeds.values() if f.first), default=None)), last_tick=iso(max(
            (f.last for f in feeds.values() if f.last), default=None)), bar_first=iso(db_ts(archive.bar_window[0])),
        bar_last=iso(db_ts(archive.bar_window[1])), material_threshold_seconds=MATERIAL_GAP_SECONDS,
        gaps=gaps[:100], gap_count=len(gaps), feeds=ranges, cases=cases)
