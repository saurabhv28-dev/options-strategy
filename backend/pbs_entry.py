"""NIFTY PBS entry policy. The PBS exit engine is independent of this module."""
import csv
import logging
from datetime import date, time, timedelta
from math import isfinite
from pathlib import Path
from statistics import mean
from uuid import uuid4

import sqlalchemy as sa

from backend.market_calendar import IST
from backend.market_data import iso, stamp
from backend.pbs_engine import initial_boundaries
from backend.premium_engine import FIXED, ROLLING, stamp_utc
from backend.premium_history import LOW_SAMPLE, WINDOWS, boundary
from backend.premium_storage import observations

PBS = 'PROGRESSIVE_BOUNDARY_STRADDLE'
FLOORS = {'NONE': time(9, 18), 'LOW': time(9, 20), 'MEDIUM': time(9, 30), 'HIGH': time(10)}
OPENING_END = time(10, 15)  # Latest opening floor (10:00) plus the maximum opening delay.
RICH_PREMIUM_PCT = 30
PROPOSAL_TTL = timedelta(seconds=30)
MAX_SPOT_CHANGE = 10
MIN_CREDIT_RATIO = 0.95
log = logging.getLogger('uvicorn.error.pbs_entry')


def expiry_closing_history(as_of, family):
    """Read the validated expiry-day control sample as historical context for PBS."""
    archived = Path('/archive/expiry_controls.csv')
    path = archived if archived.is_file() else Path(__file__).resolve().parents[1] / 'reports/backfill_5y/expiry_controls.csv'
    base = dict(as_of=str(as_of), source='NSE_EXPIRY_DAY_CONTROLS', reconciled=False, observations=[])
    try:
        with path.open(encoding='utf-8-sig', newline='') as stream:
            pairs = {}
            for row in csv.DictReader(stream):
                if row['family'] != family or row['quality_status'] != 'VALID':
                    continue
                day = date.fromisoformat(row['trade_date'])
                if day >= as_of:
                    continue
                spot, ce, pe, value = (float(row[k]) for k in ('nifty_close', 'ce_close', 'pe_close', 'straddle_pct_spot'))
                if (row['underlying'] != 'NIFTY' or row['dte'] != '0' or row['expiry_date'] != row['trade_date'] or
                        day in pairs or not all(isfinite(n) and n > 0 for n in (spot, ce, pe, value)) or
                        abs(100 * (ce + pe) / spot - value) > 1e-6):
                    return dict(base, reason='EXPIRY_HISTORY_VALIDATION_FAILED')
                pairs[day] = value
    except (OSError, KeyError, ValueError):
        return dict(base, reason='EXPIRY_HISTORY_UNAVAILABLE')
    if not pairs:
        return dict(base, reason='NO_MATCHED_EXPIRY_SESSIONS')
    return dict(base, reconciled=True, reason=None, observations=[dict(trade_date=str(day), value=value) for day, value in sorted(pairs.items())])


def fixed_observation_history(now, rows, current):
    """Short-window signals and the session so far for the same fixed CE/PE contracts."""
    minute = now.replace(second=0, microsecond=0)
    by_minute = {stamp(r['minute']): r for r in rows if r['status'] == 'VALID'
                 and r['strike'] == current['strike'] and r['ce_ltp'] > 0 and r['pe_ltp'] > 0}
    by_minute = {at: row for at, row in by_minute.items() if at < minute}
    result = []
    for minutes in (2, 5, 15):
        trail = [by_minute.get(minute - timedelta(minutes=i)) for i in range(minutes, 0, -1)]
        if any(row is None for row in trail):
            continue
        first = trail[0]
        ce_move, pe_move = current['ce_ltp'] - first['ce_ltp'], current['pe_ltp'] - first['pe_ltp']
        base = first['ce_ltp'] + first['pe_ltp']
        spots = [r['spot'] for r in trail] + [current['spot']]
        result.append(dict(minutes=minutes, spot_range=max(spots) - min(spots),
                           premium_change_pct=100 * (ce_move + pe_move) / base,
                           imbalance_pct=100 * (ce_move - pe_move) / base))
    session = None
    if by_minute:
        first_at = min(by_minute)
        first = by_minute[first_at]
        opening_premium = first['ce_ltp'] + first['pe_ltp']
        current_premium = current['ce_ltp'] + current['pe_ltp']
        spots = [r['spot'] for r in by_minute.values()] + [current['spot']]
        session = dict(first_at=iso(first_at), observed_minutes=len(by_minute),
                       low_spot=min(spots), high_spot=max(spots), spot_change=current['spot'] - first['spot'],
                       first_premium=opening_premium, current_premium=current_premium,
                       premium_change_pct=100 * (current_premium / opening_premium - 1))
    return result, session


def decide(now, risk, gap, metrics, benchmarks, blockers=(), quote_reasons=(), gap_override=False):
    """Evaluate all entry signals against explicit, independently enforced risk limits."""
    local = now.astimezone(IST)
    opening = local.time() < OPENING_END
    gap_band = None if gap is None else 'EXTREME' if abs(gap) >= 160 else 'LARGE' if abs(gap) >= 80 else 'MODERATE' if abs(gap) >= 50 else 'SMALL'
    benchmark = next((b for b in reversed(benchmarks) if b['deviation_pct'] is not None), None)
    rich = benchmark is not None and benchmark['deviation_pct'] >= RICH_PREMIUM_PCT
    floor = FLOORS.get(risk)
    result = dict(global_risk=risk, phase='OPENING' if opening else 'INTRADAY', gap_points=gap, gap_band=gap_band,
                  gap_override=gap_override, lookbacks=metrics,
                  benchmarks=benchmarks, premium_signal='UNAVAILABLE' if benchmark is None else 'EXCEPTIONAL' if rich else 'BELOW_THRESHOLD',
                  signal_window=benchmark['window'] if benchmark else None,
                  minimum_at=floor.isoformat(timespec='minutes') if opening and floor else None,
                  earliest_at=None, volatility=None)

    def decision(status, *reasons):
        return dict(result, status=status, reasons=list(reasons))

    short = {m['minutes']: m for m in metrics if m['minutes'] in (2, 5)}
    extremes = [m for m in short.values() if m['spot_range'] >= 65 or m['premium_change_pct'] >= 20 or abs(m['imbalance_pct']) >= 35]
    if opening and gap_band == 'EXTREME' and not gap_override:
        extremes.append('gap')
    if blockers or extremes:
        return decision('SKIP', *blockers, *(['EXTREME_MARKET_CONDITIONS'] if extremes else []))
    if quote_reasons:
        return decision('WAIT', *quote_reasons)
    if floor is None:
        return decision('WAIT', 'GLOBAL_RISK_UNASSESSED')
    if opening and gap is None:
        return decision('WAIT', 'OPENING_GAP_UNAVAILABLE')
    # After 09:20, require the full five-minute window as well as the short window.
    if 2 not in short or (local.time() >= time(9, 20) and 5 not in short):
        return decision('WAIT', 'OBSERVATION_WINDOW_INCOMPLETE')
    unsettled = any(m['spot_range'] >= 45 or m['premium_change_pct'] >= 12 or abs(m['imbalance_pct']) >= 25 for m in short.values())
    moderate = (opening and gap_band in ('MODERATE', 'LARGE')) or any(
        m['spot_range'] >= 25 or m['premium_change_pct'] >= 5 or abs(m['imbalance_pct']) >= 12 for m in short.values())
    result['volatility'] = 'ELEVATED' if unsettled else 'MODERATE' if moderate else 'STABLE'
    balance = ('EXCEPTIONAL_PREMIUM_SHORTENS_MODERATE_WAIT' if opening and rich and moderate and not unsettled else
               'EXCEPTIONAL_PREMIUM' if rich else 'BENCHMARKS_UNAVAILABLE' if benchmark is None else 'PREMIUM_BELOW_OPPORTUNITY_THRESHOLD')
    if opening:
        delay = (5 if rich and not unsettled else 10) if moderate else 0
        if gap_band == 'LARGE':
            delay += 5
        earliest = local.replace(hour=floor.hour, minute=floor.minute, second=0, microsecond=0) + timedelta(minutes=delay)
        result['earliest_at'] = earliest.strftime('%H:%M')
        if not unsettled and local < earliest:
            return decision('WAIT', 'OBSERVATION_TIME_NOT_REACHED', balance)
    if unsettled:
        return decision('WAIT', 'MARKET_NEEDS_TO_SETTLE', balance)
    return decision('READY', 'MARKET_WITHIN_ENTRY_LIMITS' if opening else 'RECENT_MARKET_WITHIN_ENTRY_LIMITS', balance)


class IntradayHistory:
    def __init__(self, db):
        self.db = db
        self.day = None
        self.series = {}

    def compare(self, now, info, current):
        local = now.astimezone(IST)
        day = local.date()
        if day != self.day:
            self.day, self.series = day, {}
        dte, family = info.get('trading_dte'), info.get('expiry_family')
        key = dte, family
        data = {}
        reason = 'INSUFFICIENT_MATCHED_SESSIONS'
        if not self.db:
            reason = 'INTRADAY_STORAGE_UNAVAILABLE'
        elif dte is None or family is None:
            reason = 'DTE_OR_EXPIRY_FAMILY_UNAVAILABLE'
        elif current is None:
            reason = 'LIVE_ATM_PREMIUM_UNAVAILABLE'
        else:
            try:
                if key not in self.series:
                    self.series[key] = self.load(day, dte, family)
                data = self.series[key].get((local.hour, local.minute), {})
            except sa.exc.SQLAlchemyError:
                reason = 'INTRADAY_STORAGE_UNAVAILABLE'
        result = []
        for window in WINDOWS:
            start = boundary(day, window)
            values = [value for session, value in data.items() if start <= session < day]
            average = mean(values) if len(values) >= LOW_SAMPLE else None
            result.append(dict(window=window, samples=len(values), mean_pct=average,
                               deviation_pct=round(100 * (current / average - 1), 8) if average else None,
                               status='AVAILABLE' if average else 'UNAVAILABLE', reason=None if average else reason))
        return result

    def load(self, day, dte, family):
        cols = observations.c
        query = sa.select(cols.session_date, cols.minute, cols.straddle_pct_spot).where(
            cols.index_symbol == 'NIFTY', cols.status == 'VALID', cols.source == 'KITE', cols.basis == ROLLING,
            cols.trading_dte == dte, cols.expiry_family == family, cols.straddle_pct_spot > 0,
            cols.session_date >= boundary(day, '5Y'), cols.session_date < day,
        ).order_by(cols.session_date, cols.expiry)
        data = {}
        with self.db.connect() as con:
            for row in con.execute(query):
                local = stamp_utc(row.minute).astimezone(IST)
                data.setdefault((local.hour, local.minute), {}).setdefault(row.session_date, float(row.straddle_pct_spot))
        return data


class AdaptiveEntry:
    """Live assessment and short-lived, single-use proposals. Call with the execution lock held."""
    def __init__(self, execution):
        self.execution = execution
        self.history = IntradayHistory(execution.db)
        self.proposals = {}
        self.last_decisions = {}

    def assess(self, index, expiry, lots, risk, *, preview_margin=False, with_fills=False, gap_override=False, entry_override=False):
        from backend.execution_service import ExecutionError
        ex = self.execution
        market, premium = ex.market, ex.premium
        now = market.clock()
        day = now.astimezone(IST).date()
        fills = []
        with market.lock:
            info = next((row for row in premium.tracked(index) if row['expiry'] == expiry), None)
        blockers = ex.blockers(require_complete_pnl=True)
        if index != 'NIFTY' or info is None:
            reason = 'PBS_NIFTY_ONLY' if index != 'NIFTY' else 'EXPIRY_NOT_TRACKED'
            return self.record(index, expiry, lots, dict(decide(now, risk, None, [], [], [reason]),
                                                         evaluated_at=iso(now), proposal=None))
        anchor = premium.anchor_for((day, index, expiry))
        rows = premium.rows(day, index, expiry, FIXED) if anchor else []
        with market.lock:
            now = market.clock()
            spot = market.quotes.get(market.spots.get(index)) or {}
            gap = spot['open'] - spot['close'] if spot.get('open') and spot.get('close') else None
            rolling = premium.observe(index, info, ROLLING)
            fixed = premium.observe(index, info, FIXED, anchor[0] if anchor else None)
            entry_quote_reasons = list(rolling['reasons'])
            if any('LAST_TRADE_OLDER' in warning for warning in rolling['warnings']):
                entry_quote_reasons.append('OPTION_LAST_TRADE_STALE')
            metrics, current, session_context = [], None, None
            entry_valid_until = fixed_valid_until = None
            if fixed['status'] == 'VALID':
                current = dict(strike=fixed['strike'], spot=float(fixed['spot']),
                               ce_ltp=float(fixed['ce']['ltp']), pe_ltp=float(fixed['pe']['ltp']))
                metrics, session_context = fixed_observation_history(now, rows, current)
            if not blockers and not entry_quote_reasons and rolling['status'] == 'VALID':
                try:
                    fills = [ex._fill(index, expiry, 'SELL', leg, rolling['strike'], lots) for leg in ('CE', 'PE')]
                except ExecutionError as exc:
                    entry_quote_reasons.append(exc.code)
                else:
                    quotes = [spot, rolling['ce'], rolling['pe']]
                    max_age = timedelta(seconds=market.settings.max_age)
                    entry_valid_until = min(stamp(q[key]) for q in quotes for key in ('exchange_ts', 'received_at')) + max_age
                    if fixed['status'] == 'VALID':
                        fixed_valid_until = min(stamp(q[key]) for q in (fixed['ce'], fixed['pe']) for key in ('exchange_ts', 'received_at')) + max_age
            quote_reasons = list(dict.fromkeys(entry_quote_reasons + fixed['reasons']))
            if any('LAST_TRADE_OLDER' in warning for warning in fixed['warnings']) and 'OPTION_LAST_TRADE_STALE' not in quote_reasons:
                quote_reasons.append('OPTION_LAST_TRADE_STALE')
        normalized = float(rolling['straddle_pct_spot']) if rolling['status'] == 'VALID' else None
        benchmarks = self.history.compare(now, info, normalized)
        proposal = None
        result = decide(now, risk, gap, metrics, benchmarks, blockers, quote_reasons, gap_override=gap_override)
        valid_until = min(entry_valid_until, fixed_valid_until) if entry_valid_until and fixed_valid_until else None
        if result['status'] == 'READY' and (valid_until is None or market.clock() > valid_until):
            result.update(status='WAIT', reasons=['QUOTE_SNAPSHOT_EXPIRED'])
        override_available = bool(result['status'] != 'READY' and not blockers and not entry_quote_reasons and fills and
                                  entry_valid_until and market.clock() <= entry_valid_until)
        overridden_reasons = []
        if entry_override and override_available:
            overridden_reasons = result['reasons']
            valid_until = entry_valid_until
            result.update(status='READY', reasons=['MANUAL_ENTRY_OVERRIDE'])
        elif entry_override and (blockers or entry_quote_reasons):
            result.update(status='SKIP' if blockers else 'WAIT', reasons=blockers or entry_quote_reasons)
        if result['status'] == 'READY':
            credit = sum(f['price'] for f in fills)
            proposal = dict(strike=rolling['strike'], legs=[dict(option_type=f['option_type'], tradingsymbol=f['tradingsymbol'],
                                                                 price=f['price'], quantity=f['quantity']) for f in fills],
                            credit_points=round(credit, 2), **initial_boundaries(float(rolling['spot']), credit))
            if preview_margin:
                margin = ex.margin_preview([dict(f, action=f['side']) for f in fills], fills[0]['quantity'], PBS)
                if margin['status'] != 'OK' or margin.get('sufficient') is False:
                    result.update(status='SKIP', reasons=[margin['status'] if margin['status'] != 'OK' else 'INSUFFICIENT_MARGIN',
                                                         *result['reasons']])
                    proposal = None
                    override_available = False
                elif market.clock() > valid_until:
                    result.update(status='WAIT', reasons=['QUOTE_SNAPSHOT_EXPIRED'])
                    proposal = None
        assessment = self.record(index, expiry, lots, dict(result, evaluated_at=iso(now), trading_dte=info.get('trading_dte'),
                                                           benchmark_minute=now.astimezone(IST).strftime('%H:%M'),
                                                           normalized_pct=normalized, anchor_strike=anchor[0] if anchor else None,
                                                           fixed_observation=current, session_context=session_context,
                                                           proposal=proposal, entry_override=entry_override,
                                                           override_available=override_available, overridden_reasons=overridden_reasons,
                                                           quotes_valid_until=iso(valid_until)))
        return dict(assessment, fills=fills) if with_fills else assessment

    def record(self, index, expiry, lots, result):
        mode = self.execution.mode
        local = stamp(result['evaluated_at']).astimezone(IST)
        key = (local.date(), mode, index, expiry, lots, result['global_risk'], result.get('entry_override', False))
        signature = result['status'], tuple(result['reasons']), result.get('volatility'), result['signal_window']
        if self.last_decisions.get(key) != signature:
            if len(self.last_decisions) >= 1024:
                self.last_decisions.clear()
            self.last_decisions[key] = signature
            log.info('PBS entry assessment book=%s index=%s expiry=%s lots=%s decision=%s', mode, index, expiry, lots, result)
        return result

    def issue(self, index, expiry, lots, risk, max_loss=None, gap_override=False, entry_override=False):
        ex = self.execution
        result = self.assess(index, expiry, lots, risk, preview_margin=True, gap_override=gap_override, entry_override=entry_override)
        now = ex.market.clock()
        self.proposals = {key: value for key, value in self.proposals.items() if value['expires'] > now}
        if result['status'] == 'READY':
            if len(self.proposals) >= 1024:
                self.proposals.pop(next(iter(self.proposals)))
            token = uuid4().hex
            expires = now + PROPOSAL_TTL
            self.proposals[token] = dict(index=index, expiry=expiry, lots=lots, risk=risk, mode=ex.mode, max_loss=max_loss,
                                         gap_override=gap_override, entry_override=entry_override,
                                         overridden_reasons=result.get('overridden_reasons', []), expires=expires, proposal=result['proposal'])
            result.update(approval_id=token, approval_expires_at=iso(expires))
        return result

    def validate(self, approved, index, expiry, lots, max_loss, *, final=False):
        from backend.execution_service import ExecutionError
        ex = self.execution
        if (not approved or approved['expires'] <= ex.market.clock() or
                (approved['index'], approved['expiry'], approved['lots'], approved['mode'], approved['max_loss']) !=
                (index, expiry, lots, ex.mode, max_loss)):
            raise ExecutionError('PBS_APPROVAL_REQUIRED')
        current = self.assess(index, expiry, lots, approved['risk'], with_fills=True,
                              gap_override=approved.get('gap_override', False), entry_override=approved.get('entry_override', False))
        fills = current.pop('fills', [])
        if current['status'] != 'READY':
            log.info('PBS approval blocked book=%s expiry=%s decision=%s', ex.mode, expiry, current)
            raise ExecutionError('PBS_ENTRY_NOT_READY', detail=current)
        now = ex.market.clock()
        if approved['expires'] <= now:
            raise ExecutionError('PBS_APPROVAL_REQUIRED')
        if now > stamp(current['quotes_valid_until']):
            raise ExecutionError('PBS_ENTRY_NOT_READY', detail=dict(current, status='WAIT', reasons=['QUOTE_SNAPSHOT_EXPIRED'], proposal=None))
        before, after = approved['proposal'], current['proposal']
        if (before['strike'] != after['strike'] or abs(before['entry_spot'] - after['entry_spot']) > MAX_SPOT_CHANGE
                or after['credit_points'] < before['credit_points'] * MIN_CREDIT_RATIO):
            log.info('PBS approval price changed book=%s expiry=%s reviewed=%s current=%s', ex.mode, expiry, before, after)
            raise ExecutionError('PBS_PROPOSAL_CHANGED', detail=current)
        if final:
            current['reviewed_overridden_reasons'] = approved.get('overridden_reasons', [])
            log.info('PBS entry manually approved book=%s expiry=%s lots=%s decision=%s', ex.mode, expiry, lots, current)
        return current, fills
