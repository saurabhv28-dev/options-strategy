"""Run the production strategy rules against recorded quotes in a private execution book."""
from collections import defaultdict
from math import isfinite
import threading

import sqlalchemy as sa

from backend.diagonal_engine import KEY as DIAGONAL
from backend.execution_service import ExecutionError, ExecutionService, db_ts
from backend.execution_storage import M8_TABLES, TABLES
from backend.indicator_service import IndicatorService
from backend.live_broker import LiveBroker
from backend.market_data import iso, stamp
from backend.pbs_entry import IntradayHistory, PBS
from backend.premium_engine import PremiumEngine
from backend.regime_storage import assessments
from backend.strategy_engine import ENGINE_VERSION
from backend.straddle_engine import PATTERNS
from backend.strategy_replay_feed import INDEX, MATERIAL_GAP_SECONDS, RecordedMarket, entry_tokens, executable

AUTO_STRATEGIES = ('POINT_TRACKER',)
ENTRY_RISK = 'LOW'
FILL_MODEL = 'Recorded bid/ask at the touch; queue position, liquidity and broker latency are unmodelled.'


class ResearchBroker(LiveBroker):
    def paper_affordability(self, orders, available, cache_key=None):
        return dict(status='OK', margin=dict(status='OK', required_rupees=0), available_rupees=available)

    def place(self, *args, **kwargs):
        raise RuntimeError('Recorded replay has no broker execution')


class ReplayExecution(ExecutionService):
    def _fill(self, index, expiry, action, kind, strike, lots):
        fill = super()._fill(index, expiry, action, kind, strike, lots)
        if not executable(self.market.quotes.get(fill['instrument_token'])):
            raise ExecutionError('ENTRY_BID_ASK_UNAVAILABLE')
        return fill

    def exit_quote(self, token):
        quote = super().exit_quote(token)
        if not executable(quote):
            return None
        age = self.market.clock() - stamp(quote['received_at'])
        return quote if age.total_seconds() <= MATERIAL_GAP_SECONDS else None


class RecordedContext:
    def __init__(self, archive):
        self.lock, self.latest, self.path = threading.RLock(), {}, []
        cols = assessments.c
        with archive.context_bind.connect() as con:
            self.rows = iter(con.execute(sa.select(cols.assessed_at, cols.horizon, cols.record).where(
                cols.session_date == archive.day, cols.index_symbol == INDEX, cols.mode == 'LIVE',
                cols.assessed_at < archive.end_at
            ).order_by(cols.assessed_at, cols.id)).all())
        self.next = next(self.rows, None)

    def update(self, at):
        while self.next and db_ts(self.next.assessed_at) <= at:
            self.latest[(INDEX, self.next.horizon)] = self.next.record
            self.next = next(self.rows, None)

    def spot_path(self, *_):
        return self.path

    def live_window_oi(self, *_):
        return None


class Trial:
    def __init__(self, strategy, entry, archive, market, premium, context, history):
        self.strategy, self.entry = strategy, entry
        self.archive, self.market, self.premium = archive, market, premium
        self.db = sa.create_engine('sqlite://')
        for table in TABLES + M8_TABLES:
            table.create(self.db, checkfirst=True)
        self.engine = ReplayExecution(market, premium, context, self.db, env={}, broker=ResearchBroker(market, {}))
        self.engine.pbs_entry.history = history
        self.run_id = None
        self.open_run = None
        self.fill_quotes = {}
        self.path, self.errors, self.gaps = [], set(), {}
        self.in_gap = False
        self.high, self.drawdown = 0., 0.
        self.reason, self.finished = None, False
        self.native = archive.settings['entry_mode'] == 'NATIVE'

    def entry_attempt(self, at):
        settings = self.archive.settings
        ex = self.engine
        cfg = dict(adjust_mode='AUTO' if self.strategy in AUTO_STRATEGIES else 'MANUAL',
                   max_loss=settings['max_loss'], patterns=list(PATTERNS), max_adjustments=3, cooldown_minutes=30)
        lots = settings['lots']
        try:
            if self.native:
                assessment = ex.pbs_entry.issue(INDEX, settings['expiry'], lots, ENTRY_RISK, settings['max_loss'])
                if assessment['status'] != 'READY':
                    self.reason = ', '.join(assessment['reasons']) or assessment['status']
                    return
                run = ex.execute(PBS, INDEX, settings['expiry'], lots, cfg, pbs_approval=assessment['approval_id'])
            else:
                _, reason = entry_tokens(self.archive, self.market, self.premium, self.strategy)
                if reason:
                    raise ExecutionError(reason)
                if self.strategy == DIAGONAL:
                    run = ex.dd_execute(INDEX, dict(lots=lots, weekly_expiry=settings['weekly_expiry'],
                        hedge_expiry=settings['hedge_expiry']), dict(max_loss=settings['max_loss'], manage='AUTO'))
                else:
                    run = ex._execute(self.strategy, INDEX, settings['expiry'], lots, cfg)
        except ExecutionError as exc:
            self.reason = exc.code
            self.finished = not self.native
            return
        self.reason = None
        self.run_id, self.open_run = run['id'], run

    def step(self, at):
        if self.finished:
            return
        ex = self.engine
        if not self.run_id:
            if self.native and at >= self.archive.entry_cutoff:
                self.finished = True
            if at >= self.entry and (not self.native or at.second == 0) and not self.finished:
                self.entry_attempt(at)
            if not self.run_id:
                return
        material_gap = False
        for token in {self.archive.spot, *ex.open_tokens}:
            seen = self.market.receipt_clock.get(token)
            if not seen or (at-seen).total_seconds() > MATERIAL_GAP_SECONDS:
                material_gap = True
                self.gaps.setdefault(self.market.contracts.get(token, {}).get('tradingsymbol', 'NIFTY'),
                                     dict(at=iso(at), last_observed=iso(seen)))
        if material_gap and not self.in_gap and at.second != 0:
            self.path.append(dict(at=iso(at), net=None, spot=None, buyback_points=None))
        self.in_gap = material_gap
        ex.cycle()
        if ex.error_code:
            self.errors.add(ex.error_code)
        current = ex.run(self.run_id)
        self.open_run = current
        for leg in current['legs']:
            for action in ('entry', 'exit'):
                key = leg['id'], action
                if leg.get(action + '_at') and key not in self.fill_quotes:
                    quote = self.market.quotes.get(leg['instrument_token'])
                    fill_at = stamp(leg[action + '_at'])
                    if quote and stamp(quote['received_at']) <= fill_at:
                        self.fill_quotes[key] = dict(packet_id=quote['replay_tick_id'], bid=quote['bid'], ask=quote['ask'],
                            exchange_at=quote['exchange_ts'], received_at=quote['received_at'],
                            received_age_seconds=round((fill_at-stamp(quote['received_at'])).total_seconds(), 3))
        if current['status'] == 'CLOSED':
            self.sample(current['net_pnl'], at)
            self.finished = True
        elif at.second % 2 == 0:
            view = ex.view(current)
            open_legs = [l for l in view['legs'] if l['status'] == 'OPEN']
            live = not material_gap and view['spot_status'] == 'LIVE' and all(l['quote_status'] == 'LIVE' for l in open_legs)
            buyback = None
            shorts = [l for l in open_legs if l['side'] == 'SELL']
            if live and len(shorts) == 2 and shorts[0]['strike'] == shorts[1]['strike']:
                asks = [self.market.quotes[l['instrument_token']].get('ask') for l in shorts]
                if all(asks):
                    buyback = round(sum(asks), 2)
            self.sample(view['totals']['net_pnl_rupees'] if live else None, at, view['spot'] if live else None, buyback)

    def sample(self, net, at, spot=None, premium=None):
        if net is not None and isfinite(net):
            self.high = max(self.high, net)
            self.drawdown = max(self.drawdown, self.high - net)
        if at.second == 0 or self.open_run.get('closed_at'):
            self.path.append(dict(at=iso(at), net=net, spot=spot, buyback_points=premium))

    def result(self):
        out = dict(strategy=self.strategy, scenario=iso(self.entry), reason=self.reason)
        if not self.run_id:
            status = 'NO_SIGNAL' if self.native else 'NO_ENTRY'
            return dict(out, status=status)
        ex = self.engine
        run = ex.run(self.run_id)
        events = sorted(ex.events_for(run['id'], limit=10000), key=lambda e: e['at'])
        close = next((e for e in events if e['kind'] == 'CLOSED'), None)
        status = ('ENGINE_ERROR' if any(e.startswith(('EXECUTION_TYPEERROR', 'EXECUTION_ATTRIBUTEERROR')) for e in self.errors)
                  else 'DATA_GAP' if self.gaps else 'COMPLETED' if close else 'OPEN_AT_END')
        entry_quantity = next(l['quantity'] for l in run['legs'] if l['opened_by'] == 'ENTRY')
        mark = next((p['net'] for p in reversed(self.path) if p['net'] is not None), None)
        return dict(out, status=status, opened_at=run['opened_at'], closed_at=run['closed_at'],
                    net=run['net_pnl'], gross=run['realized_pnl'], charges=run['charges_rupees'],
                    points=round(run['net_pnl']/entry_quantity, 4) if run['net_pnl'] is not None else None,
                    drawdown=round(self.drawdown, 2), mark=mark,
                    exit_rule=close.get('source') if close else None,
                    legs=[dict(leg, entry_quote=self.fill_quotes.get((leg['id'], 'entry')),
                               exit_quote=self.fill_quotes.get((leg['id'], 'exit'))) for leg in run['legs']], events=events,
                    gaps=self.gaps, errors=sorted(self.errors), path=self.path)


def ranking(cases, strategies, native):
    eligible = [strategy for strategy in strategies if strategy != DIAGONAL and any(
        case['strategy'] == strategy and case['status'] == 'COMPLETED' for case in cases)]
    common = set.intersection(*(set(case['scenario'] for case in cases if case['strategy'] == strategy
        and case['status'] == 'COMPLETED') for strategy in eligible)) if eligible else set()
    groups = defaultdict(list)
    for case in cases:
        if case['strategy'] in eligible and case['status'] == 'COMPLETED' and (native or case['scenario'] in common):
            groups[case['strategy']].append(case)
    rows = []
    for key, group in groups.items():
        rows.append(dict(strategy=key, samples=len(group), net=round(sum(c['net'] for c in group), 2),
                         points=round(sum(c['points'] for c in group), 4), wins=sum(c['net'] > 0 for c in group),
                         drawdown=max(c['drawdown'] for c in group), charges=round(sum(c['charges'] for c in group), 2)))
    rows.sort(key=lambda r: (-r['net'], r['drawdown'], r['strategy']))
    for i, row in enumerate(rows):
        row['rank'] = rows[i-1]['rank'] if i and (row['net'], row['drawdown']) == (rows[i-1]['net'], rows[i-1]['drawdown']) else i+1
    return rows, sorted(common)


def replay(archive, cancel, progress):
    market = RecordedMarket(archive)
    premium = PremiumEngine(market, None).attach()
    context = RecordedContext(archive)
    indicators = IndicatorService(market, context).attach()
    history = IntradayHistory(archive.context_bind)
    native = archive.settings['entry_mode'] == 'NATIVE'
    strategies = archive.settings['strategies']
    trials = []
    try:
        for strategy in strategies:
            if native and strategy != PBS:
                continue
            for entry in ([archive.open_at] if native else archive.entries):
                trials.append(Trial(strategy, entry, archive, market, premium, context, history))

        def on_clock(at):
            context.update(at)
            if at.second <= 12 and (native and any(not t.run_id for t in trials) or at.second == 0):
                premium.cycle()
            if at.second == 0:
                spot = market.quotes.get(archive.spot)
                if market.quote_status(spot) == 'LIVE':
                    context.path.append((at, spot['ltp']))
                indicators.refresh(INDEX)
            for trial in trials:
                trial.step(at)
            return all(trial.finished for trial in trials)

        archive.timeline(market, on_clock, cancel, progress)
        cases = [t.result() for t in trials]
        if native:
            cases.extend(dict(strategy=s, status='MANUAL_ENTRY', reason='This strategy requires a chosen entry time.')
                         for s in strategies if s != PBS)
        rows, common = ranking(cases, strategies, native)
        return dict(engine_version=ENGINE_VERSION, fill_model=FILL_MODEL, quote_gap_seconds=MATERIAL_GAP_SECONDS,
                    fees=trials[0].engine.rates if trials else {}, comparable_entries=common, ranking=rows, cases=cases)
    finally:
        for trial in trials:
            trial.db.dispose()
