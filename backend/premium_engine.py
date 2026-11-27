"""M3 Premium Intelligence Engine.

Reads the single M2 collector's quote cache (no second broker connection), derives live ATM call,
put and straddle premiums normalized by the contemporaneous index level, records one observation
per minute for a rolling-ATM series and a fixed-strike series, and compares rolling-ATM premiums
with the validated EOD history for the matching trading DTE and expiry family.

Rules enforced here:
- Live values come only from LIVE quotes (fresh exchange time) with <= max skew across spot/CE/PE.
- 0-DTE contracts are never compared with history; history has no 0-DTE observations.
- Only the nearest expiry strictly after today matches Gate B's 1–5 DTE ATM sample.
- BANK NIFTY never borrows NIFTY history. Intraday comparisons are labeled indicative.
- Missing or invalid minutes stay missing; nothing is interpolated or carried forward.
"""
import threading
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4
import sqlalchemy as sa
from backend.market_calendar import IST
from backend.market_data import INDICES, iso, stamp
from backend.premium_history import FAMILIES, HISTORY_INDEX, METRICS, HistoryStore
from backend.premium_storage import observations

ENGINE_VERSION = 'm3-premium-1.0'
ROLLING, FIXED = 'ROLLING_ATM', 'FIXED_STRIKE'
BASES = (ROLLING, FIXED)
NEIGHBOURS = 2                  # strikes either side of ATM kept subscribed so ATM changes have quotes
RECORD_DEADLINE_SECONDS = 50    # wait this long within a minute for a valid sample before recording INVALID
LOOKBACKS_MINUTES = (5, 15, 30, 60)
LOOKBACK_TOLERANCE_MINUTES = 2
LAST_TRADE_WARNING_SECONDS = 60
Q12 = Decimal('1e-12')
OBSERVATION_BASIS = 'LIVE_LTP_INTRADAY'
COMPARISON_LABEL = 'Indicative only: live intraday last-traded premiums compared with historical NSE end-of-day closing premiums.'
COMPARABILITY_TEXT = {
    'COMPARABLE': 'Nearest expiry after today with 1–5 trading DTE: matches the validated historical ATM sample.',
    'NO_VALIDATED_HISTORY': 'BANK NIFTY history has not been validated; NIFTY history is never substituted.',
    'CALENDAR_UNVERIFIED': 'Trading DTE cannot be verified from the exchange calendar.',
    'ZERO_DTE_NO_BENCHMARK': 'Expiry-day (0 DTE) premiums have no historical benchmark and are never compared with 1 DTE.',
    'NOT_NEAREST_EXPIRY': 'History contains only the nearest expiry after each trade date; this expiry is not that contract.',
    'DTE_OUT_OF_RANGE': 'Historical benchmarks cover trading DTE 1–5 only.',
}


def stamp_utc(value):
    """Database timestamps: aware values convert to UTC; naive values (SQLite) were stored as UTC."""
    if value is None:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def dec(value):
    return None if value is None else Decimal(str(value))


def num(value):
    return None if value is None else float(value)


def plain(value):
    """Decimal -> float for JSON responses."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [plain(v) for v in value]
    return value


def atm(strikes, spot):
    """Nearest listed strike with both CE and PE; an exact tie selects the lower strike."""
    return min(strikes, key=lambda s: (abs(s - spot), s)) if strikes and spot else None


def comparability(index, info):
    if index != HISTORY_INDEX:
        return 'NO_VALIDATED_HISTORY'
    if info.get('trading_dte') is None:
        return 'CALENDAR_UNVERIFIED'
    if info['trading_dte'] == 0:
        return 'ZERO_DTE_NO_BENCHMARK'
    if 'NEAREST_AFTER_TODAY' not in info['roles']:
        return 'NOT_NEAREST_EXPIRY'
    if not 1 <= info['trading_dte'] <= 5:
        return 'DTE_OUT_OF_RANGE'
    return 'COMPARABLE'


def change(first, last, field):
    a, b = first.get(field), last.get(field)
    if a is None or b is None:
        return None
    return dict(from_value=a, to_value=b, change=b - a, change_pct=100 * (b / a - 1) if a > 0 else None,
                from_minute=first['minute'], to_minute=last['minute'])


def reference_row(valid, target):
    """Latest valid row at or before target, if it is within the tolerance; never interpolated."""
    candidates = [r for r in valid if stamp(r['minute']) <= target]
    if not candidates:
        return None
    ref = candidates[-1]
    return ref if (target - stamp(ref['minute'])) <= timedelta(minutes=LOOKBACK_TOLERANCE_MINUTES) else None


def series_metrics(rows, basis):
    """Expansion/contraction from valid minute observations only."""
    valid = [r for r in rows if r['status'] == 'VALID']
    coverage = dict(rows=len(rows), valid=len(valid), invalid=len(rows) - len(valid), first_minute=rows[0]['minute'] if rows else None,
                    last_minute=rows[-1]['minute'] if rows else None)
    if rows:
        span = int((stamp(rows[-1]['minute']) - stamp(rows[0]['minute'])).total_seconds() // 60) + 1
        coverage.update(expected_minutes=span, missing_minutes=span - len(rows))
    if not valid:
        return dict(basis=basis, status='NO_VALID_OBSERVATIONS', coverage=coverage)
    first, last = valid[0], valid[-1]
    fields = ['straddle_pct_spot', 'ce_pct_spot', 'pe_pct_spot']
    if basis == FIXED:
        fields = ['straddle_points', 'ce_ltp', 'pe_ltp'] + fields
    primary = 'straddle_points' if basis == FIXED else 'straddle_pct_spot'
    lookbacks = []
    for minutes in LOOKBACKS_MINUTES:
        ref = reference_row(valid, stamp(last['minute']) - timedelta(minutes=minutes))
        lookbacks.append(dict(minutes=minutes, status='OK' if ref else 'INSUFFICIENT_OBSERVATIONS',
                              changes={f: change(ref, last, f) for f in fields} if ref else {}))
    since = {f: change(first, last, f) for f in fields}
    move = since[primary]['change'] if since[primary] else None
    high = max(valid, key=lambda r: r[primary])
    low = min(valid, key=lambda r: r[primary])
    strike_changes = []
    for prev, row in zip(valid, valid[1:]):
        if row['strike'] != prev['strike']:
            strike_changes.append(dict(minute=row['minute'], from_strike=prev['strike'], to_strike=row['strike']))
    return dict(basis=basis, status='OK', primary_metric=primary, first=first, last=last, since_first=since, lookbacks=lookbacks,
                direction=None if move is None else 'EXPANSION' if move > 0 else 'CONTRACTION' if move < 0 else 'UNCHANGED',
                high=dict(value=high[primary], minute=high['minute'], strike=high['strike']),
                low=dict(value=low[primary], minute=low['minute'], strike=low['strike']),
                strike_changes=strike_changes, coverage=coverage,
                note='Rolling ATM follows the current ATM strike; compare % of spot, not points.' if basis == ROLLING
                else 'Same CE/PE contracts all session; points changes include spot movement and time decay.')


class PremiumEngine:
    def __init__(self, market, db=None, history=None):
        self.market, self.db = market, db
        self.history = history or HistoryStore(db)
        self.lock = threading.RLock()
        self.recorded = {}          # (index, expiry, basis) -> minute recorded
        self.anchors = {}           # (session_date, index, expiry) -> (strike, minute iso)
        self.anchor_checked = set()
        self.series = {}            # (session_date, index, expiry, basis) -> [rows]
        self.series_loaded = set()  # (session_date, index, expiry)
        self._strikes = {}
        self._tracked = {}
        self.error_code = None
        self.storage_error = None
        self.last_cycle_at = None
        self.last_recorded_minute = None
        self.recorded_today = 0
        self._counter_day = None

    def attach(self):
        self.market.extensions['premiums'] = self
        return self

    # ---- contract views (call with market.lock held) ----
    def strike_map(self, index, expiry):
        key = (self.market.master_at, index, expiry)
        cached = self._strikes.get(key)
        if cached is None:
            rows = {}
            for token, r in self.market.contracts.items():
                if r.get('name') == index and r.get('expiry') == expiry and r.get('instrument_type') in ('CE', 'PE'):
                    rows.setdefault(float(r['strike']), {})[r['instrument_type']] = token
            cached = {s: legs for s, legs in rows.items() if {'CE', 'PE'} <= legs.keys()}
            if len(self._strikes) > 64:
                self._strikes.clear()
            self._strikes[key] = cached
        return cached

    def tracked(self, index):
        """Nearest listed expiry (may be 0 DTE), nearest expiry after today (Gate B match) and the user's selection."""
        m = self.market
        today = str(m.clock().astimezone(IST).date())
        ex = m.extensions.get('execution')
        held = tuple(sorted(e for i, e in getattr(ex, 'open_expiries', ()) if i == index))  # open positions stay tracked
        key = (index, m.master_at, today, m.selected.get(index), held)
        cached = self._tracked.get(index)
        if cached and cached[0] == key:
            return [dict(e, roles=list(e['roles'])) for e in cached[1]]
        listed = m.expiries(index)
        roles = {}
        if listed:
            roles.setdefault(listed[0]['expiry'], []).append('NEAREST_LISTED')
        after = next((e for e in listed if e['expiry'] > today), None)
        if after:
            roles.setdefault(after['expiry'], []).append('NEAREST_AFTER_TODAY')
        selected = m.selected.get(index)
        if selected in {e['expiry'] for e in listed}:
            roles.setdefault(selected, []).append('SELECTED')
        for e in held:
            roles.setdefault(e, []).append('OPEN_POSITION')
        result = [dict(e, roles=roles[e['expiry']]) for e in listed if e['expiry'] in roles]
        self._tracked[index] = (key, result)   # expiries change only with master, date or selection
        return [dict(e, roles=list(e['roles'])) for e in result]

    def desired_tokens(self):
        """Extra subscriptions for the M2 collector: ATM±2 strikes of tracked expiries plus anchored contracts."""
        m = self.market
        tokens = set()
        today = m.clock().astimezone(IST).date()
        for index in INDICES:
            spot_q = m.quotes.get(m.spots.get(index))
            spot = spot_q['ltp'] if spot_q else None
            for info in self.tracked(index):
                strikes = self.strike_map(index, info['expiry'])
                ordered = sorted(strikes)
                centre = atm(ordered, spot)
                if centre is not None:
                    n = ordered.index(centre)
                    for s in ordered[max(0, n - NEIGHBOURS):n + NEIGHBOURS + 1]:
                        tokens.update(strikes[s].values())
                anchor = self.anchors.get((today, index, info['expiry']))
                if anchor and anchor[0] in strikes:
                    tokens.update(strikes[anchor[0]].values())
        return tokens

    # ---- live observation (call with market.lock held) ----
    def observe(self, index, info, basis, anchor=None):
        m = self.market
        now = m.clock()
        expiry = info['expiry']
        strikes = self.strike_map(index, expiry)
        reasons, warnings = [], []
        opened, session = m.calendar.state(now)
        if not m.settings.configured:
            reasons.append('FEED_NOT_CONFIGURED')
        elif m.session_status == 'AUTH_EXPIRED':
            reasons.append('FEED_AUTH_EXPIRED')
        elif not m.authenticated or m.stream_status != 'CONNECTED':
            reasons.append('FEED_DISCONNECTED')
        if session == 'CALENDAR_UNVERIFIED':
            reasons.append('CALENDAR_UNVERIFIED')
        elif not opened:
            reasons.append('MARKET_CLOSED')
        feed_ok = not reasons
        spot_q = m.quotes.get(m.spots.get(index))
        spot = spot_q['ltp'] if spot_q else None
        if basis == ROLLING:
            strike = atm(strikes, spot)
            if strike is None:
                reasons.append('ATM_PAIR_UNAVAILABLE')
        else:
            strike = anchor
            if strike is None:
                reasons.append('ANCHOR_NOT_SET')
            elif strike not in strikes:
                reasons.append('ANCHOR_CONTRACT_UNAVAILABLE')
        legs = strikes.get(strike, {}) if strike is not None else {}
        quoted = {'SPOT': spot_q}
        for leg in ('CE', 'PE'):
            quoted[leg] = m.quotes.get(legs[leg]) if leg in legs else None
        statuses = {}
        for name, q in quoted.items():
            statuses[name] = m.quote_status(q) if q else 'NOT_AVAILABLE'
            if name != 'SPOT' and name not in legs:
                continue
            if feed_ok:
                if q is None:
                    reasons.append(name + '_QUOTE_UNAVAILABLE')
                elif statuses[name] != 'LIVE':
                    reasons.append(name + '_' + statuses[name])
                elif not q['ltp'] or q['ltp'] <= 0:
                    reasons.append(name + '_NONPOSITIVE_PRICE')
        times = [stamp(q['exchange_ts']) for q in quoted.values() if q and q.get('exchange_ts')]
        skew = (max(times) - min(times)).total_seconds() if len(times) == 3 else None
        if skew is not None and skew > m.settings.max_skew:
            reasons.append('QUOTE_SKEW_EXCEEDED')
        for leg in ('CE', 'PE'):
            q = quoted[leg]
            if not q:
                continue
            if q.get('bid') is None or q.get('ask') is None:
                warnings.append(leg + '_DEPTH_UNAVAILABLE')
            else:
                # One exchange tick of tolerance: a fast print one tick beyond the touch is normal.
                tick = float(m.contracts.get(q.get('instrument_token'), {}).get('tick_size') or 0.05)
                if not q['bid'] - tick - 1e-9 <= q['ltp'] <= q['ask'] + tick + 1e-9:
                    warnings.append(leg + '_LTP_OUTSIDE_BID_ASK')
            traded = q.get('last_trade_ts')
            if traded and (now - stamp(traded)).total_seconds() > LAST_TRADE_WARNING_SECONDS:
                warnings.append(leg + '_LAST_TRADE_OLDER_THAN_60S')
        ce_q, pe_q = quoted['CE'], quoted['PE']
        valid = not reasons
        spot_d = dec(spot)
        ce_d, pe_d = dec(ce_q['ltp'] if ce_q else None), dec(pe_q['ltp'] if pe_q else None)
        derived = dict(straddle_points=None, ce_pct_spot=None, pe_pct_spot=None, straddle_pct_spot=None)
        if valid:
            straddle = ce_d + pe_d
            derived = dict(straddle_points=straddle, ce_pct_spot=(100 * ce_d / spot_d).quantize(Q12),
                           pe_pct_spot=(100 * pe_d / spot_d).quantize(Q12), straddle_pct_spot=(100 * straddle / spot_d).quantize(Q12))

        def leg_view(name):
            q = quoted[name]
            token = legs.get(name)
            if q is None:
                return dict(instrument_token=token, instrument_uid=m.contracts.get(token, {}).get('instrument_uid') if token else None,
                            tradingsymbol=m.contracts.get(token, {}).get('tradingsymbol') if token else None, status=statuses[name])
            return dict(instrument_token=token, instrument_uid=q['instrument_uid'], tradingsymbol=m.contracts.get(token, {}).get('tradingsymbol'),
                        ltp=dec(q['ltp']), bid=dec(q.get('bid')), ask=dec(q.get('ask')), exchange_ts=q.get('exchange_ts'),
                        received_at=q.get('received_at'), last_trade_ts=q.get('last_trade_ts'), status=statuses[name],
                        age_seconds=max(0.0, (now - stamp(q['exchange_ts'])).total_seconds()) if q.get('exchange_ts') else None)
        return dict(index=index, expiry=expiry, expiry_family=info.get('expiry_family'), trading_dte=info.get('trading_dte'),
                    basis=basis, strike=strike, status='VALID' if valid else 'INVALID', reasons=reasons, warnings=warnings,
                    sampled_at=iso(now), spot=spot_d, spot_status=statuses['SPOT'],
                    spot_exchange_ts=spot_q.get('exchange_ts') if spot_q else None,
                    atm_distance_points=spot_d - dec(strike) if spot_d is not None and strike is not None else None,
                    quote_skew_seconds=skew, ce=leg_view('CE'), pe=leg_view('PE'), **derived)

    # ---- persistence ----
    def anchor_for(self, key):
        """Fixed-strike anchor for (session_date, index, expiry); restored from storage after a restart."""
        if key in self.anchors or key in self.anchor_checked or self.db is None:
            return self.anchors.get(key)
        session_date, index, expiry = key
        base = sa.select(observations.c.strike, observations.c.minute).where(
            observations.c.session_date == session_date, observations.c.index_symbol == index,
            observations.c.expiry == date.fromisoformat(expiry)).order_by(observations.c.minute).limit(1)
        try:
            with self.db.connect() as con:
                row = con.execute(base.where(observations.c.basis == FIXED)).first() or con.execute(
                    base.where(observations.c.basis == ROLLING, observations.c.status == 'VALID')).first()
        except sa.exc.SQLAlchemyError:
            self.storage_error = 'M3_STORAGE_UNAVAILABLE'
            return None
        with self.lock:
            self.anchor_checked.add(key)
            if row is not None and row.strike is not None:
                self.anchors.setdefault(key, (float(row.strike), iso(stamp_utc(row.minute))))
        return self.anchors.get(key)

    def db_row(self, minute, session_date, obs):
        ce, pe = obs['ce'], obs['pe']
        return dict(id=str(uuid4()), session_date=session_date, minute=minute, sampled_at=stamp(obs['sampled_at']),
                    index_symbol=obs['index'], expiry=date.fromisoformat(obs['expiry']), expiry_family=obs['expiry_family'],
                    trading_dte=obs['trading_dte'], basis=obs['basis'], strike=dec(obs['strike']), spot=obs['spot'],
                    ce_ltp=ce.get('ltp'), pe_ltp=pe.get('ltp'), ce_bid=ce.get('bid'), ce_ask=ce.get('ask'),
                    pe_bid=pe.get('bid'), pe_ask=pe.get('ask'), spot_exchange_ts=stamp(obs['spot_exchange_ts']),
                    ce_exchange_ts=stamp(ce.get('exchange_ts')), pe_exchange_ts=stamp(pe.get('exchange_ts')),
                    ce_instrument_uid=ce.get('instrument_uid'), pe_instrument_uid=pe.get('instrument_uid'),
                    straddle_points=obs['straddle_points'], ce_pct_spot=obs['ce_pct_spot'], pe_pct_spot=obs['pe_pct_spot'],
                    straddle_pct_spot=obs['straddle_pct_spot'], quote_skew_seconds=obs['quote_skew_seconds'],
                    status=obs['status'], reasons=obs['reasons'], warnings=obs['warnings'], source='KITE', engine_version=ENGINE_VERSION)

    @staticmethod
    def api_row(row):
        get = row.get if isinstance(row, dict) else row._mapping.get
        return dict(minute=iso(stamp_utc(get('minute'))), sampled_at=iso(stamp_utc(get('sampled_at'))), basis=get('basis'),
                    expiry_family=get('expiry_family'), trading_dte=get('trading_dte'), strike=num(get('strike')), spot=num(get('spot')),
                    ce_ltp=num(get('ce_ltp')), pe_ltp=num(get('pe_ltp')), straddle_points=num(get('straddle_points')),
                    ce_pct_spot=num(get('ce_pct_spot')), pe_pct_spot=num(get('pe_pct_spot')), straddle_pct_spot=num(get('straddle_pct_spot')),
                    quote_skew_seconds=get('quote_skew_seconds'), status=get('status'), reasons=list(get('reasons') or []),
                    warnings=list(get('warnings') or []))

    def load_series(self, session_date, index, expiry):
        """Merge stored minute rows for one session/expiry into memory (DB I/O happens outside locks)."""
        key = (session_date, index, expiry)
        with self.lock:
            if key in self.series_loaded:
                return
            if self.db is None:
                self.series_loaded.add(key)
                return
        try:
            with self.db.connect() as con:
                stored = con.execute(sa.select(observations).where(
                    observations.c.session_date == session_date, observations.c.index_symbol == index,
                    observations.c.expiry == date.fromisoformat(expiry)).order_by(observations.c.minute)).mappings().all()
        except sa.exc.SQLAlchemyError:
            self.storage_error = 'M3_STORAGE_UNAVAILABLE'
            return
        with self.lock:
            if key in self.series_loaded:
                return
            for basis in BASES:
                merged = {r['minute']: r for r in (self.api_row(dict(x)) for x in stored if x['basis'] == basis)}
                for r in self.series.get(key + (basis,), []):
                    merged.setdefault(r['minute'], r)
                self.series[key + (basis,)] = [merged[k] for k in sorted(merged, key=stamp)]
            self.series_loaded.add(key)
            if len(self.series_loaded) > 60:
                today = self.market.clock().astimezone(IST).date()
                for old in [k for k in self.series_loaded if k[0] != today]:
                    self.series_loaded.discard(old)
                    for basis in BASES:
                        self.series.pop(old + (basis,), None)

    def rows(self, session_date, index, expiry, basis):
        self.load_series(session_date, index, expiry)
        with self.lock:
            return list(self.series.get((session_date, index, expiry, basis), []))

    def record(self, minute, session_date, obs):
        row = self.db_row(minute, session_date, obs)
        stored = True
        if self.db is not None:
            try:
                with self.db.begin() as con:
                    con.execute(observations.insert().values(**row))
                self.storage_error = None
            except sa.exc.IntegrityError:
                stored = False   # Already recorded for this minute (e.g. restart within the minute).
            except sa.exc.SQLAlchemyError:
                stored = False
                self.storage_error = 'M3_STORAGE_UNAVAILABLE'
        key = (session_date, obs['index'], obs['expiry'], obs['basis'])
        with self.lock:
            self.recorded[(obs['index'], obs['expiry'], obs['basis'])] = minute
            if not stored:
                return
            if self._counter_day != session_date:
                self._counter_day, self.recorded_today = session_date, 0
            self.recorded_today += 1
            self.last_recorded_minute = iso(minute)
            series = self.series.setdefault(key, [])
            if not series or stamp(series[-1]['minute']) < minute:
                series.append(self.api_row(row))

    def cycle(self):
        """Called once per collector loop (about every second). Errors never stop the M2 collector."""
        try:
            self._cycle()
            self.error_code = None
        except Exception as exc:  # Surface a code; the collector keeps streaming.
            self.error_code = 'M3_' + type(exc).__name__.upper()

    def _cycle(self):
        m = self.market
        with m.lock:
            now = m.clock()
            if not m.authenticated:
                return
            opened, _ = m.calendar.state(now)
            if not opened:
                return
            tracked = {i: self.tracked(i) for i in INDICES}
        self.last_cycle_at = iso(now)
        session_date = now.astimezone(IST).date()
        minute = now.replace(second=0, microsecond=0)
        late = (now - minute).total_seconds() >= RECORD_DEADLINE_SECONDS
        for index, infos in tracked.items():
            for info in infos:
                self.anchor_for((session_date, index, info['expiry']))
        pending, new_anchors = [], {}
        # Only in-memory reads while the collector lock is held; storage writes follow below.
        with m.lock:
            for index, infos in tracked.items():
                for info in infos:
                    expiry = info['expiry']
                    akey = (session_date, index, expiry)
                    anchor = self.anchors.get(akey)
                    if self.recorded.get((index, expiry, ROLLING)) != minute:
                        obs = self.observe(index, info, ROLLING)
                        if obs['status'] == 'VALID' or late:
                            pending.append(obs)
                            if obs['status'] == 'VALID' and anchor is None:
                                anchor = new_anchors[akey] = (obs['strike'], iso(minute))
                    if anchor and self.recorded.get((index, expiry, FIXED)) != minute:
                        obs = self.observe(index, info, FIXED, anchor[0])
                        if obs['status'] == 'VALID' or late:
                            pending.append(obs)
        if new_anchors:
            with self.lock:
                for key, value in new_anchors.items():
                    self.anchors.setdefault(key, value)
        for obs in pending:
            self.record(minute, session_date, obs)

    # ---- API views ----
    def comparison(self, index, info, observation, source):
        snapshot = self.history.current() if index == HISTORY_INDEX else None
        status = comparability(index, info)
        base = dict(series=ROLLING, observation_basis=OBSERVATION_BASIS, benchmark_basis='NSE_EOD_CLOSE', label=COMPARISON_LABEL,
                    fixed_strike_note='Fixed-strike premiums stop being ATM once spot moves, so only the rolling-ATM series is compared with ATM history.',
                    comparability=status, comparability_text=COMPARABILITY_TEXT[status], source=source,
                    observed_at=None if observation is None else observation['minute'] if source == 'LAST_RECORDED' else observation.get('sampled_at'),
                    families=[], cells=[], benchmark_version=None, as_of=None, algorithm_version=None, reconciliation=None)
        if status != 'COMPARABLE':
            return dict(base, status='NOT_COMPARABLE', reason=status)
        if snapshot is None:
            return dict(base, status='UNAVAILABLE', reason=self.history.error or 'NO_HISTORICAL_SNAPSHOT')
        base.update(benchmark_version=snapshot.version_id, as_of=str(snapshot.as_of), algorithm_version=snapshot.algorithm_version,
                    reconciliation=snapshot.reconciliation()['status'])
        if observation is None:
            return dict(base, status='UNAVAILABLE', reason='NO_VALID_OBSERVATION')
        families = [info['expiry_family'], 'all_nearest'] if info.get('expiry_family') in FAMILIES else ['all_nearest']
        cells = []
        for family in families:
            for metric in METRICS:
                current = observation.get(metric)
                if current is None:
                    continue
                for cell in snapshot.compare(info['trading_dte'], family, metric, float(current)):
                    cells.append(dict(cell, family=family, metric=metric, trading_dte=info['trading_dte']))
        return dict(base, status='INDICATIVE_INTRADAY_VS_EOD', reason=None if info.get('expiry_family') else 'EXPIRY_FAMILY_UNVERIFIED',
                    families=families, cells=cells)

    def feed(self, index):
        m = self.market
        with m.lock:
            s = m.status()
            spot_q = m.quotes.get(m.spots.get(index))
            return dict(stream_status=s['stream_status'], session_status=s['session_status'], authenticated=s['authenticated'],
                        configured=s['configured'], error_code=s['error_code'], is_market_open=s['is_market_open'],
                        session_type=s['session_type'], last_tick_at=s['last_tick_at'], ticks_accepted=s['ticks_accepted'],
                        spot=spot_q['ltp'] if spot_q else None, spot_status=m.quote_status(spot_q),
                        spot_exchange_ts=spot_q.get('exchange_ts') if spot_q else None,
                        spot_received_at=spot_q.get('received_at') if spot_q else None,
                        spot_age_seconds=max(0.0, (m.clock() - stamp(spot_q['exchange_ts'])).total_seconds()) if spot_q and spot_q.get('exchange_ts') else None,
                        server_time=iso(m.clock()))

    def overview(self, index):
        m = self.market
        with m.lock:
            now = m.clock()
            tracked = self.tracked(index)
        session_date = now.astimezone(IST).date()
        for info in tracked:
            self.anchor_for((session_date, index, info['expiry']))
        snapshot = self.history.current()
        with m.lock:
            live = {}
            for info in tracked:
                anchor = self.anchors.get((session_date, index, info['expiry']))
                live[info['expiry']] = (self.observe(index, info, ROLLING), self.observe(index, info, FIXED, anchor[0] if anchor else None), anchor)
        expiries = []
        for info in tracked:
            rolling, fixed, anchor = live[info['expiry']]
            rolling_rows = self.rows(session_date, index, info['expiry'], ROLLING)
            fixed_rows = self.rows(session_date, index, info['expiry'], FIXED)
            last_valid = next((r for r in reversed(rolling_rows) if r['status'] == 'VALID'), None)
            if rolling['status'] == 'VALID':
                comparison = self.comparison(index, info, plain(rolling), 'LIVE')
            else:
                comparison = self.comparison(index, info, last_valid, 'LAST_RECORDED')
            expiries.append(dict(expiry=info['expiry'], expiry_family=info.get('expiry_family'), trading_dte=info.get('trading_dte'),
                                 calendar_status=info.get('calendar_status'), roles=info['roles'],
                                 comparability=comparability(index, info),
                                 anchor=dict(strike=anchor[0], set_at=anchor[1]) if anchor else None,
                                 rolling=plain(rolling), fixed=plain(fixed),
                                 last_valid=dict(rolling=last_valid, fixed=next((r for r in reversed(fixed_rows) if r['status'] == 'VALID'), None)),
                                 comparison=comparison,
                                 intraday=dict(rolling=series_metrics(rolling_rows, ROLLING), fixed=series_metrics(fixed_rows, FIXED))))
        default = next((e['expiry'] for e in expiries if e['comparability'] == 'COMPARABLE'), expiries[0]['expiry'] if expiries else None)
        return dict(schema_version='1.0', engine_version=ENGINE_VERSION, index=index, session_date=str(session_date),
                    server_time=iso(now), feed=self.feed(index), default_expiry=default, expiries=expiries,
                    history=self.history_status(index, snapshot),
                    recorder=dict(last_cycle_at=self.last_cycle_at, last_recorded_minute=self.last_recorded_minute,
                                  recorded_today=self.recorded_today if self._counter_day == session_date else 0,
                                  error_code=self.error_code, storage_error=self.storage_error, persistence='DATABASE' if self.db is not None else 'MEMORY_ONLY'),
                    method=dict(premium_price='Kite last traded price (LTP) per leg', normalization='100 * premium / contemporaneous index LTP',
                                validity='Spot, CE and PE LIVE (exchange time <= %gs old) with <= %gs cross-quote skew' % (m.settings.max_age, m.settings.max_skew),
                                atm='Nearest listed strike with both CE and PE; exact tie takes the lower strike',
                                minute_sampling='First valid sample in each minute; INVALID with reasons if none by second %d' % RECORD_DEADLINE_SECONDS,
                                fixed_strike='Contracts of the first valid rolling-ATM observation of the session'))

    def status(self):
        today = self.market.clock().astimezone(IST).date()
        return dict(engine_version=ENGINE_VERSION, last_cycle_at=self.last_cycle_at, last_recorded_minute=self.last_recorded_minute,
                    recorded_today=self.recorded_today if self._counter_day == today else 0, error_code=self.error_code,
                    storage_error=self.storage_error, history_error=self.history.error)

    def available_strikes(self, index, expiry):
        """Return sorted list of strikes that have both CE and PE for the given index/expiry."""
        m = self.market
        with m.lock:
            strikes = self.strike_map(index, expiry)
            spot_q = m.quotes.get(m.spots.get(index))
            spot = spot_q['ltp'] if spot_q else None
        ordered = sorted(strikes.keys())
        atm_strike = atm(ordered, spot) if spot else None
        return dict(index=index, expiry=expiry, spot=num(spot), atm_strike=num(atm_strike),
                    strikes=[num(s) for s in ordered])

    def observe_at_strike(self, index, expiry, strike):
        """Live observation for a user-selected strike. Reuses the observe() method with FIXED basis."""
        m = self.market
        with m.lock:
            tracked = self.tracked(index)
        info = next((t for t in tracked if t['expiry'] == expiry), None)
        if info is None:
            info = {'expiry': expiry, 'expiry_family': None, 'trading_dte': None}
        with m.lock:
            obs = self.observe(index, info, FIXED, strike)
        return plain(obs)

    def history_status(self, index, snapshot=None):
        if index != HISTORY_INDEX:
            return dict(status='NOT_AVAILABLE', reason='BANK NIFTY history has not been validated.')
        snapshot = snapshot or self.history.current()
        if snapshot is None:
            return dict(status='NOT_AVAILABLE', reason=self.history.error or 'NO_HISTORICAL_SNAPSHOT')
        summary = snapshot.reconciliation()
        summary.pop('failed', None)
        return dict(summary, status='HISTORICAL', reconciliation=summary['status'], basis='NSE_EOD_CLOSE')

    def intraday(self, index, expiry=None, session_date=None):
        m = self.market
        with m.lock:
            now = m.clock()
            tracked = self.tracked(index)
        session_date = session_date or now.astimezone(IST).date()
        if expiry is None:
            expiry = next((e['expiry'] for e in tracked if comparability(index, e) == 'COMPARABLE'), tracked[0]['expiry'] if tracked else None)
        if expiry is None:
            return dict(schema_version='1.0', index=index, session_date=str(session_date), expiry=None, status='NO_TRACKED_EXPIRY', series=[])
        series = []
        for basis in BASES:
            rows = self.rows(session_date, index, expiry, basis)
            series.append(dict(basis=basis, rows=rows, metrics=series_metrics(rows, basis)))
        anchor = self.anchors.get((session_date, index, expiry))
        return dict(schema_version='1.0', index=index, session_date=str(session_date), expiry=expiry,
                    status='OK' if any(s['rows'] for s in series) else 'NO_OBSERVATIONS',
                    anchor=dict(strike=anchor[0], set_at=anchor[1]) if anchor else None, series=series)

    def sessions(self, index, limit=30):
        if self.db is None:
            with self.lock:
                keys = sorted({(k[0], k[2], k[3]) for k in self.series if k[1] == index}, reverse=True)
            return [dict(session_date=str(d), expiry=e, basis=b) for d, e, b in keys][:limit]
        c = observations.c
        query = sa.select(c.session_date, c.expiry, c.basis, sa.func.count().label('rows'),
                          sa.func.sum(sa.case((c.status == 'VALID', 1), else_=0)).label('valid'),
                          sa.func.min(c.minute).label('first_minute'), sa.func.max(c.minute).label('last_minute')).where(
            c.index_symbol == index).group_by(c.session_date, c.expiry, c.basis).order_by(c.session_date.desc(), c.expiry, c.basis).limit(limit)
        with self.db.connect() as con:
            return [dict(session_date=str(r.session_date), expiry=str(r.expiry), basis=r.basis, rows=r.rows, valid=int(r.valid or 0),
                         first_minute=iso(stamp_utc(r.first_minute)), last_minute=iso(stamp_utc(r.last_minute))) for r in con.execute(query)]

