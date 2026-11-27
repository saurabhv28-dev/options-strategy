"""M4 live regime service: schedules assessments, persists the learning dataset and resolves actual outcomes.

Reuses M2 and M3 without a second broker connection:
- the single M2 MarketService quote cache and its one-minute snapshots (live_quote_snapshots) for the index path and OI;
- the M2 extension hook to add front-expiry ATM +/- 10 strikes to the existing KiteTicker subscription (for PCR);
- the M3 PremiumEngine overview for ATM straddle levels, historical ranks and intraday premium lookbacks.
Assessments run on M4's own worker thread so daily horizons keep updating without a Kite login. Errors are reported
as M4_* codes and never reach the collector. The service only reads market data and writes its own tables.
"""
import math
import threading
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

import sqlalchemy as sa

from backend.market_calendar import IST
from backend.regime_engine import (ANNUAL, ENGINE_VERSION, OUTCOME_VERSION, HORIZON_SPEC, HORIZONS, INDICES, INSUFFICIENT, INTRADAY, MULTI_SESSION, NEXT_SESSION,
                                   RULE_VERSION, RULES, RULES_DIGEST, SESSION_MINUTES, assess, calendar_events, daily_evidence, daily_features,
                                   daily_outcome, daily_targets, intraday_evidence, intraday_outcome, oi_features, premium_features, trailing)
from backend.regime_history import DATA, ArtifactError, build_history, load_artifact, trading_calendar, validated_pairs
from backend.regime_storage import assessments, outcomes, runs, session_bars

UTC = timezone.utc
WINDOW = 10
INTRADAY_EVERY_MINUTES = 5
DAILY_EVERY_MINUTES = 30


def iso(v):
    return v.isoformat() if v else None


def as_utc(v):
    if v is None:
        return None
    if isinstance(v, str):
        v = datetime.fromisoformat(v)
    return v.replace(tzinfo=UTC) if v.tzinfo is None else v.astimezone(UTC)


def num(v):
    return None if v is None else float(v)


def db_assessment(a, run_id, now=None):
    t = a.get('target') or {}
    s = a.get('scores') or {}
    return dict(id=a['id'], mode=a['mode'], run_id=run_id, index_symbol=a['index'], horizon=a['horizon'], assessed_at=as_utc(a['assessed_at']),
                session_date=date.fromisoformat(a['session_date']), target_start=str(t.get('start')) if t else None, target_end=str(t.get('end')) if t else None,
                rule_version=a['rule_version'], rules_digest=a['rules_digest'], engine_version=a['engine_version'], direction=a['direction'],
                conviction=a['conviction'], bullish_score=s.get('BULLISH'), sideways_score=s.get('SIDEWAYS'), bearish_score=s.get('BEARISH'),
                direction_coverage=a.get('direction_coverage'), volatility_level=a['volatility_level'], volatility_trend=a['volatility_trend'],
                reliability=a['reliability'], reference_price=(a.get('reference') or {}).get('price'), record=a, inputs_digest=a['inputs_digest'],
                created_at=now or datetime.now(UTC))


def db_outcome(assessment_id, o, now=None):
    return dict(assessment_id=assessment_id, status=o['status'], resolved_at=now or datetime.now(UTC), realized_return=o.get('realized_return'),
                realized_direction=o.get('realized_direction'), realized_vol_annualized=o.get('realized_vol_annualized'),
                realized_vol_level=o.get('realized_vol_level'), realized_vol_trend=o.get('realized_vol_trend'), direction_hit=o.get('direction_hit'),
                vol_level_hit=o.get('vol_level_hit'), vol_trend_hit=o.get('vol_trend_hit'), record=o, outcome_version=OUTCOME_VERSION)


def floor_minutes(t, minutes):
    t = t.astimezone(UTC).replace(second=0, microsecond=0)
    return t - timedelta(minutes=t.minute % minutes)


class RegimeService:
    def __init__(self, market, premium, db=None, clock=None, artifact_dir=DATA, interval=5.0, validate_on_start=True):
        self.market, self.premium, self.db = market, premium, db
        self.clock = clock or market.clock
        self.interval, self.validate_on_start = interval, validate_on_start
        self.lock = threading.RLock()
        try:
            self.manifest, self.rows = load_artifact(artifact_dir)
            self.artifact_error = None
        except (ArtifactError, OSError, ValueError) as exc:
            self.manifest, self.rows, self.artifact_error = None, [], str(exc)
        self.cal = trading_calendar(market.calendar, self.rows)
        self.latest = {}
        self.last_persisted = {}
        self.last_daily_check = {}
        self.bars_cache, self.bars_version, self._hist = None, 0, {}
        self.snaps = {}
        self.bar_written = {}
        self.validation = dict(status='NOT_STARTED')
        self.error_code = self.storage_error = None
        self.last_cycle_at = self.last_resolve_at = None
        self.conflicts = []
        self.stop_event = threading.Event()
        self.worker = None
        self._validation_thread = None
        self.counters = defaultdict(int)

    # ------------------------------------------------------------ wiring
    def attach(self):
        self.market.extensions['regimes'] = self
        return self

    def cycle(self):
        """M2 collector hook: intentionally empty. M4 work runs on its own thread."""

    def start(self):
        if self.worker and self.worker.is_alive():
            return
        self.stop_event.clear()
        self.worker = threading.Thread(target=self.run, name='m4-regimes', daemon=True)
        self.worker.start()

    def stop(self):
        self.stop_event.set()
        if self.worker:
            self.worker.join(timeout=10)

    def run(self):
        if self.validate_on_start:
            self.start_validation()
        self.tick()
        while not self.stop_event.wait(self.interval):
            self.tick()

    def tick(self):
        try:
            now = self.clock()
            self.last_cycle_at = iso(now)
            self.capture_bars(now)
            self.assess_due(now)
            if not self.last_resolve_at or (now - as_utc(self.last_resolve_at)).total_seconds() >= 60:
                self.resolve(now)
                self.last_resolve_at = iso(now)
            self.error_code = None
        except sa.exc.SQLAlchemyError:
            self.storage_error = 'M4_STORAGE_UNAVAILABLE'
        except Exception as exc:     # surfaced as a code; streaming and M3 are unaffected
            self.error_code = 'M4_' + type(exc).__name__.upper()

    # ------------------------------------------------------------ front-expiry OI window (M2 subscription hook)
    def front(self, index):
        """Nearest listed expiry strictly after today (call with market.lock held)."""
        tracked = self.premium.tracked(index)
        return next((e for e in tracked if 'NEAREST_AFTER_TODAY' in e['roles']), None)

    def window(self, index):
        """(front info, [(strike, {CE: token, PE: token})], atm) for ATM +/- 10 listed strikes (market.lock held)."""
        m = self.market
        info = self.front(index)
        spot_q = m.quotes.get(m.spots.get(index))
        if not info or not spot_q:
            return info, [], None
        strikes = self.premium.strike_map(index, info['expiry'])
        ordered = sorted(strikes)
        if not ordered:
            return info, [], None
        atm = min(ordered, key=lambda s: (abs(s - spot_q['ltp']), s))
        n = ordered.index(atm)
        return info, [(s, strikes[s]) for s in ordered[max(0, n - WINDOW):n + WINDOW + 1]], atm

    def desired_tokens(self):
        tokens = set()
        for index in INDICES:
            _, rows, _ = self.window(index)
            for _, legs in rows:
                tokens.update(legs.values())
        return tokens

    def live_window_oi(self, index):
        """Current window OI from the live cache; incomplete unless every leg has an OI value received this session.

        OI is published periodically, so a quiet contract's last OI stays current even when its price quote is
        older than the 10 s price-freshness limit. Each value must still come from today's session (exchange time
        today); the oldest value's time is reported as `oldest`.
        """
        m = self.market
        with m.lock:
            if not m.authenticated or m.stream_status != 'CONNECTED':
                return dict(status='FEED_NOT_CONNECTED')
            info, rows, atm = self.window(index)
            if not rows:
                return None
            today = m.clock().astimezone(IST).date()
            ce = pe = 0.0
            stamps, per_token = [], {}
            for _, legs in rows:
                for side, token in legs.items():
                    q = m.quotes.get(token)
                    ts = as_utc(q.get('exchange_ts')) if q else None
                    if not q or q.get('oi') is None or ts is None or ts.astimezone(IST).date() != today:
                        return dict(status='WINDOW_OI_INCOMPLETE', front_expiry=info['expiry'])
                    per_token[token] = (side, float(q['oi']))
                    if side == 'CE':
                        ce += float(q['oi'])
                    else:
                        pe += float(q['oi'])
                    stamps.append(ts)
        return dict(status='OK', front_expiry=info['expiry'], window_strikes=len(rows), atm_strike=atm, window_ce_oi=ce, window_pe_oi=pe,
                    pcr=pe / ce if ce else None, as_of=iso(max(stamps)), oldest=iso(min(stamps)), per_token=per_token, trading_dte=info.get('trading_dte'))

    # ------------------------------------------------------------ M2 minute snapshots
    def snapshots(self, session_date):
        """[(minute_utc, observed {token: quote}, derived {index: snapshot})] for one session, loaded incrementally."""
        if self.db is None:
            return []
        from backend.live_storage import snapshots as snap_table
        b = self.cal.bounds(str(session_date))
        if not b:
            return []
        start, end = b[0] - timedelta(minutes=30), b[1] + timedelta(minutes=30)
        cache = self.snaps.setdefault(str(session_date), dict(rows=[], until=None))
        q = sa.select(snap_table.c.observed_at, snap_table.c.observed, snap_table.c.derived).where(
            snap_table.c.observed_at >= (cache['until'] + timedelta(seconds=1) if cache['until'] else start), snap_table.c.observed_at <= end).order_by(snap_table.c.observed_at)
        with self.db.connect() as con:
            fresh = con.execute(q).all()
        for row in fresh:
            minute = as_utc(row.observed_at)
            observed = {int(x['instrument_token']): x for x in (row.observed or []) if x.get('instrument_token') is not None}
            derived = {x.get('index'): x for x in (row.derived or [])}
            cache['rows'].append((minute, observed, derived))
            cache['until'] = minute
        if len(self.snaps) > 6:
            for key in sorted(self.snaps)[:-6]:
                self.snaps.pop(key, None)
        return cache['rows']

    def spot_path(self, index, session_date, upto=None):
        """Valid one-minute index prices: the M2 snapshot marked the index LIVE inside the session."""
        b = self.cal.bounds(str(session_date))
        if not b:
            return []
        out = []
        for minute, _, derived in self.snapshots(session_date):
            d = derived.get(index) or {}
            if d.get('data_status') != 'LIVE' or not d.get('spot') or not (b[0] <= minute <= b[1]):
                continue
            if upto and minute > upto:
                break
            out.append((minute, float(d['spot'])))
        return out

    def snapshot_oi(self, session_date, tokens, first=True, upto=None):
        """Per-token OI from the first (or last) snapshot of a session that contains every requested token."""
        rows = self.snapshots(session_date)
        b = self.cal.bounds(str(session_date))
        if not b:
            return None, None
        seq = rows if first else list(reversed(rows))
        for minute, observed, _ in seq:
            if not (b[0] <= minute <= b[1] + timedelta(minutes=1)) or (upto and minute > upto):
                continue
            if all(t in observed and observed[t].get('oi') is not None for t in tokens):
                return minute, {t: float(observed[t]['oi']) for t in tokens}
        return None, None

    # ------------------------------------------------------------ session bars (live capture)
    def bars(self):
        if self.db is None:
            return []
        if self.bars_cache is None:
            with self.db.connect() as con:
                self.bars_cache = [dict(r) for r in con.execute(sa.select(session_bars)).mappings()]
        return self.bars_cache

    def upsert_bar(self, index, session_date, values, details):
        if self.db is None:
            return
        now = self.clock()
        key = dict(index_symbol=index, session_date=date.fromisoformat(session_date))
        with self.db.begin() as con:
            current = con.execute(sa.select(session_bars).where(session_bars.c.index_symbol == index, session_bars.c.session_date == key['session_date'])).mappings().first()
            if current:
                merged = dict(current['details'] or {})
                merged.update(details)
                changes = {k: v for k, v in values.items() if v is not None}
                if current['close_status'] == 'OFFICIAL' and values.get('close_status') == 'PROVISIONAL':
                    changes.pop('close', None)
                    changes.pop('close_status', None)
                    changes.pop('price_source', None)
                if not changes:
                    return
                con.execute(session_bars.update().where(session_bars.c.index_symbol == index, session_bars.c.session_date == key['session_date']).values(
                    updated_at=now, details=merged, **changes))
            else:
                con.execute(session_bars.insert().values(updated_at=now, details=details, **key, **values))
        self.bars_cache = None
        self.bars_version += 1

    def verified_close(self, index, session_date):
        return next((r['close'] for r in self.rows if r['index_symbol'] == index and r['trade_date'] == session_date and r.get('close')), None)

    def capture_bars(self, now):
        """Previous official close and today's provisional bar/OI from the live feed (trading days only)."""
        m = self.market
        state, today = self.cal.session_of(now)
        if not m.authenticated or not self.cal.is_open(today) or state == 'UNVERIFIED':
            return
        prev = self.cal.prev_open(today)
        for index in INDICES:
            with m.lock:
                q = m.quotes.get(m.spots.get(index))
                q = dict(q) if q else None
                status = m.quote_status(q) if q else None
            if not q:
                continue
            ts = as_utc(q.get('exchange_ts'))
            if prev and q.get('close') and self.bar_written.get((index, prev, 'official')) != q['close']:
                verified = self.verified_close(index, prev)
                details = dict(previous_close_observed_at=iso(now), previous_close_value=q['close'])
                if verified is not None and float(verified) != float(q['close']):
                    details['verified_history_conflict'] = dict(verified=verified, kite=q['close'])
                    self.conflicts.append(dict(index=index, session=prev, verified=verified, kite=q['close']))
                self.upsert_bar(index, prev, dict(close=q['close'], close_status='OFFICIAL', price_source='KITE_PREVIOUS_CLOSE'), details)
                self.bar_written[(index, prev, 'official')] = q['close']
            b = self.cal.bounds(today)
            if not b or now < b[0] or not ts or ts.astimezone(IST).date() != date.fromisoformat(today) or ts < b[0]:
                continue
            slot = floor_minutes(now, 5) if now < b[1] else 'after-close'
            if self.bar_written.get((index, today, 'provisional')) == slot:
                continue
            values = dict(open=q.get('open'), high=q.get('high'), low=q.get('low'), close=q['ltp'], close_status='PROVISIONAL',
                          price_source='KITE_SESSION_LAST')
            details = dict(last_price_exchange_ts=q.get('exchange_ts'), last_price_status=status,
                           ohlc_source='KITE_DAY_OHLC' if q.get('high') else None)
            oi = self.live_window_oi(index)
            if oi and oi.get('status') == 'OK':
                values.update(front_expiry=date.fromisoformat(oi['front_expiry']), window_strikes=oi['window_strikes'], window_ce_oi=oi['window_ce_oi'],
                              window_pe_oi=oi['window_pe_oi'], oi_observed_at=as_utc(oi['as_of']))
                details.update(window_atm_strike=oi['atm_strike'], window_oi_oldest=oi['oldest'])
            elif oi:
                details.update(window_oi_status=oi.get('status'))
            self.upsert_bar(index, today, values, details)
            self.bar_written[(index, today, 'provisional')] = slot

    # ------------------------------------------------------------ histories
    def history(self, official_only=False):
        key = (self.bars_version, official_only, str(self.clock().astimezone(IST).date()))
        cached = self._hist.get(official_only)
        if cached and cached[0] == key:
            return cached[1]
        h, conflicts = build_history(self.market.calendar, self.rows, self.bars(), official_only=official_only)
        self._hist[official_only] = (key, h)
        return h

    def pairs(self):
        return validated_pairs(self.premium.history.current())

    # ------------------------------------------------------------ live inputs from M3
    def premium_live(self, index, now, path):
        """Front-expiry ATM straddle from M3: live (or last recorded today), 1Y rank, 60-minute lookback."""
        try:
            over = self.premium.overview(index)
        except Exception:
            return dict(status='M3_UNAVAILABLE'), dict(reason='M3_UNAVAILABLE')
        front = next((e for e in over['expiries'] if 'NEAREST_AFTER_TODAY' in e['roles']), None)
        if not front:
            return dict(status='NO_FRONT_EXPIRY'), dict(reason='NO_FRONT_EXPIRY')
        left = self.cal.trading_minutes_left(now)
        cmp_ = front['comparison']
        obs, observed_at = None, None
        if front['rolling']['status'] == 'VALID':
            obs, observed_at = front['rolling'].get('straddle_pct_spot'), front['rolling'].get('sampled_at')
        elif (front['last_valid'] or {}).get('rolling'):
            lv = front['last_valid']['rolling']
            obs, observed_at = lv.get('straddle_pct_spot'), lv.get('minute')
        cell = next((c for c in cmp_.get('cells', []) if c['window'] == '1Y' and c['family'] == 'all_nearest' and c['metric'] == 'straddle_pct_spot'), None)
        daily = dict(status='OK' if obs is not None and front.get('comparability') == 'COMPARABLE' else
                     (front.get('comparability') if front.get('comparability') != 'COMPARABLE' else 'NO_VALID_PREMIUM_OBSERVATION'),
                     straddle_pct_spot=obs, dte=front.get('trading_dte'), time_to_expiry_sessions=(front.get('trading_dte') or 0) + left / SESSION_MINUTES,
                     percentile_rank=cell.get('percentile_rank') if cell else None, samples=cell.get('n_valid') if cell else None,
                     source='M3_PREMIUM_ENGINE', as_of=observed_at, comparison_source=cmp_.get('source'))
        look = next((l for l in (front['intraday']['rolling'].get('lookbacks') or []) if l['minutes'] == 60), None)
        intraday = dict(reason='NO_60_MINUTE_PREMIUM_LOOKBACK', expiry=front['expiry'], dte=front.get('trading_dte'))
        if look and look['status'] == 'OK' and (look['changes'].get('straddle_pct_spot') or {}).get('change_pct') is not None:
            ch = look['changes']['straddle_pct_spot']
            a, b = as_utc(ch['from_minute']), as_utc(ch['to_minute'])
            pa = next((v for t, v in reversed(path) if t <= a), None)
            pb = next((v for t, v in reversed(path) if t <= b), None)
            intraday.update(change_pct=ch['change_pct'], as_of=ch['to_minute'], reason=None,
                            spot_change_pct=100 * (pb / pa - 1) if pa and pb else None)
        if cell and cell.get('percentile_rank') is not None:
            intraday['percentile'] = cell['percentile_rank']
        return daily, intraday

    # ------------------------------------------------------------ assessments
    def daily_assessment(self, index, horizon, now):
        h = self.history()
        state, today = self.cal.session_of(now)
        m = self.market
        live_ok = m.authenticated and m.stream_status == 'CONNECTED'
        provisional, in_session, day = None, False, None
        with m.lock:
            q = m.quotes.get(m.spots.get(index))
            q = dict(q) if q else None
            qstatus = m.quote_status(q) if q else None
        blockers = []
        if state == 'OPEN' and self.cal.is_open(today):
            day, in_session = today, True
            if live_ok and q and qstatus == 'LIVE':
                provisional = dict(open=q.get('open'), high=q.get('high'), low=q.get('low'), close=q['ltp'], source='KITE_LIVE', as_of=q.get('exchange_ts'))
            else:
                blockers.append('NO_LIVE_INDEX_PRICE_DURING_SESSION')
        elif state == 'CLOSED' and self.cal.is_open(today) and self.cal.bounds(today) and now >= self.cal.bounds(today)[1]:
            bar = (h.bars[index].get(today) or {})
            if bar.get('close'):
                day = today            # provisional close from the live feed (official close arrives next session)
            else:
                day = h.last_close_session(index, self.cal.prev_open(today))
        else:
            ref = today if (state == 'PRE_OPEN' or not self.cal.is_open(today)) else today
            day = h.last_close_session(index, self.cal.prev_open(ref) if self.cal.is_open(ref) else ref) if ref in h.pos else h.last_close_session(index)
        if day is None or day not in h.pos:
            day = h.last_close_session(index)
        if in_session and provisional is None:
            f = dict(status='NO_LIVE_INDEX_PRICE_DURING_SESSION')   # today's move is unknown: no stale stand-in
        else:
            f = daily_features(h, index, day, provisional, in_session) if day else dict(status='NO_HISTORY')
        live_oi = None
        if day == today and self.cal.is_open(today):
            w = self.live_window_oi(index) if live_ok else None
            if w and w.get('status') == 'OK':
                prev = self.cal.prev_open(today)
                pb = h.bars[index].get(prev) or {}
                live_oi = dict(window_ce_oi=w['window_ce_oi'], window_pe_oi=w['window_pe_oi'], front_expiry=w['front_expiry'], window_strikes=w['window_strikes'],
                               oi_source='KITE_LIVE_OI', prev_front_expiry=pb.get('front_expiry'),
                               prev_pcr=float(pb['window_pe_oi']) / float(pb['window_ce_oi']) if pb.get('window_ce_oi') and pb.get('window_pe_oi') and float(pb['window_ce_oi']) else None)
                minute, prev_oi = self.snapshot_oi(prev, list(w['per_token']), first=False) if prev else (None, None)
                if prev_oi:
                    d_ce = sum(w['per_token'][t][1] - prev_oi[t] for t in prev_oi if w['per_token'][t][0] == 'CE')
                    d_pe = sum(w['per_token'][t][1] - prev_oi[t] for t in prev_oi if w['per_token'][t][0] == 'PE')
                    live_oi.update(window_ce_oi_change=d_ce, window_pe_oi_change=d_pe)
            elif in_session:
                live_oi = None
        oi = oi_features(h, index, day, live=live_oi) if day else dict(status='NO_HISTORY')
        if live_oi and 'window_ce_oi_change' not in live_oi:
            oi['flow_reason'] = 'NO_PREVIOUS_SESSION_OI_FOR_WINDOW_CONTRACTS'
            oi.pop('net_put_share', None)
        prem = None
        if index == 'NIFTY':
            if day == today and self.cal.is_open(today):
                prem, _ = self.premium_live(index, now, [])
                prem = premium_features([], day, live=prem)
            else:
                prem = premium_features(self.pairs(), day) if day else None
        targets = daily_targets(self.cal, now, horizon)
        front = oi.get('front_expiry') or (h.bars[index].get(day) or {}).get('front_expiry')
        events = calendar_events(self.cal, index, horizon, day, targets, front, f, day) if targets and day else []
        items = daily_evidence(index, horizon, f, oi, prem, events, as_of=iso(now) if provisional else day, provisional=bool(provisional))
        target = dict(reference_session=targets[0], sessions=targets[1], start=targets[1][0], end=targets[1][-1]) if targets else None
        ref_price = f.get('close') if (target and day == target['reference_session'] and not in_session) else None
        if self.artifact_error:
            blockers.append(self.artifact_error)
        return assess(index, horizon, items, cutoff=now, session_date=today, mode='LIVE', blockers=blockers,
                      reference=dict(session=target['reference_session'] if target else None, price=ref_price,
                                     basis='OFFICIAL_CLOSE_OF_REFERENCE_SESSION', note=None if ref_price else 'Reference close not yet official at the cutoff'),
                      sigma=f.get('sigma'), outcome_vol=(f.get('outcome_vol') or {}).get(horizon), target=target,
                      inputs=dict(feature_session=day, provisional_live_bar=bool(provisional), in_session=in_session, market_state=state,
                                  feed=dict(authenticated=m.authenticated, stream=m.stream_status, spot_status=qstatus),
                                  history_artifact=(self.manifest or {}).get('sha256'), computed_at=iso(now)))

    def intraday_context(self, index, now):
        m = self.market
        h = self.history()
        state, today = self.cal.session_of(now)
        with m.lock:
            q = m.quotes.get(m.spots.get(index))
            q = dict(q) if q else None
            qstatus = m.quote_status(q) if q else None
        path = self.spot_path(index, today, upto=now)
        spot = q['ltp'] if q and qstatus == 'LIVE' else None
        if spot is not None:
            path = [p for p in path if p[0] < now.replace(second=0, microsecond=0)] + [(now, float(spot))]
        prev = self.cal.prev_open(today)
        prev_close = q.get('close') if q and q.get('close') else (h.series[index]['close'][h.pos[prev]] if prev in h.pos else None)
        fp = daily_features(h, index, prev) if prev in h.pos else {}
        rv_hist = []
        if prev in h.pos:
            rv_hist = [v * math.sqrt(ANNUAL) for v in trailing(h.series[index]['rv20'], h.pos[prev], RULES['percentile_lookback_sessions'])]
        hi, lo, src = (q.get('high'), q.get('low'), 'KITE_DAY_OHLC') if q and q.get('high') else (None, None, None)
        if hi is None and path:
            hi, lo, src = max(v for _, v in path), min(v for _, v in path), 'M2_MINUTE_PATH'
        _, prem_intraday = self.premium_live(index, now, path)
        oi = dict(reason='NO_SESSION_START_OI')
        w = self.live_window_oi(index)
        if w and w.get('status') == 'OK':
            minute, start_oi = self.snapshot_oi(today, list(w['per_token']), first=True, upto=now)
            if start_oi:
                ce0 = sum(v for t, v in start_oi.items() if w['per_token'][t][0] == 'CE')
                pe0 = sum(v for t, v in start_oi.items() if w['per_token'][t][0] == 'PE')
                dce, dpe = w['window_ce_oi'] - ce0, w['window_pe_oi'] - pe0
                oi = dict(net_put_share=(dpe - dce) / (w['window_ce_oi'] + w['window_pe_oi']), pcr=w['pcr'], pcr_change=w['pcr'] - (pe0 / ce0 if ce0 else w['pcr']),
                          since=iso(minute), as_of=w['as_of'], front_expiry=w['front_expiry'], window_strikes=w['window_strikes'])
            else:
                oi = dict(reason='WINDOW_CONTRACTS_NOT_IN_SESSION_START_SNAPSHOT', pcr=w['pcr'])
        elif w:
            oi = dict(reason=w['status'])
        gap_z = math.log(float(q['open']) / prev_close) / fp['sigma'] if q and q.get('open') and prev_close and fp.get('sigma') else None
        return dict(now=now, spot=spot, spot_status=qstatus, path=path, prev_close=prev_close, day_high=hi, day_low=lo, ohlc_source=src,
                    sigma=fp.get('sigma'), rv_percentile=fp.get('rv_percentile'), vol_edges=fp.get('vol_edges'), rv_history=rv_hist, rv_ratio=fp.get('rv_ratio'),
                    outcome_vol=(fp.get('outcome_vol') or {}).get(INTRADAY),
                    daily_z20=fp.get('z20'), history_session=prev, history_source=fp.get('price_source'), premium=prem_intraday, oi=oi,
                    minutes_left=self.cal.trading_minutes_left(now), gap_z=gap_z, state=state, today=today)

    def intraday_assessment(self, index, now, ctx=None):
        ctx = ctx or self.intraday_context(index, now)
        items = intraday_evidence(ctx)
        end = self.cal.add_trading_minutes(now, HORIZON_SPEC[INTRADAY]['minutes'])
        chk = self.cal.add_trading_minutes(now, HORIZON_SPEC[INTRADAY]['checkpoint_minutes'])
        target = dict(start=iso(now), end=iso(end), checkpoint=iso(chk)) if end and chk else None
        blockers = []
        if ctx['state'] != 'OPEN':
            blockers.append('MARKET_NOT_OPEN')
        if ctx.get('spot') is None:
            blockers.append('LIVE_SPOT_NOT_LIVE')
        return assess(index, INTRADAY, items, cutoff=now, session_date=ctx['today'], mode='LIVE', blockers=blockers,
                      reference=dict(price=ctx.get('spot'), time=iso(now), source='KITE_LIVE', basis='LIVE_INDEX_LTP'),
                      sigma=ctx.get('sigma'), outcome_vol=ctx.get('outcome_vol'), target=target,
                      inputs=dict(minute_path_points=len(ctx['path']), path_first=iso(ctx['path'][0][0]) if ctx['path'] else None,
                                  prev_close=ctx.get('prev_close'), ohlc_source=ctx.get('ohlc_source'), market_state=ctx['state'],
                                  history_session=ctx.get('history_session'), computed_at=iso(now)))

    def persist(self, record):
        record['id'] = str(uuid4())
        if self.db is not None:
            with self.db.begin() as con:
                con.execute(assessments.insert().values(**db_assessment(record, 'LIVE', self.clock())))
            self.counters['persisted'] += 1
        with self.lock:
            self.latest[(record['index'], record['horizon'])] = record
            self.last_persisted[(record['index'], record['horizon'])] = record['inputs_digest']

    def assess_due(self, now):
        state, today = self.cal.session_of(now)
        for index in INDICES:
            if state == 'OPEN' and self.market.authenticated:
                slot = floor_minutes(now, INTRADAY_EVERY_MINUTES)
                if self.last_daily_check.get((index, INTRADAY)) != slot:
                    self.last_daily_check[(index, INTRADAY)] = slot
                    self.persist(self.intraday_assessment(index, now))
            for horizon in (NEXT_SESSION, MULTI_SESSION):
                key = (index, horizon)
                if state == 'OPEN':
                    slot = floor_minutes(now, DAILY_EVERY_MINUTES)
                    # After a restart or login, an INSUFFICIENT_EVIDENCE call is re-checked every 5 minutes
                    # instead of waiting for the next 30-minute slot (persisted only when the inputs changed).
                    last = self.stored_latest(index, horizon)
                    retry_slot = floor_minutes(now, INTRADAY_EVERY_MINUTES)
                    retry = bool(last and last['direction'] == INSUFFICIENT and self.last_daily_check.get(key + ('retry',)) != retry_slot)
                    if self.last_daily_check.get(key) == slot and not retry:
                        continue
                    if self.last_daily_check.get(key) == slot:
                        self.last_daily_check[key + ('retry',)] = retry_slot
                        rec = self.daily_assessment(index, horizon, now)
                        if rec['inputs_digest'] != (last or {}).get('inputs_digest'):
                            self.persist(rec)
                        continue
                    self.last_daily_check[key] = slot
                    self.persist(self.daily_assessment(index, horizon, now))
                else:
                    slot = floor_minutes(now, 5)
                    if self.last_daily_check.get(key) == slot:
                        continue
                    self.last_daily_check[key] = slot
                    rec = self.daily_assessment(index, horizon, now)
                    if rec['inputs_digest'] != self.last_persisted.get(key) and rec['inputs_digest'] != (self.stored_latest(index, horizon) or {}).get('inputs_digest'):
                        self.persist(rec)

    def stored_latest(self, index, horizon):
        with self.lock:
            cached = self.latest.get((index, horizon))
        if cached or self.db is None:
            return cached
        with self.db.connect() as con:
            row = con.execute(sa.select(assessments.c.record, assessments.c.id).where(assessments.c.mode == 'LIVE', assessments.c.index_symbol == index,
                              assessments.c.horizon == horizon).order_by(assessments.c.assessed_at.desc()).limit(1)).first()
        if row:
            rec = dict(row.record, id=row.id)
            with self.lock:
                self.latest[(index, horizon)] = rec
                self.last_persisted[(index, horizon)] = rec['inputs_digest']
            return rec
        return None

    # ------------------------------------------------------------ outcomes
    def resolve(self, now):
        if self.db is None:
            return
        with self.db.connect() as con:
            pending = con.execute(sa.select(assessments.c.id, assessments.c.record).select_from(assessments.outerjoin(outcomes, outcomes.c.assessment_id == assessments.c.id))
                                  .where(outcomes.c.assessment_id.is_(None), assessments.c.mode == 'LIVE').order_by(assessments.c.assessed_at).limit(500)).all()
        if not pending:
            return
        h_out = self.history(official_only=True)
        done = []
        for row in pending:
            a = dict(row.record, id=row.id)
            o = self.outcome_for(a, h_out, now)
            if o is not None:
                done.append(db_outcome(row.id, o, now))
        if done:
            with self.db.begin() as con:
                for r in done:
                    if not con.execute(sa.select(outcomes.c.assessment_id).where(outcomes.c.assessment_id == r['assessment_id'])).first():
                        con.execute(outcomes.insert().values(**r))
            self.counters['resolved'] += len(done)

    def outcome_for(self, a, h_out, now):
        target = a.get('target')
        if not target:
            return dict(status='UNAVAILABLE', reasons=['NO_TARGET_WINDOW'], details={}) if a['direction'] == INSUFFICIENT else None
        if a['horizon'] == INTRADAY:
            end = as_utc(target['end'])
            if now < end + timedelta(minutes=3):
                return None
            path = []
            for d in sorted({str(as_utc(a['assessed_at']).astimezone(IST).date()), str(end.astimezone(IST).date())}):
                path += self.spot_path(a['index'], d)
            o = intraday_outcome(a, path, now)
            if o and o['status'] == 'UNAVAILABLE' and now < end + timedelta(minutes=10):
                return None
            return o
        last = target['sessions'][-1]
        b = self.cal.bounds(last)
        if not b or now < b[1]:
            return None
        o = daily_outcome(h_out, a['index'], a)
        if o is None:
            return None
        if o['status'] == 'UNAVAILABLE':
            newest = max(o['details'].get('missing_sessions') or [last])
            if (now.astimezone(IST).date() - date.fromisoformat(newest)).days < 5:
                return None           # the official close normally arrives with the next login
        return o

    # ------------------------------------------------------------ validation (background)
    def start_validation(self):
        if self.db is None or self.manifest is None:
            self.validation = dict(status='NOT_AVAILABLE', reason=self.artifact_error or 'NO_DATABASE')
            return
        if self._validation_thread and self._validation_thread.is_alive():
            return

        def work():
            from backend.regime_history import pairs_digest
            from backend.regime_validation import run_identity, validate
            try:
                pairs = self.pairs()
                run_id = run_identity(self.manifest, pairs_digest(pairs))
                with self.db.connect() as con:
                    row = con.execute(sa.select(runs).where(runs.c.run_id == run_id)).mappings().first()
                if row:
                    self.validation = dict(status='READY', run_id=run_id, created_at=iso(row['created_at']), reused=True)
                    return
                self.validation = dict(status='RUNNING', run_id=run_id, started_at=iso(datetime.now(UTC)))
                result, _ = validate(self.db, self.market.calendar, self.manifest, self.rows, pairs)
                self.validation = dict(status='READY', run_id=result['run_id'], created_at=iso(datetime.now(UTC)), reused=False)
            except Exception as exc:
                self.validation = dict(status='FAILED', error='M4_VALIDATION_' + type(exc).__name__.upper())
        self._validation_thread = threading.Thread(target=work, name='m4-validation', daemon=True)
        self._validation_thread.start()

    def validation_summary(self):
        if self.db is None:
            return None
        run_id = self.validation.get('run_id')
        with self.db.connect() as con:
            q = sa.select(runs).where(runs.c.status == 'COMPLETE', runs.c.rule_version == RULE_VERSION)
            q = q.where(runs.c.run_id == run_id) if run_id else q.order_by(runs.c.created_at.desc())
            row = con.execute(q.limit(1)).mappings().first()
        return dict(row) if row else None

    # ------------------------------------------------------------ API views
    def status(self):
        return dict(engine_version=ENGINE_VERSION, rule_version=RULE_VERSION, rules_digest=RULES_DIGEST, last_cycle_at=self.last_cycle_at,
                    error_code=self.error_code, storage_error=self.storage_error, artifact=dict(status='VERIFIED' if self.manifest else 'NOT_AVAILABLE',
                    error=self.artifact_error, sha256=(self.manifest or {}).get('sha256')), validation=self.validation,
                    persisted=self.counters['persisted'], resolved=self.counters['resolved'], worker_alive=bool(self.worker and self.worker.is_alive()))

    def outcome_of(self, assessment_id):
        if self.db is None or not assessment_id:
            return None
        with self.db.connect() as con:
            row = con.execute(sa.select(outcomes.c.record, outcomes.c.status, outcomes.c.resolved_at).where(outcomes.c.assessment_id == assessment_id)).first()
        return dict(row.record, status=row.status, resolved_at=iso(as_utc(row.resolved_at))) if row else None

    def overview(self, index):
        now = self.clock()
        state, today = self.cal.session_of(now)
        horizons = []
        for horizon in HORIZONS:
            rec = self.stored_latest(index, horizon)
            if rec is None:
                horizons.append(dict(horizon=horizon, horizon_label=HORIZON_SPEC[horizon]['label'], status='NO_ASSESSMENT',
                                     reason='Intraday assessments are made only while the market is open with a live feed.' if horizon == INTRADAY else 'Not yet assessed.'))
                continue
            age = (now - as_utc(rec['assessed_at'])).total_seconds()
            stale = horizon == INTRADAY and (state != 'OPEN' or age > 15 * 60)
            horizons.append(dict(rec, status='STALE' if stale else 'CURRENT', age_seconds=round(age), outcome=self.outcome_of(rec.get('id'))))
        h = self.history()
        last = h.last_close_session(index)
        manifest_summary = ((self.manifest or {}).get('summary') or {}).get(index, {})
        with self.market.lock:
            q = self.market.quotes.get(self.market.spots.get(index))
            qs = self.market.quote_status(q) if q else 'NOT_AVAILABLE'
            feed = dict(authenticated=self.market.authenticated, stream_status=self.market.stream_status, session_status=self.market.session_status,
                        spot=q['ltp'] if q else None, spot_status=qs, spot_exchange_ts=q.get('exchange_ts') if q else None)
        live_bars = [b for b in self.bars() if b['index_symbol'] == index]
        return dict(schema_version='1.0', engine_version=ENGINE_VERSION, rule_version=RULE_VERSION, rules_digest=RULES_DIGEST, index=index,
                    server_time=iso(now), market=dict(state=state, date=today), feed=feed, horizons=horizons,
                    history=dict(status='VERIFIED' if self.manifest else 'NOT_AVAILABLE', error=self.artifact_error, artifact_sha256=(self.manifest or {}).get('sha256'),
                                 build_version=(self.manifest or {}).get('build_version'), verified=manifest_summary,
                                 last_close_session=last, live_sessions=sorted(str(b['session_date']) for b in live_bars),
                                 official_live_closes=sum(b['close_status'] == 'OFFICIAL' for b in live_bars), conflicts=[c for c in self.conflicts if c['index'] == index]),
                    engine=self.status(), learning=self.learning_counts(index),
                    notes=['Evidence scores are shares of the available evidence weight (0–100); they are not probabilities and have not been calibrated.',
                           'News and scheduled macro events: no verified feed is connected; they are reported as NOT_AVAILABLE and never inferred.',
                           'BANK NIFTY premium history is not validated, so premium evidence is not used for its daily horizons.'])

    def learning_counts(self, index=None):
        if self.db is None:
            return dict(persistence='MEMORY_ONLY')
        a, o = assessments, outcomes
        q = sa.select(a.c.mode, a.c.horizon, sa.func.count().label('n'), sa.func.count(o.c.assessment_id).label('with_outcome'),
                      sa.func.sum(sa.case((o.c.status == 'RESOLVED', 1), else_=0)).label('resolved'),
                      sa.func.sum(sa.case((o.c.direction_hit.is_(True), 1), else_=0)).label('hits'),
                      sa.func.sum(sa.case((o.c.direction_hit.is_not(None), 1), else_=0)).label('scored'),
                      sa.func.min(a.c.assessed_at).label('first'), sa.func.max(a.c.assessed_at).label('last')).select_from(
            a.outerjoin(o, o.c.assessment_id == a.c.id)).group_by(a.c.mode, a.c.horizon)
        if index:
            q = q.where(a.c.index_symbol == index)
        with self.db.connect() as con:
            rows = con.execute(q).all()
        out = defaultdict(dict)
        for r in rows:
            out[r.mode][r.horizon] = dict(assessments=r.n, with_outcome=r.with_outcome, resolved=int(r.resolved or 0), scored=int(r.scored or 0),
                                          hits=int(r.hits or 0), first=iso(as_utc(r.first)), last=iso(as_utc(r.last)))
        return dict(out)

    def list_assessments(self, index, horizon=None, mode='LIVE', limit=50, offset=0, run_id=None):
        if self.db is None:
            with self.lock:
                recs = [r for (i, hz), r in self.latest.items() if i == index and (horizon is None or hz == horizon)]
            return dict(total=len(recs), rows=[self.row_view(r, None) for r in recs])
        a, o = assessments, outcomes
        cond = [a.c.mode == mode, a.c.index_symbol == index]
        if horizon:
            cond.append(a.c.horizon == horizon)
        if run_id:
            cond.append(a.c.run_id == run_id)
        with self.db.connect() as con:
            total = con.execute(sa.select(sa.func.count()).select_from(a).where(*cond)).scalar()
            rows = con.execute(sa.select(a.c.id, a.c.record, o.c.record.label('outcome'), o.c.status.label('outcome_status')).select_from(a.outerjoin(o, o.c.assessment_id == a.c.id))
                               .where(*cond).order_by(a.c.assessed_at.desc()).offset(offset).limit(limit)).all()
        return dict(total=total, rows=[self.row_view(dict(r.record, id=r.id), dict(r.outcome, status=r.outcome_status) if r.outcome else None) for r in rows])

    @staticmethod
    def row_view(rec, outcome):
        return dict(id=rec.get('id'), index=rec['index'], horizon=rec['horizon'], mode=rec['mode'], assessed_at=rec['assessed_at'], session_date=rec['session_date'],
                    direction=rec['direction'], conviction=rec['conviction'], scores=rec['scores'], volatility_level=rec['volatility_level'],
                    volatility_trend=rec['volatility_trend'], reliability=rec['reliability'], direction_coverage=rec.get('direction_coverage'),
                    target=rec.get('target'), reference=rec.get('reference'), insufficient_reasons=rec.get('insufficient_reasons', []),
                    rule_version=rec['rule_version'], inputs_digest=rec['inputs_digest'],
                    outcome=None if not outcome else {k: outcome.get(k) for k in ('status', 'realized_return', 'realized_direction', 'realized_vol_annualized',
                                                                                    'realized_vol_level', 'realized_vol_trend', 'direction_hit', 'vol_level_hit',
                                                                                    'vol_trend_hit', 'checkpoint_return', 'reasons')})

    def assessment(self, assessment_id):
        if self.db is None:
            return None
        with self.db.connect() as con:
            row = con.execute(sa.select(assessments.c.record).where(assessments.c.id == assessment_id)).first()
        if not row:
            return None
        return dict(row.record, id=assessment_id, outcome=self.outcome_of(assessment_id))

    def performance(self, index):
        run = self.validation_summary()
        live = self.live_metrics(index)
        if not run:
            return dict(index=index, status=self.validation.get('status', 'NOT_AVAILABLE'), validation=self.validation, historical=None, live=live)
        return dict(index=index, status='READY', run_id=run['run_id'], created_at=iso(as_utc(run['created_at'])), parameters=run['parameters'],
                    historical=(run['summary'] or {}).get(index), live=live,
                    intraday_history='NOT_AVAILABLE: no verified intraday index history exists before the live feed started on 2026-11-23; '
                                     'intraday assessments are evaluated as live outcomes accumulate.')

    def live_metrics(self, index):
        if self.db is None:
            return None
        from backend.regime_validation import direction_metrics, volatility_metrics
        a, o = assessments, outcomes
        with self.db.connect() as con:
            rows = con.execute(sa.select(a.c.record, o.c.record.label('outcome'), o.c.status).select_from(a.join(o, o.c.assessment_id == a.c.id))
                               .where(a.c.mode == 'LIVE', a.c.index_symbol == index)).all()
        out = {}
        for horizon in HORIZONS:
            pairs = [(r.record, dict(r.outcome, status=r.status)) for r in rows if r.record['horizon'] == horizon]
            if pairs:
                d = direction_metrics(pairs, horizon)
                out[horizon] = dict(direction={k: d.get(k) for k in ('n', 'hits', 'accuracy', 'accuracy_ci95', 'realized_base_rates', 'resolved', 'unavailable_outcomes')},
                                    volatility=volatility_metrics(pairs), note='Live outcomes so far; small samples are not evidence of skill.')
        return out

    def method(self):
        return dict(rule_version=RULE_VERSION, rules_digest=RULES_DIGEST, engine_version=ENGINE_VERSION, rules=RULES,
                    horizons=HORIZON_SPEC, outcome_version=OUTCOME_VERSION,
                    definitions=dict(
                        direction_scores='Each available evidence item casts weighted votes for BULLISH, SIDEWAYS and BEARISH; scores are the weighted shares (0–100). '
                                         'They are not probabilities and are not calibrated.',
                        direction_label='Highest score. INSUFFICIENT_EVIDENCE when under 50% of the configured weight is available, core price evidence is missing, '
                                        'trailing volatility is unavailable, the live spot is not live during the session, or the target window cannot be verified.',
                        conviction='Margin between the top two scores: under 10 LOW, 10–25 MODERATE, over 25 HIGH.',
                        volatility_level='Mean of the available volatility percentiles (realized 20-session vs prior year, ATM straddle vs 1Y same-DTE history, '
                                         'intraday realized): <25 LOW, 25–75 NORMAL, 75–95 HIGH, ≥95 EXTREME.',
                        volatility_trend='Weighted votes from realized short/long volatility, premium-implied vs realized, intraday premium and calendar/price events.',
                        outcome_direction='Log return from the reference to the end of the window; SIDEWAYS within ±0.5σ·√h, σ = trailing 20-session daily volatility at the cutoff.',
                        outcome_windows='Intraday: 240 trading minutes from the cutoff (checkpoint 120). Next session: close of the reference session to the next session close. '
                                        '3–5 sessions: reference close to the 5th session close (checkpoint at the 3rd).',
                        outcome_volatility='Realized daily variance (overnight gap² + high-low range estimator, close-to-close when OHLC is missing; minute returns intraday), '
                                           'annualized and banded with the P25/P75/P95 edges of the prior-year 20-session volatility stored at the cutoff.',
                        look_ahead='Assessments read only data timestamped at or before the cutoff; outcome thresholds are stored with the assessment; outcomes read only later data.'),
                    sources=dict(history='backend/regime_data (built by backend.regime_sources from hash-verified NSE files)', premiums='M3 PremiumEngine / Gate B archive',
                                 live='M2 MarketService quote cache and one-minute snapshots', news='NOT_AVAILABLE'))
