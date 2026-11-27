"""M4 Market Regime Intelligence: evidence, scoring and outcome definitions (pure functions, no I/O).

Three horizons per index: the next 2-4 trading hours, the next trading session and the next 3-5 sessions.
Each assessment is built only from information available at its cutoff time. Every evidence item states its
value, source, reliability and how it votes. Direction scores are evidence shares (0-100, summing to 100) and are
NOT probabilities: they have not been statistically calibrated. Missing inputs are listed, never estimated.

Outcome definitions (fixed at assessment time, stored with the assessment):
- Direction: log return from the reference price to the end of the horizon. SIDEWAYS when |r| <= 0.5 * sigma_h,
  where sigma_h = trailing 20-session daily volatility (known at the cutoff) * sqrt(horizon in sessions).
- Volatility level: realized annualized volatility over the horizon against the 25th/75th/95th percentiles of the
  prior-year distribution of the same measure (one session, five sessions, or intraday range), known at the cutoff.
- Volatility trend: realized volatility over the horizon divided by the median of the same measure over the last
  20 sessions at the cutoff: above 1.25 EXPANDING, below 0.80 CONTRACTING, otherwise STABLE.
"""
import hashlib
import json
import math
from datetime import date, datetime, time, timedelta, timezone

from backend.market_calendar import IST

RULE_VERSION = 'm4-rules-1.0'
ENGINE_VERSION = 'm4-regime-1.0'
OUTCOME_VERSION = 'm4-outcome-1.0'
INDICES = ('NIFTY', 'BANKNIFTY')
INTRADAY, NEXT_SESSION, MULTI_SESSION = 'INTRADAY_2_4H', 'NEXT_SESSION', 'MULTI_SESSION_3_5'
HORIZONS = (INTRADAY, NEXT_SESSION, MULTI_SESSION)
DIRECTIONS = ('BULLISH', 'SIDEWAYS', 'BEARISH')
VOL_TRENDS = ('EXPANDING', 'STABLE', 'CONTRACTING')
VOL_LEVELS = ('LOW', 'NORMAL', 'HIGH', 'EXTREME')
INSUFFICIENT = 'INSUFFICIENT_EVIDENCE'
UTC = timezone.utc
SESSION_MINUTES = 375
ANNUAL = 252
SQRT_2_OVER_PI = math.sqrt(2 / math.pi)

HORIZON_SPEC = {
    INTRADAY: dict(label='Next 2–4 trading hours', minutes=240, checkpoint_minutes=120, sessions_equivalent=240 / SESSION_MINUTES),
    NEXT_SESSION: dict(label='Next trading session', sessions=1, sessions_equivalent=1),
    MULTI_SESSION: dict(label='Next 3–5 trading sessions', sessions=5, checkpoint_sessions=3, sessions_equivalent=5),
}

# Every threshold and weight of the rule set. Changing any value requires a new RULE_VERSION.
RULES = dict(
    sideways_band_sigma=0.5,
    rv_long=20, rv_long_min=15, rv_short=5, rv_short_min=4,
    percentile_lookback_sessions=252, percentile_min_samples=120,
    premium_rank_min_samples=20,
    vol_level_percentiles=[25, 75, 95],
    vol_trend_outcome_ratio=[0.80, 1.25],
    conviction_margin=[10, 25],
    min_coverage=0.5,
    stale_spot_seconds=120,
    intraday_min_minute_returns=30,
    shock_sigma=2.5, gap_sigma=1.0,
    scales=dict(trend=1.0, momentum=1.0, last_move=1.0, oi_flow=0.03, pcr_change=0.08, straddle_change_pct=5.0),
    # (direction weight, volatility weight) per evidence key and horizon.
    weights={
        NEXT_SESSION: dict(trend_20=(1.0, 0), momentum_5=(1.0, 0), last_session=(0.5, 0), range_20=(0.5, 0),
                           realized_vol=(0.5, 1.0), premium_level=(0.75, 0), implied_vs_realized=(0.5, 1.0),
                           oi_flow=(0.75, 0), pcr_change=(0.5, 0), pcr_extreme=(0.25, 0),
                           holiday_break=(0, 0.5), price_shock=(0, 0.5), expiry_next=(0, 0.25)),
        MULTI_SESSION: dict(trend_20=(1.5, 0), momentum_5=(1.0, 0), last_session=(0.25, 0), range_20=(0.5, 0),
                            realized_vol=(0.5, 1.0), premium_level=(0.75, 0), implied_vs_realized=(0.5, 1.0),
                            oi_flow=(0.5, 0), pcr_change=(0.25, 0), pcr_extreme=(0.25, 0),
                            holiday_break=(0, 0.25), price_shock=(0, 0.5), expiry_next=(0, 0)),
        INTRADAY: dict(session_move=(1.0, 0), momentum_60m=(1.0, 0), momentum_15m=(0.5, 0), intraday_range=(0.5, 0),
                       intraday_vol=(0.5, 1.0), premium_trend=(0.5, 1.0), oi_flow_intraday=(0.75, 0),
                       pcr_change_intraday=(0.5, 0), daily_trend=(0.5, 0), realized_vol=(0, 0.5),
                       opening_gap=(0, 0.5), session_close_in_window=(0, 0.25)),
    },
)
RULES_DIGEST = hashlib.sha256(json.dumps(RULES, sort_keys=True).encode()).hexdigest()
CORE_PRICE = {INTRADAY: ('session_move',), NEXT_SESSION: ('trend_20', 'momentum_5'), MULTI_SESSION: ('trend_20', 'momentum_5')}


# ---------------------------------------------------------------- small numeric helpers

def clamp(x, lo=0.0, hi=1.0):
    return max(lo, min(hi, x))


def percentile_rank(values, current):
    """Share of values <= current (same empirical definition as Gate B), in percent."""
    return 100 * sum(v <= current for v in values) / len(values) if values else None


def quantile(values, p):
    """Linear interpolation between order statistics (same as Gate B summaries)."""
    v = sorted(values)
    if not v:
        return None
    pos = (len(v) - 1) * p / 100
    i = int(pos)
    return v[i] + (pos - i) * (v[min(len(v) - 1, i + 1)] - v[i])


def band(value, edges):
    """LOW / NORMAL / HIGH / EXTREME against [P25, P75, P95] edges."""
    if value is None or not edges or None in edges:
        return None
    p25, p75, p95 = edges
    return 'LOW' if value < p25 else 'NORMAL' if value < p75 else 'HIGH' if value < p95 else 'EXTREME'


def level_from_percentile(pct):
    lo, mid, hi = RULES['vol_level_percentiles']
    return None if pct is None else 'LOW' if pct < lo else 'NORMAL' if pct < mid else 'HIGH' if pct < hi else 'EXTREME'


def r6(x):
    return None if x is None else round(float(x), 6)


# ---------------------------------------------------------------- votes

def directional(z, scale):
    """Signed strength -> votes. Weak signals vote SIDEWAYS; strong ones vote in their own direction."""
    d = math.tanh(abs(z) / scale)
    return dict(BULLISH=d if z > 0 else 0.0, SIDEWAYS=1 - d, BEARISH=d if z < 0 else 0.0)


def movement(m):
    """m in [0, 1]: expected movement without a known direction. 1 -> split BULLISH/BEARISH, 0 -> SIDEWAYS."""
    m = clamp(m)
    return dict(BULLISH=m / 2, SIDEWAYS=1 - m, BEARISH=m / 2)


def ratio_trend(ratio, lo=0.8, hi=1.25):
    """Volatility ratio (short/long or implied/realized) -> EXPANDING/STABLE/CONTRACTING votes."""
    e = clamp((ratio - 1) / (hi - 1)) if ratio > 1 else 0.0
    c = clamp((1 - ratio) / (1 - lo)) if ratio < 1 else 0.0
    return dict(EXPANDING=e, STABLE=1 - e - c, CONTRACTING=c)


def item(key, category, label, horizon, *, value=None, unit=None, display=None, source=None, reliability='DERIVED',
         as_of=None, direction=None, volatility=None, level_percentile=None, explanation='', observed=None,
         status='AVAILABLE', reason=None, validated=True):
    wd, wv = RULES['weights'][horizon].get(key, (0, 0))
    available = status == 'AVAILABLE'
    return dict(key=key, category=category, label=label, status=status, reason=reason, value=r6(value) if isinstance(value, float) else value,
                unit=unit, display=display, source=source, reliability=reliability if available else 'NOT_AVAILABLE',
                as_of=as_of, observed=observed or {}, explanation=explanation, historically_validated=validated,
                direction=dict(weight=wd, votes={k: r6(v) for k, v in direction.items()}) if available and direction and wd else dict(weight=wd, votes=None),
                volatility=dict(weight=wv, votes={k: r6(v) for k, v in volatility.items()}) if available and volatility and wv else dict(weight=wv, votes=None),
                level_percentile=r6(level_percentile) if available else None)


def missing(key, category, label, horizon, reason, validated=True, source=None):
    return item(key, category, label, horizon, status='NOT_AVAILABLE', reason=reason, source=source, validated=validated,
                explanation='Not available: ' + reason.replace('_', ' ').lower() + '. Nothing is estimated in its place.')


# ---------------------------------------------------------------- trading calendar

class TradingCalendar:
    """Exchange sessions from the verified calendar plus history session dates before the calendar starts.

    Dates the calendar does not cover are unknown: targets that need them fail closed (None).
    """
    def __init__(self, calendar, history_sessions=()):
        self.calendar = calendar
        self.days = {}
        for d in history_sessions:
            self.days[d] = dict(open=True, start='09:15', end='15:30', special=False, verified_hours=True, source='HISTORY_SESSION')
        for d, s in calendar.sessions.items():
            self.days[d] = s
        self.known = sorted(self.days)
        self.open_days = sorted(d for d, s in self.days.items() if s['open'])
        self.first, self.last = (self.known[0], self.known[-1]) if self.known else (None, None)
        # Before the exchange calendar starts, the published index history lists every session: absent days are closed.
        self.calendar_first = min(calendar.sessions) if calendar.sessions else self.last

    def _closed_known(self, key):
        return key not in self.days and self.calendar_first is not None and key < self.calendar_first

    def covered(self, d):
        return d in self.days

    def is_open(self, d):
        s = self.days.get(d)
        return bool(s and s['open'])

    def hours_verified(self, d):
        s = self.days.get(d)
        return bool(s) and (not s.get('special') or s.get('verified_hours'))

    def bounds(self, d):
        """(start, end) UTC datetimes of an open session with verified hours, else None."""
        s = self.days.get(d)
        if not s or not s['open'] or not self.hours_verified(d):
            return None
        day = date.fromisoformat(d)
        start = datetime.combine(day, time.fromisoformat(s['start']), IST).astimezone(UTC)
        end = datetime.combine(day, time.fromisoformat(s['end']), IST).astimezone(UTC)
        return start, end

    def next_open(self, d, n=1):
        """The n-th open session strictly after d; None if any day in between is not covered."""
        day, found = date.fromisoformat(d), 0
        for _ in range(60):
            day += timedelta(days=1)
            key = str(day)
            if self._closed_known(key):
                continue
            if key not in self.days:
                return None
            if self.days[key]['open']:
                found += 1
                if found == n:
                    return key
        return None

    def prev_open(self, d):
        day = date.fromisoformat(d)
        for _ in range(60):
            day -= timedelta(days=1)
            key = str(day)
            if self._closed_known(key):
                continue
            if key not in self.days:
                return None
            if self.days[key]['open']:
                return key
        return None

    def holidays_between(self, a, b):
        """Weekday non-session dates strictly between sessions a and b (exchange holidays)."""
        out, day, end = [], date.fromisoformat(a) + timedelta(days=1), date.fromisoformat(b)
        while day < end:
            if day.weekday() < 5 and not self.is_open(str(day)):
                out.append(str(day))
            day += timedelta(days=1)
        return out

    def add_trading_minutes(self, t, minutes):
        """Point `minutes` of trading time after t (t inside or before a session). None if not covered."""
        t = t.astimezone(UTC)
        d = str(t.astimezone(IST).date())
        remaining = minutes
        for _ in range(30):
            b = self.bounds(d) if self.is_open(d) else None
            if self.covered(d) and self.is_open(d) and b is None:
                return None                      # special session with unverified hours
            if b:
                start, end = b
                cursor = max(t, start)
                if cursor < end:
                    room = (end - cursor).total_seconds() / 60
                    if remaining <= room:
                        return cursor + timedelta(minutes=remaining)
                    remaining -= room
            nxt = self.next_open(d)
            if nxt is None:
                return None
            d = nxt
            t = self.bounds(d)[0] if self.bounds(d) else None
            if t is None:
                return None
        return None

    def trading_minutes_left(self, t):
        d = str(t.astimezone(IST).date())
        b = self.bounds(d)
        if not b or t >= b[1]:
            return 0.0
        return (b[1] - max(t, b[0])).total_seconds() / 60

    def session_of(self, t):
        """'OPEN' with the session date, 'PRE_OPEN' / 'CLOSED' with today's date, or 'UNVERIFIED'."""
        d = str(t.astimezone(IST).date())
        if not self.covered(d) or (self.is_open(d) and not self.hours_verified(d)):
            return 'UNVERIFIED', d
        b = self.bounds(d)
        if not b:
            return 'CLOSED', d
        if t < b[0]:
            return 'PRE_OPEN', d
        return ('OPEN', d) if t < b[1] else ('CLOSED', d)


def daily_targets(cal, t, horizon, eod=False):
    """Target sessions for a daily horizon at cutoff t: (reference_session, [target sessions]) or None.

    eod=True marks a cutoff after the session's close (backtest): a special session whose hours are not verified
    is then known to be complete. Live cutoffs inside such a session fail closed.
    """
    state, d = cal.session_of(t)
    if state == 'UNVERIFIED' and eod and cal.is_open(d):
        state = 'CLOSED'
    if state == 'UNVERIFIED':
        return None
    first = d if state == 'PRE_OPEN' else cal.next_open(d)
    if first is None:
        return None
    n = HORIZON_SPEC[horizon]['sessions']
    sessions = [first] + [cal.next_open(first, k) for k in range(1, n)]
    if None in sessions:
        return None
    ref = cal.prev_open(first)
    return (ref, sessions) if ref else None


# ---------------------------------------------------------------- daily history (point-in-time)

class DailyHistory:
    """Per-index daily bars on a master session list. Values at session k depend only on sessions <= k."""
    def __init__(self, rows, sessions):
        self.sessions = sorted(set(sessions))
        self.pos = {d: i for i, d in enumerate(self.sessions)}
        self.bars = {i: {} for i in INDICES}
        for r in rows:
            if r['trade_date'] in self.pos:
                self.bars[r['index_symbol']][r['trade_date']] = r
        self.series = {i: self._series(i) for i in INDICES}

    @staticmethod
    def _f(row, key):
        v = row.get(key) if row else None
        return None if v in (None, '') else float(v)

    def _series(self, index):
        n = len(self.sessions)
        close, var, ret, kind = [None] * n, [None] * n, [None] * n, [None] * n
        for k, d in enumerate(self.sessions):
            b = self.bars[index].get(d)
            close[k] = self._f(b, 'close')
            if k and close[k] and close[k - 1]:
                ret[k] = math.log(close[k] / close[k - 1])
                o, h, l = self._f(b, 'open'), self._f(b, 'high'), self._f(b, 'low')
                if o and h and l and h >= l > 0:
                    # Overnight gap plus Parkinson intraday range variance.
                    var[k] = math.log(o / close[k - 1]) ** 2 + math.log(h / l) ** 2 / (4 * math.log(2))
                    kind[k] = 'GAP_PLUS_RANGE'
                else:
                    var[k] = ret[k] ** 2
                    kind[k] = 'CLOSE_TO_CLOSE'
        rv20, rv5 = [None] * n, [None] * n
        for k in range(n):
            for target, length, minimum in ((rv20, RULES['rv_long'], RULES['rv_long_min']), (rv5, RULES['rv_short'], RULES['rv_short_min'])):
                vals = [v for v in var[max(0, k - length + 1):k + 1] if v is not None]
                if len(vals) >= minimum and k - length + 1 >= 0:
                    target[k] = math.sqrt(sum(vals) / len(vals))
        # Outcome measures: one session (gap + range), five sessions (RMS) and intraday only (Parkinson range).
        dvol = [math.sqrt(v) if v is not None else None for v in var]
        pvol = [None] * n
        for k, d in enumerate(self.sessions):
            b = self.bars[index].get(d)
            hi, lo = self._f(b, 'high'), self._f(b, 'low')
            if hi and lo and hi >= lo > 0:
                pvol[k] = math.log(hi / lo) / math.sqrt(4 * math.log(2))
        five = [None] * n
        for k in range(n):
            w = var[k - 4:k + 1] if k >= 4 else []
            if len(w) == 5 and None not in w:
                five[k] = math.sqrt(sum(w) / 5)
        return dict(close=close, var=var, ret=ret, kind=kind, rv20=rv20, rv5=rv5, dvol=dvol, pvol=pvol, five=five)

    def last_close_session(self, index, upto=None):
        s = self.series[index]['close']
        k = (self.pos[upto] if upto in self.pos else len(self.sessions) - 1) if upto else len(self.sessions) - 1
        while k >= 0 and s[k] is None:
            k -= 1
        return self.sessions[k] if k >= 0 else None

    def truncated(self, day):
        """A copy containing only sessions <= day (used by the look-ahead tests)."""
        keep = [d for d in self.sessions if d <= day]
        rows = [r for i in INDICES for d, r in self.bars[i].items() if d <= day]
        return DailyHistory(rows, keep)


def trailing(values, k, lookback):
    return [v for v in values[max(0, k - lookback):k] if v is not None]


def daily_features(h, index, day, provisional=None, in_session=False):
    """Point-in-time daily features at session `day` (EOD), or during `day` with a provisional live bar.

    provisional: dict(open, high, low, close, as_of) for `day` from the live feed. During an open session the
    volatility statistics come from the previous completed session; price features use the provisional close.
    """
    s = h.series[index]
    if day not in h.pos:
        return dict(status='SESSION_NOT_IN_HISTORY')
    k = h.pos[day]
    close = list(s['close'])
    bar = h.bars[index].get(day)
    price_source = (bar or {}).get('price_source')
    if provisional and provisional.get('close'):
        close[k] = float(provisional['close'])
        price_source = provisional.get('source', 'KITE_LIVE')
    c = close[k]
    if c is None:
        return dict(status='NO_CLOSE')
    kv = k - 1 if in_session else k          # volatility statistics only from completed sessions
    rv20, rv5 = (s['rv20'][kv], s['rv5'][kv]) if kv >= 0 else (None, None)
    out = dict(status='OK', session=day, close=c, price_source=price_source, sigma=rv20, rv5=rv5,
               vol_session=h.sessions[kv] if kv >= 0 else None, prev_close=close[k - 1] if k else None)
    look = RULES['percentile_lookback_sessions']
    hist = trailing(s['rv20'], kv, look) if kv >= 0 else []
    out['rv_samples'] = len(hist)
    if rv20 is not None and len(hist) >= RULES['percentile_min_samples']:
        ann = [v * math.sqrt(ANNUAL) for v in hist]
        out['rv_percentile'] = percentile_rank(ann, rv20 * math.sqrt(ANNUAL))
        out['vol_edges'] = [quantile(ann, p) for p in RULES['vol_level_percentiles']]
    out['outcome_vol'] = outcome_references(s, kv) if kv >= 0 else {}
    if rv20:
        prev = close[k - 1] if k else None
        out['ret1'] = math.log(c / prev) if prev else None
        out['z1'] = out['ret1'] / rv20 if prev else None
        for n, key in ((5, 'z5'), (20, 'z20')):
            base = close[k - n] if k - n >= 0 else None
            out['ret%d' % n] = math.log(c / base) if base else None
            out[key] = math.log(c / base) / (rv20 * math.sqrt(n)) if base else None
        window = [x for x in close[max(0, k - 19):k + 1] if x is not None]
        if len(window) >= 18 and max(window) > min(window):
            out['range20'] = (c - min(window)) / (max(window) - min(window))
            out['range20_low'], out['range20_high'] = min(window), max(window)
        if rv5 is not None:
            out['rv_ratio'] = rv5 / rv20
        o = float(provisional['open']) if provisional and provisional.get('open') else h._f(bar, 'open') if not provisional else None
        prev = close[k - 1] if k else None
        if o and prev:
            out['gap'] = math.log(o / prev)
            out['gap_z'] = out['gap'] / rv20
    return out


OUTCOME_MEASURES = {NEXT_SESSION: ('dvol', 'SESSION_REALIZED_VOL'), MULTI_SESSION: ('five', 'FIVE_SESSION_REALIZED_VOL'),
                    INTRADAY: ('pvol', 'INTRADAY_RANGE_VOL')}


def outcome_references(s, k):
    """Per horizon, from sessions <= k: the prior-year distribution of the same realized measure (level edges) and
    its median over the last 20 sessions (trend baseline). Like is compared with like, so a one-session outcome is
    never banded against a 20-session average."""
    out = {}
    look = RULES['percentile_lookback_sessions']
    for horizon, (key, name) in OUTCOME_MEASURES.items():
        series = s[key]
        if key == 'pvol' and sum(v is not None for v in series[max(0, k - look + 1):k + 1]) < RULES['percentile_min_samples']:
            series, name = s['dvol'], 'SESSION_REALIZED_VOL'     # no OHLC: intraday window compared with session vol
        hist = [v for v in series[max(0, k - look + 1):k + 1] if v is not None]
        recent = [v for v in series[max(0, k - 19):k + 1] if v is not None]
        if len(hist) < RULES['percentile_min_samples'] or len(recent) < RULES['rv_long_min']:
            continue
        ann = [v * math.sqrt(ANNUAL) for v in hist]
        out[horizon] = dict(measure=name, edges=[quantile(ann, p) for p in RULES['vol_level_percentiles']], baseline=quantile(recent, 50),
                            samples=len(hist), last=series[k])
    return out


def oi_features(h, index, day, live=None):
    """Front-expiry OI at session `day` (EOD from the exchange bhavcopy) or from the live window."""
    k = h.pos.get(day)
    bar = live or (h.bars[index].get(day) if k is not None else None)
    if not bar or not bar.get('window_ce_oi') or not bar.get('window_pe_oi'):
        return dict(status='NO_WINDOW_OI')
    f = lambda key: None if bar.get(key) in (None, '') else float(bar[key])
    ce, pe = f('window_ce_oi'), f('window_pe_oi')
    out = dict(status='OK', front_expiry=bar.get('front_expiry'), pcr=pe / ce if ce else None, window_strikes=bar.get('window_strikes'),
               ce_oi=ce, pe_oi=pe, source=bar.get('oi_source', 'NSE_FO_BHAVCOPY'))
    dce, dpe = f('window_ce_oi_change'), f('window_pe_oi_change')
    if dce is not None and dpe is not None and ce + pe > 0:
        out['net_put_share'] = (dpe - dce) / (ce + pe)
    prev_day = h.sessions[k - 1] if k else None
    prev = h.bars[index].get(prev_day) if prev_day else None
    if live and live.get('prev_pcr') is not None:
        if live.get('prev_front_expiry') == out['front_expiry']:
            out['pcr_change'] = out['pcr'] - live['prev_pcr']
        else:
            out['pcr_change_reason'] = 'FRONT_EXPIRY_ROLLED'
    elif prev and prev.get('window_ce_oi') and prev.get('window_pe_oi'):
        if prev.get('front_expiry') == out['front_expiry']:
            out['pcr_change'] = out['pcr'] - float(prev['window_pe_oi']) / float(prev['window_ce_oi'])
        else:
            out['pcr_change_reason'] = 'FRONT_EXPIRY_ROLLED'
    # PCR level against its own trailing year (sessions strictly before `day`).
    pcrs = []
    for d in h.sessions[max(0, (k or 0) - RULES['percentile_lookback_sessions']):(k or 0)]:
        b = h.bars[index].get(d)
        if b and b.get('window_ce_oi') and b.get('window_pe_oi') and float(b['window_ce_oi']) > 0:
            pcrs.append(float(b['window_pe_oi']) / float(b['window_ce_oi']))
    out['pcr_samples'] = len(pcrs)
    if out['pcr'] is not None and len(pcrs) >= RULES['percentile_min_samples']:
        out['pcr_percentile'] = percentile_rank(pcrs, out['pcr'])
    return out


def premium_features(pairs, day, live=None):
    """NIFTY ATM straddle (% of spot) for the nearest expiry after `day` with trading DTE 1-5.

    pairs: validated Gate B daily pairs (dicts with trade_date (date), dte, straddle_pct_spot). The percentile is the
    Gate B empirical rank within the trailing one-year window strictly before `day` for the same trading DTE.
    live: dict(straddle_pct_spot, dte, time_to_expiry_sessions, percentile_rank, source, as_of) from M3.
    """
    from backend.premium_history import boundary
    d = date.fromisoformat(day)
    if live is not None:
        cur, dte, t = live.get('straddle_pct_spot'), live.get('dte'), live.get('time_to_expiry_sessions')
        if cur is None or not dte or live.get('status') not in (None, 'OK'):
            return dict(status=live.get('status') if live.get('status') not in (None, 'OK') else 'NO_LIVE_PREMIUM', source='M3_PREMIUM_ENGINE')
        out = dict(status='OK', straddle_pct=cur, dte=dte, source=live.get('source', 'M3_PREMIUM_ENGINE'), as_of=live.get('as_of'),
                   percentile=live.get('percentile_rank'), samples=live.get('samples'))
        t = t or dte
    else:
        pair = next((p for p in pairs if p['trade_date'] == d), None)
        if pair is None:
            return dict(status='NO_VALIDATED_PAIR', source='GATE_B_ARCHIVE')
        cur, dte, t = pair['straddle_pct_spot'], pair['dte'], pair['dte']
        start = boundary(d, '1Y')
        values = [p['straddle_pct_spot'] for p in pairs if start <= p['trade_date'] < d and p['dte'] == dte]
        out = dict(status='OK', straddle_pct=cur, dte=dte, source='GATE_B_ARCHIVE', as_of=day, samples=len(values),
                   expiry=pair.get('expiry_date'))
        out['percentile'] = percentile_rank(values, cur) if len(values) >= RULES['premium_rank_min_samples'] else None
    out['implied_daily'] = cur / 100 / (SQRT_2_OVER_PI * math.sqrt(t)) if t and t > 0 else None
    return out


# ---------------------------------------------------------------- daily-horizon evidence

def fmt_pct(x, d=2):
    return '—' if x is None else ('%+.' + str(d) + 'f%%') % (100 * x)


def daily_evidence(index, horizon, f, oi, prem, events, as_of, provisional=False):
    """Evidence items for NEXT_SESSION / MULTI_SESSION from point-in-time features."""
    sc = RULES['scales']
    price_rel = 'LIVE' if provisional else 'VERIFIED_HISTORY'
    src = f.get('price_source') or 'HISTORY'
    items = []
    sig = f.get('sigma')
    if f.get('status') != 'OK' or sig is None:
        reason = (f.get('status') or 'NO_CLOSE') if f.get('status') != 'OK' else 'TRAILING_VOLATILITY_UNAVAILABLE'
        for key, label in (('trend_20', 'Trend over 20 sessions'), ('momentum_5', 'Momentum over 5 sessions'),
                           ('last_session', 'Latest session move'), ('range_20', 'Position in 20-session range'),
                           ('realized_vol', 'Realized volatility')):
            items.append(missing(key, 'PRICE', label, horizon, reason, source=src))
    else:
        for key, zkey, rkey, n, label in (('trend_20', 'z20', 'ret20', 20, 'Trend over 20 sessions'), ('momentum_5', 'z5', 'ret5', 5, 'Momentum over 5 sessions')):
            z = f.get(zkey)
            if z is None:
                items.append(missing(key, 'PRICE', label, horizon, 'CLOSE_%d_SESSIONS_AGO_UNAVAILABLE' % n, source=src))
                continue
            votes = directional(z, sc['trend' if n == 20 else 'momentum'])
            items.append(item(key, 'PRICE', label, horizon, value=z, unit='sigma', source=src, reliability=price_rel, as_of=as_of,
                              display='%s over %d sessions (%+.2fσ)' % (fmt_pct(f[rkey]), n, z), direction=votes,
                              observed=dict(log_return=r6(f[rkey]), sigma_daily=r6(sig)),
                              explanation='Close is %s versus %d sessions ago, %+.2f standard deviations of the trailing 20-session daily volatility. '
                                          'Larger moves vote in their own direction; small ones vote sideways.' % (fmt_pct(f[rkey]), n, z)))
        z1 = f.get('z1')
        if z1 is None:
            items.append(missing('last_session', 'PRICE', 'Latest session move', horizon, 'PREVIOUS_CLOSE_UNAVAILABLE', source=src))
        else:
            items.append(item('last_session', 'PRICE', 'Latest session move', horizon, value=z1, unit='sigma', source=src, reliability=price_rel,
                              as_of=as_of, display='%s (%+.2fσ)%s' % (fmt_pct(f['ret1']), z1, ' so far today' if provisional else ''),
                              direction=directional(z1, sc['last_move']), observed=dict(log_return=r6(f['ret1'])),
                              explanation='Latest session close-to-close move%s.' % (' (live price as a provisional close)' if provisional else '')))
        rng = f.get('range20')
        if rng is None:
            items.append(missing('range_20', 'PRICE', 'Position in 20-session range', horizon, 'INSUFFICIENT_CLOSES_IN_WINDOW', source=src))
        else:
            d = clamp(abs(rng - 0.5) / 0.5)
            votes = dict(BULLISH=d if rng > 0.5 else 0.0, SIDEWAYS=1 - d, BEARISH=d if rng < 0.5 else 0.0)
            items.append(item('range_20', 'PRICE', 'Position in 20-session range', horizon, value=rng, unit='fraction', source=src,
                              reliability=price_rel, as_of=as_of, display='%.0f%% of the 20-session close range' % (100 * rng), direction=votes,
                              observed=dict(low=r6(f['range20_low']), high=r6(f['range20_high'])),
                              explanation='Closes near the top or bottom of the recent range are trend evidence; the middle of the range is sideways evidence.'))
        ratio = f.get('rv_ratio')
        if ratio is None:
            items.append(missing('realized_vol', 'VOLATILITY', 'Realized volatility', horizon, 'INSUFFICIENT_SESSIONS_FOR_5_SESSION_VOLATILITY', source=src))
        else:
            items.append(item('realized_vol', 'VOLATILITY', 'Realized volatility', horizon, value=ratio, unit='ratio', source=src,
                              reliability='VERIFIED_HISTORY', as_of=f.get('vol_session'),
                              display='5-session %.1f%% vs 20-session %.1f%% annualized (ratio %.2f)' % (100 * f['rv5'] * math.sqrt(ANNUAL), 100 * sig * math.sqrt(ANNUAL), ratio),
                              direction=movement(clamp((ratio - 0.8) / 0.6)), volatility=ratio_trend(ratio),
                              level_percentile=f.get('rv_percentile'),
                              observed=dict(rv5_annualized=r6(f['rv5'] * math.sqrt(ANNUAL)), rv20_annualized=r6(sig * math.sqrt(ANNUAL)),
                                            rv20_percentile_1y=r6(f.get('rv_percentile')), samples=f.get('rv_samples')),
                              explanation='Daily variance = overnight gap squared plus the high-low range estimator (close-to-close where OHLC is missing). '
                                          'Rising short-term volatility votes for movement and expansion; compression votes sideways and contraction.'))
    # Premium (M3 / Gate B): NIFTY only.
    if index != 'NIFTY' and prem is None:
        for key, label in (('premium_level', 'ATM straddle level vs history'), ('implied_vs_realized', 'Premium-implied vs realized move')):
            items.append(missing(key, 'PREMIUM', label, horizon, 'NO_VALIDATED_BANK_NIFTY_PREMIUM_HISTORY', source='GATE_B_ARCHIVE'))
    elif prem is None or prem.get('status') != 'OK':
        reason = (prem or {}).get('status') or 'PREMIUM_UNAVAILABLE'
        psrc = (prem or {}).get('source') or ('M3_PREMIUM_ENGINE' if provisional else 'GATE_B_ARCHIVE')
        items.append(missing('premium_level', 'PREMIUM', 'ATM straddle level vs history', horizon, reason, source=psrc))
        items.append(missing('implied_vs_realized', 'PREMIUM', 'Premium-implied vs realized move', horizon, reason, source=psrc))
    else:
        rel = 'INDICATIVE' if prem.get('source') == 'M3_PREMIUM_ENGINE' else 'VERIFIED_HISTORY'
        pct = prem.get('percentile')
        if pct is None:
            items.append(missing('premium_level', 'PREMIUM', 'ATM straddle level vs history', horizon,
                                 'PERCENTILE_SUPPRESSED_BELOW_%d_SAMPLES_OR_UNQUALIFIED' % RULES['premium_rank_min_samples'], source=prem.get('source')))
        else:
            items.append(item('premium_level', 'PREMIUM', 'ATM straddle level vs history', horizon, value=pct, unit='percentile', source=prem['source'],
                              reliability=rel, as_of=prem.get('as_of'), level_percentile=pct, direction=movement(pct / 100),
                              display='%.3f%% of spot at %d DTE · %.0fth percentile of 1Y' % (prem['straddle_pct'], prem['dte'], pct),
                              observed=dict(straddle_pct_spot=r6(prem['straddle_pct']), trading_dte=prem['dte'], samples=prem.get('samples')),
                              explanation='Rich premiums mean the options market expects larger moves (less sideways); cheap premiums favour range-bound trade. '
                                          + ('Intraday LTP vs EOD history: indicative.' if rel == 'INDICATIVE' else 'EOD close vs EOD history.')))
        iv = prem.get('implied_daily')
        if iv is None or sig is None:
            items.append(missing('implied_vs_realized', 'PREMIUM', 'Premium-implied vs realized move', horizon,
                                 'TRAILING_VOLATILITY_UNAVAILABLE' if sig is None else 'TIME_TO_EXPIRY_UNAVAILABLE', source=prem.get('source')))
        else:
            ratio = iv / sig
            items.append(item('implied_vs_realized', 'PREMIUM', 'Premium-implied vs realized move', horizon, value=ratio, unit='ratio',
                              source=prem['source'], reliability=rel, as_of=prem.get('as_of'), direction=movement(clamp((ratio - 0.8) / 0.7)),
                              volatility=ratio_trend(ratio, 0.85, 1.3),
                              display='Implied %.2f%%/session vs realized %.2f%% (×%.2f)' % (100 * iv, 100 * sig, ratio),
                              observed=dict(implied_daily=r6(iv), realized_daily=r6(sig)),
                              explanation='ATM straddle ≈ 0.80 × σ × √T × spot gives the premium-implied daily move. Implied well above realized '
                                          'means the market prices expanding volatility; well below means contraction.'))
    # OI / PCR (front-expiry ATM ± 10 strikes).
    if oi is None or oi.get('status') != 'OK':
        reason = (oi or {}).get('status') or 'NO_WINDOW_OI'
        for key, label in (('oi_flow', 'Net OI change (put vs call)'), ('pcr_change', 'PCR change'), ('pcr_extreme', 'PCR level vs 1Y')):
            items.append(missing(key, 'OI_PCR', label, horizon, reason, source='NSE_FO_BHAVCOPY'))
    else:
        src_oi = oi.get('source', 'NSE_FO_BHAVCOPY')
        rel = 'LIVE' if src_oi.startswith('KITE') else 'VERIFIED_HISTORY'
        share = oi.get('net_put_share')
        if share is None:
            items.append(missing('oi_flow', 'OI_PCR', 'Net OI change (put vs call)', horizon, oi.get('flow_reason') or 'OI_CHANGE_UNAVAILABLE', source=src_oi))
        else:
            items.append(item('oi_flow', 'OI_PCR', 'Net OI change (put vs call)', horizon, value=share, unit='share_of_window_oi', source=src_oi,
                              reliability=rel, as_of=as_of, direction=directional(share, sc['oi_flow']),
                              display='%+.1f%% of window OI (put minus call additions)' % (100 * share),
                              observed=dict(front_expiry=oi.get('front_expiry'), window_strikes=oi.get('window_strikes')),
                              explanation='Puts added faster than calls near the money is read as put-writing support (bullish); '
                                          'call additions as resistance (bearish).'))
        dp = oi.get('pcr_change')
        if dp is None:
            items.append(missing('pcr_change', 'OI_PCR', 'PCR change', horizon, oi.get('pcr_change_reason') or 'PREVIOUS_SESSION_PCR_UNAVAILABLE', source=src_oi))
        else:
            items.append(item('pcr_change', 'OI_PCR', 'PCR change', horizon, value=dp, unit='pcr_points', source=src_oi, reliability=rel,
                              as_of=as_of, direction=directional(dp, sc['pcr_change']),
                              display='PCR %.2f (%+.2f vs previous session)' % (oi['pcr'], dp), observed=dict(pcr=r6(oi['pcr'])),
                              explanation='Rising put-call OI ratio on the front expiry window is bullish evidence; falling is bearish.'))
        pp = oi.get('pcr_percentile')
        if pp is None:
            items.append(missing('pcr_extreme', 'OI_PCR', 'PCR level vs 1Y', horizon, 'FEWER_THAN_%d_PRIOR_SESSIONS' % RULES['percentile_min_samples'], source=src_oi))
        else:
            # Contrarian only at the extremes; otherwise neutral-to-sideways.
            d = clamp((pp - 90) / 10) if pp > 90 else clamp((10 - pp) / 10) if pp < 10 else 0.0
            votes = dict(BULLISH=d if pp < 10 else 0.0, SIDEWAYS=1 - d, BEARISH=d if pp > 90 else 0.0)
            items.append(item('pcr_extreme', 'OI_PCR', 'PCR level vs 1Y', horizon, value=pp, unit='percentile', source=src_oi, reliability=rel,
                              as_of=as_of, direction=votes, display='PCR %.2f · %.0fth percentile of the prior year' % (oi['pcr'], pp),
                              explanation='Only extreme PCR levels count, contrarian: above the 90th percentile leans bearish, below the 10th bullish.'))
    items.extend(events)
    return items


def calendar_events(cal, index, horizon, cutoff_session, targets, front_expiry, f, as_of):
    """Exchange-calendar events and observed price shocks (no news feed is available)."""
    out = []
    ref, sessions = targets
    first = sessions[0]
    hol = cal.holidays_between(ref, first)
    gap_days = (date.fromisoformat(first) - date.fromisoformat(ref)).days
    if hol or gap_days >= 4:
        out.append(item('holiday_break', 'EVENT', 'Market holiday before the next session', horizon, value=gap_days, unit='calendar_days',
                        source='EXCHANGE_CALENDAR', reliability='VERIFIED_HISTORY', as_of=as_of, volatility=dict(EXPANDING=1.0, STABLE=0.0, CONTRACTING=0.0),
                        display='%d calendar days from %s to %s%s' % (gap_days, ref, first, (' · holiday ' + ', '.join(hol)) if hol else ''),
                        explanation='A longer break accumulates overnight news and gap risk: volatility expansion evidence, no direction.'))
    else:
        out.append(item('holiday_break', 'EVENT', 'Market holiday before the next session', horizon, value=gap_days, unit='calendar_days',
                        source='EXCHANGE_CALENDAR', reliability='VERIFIED_HISTORY', as_of=as_of, volatility=dict(EXPANDING=0.0, STABLE=1.0, CONTRACTING=0.0),
                        display='No holiday before %s' % first, explanation='Regular session spacing.'))
    z1, gz = f.get('z1'), f.get('gap_z')
    if z1 is None:
        out.append(missing('price_shock', 'EVENT', 'Material price move', horizon, 'LATEST_MOVE_UNAVAILABLE'))
    else:
        shock = abs(z1) >= RULES['shock_sigma'] or (gz is not None and abs(gz) >= RULES['gap_sigma'] * 1.5)
        out.append(item('price_shock', 'EVENT', 'Material price move', horizon, value=z1, unit='sigma', source=f.get('price_source'),
                        reliability='VERIFIED_HISTORY', as_of=as_of,
                        volatility=dict(EXPANDING=1.0, STABLE=0.0, CONTRACTING=0.0) if shock else dict(EXPANDING=0.0, STABLE=1.0, CONTRACTING=0.0),
                        display=('Shock: latest move %+.2fσ%s' if shock else 'No shock: latest move %+.2fσ%s') % (z1, '' if gz is None else ', gap %+.2fσ' % gz),
                        explanation='A move beyond %.1fσ (or an opening gap beyond %.1fσ) is treated as a material market event; volatility tends to cluster after it.'
                                    % (RULES['shock_sigma'], RULES['gap_sigma'] * 1.5)))
    if horizon == NEXT_SESSION:
        if front_expiry is None:
            out.append(missing('expiry_next', 'EVENT', 'Expiry in the next session', horizon, 'FRONT_EXPIRY_UNKNOWN'))
        else:
            hit = front_expiry == first
            out.append(item('expiry_next', 'EVENT', 'Expiry in the next session', horizon, value=hit, source='EXCHANGE_CONTRACTS', reliability='VERIFIED_HISTORY',
                            as_of=as_of, volatility=dict(EXPANDING=1.0, STABLE=0.0, CONTRACTING=0.0) if hit else dict(EXPANDING=0.0, STABLE=1.0, CONTRACTING=0.0),
                            display=('Front expiry %s is the next session' if hit else 'Front expiry %s is later') % front_expiry,
                            explanation='Expiry sessions carry gamma-driven intraday swings.'))
    out.append(item('news_feed', 'EVENT', 'News and scheduled macro events', horizon, status='NOT_AVAILABLE', reason='NO_VERIFIED_NEWS_OR_EVENT_FEED',
                    source=None, validated=False,
                    explanation='No verified news or macro-event source is connected. Events are not inferred or invented; the rule set gives this input zero weight.'))
    return out


# ---------------------------------------------------------------- intraday evidence (live only)

def intraday_evidence(ctx):
    """Evidence for the next 2-4 trading hours from the live minute path, M3 premiums and live OI.

    ctx: now, spot (current LIVE price or None), spot_status, path [(minute_utc, price)], prev_close, day_open/high/low,
    sigma (daily, previous completed session), rv_percentile, vol_edges, daily_z20, premium dict, oi dict, minutes_left.
    """
    H = INTRADAY
    sc = RULES['scales']
    items = []
    sig, p, prev = ctx.get('sigma'), ctx.get('spot'), ctx.get('prev_close')
    as_of = ctx['now'].isoformat()
    if p is None or prev is None or sig is None:
        reason = 'LIVE_SPOT_UNAVAILABLE' if p is None else 'PREVIOUS_CLOSE_UNAVAILABLE' if prev is None else 'TRAILING_VOLATILITY_UNAVAILABLE'
        items.append(missing('session_move', 'PRICE', 'Move since previous close', H, reason, validated=False, source='KITE_LIVE'))
    else:
        z = math.log(p / prev) / sig
        items.append(item('session_move', 'PRICE', 'Move since previous close', H, value=z, unit='sigma', source='KITE_LIVE', reliability='LIVE',
                          as_of=as_of, direction=directional(z, sc['trend']), validated=False,
                          display='%s since previous close %.2f (%+.2fσ)' % (fmt_pct(math.log(p / prev)), prev, z),
                          explanation='Today\'s move including the opening gap, in units of trailing daily volatility.'))
    path = ctx.get('path') or []

    def at(minutes_ago):
        target = ctx['now'] - timedelta(minutes=minutes_ago)
        cands = [(t, v) for t, v in path if t <= target]
        if not cands or target - cands[-1][0] > timedelta(minutes=2):
            return None
        return cands[-1][1]
    for key, minutes, weight_key in (('momentum_60m', 60, 'momentum'), ('momentum_15m', 15, 'momentum')):
        base = at(minutes)
        label = 'Momentum over %d minutes' % minutes
        if base is None or p is None or sig is None:
            items.append(missing(key, 'PRICE', label, H, 'NO_VALID_MINUTE_%d_MINUTES_AGO' % minutes if base is None else 'LIVE_SPOT_OR_VOLATILITY_UNAVAILABLE',
                                 validated=False, source='M2_MINUTE_SNAPSHOTS'))
            continue
        z = math.log(p / base) / (sig * math.sqrt(minutes / SESSION_MINUTES))
        items.append(item(key, 'PRICE', label, H, value=z, unit='sigma', source='M2_MINUTE_SNAPSHOTS', reliability='LIVE', as_of=as_of,
                          direction=directional(z, sc[weight_key]), validated=False,
                          display='%s over %d min (%+.2fσ)' % (fmt_pct(math.log(p / base)), minutes, z),
                          explanation='Recent intraday momentum scaled by the volatility expected over that many trading minutes.'))
    hi, lo = ctx.get('day_high'), ctx.get('day_low')
    if p is not None and hi and lo and hi > lo:
        rng = clamp((p - lo) / (hi - lo))
        d = clamp(abs(rng - 0.5) / 0.5)
        items.append(item('intraday_range', 'PRICE', 'Position in today\'s range', H, value=rng, unit='fraction', source=ctx.get('ohlc_source', 'KITE_LIVE'),
                          reliability='LIVE', as_of=as_of, validated=False,
                          direction=dict(BULLISH=d if rng > 0.5 else 0.0, SIDEWAYS=1 - d, BEARISH=d if rng < 0.5 else 0.0),
                          display='%.0f%% of today\'s range %.2f–%.2f' % (100 * rng, lo, hi),
                          explanation='Trading near the day\'s high or low is trend evidence; mid-range is sideways evidence.'))
    else:
        items.append(missing('intraday_range', 'PRICE', 'Position in today\'s range', H, 'DAY_RANGE_UNAVAILABLE', validated=False))
    # Intraday realized volatility so far (valid consecutive minutes only).
    rets = [math.log(b[1] / a[1]) for a, b in zip(path, path[1:]) if (b[0] - a[0]) == timedelta(minutes=1)]
    if len(rets) >= RULES['intraday_min_minute_returns'] and sig:
        rv = math.sqrt(sum(r * r for r in rets) / (len(rets) / SESSION_MINUTES))   # daily-equivalent
        ratio = rv / sig
        edges = ctx.get('vol_edges')
        pct = None
        if edges and ctx.get('rv_history'):
            pct = percentile_rank(ctx['rv_history'], rv * math.sqrt(ANNUAL))
        items.append(item('intraday_vol', 'VOLATILITY', 'Intraday realized volatility', H, value=ratio, unit='ratio', source='M2_MINUTE_SNAPSHOTS',
                          reliability='LIVE', as_of=as_of, validated=False, direction=movement(clamp((ratio - 0.6) / 0.8)),
                          volatility=ratio_trend(ratio, 0.7, 1.3), level_percentile=pct,
                          display='%.1f%% annualized from %d minute returns vs %.1f%% daily baseline (×%.2f)' % (100 * rv * math.sqrt(ANNUAL), len(rets), 100 * sig * math.sqrt(ANNUAL), ratio),
                          explanation='Minute-return volatility so far today compared with the trailing 20-session daily volatility.'))
    else:
        items.append(missing('intraday_vol', 'VOLATILITY', 'Intraday realized volatility', H,
                             'FEWER_THAN_%d_VALID_MINUTE_RETURNS' % RULES['intraday_min_minute_returns'], validated=False, source='M2_MINUTE_SNAPSHOTS'))
    prem = ctx.get('premium') or {}
    ch = prem.get('change_pct')
    if ch is None:
        items.append(missing('premium_trend', 'PREMIUM', 'ATM straddle trend (60 min)', H, prem.get('reason') or 'NO_60_MINUTE_PREMIUM_LOOKBACK',
                             validated=False, source='M3_PREMIUM_ENGINE'))
    else:
        spot_move = prem.get('spot_change_pct')
        e = clamp(ch / sc['straddle_change_pct'])
        votes = dict(EXPANDING=e, STABLE=1 - e - clamp(-ch / sc['straddle_change_pct']), CONTRACTING=clamp(-ch / sc['straddle_change_pct']))
        if spot_move is not None and ch > 0:
            # Rising premium with a falling index is fear (bearish); with a rising index, a squeeze (bullish).
            dvotes = directional(-1.0 if spot_move < 0 else 1.0, 1.0)
            k = clamp(ch / sc['straddle_change_pct'])
            dvotes = {c: k * v + (1 - k) * (1.0 if c == 'SIDEWAYS' else 0.0) for c, v in dvotes.items()}
        else:
            dvotes = movement(0.0 if ch <= 0 else clamp(ch / sc['straddle_change_pct']))
        items.append(item('premium_trend', 'PREMIUM', 'ATM straddle trend (60 min)', H, value=ch, unit='pct_change', source='M3_PREMIUM_ENGINE',
                          reliability='LIVE', as_of=prem.get('as_of'), validated=False, direction=dvotes, volatility=votes,
                          display='Rolling ATM straddle %+.1f%% of its value 60 min ago (%s, %s DTE)' % (ch, prem.get('expiry'), prem.get('dte')),
                          explanation='Straddle premium in % of spot from M3 one-minute observations. It decays through the day, so expansion is the stronger signal.'))
    if prem.get('percentile') is not None:
        items.append(item('premium_level', 'PREMIUM', 'ATM straddle level vs history', H, value=prem['percentile'], unit='percentile',
                          source='M3_PREMIUM_ENGINE', reliability='INDICATIVE', as_of=prem.get('as_of'), level_percentile=prem['percentile'], validated=False,
                          display='%.0fth percentile of 1Y at %s DTE (indicative intraday vs EOD)' % (prem['percentile'], prem.get('dte')),
                          explanation='Used for the volatility level only.'))
    oi = ctx.get('oi') or {}
    since = datetime.fromisoformat(oi['since']).astimezone(IST).strftime('%H:%M IST') if oi.get('since') else None
    for key, label, val_key, scale, fmt in (('oi_flow_intraday', 'Net OI change this session', 'net_put_share', sc['oi_flow'], '%+.1f%% of window OI'),
                                             ('pcr_change_intraday', 'PCR change this session', 'pcr_change', sc['pcr_change'], '%+.2f PCR points')):
        v = oi.get(val_key)
        if v is None:
            items.append(missing(key, 'OI_PCR', label, H, oi.get('reason') or 'NO_SESSION_START_OI', validated=False, source='KITE_LIVE_OI'))
        else:
            items.append(item(key, 'OI_PCR', label, H, value=v, unit='ratio', source='KITE_LIVE_OI', reliability='LIVE', as_of=oi.get('as_of'), validated=False,
                              direction=directional(v, scale),
                              display=(fmt % (100 * v if val_key == 'net_put_share' else v)) + ' since %s · PCR %.2f' % (since, oi.get('pcr', float('nan'))),
                              observed=dict(front_expiry=oi.get('front_expiry'), window_strikes=oi.get('window_strikes'), since=oi.get('since')),
                              explanation='Front-expiry ATM ± 10 strikes, measured from the first one-minute snapshot of the session that holds every '
                                          'window contract (normally the open; later after a restart or a new subscription). Put additions read as '
                                          'support (bullish), call additions as resistance (bearish).'))
    z20 = ctx.get('daily_z20')
    if z20 is None:
        items.append(missing('daily_trend', 'PRICE', 'Daily trend context (20 sessions)', H, 'DAILY_TREND_UNAVAILABLE', validated=False))
    else:
        items.append(item('daily_trend', 'PRICE', 'Daily trend context (20 sessions)', H, value=z20, unit='sigma', source=ctx.get('history_source'),
                          reliability='VERIFIED_HISTORY', as_of=ctx.get('history_session'), direction=directional(z20, sc['trend']), validated=False,
                          display='%+.2fσ over 20 sessions to %s' % (z20, ctx.get('history_session')),
                          explanation='Background daily trend; lower weight than intraday evidence.'))
    if ctx.get('rv_percentile') is not None:
        items.append(item('realized_vol', 'VOLATILITY', 'Daily realized volatility level', H, value=ctx['rv_percentile'], unit='percentile',
                          source=ctx.get('history_source'), reliability='VERIFIED_HISTORY', as_of=ctx.get('history_session'), validated=False,
                          level_percentile=ctx['rv_percentile'], volatility=ratio_trend(ctx['rv_ratio']) if ctx.get('rv_ratio') else None,
                          display='20-session volatility at the %.0fth percentile of the prior year' % ctx['rv_percentile'],
                          explanation='Volatility clusters: the daily regime is the baseline for the next hours.'))
    else:
        items.append(missing('realized_vol', 'VOLATILITY', 'Daily realized volatility level', H, 'TRAILING_VOLATILITY_HISTORY_UNAVAILABLE', validated=False))
    gz = ctx.get('gap_z')
    if gz is not None:
        big = abs(gz) >= RULES['gap_sigma']
        items.append(item('opening_gap', 'EVENT', 'Opening gap', H, value=gz, unit='sigma', source='KITE_LIVE', reliability='LIVE', as_of=as_of, validated=False,
                          volatility=dict(EXPANDING=1.0, STABLE=0.0, CONTRACTING=0.0) if big else dict(EXPANDING=0.0, STABLE=1.0, CONTRACTING=0.0),
                          display='Opened %+.2fσ from the previous close%s' % (gz, ' (material)' if big else ''),
                          explanation='A gap beyond %.1fσ is a material market event and raises near-term volatility.' % RULES['gap_sigma']))
    left = ctx.get('minutes_left')
    if left is not None:
        spans = left < HORIZON_SPEC[INTRADAY]['minutes']
        items.append(item('session_close_in_window', 'EVENT', 'Session close inside the window', H, value=round(left), unit='minutes_left', source='EXCHANGE_CALENDAR',
                          reliability='VERIFIED_HISTORY', as_of=as_of, validated=False,
                          volatility=dict(EXPANDING=1.0, STABLE=0.0, CONTRACTING=0.0) if spans else dict(EXPANDING=0.0, STABLE=1.0, CONTRACTING=0.0),
                          display='%d trading minutes left today%s' % (left, ' · window continues into the next session (overnight gap risk)' if spans else ''),
                          explanation='When fewer than 240 minutes remain, the window includes the overnight gap to the next session.'))
    items.append(item('news_feed', 'EVENT', 'News and scheduled macro events', H, status='NOT_AVAILABLE', reason='NO_VERIFIED_NEWS_OR_EVENT_FEED', validated=False,
                      explanation='No verified news or macro-event source is connected. Events are not inferred or invented; the rule set gives this input zero weight.'))
    return items


# ---------------------------------------------------------------- scoring and assessment

def score(items, part, classes, horizon=None):
    # Coverage is measured against the whole rule set for the horizon: absent items count as missing evidence.
    index = 0 if part == 'direction' else 1
    configured = sum(w[index] for w in RULES['weights'][horizon].values()) if horizon else sum(i[part]['weight'] for i in items)
    used = [i for i in items if i[part]['votes'] and i[part]['weight']]
    weight = sum(i[part]['weight'] for i in used)
    if not weight:
        return None, 0.0 if configured else None
    totals = {c: sum(i[part]['weight'] * i[part]['votes'][c] for i in used) / weight * 100 for c in classes}
    return totals, weight / configured if configured else None


def assess(index, horizon, items, *, cutoff, session_date, reference, sigma, outcome_vol, target, mode='LIVE', inputs=None, blockers=()):
    """Combine evidence into labels. Scores are evidence shares, not probabilities."""
    dscore, dcov = score(items, 'direction', DIRECTIONS, horizon)
    vscore, vcov = score(items, 'volatility', VOL_TRENDS, horizon)
    available = {i['key'] for i in items if i['status'] == 'AVAILABLE'}
    reasons = list(blockers)
    if dcov is None or dcov < RULES['min_coverage']:
        reasons.append('DIRECTION_EVIDENCE_COVERAGE_BELOW_%d_PCT' % int(100 * RULES['min_coverage']))
    if not set(CORE_PRICE[horizon]) <= available:
        reasons.append('CORE_PRICE_EVIDENCE_MISSING')
    if sigma is None:
        reasons.append('TRAILING_VOLATILITY_UNAVAILABLE')
    if target is None:
        reasons.append('TARGET_WINDOW_UNVERIFIED')
    direction, conviction = INSUFFICIENT, None
    if not reasons:
        ranked = sorted(DIRECTIONS, key=lambda c: (-dscore[c], DIRECTIONS.index(c)))
        direction = ranked[0]
        margin = dscore[ranked[0]] - dscore[ranked[1]]
        lo, hi = RULES['conviction_margin']
        conviction = 'LOW' if margin < lo else 'MODERATE' if margin < hi else 'HIGH'
    trend = INSUFFICIENT
    if vscore and vcov is not None and vcov >= RULES['min_coverage'] and sigma is not None:
        trend = sorted(VOL_TRENDS, key=lambda c: (-vscore[c], VOL_TRENDS.index(c)))[0]
    pcts = [i['level_percentile'] for i in items if i['status'] == 'AVAILABLE' and i.get('level_percentile') is not None]
    level_pct = sum(pcts) / len(pcts) if pcts else None
    level = level_from_percentile(level_pct) if sigma is not None and level_pct is not None else INSUFFICIENT
    lead = direction if direction != INSUFFICIENT else None

    def side(i):
        v = i['direction']['votes']
        if not v or not lead:
            return None
        best = max(DIRECTIONS, key=lambda c: v[c])
        if v[best] - sorted(v.values())[-2] < 0.05:
            return 'NEUTRAL'
        return 'SUPPORTING' if best == lead else 'CONFLICTING'
    for i in items:
        i['role'] = side(i)
        if i['direction']['votes'] and dscore:
            i['direction']['contribution'] = {c: r6(i['direction']['weight'] * i['direction']['votes'][c] / max(1e-12, sum(j['direction']['weight'] for j in items if j['direction']['votes']))) for c in DIRECTIONS}
    rels = [i['reliability'] for i in items if i['status'] == 'AVAILABLE' and (i['direction']['weight'] or i['volatility']['weight'])]
    if direction == INSUFFICIENT:
        reliability = 'INSUFFICIENT'
    elif dcov >= 0.8 and 'STALE' not in rels:
        reliability = 'HIGH'
    elif dcov >= 0.65:
        reliability = 'MEDIUM'
    else:
        reliability = 'LOW'
    h = HORIZON_SPEC[horizon]
    theta = RULES['sideways_band_sigma'] * sigma * math.sqrt(h['sessions_equivalent']) if sigma is not None else None
    record = dict(index=index, horizon=horizon, horizon_label=h['label'], mode=mode, rule_version=RULE_VERSION, rules_digest=RULES_DIGEST,
                  engine_version=ENGINE_VERSION, assessed_at=cutoff.astimezone(UTC).isoformat(), session_date=session_date,
                  direction=direction, conviction=conviction, insufficient_reasons=sorted(set(reasons)),
                  scores={c: r6(v) for c, v in dscore.items()} if dscore else None, direction_coverage=r6(dcov),
                  volatility_level=level, volatility_level_percentile=r6(level_pct), volatility_trend=trend,
                  volatility_trend_scores={c: r6(v) for c, v in vscore.items()} if vscore else None, volatility_coverage=r6(vcov),
                  expected_daily_vol=r6(sigma), reliability=reliability,
                  reference=reference, target=target,
                  outcome_rule=dict(direction_threshold_log_return=r6(theta), sideways_band_sigma=RULES['sideways_band_sigma'],
                                    sigma_daily=r6(sigma), vol_measure=(outcome_vol or {}).get('measure'),
                                    vol_level_edges_annualized=[r6(e) for e in outcome_vol['edges']] if outcome_vol else None,
                                    vol_trend_baseline_daily=r6(outcome_vol['baseline']) if outcome_vol else None,
                                    vol_reference_samples=(outcome_vol or {}).get('samples'),
                                    vol_trend_ratio=RULES['vol_trend_outcome_ratio'], sessions_equivalent=r6(h['sessions_equivalent'])),
                  evidence=items, inputs=inputs or {},
                  probability_note='Evidence scores are shares of the available evidence weight (0–100). They are not probabilities and have not been calibrated.')
    record['inputs_digest'] = digest(record)
    return record


def digest(record):
    """Digest of everything except timestamps of the assessment itself (used to skip identical repeats)."""
    keep = {k: v for k, v in record.items() if k not in ('assessed_at', 'inputs_digest', 'id')}
    keep['inputs'] = {k: v for k, v in (record.get('inputs') or {}).items() if k not in ('computed_at',)}
    return hashlib.sha256(json.dumps(keep, sort_keys=True, default=str).encode()).hexdigest()


# ---------------------------------------------------------------- outcomes

def classify_direction(r, theta):
    if r is None or theta is None:
        return None
    return 'BULLISH' if r > theta else 'BEARISH' if r < -theta else 'SIDEWAYS'


def classify_trend(realized, sigma):
    if realized is None or not sigma:
        return None
    lo, hi = RULES['vol_trend_outcome_ratio']
    ratio = realized / sigma
    return 'EXPANDING' if ratio > hi else 'CONTRACTING' if ratio < lo else 'STABLE'


def score_outcome(assessment, realized_return, realized_daily_vol, checkpoint_return=None, details=None):
    rule = assessment['outcome_rule']
    theta, sigma = rule.get('direction_threshold_log_return'), rule.get('vol_trend_baseline_daily')
    edges = rule.get('vol_level_edges_annualized')
    realized_dir = classify_direction(realized_return, theta)
    level = band(realized_daily_vol * math.sqrt(ANNUAL), edges) if realized_daily_vol is not None and edges else None
    trend = classify_trend(realized_daily_vol, sigma)
    called = assessment['direction'] not in (INSUFFICIENT, None)
    return dict(status='RESOLVED', realized_return=r6(realized_return), checkpoint_return=r6(checkpoint_return),
                realized_direction=realized_dir, realized_vol_daily=r6(realized_daily_vol),
                realized_vol_annualized=r6(realized_daily_vol * math.sqrt(ANNUAL)) if realized_daily_vol is not None else None,
                realized_vol_level=level, realized_vol_trend=trend,
                direction_hit=(assessment['direction'] == realized_dir) if called and realized_dir else None,
                vol_level_hit=(assessment['volatility_level'] == level) if level and assessment['volatility_level'] in VOL_LEVELS else None,
                vol_trend_hit=(assessment['volatility_trend'] == trend) if trend and assessment['volatility_trend'] in VOL_TRENDS else None,
                details=details or {})


def daily_outcome(h, index, assessment):
    """Close-to-close outcome for a daily horizon; UNAVAILABLE (with reasons) when any needed close is missing."""
    ref, sessions = assessment['target']['reference_session'], assessment['target']['sessions']
    s = h.series[index]
    need = [ref] + sessions
    if any(d not in h.pos for d in need):
        return None   # not yet in history: pending
    closes = {d: s['close'][h.pos[d]] for d in need}
    missing_days = [d for d, c in closes.items() if c is None]
    if missing_days:
        return dict(status='UNAVAILABLE', reasons=['CLOSE_MISSING'], details=dict(missing_sessions=missing_days))
    end = sessions[-1]
    r = math.log(closes[end] / closes[ref])
    chk = None
    if assessment['horizon'] == MULTI_SESSION:
        chk = math.log(closes[sessions[HORIZON_SPEC[MULTI_SESSION]['checkpoint_sessions'] - 1]] / closes[ref])
    var = [s['var'][h.pos[d]] for d in sessions]
    kinds = [s['kind'][h.pos[d]] for d in sessions]
    vol = math.sqrt(sum(var) / len(var)) if None not in var else None
    bars = {d: h.bars[index].get(d) or {} for d in need}
    return score_outcome(assessment, r, vol, chk, details=dict(reference_close=closes[ref], end_close=closes[end],
                         closes={d: closes[d] for d in need}, variance_basis=kinds,
                         sources=sorted({b.get('price_source') or b.get('source') or '' for b in bars.values()})))


def intraday_outcome(assessment, path, now):
    """Outcome from one-minute index prices: end and checkpoint must each have a valid minute within 2 minutes."""
    t = assessment['target']
    end, chk = datetime.fromisoformat(t['end']), datetime.fromisoformat(t['checkpoint'])
    if now < end + timedelta(minutes=3):
        return None
    ref = assessment['reference']['price']

    def at(target):
        c = [(m, v) for m, v in path if m <= target]
        return c[-1] if c and target - c[-1][0] <= timedelta(minutes=2) else None
    e, c = at(end), at(chk)
    if e is None:
        return dict(status='UNAVAILABLE', reasons=['END_MINUTE_MISSING'], details=dict(end=t['end']))
    start = datetime.fromisoformat(assessment['assessed_at'])
    window = [(m, v) for m, v in path if start <= m <= end]
    rets = [math.log(b[1] / a[1]) for a, b in zip(window, window[1:]) if b[0] - a[0] == timedelta(minutes=1)]
    expected = HORIZON_SPEC[INTRADAY]['minutes']
    vol = math.sqrt(sum(r * r for r in rets) / (len(rets) / SESSION_MINUTES)) if len(rets) >= 0.8 * expected else None
    return score_outcome(assessment, math.log(e[1] / ref), vol, math.log(c[1] / ref) if c else None,
                         details=dict(end_minute=e[0].isoformat(), end_price=e[1], checkpoint_minute=c[0].isoformat() if c else None,
                                      minute_returns=len(rets), expected_minutes=expected, vol_reason=None if vol is not None else 'MINUTE_COVERAGE_BELOW_80_PCT'))
