"""M6 Strategy Lab and Execution & P&L API (Paper by default, Real through Kite once switched on the dashboard).

Mutations need the same-origin header and a Kite browser session."""
from datetime import date
from typing import Literal
from fastapi import HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from backend.charges import schedule
from backend.execution_service import ExecutionError, ADJUST_MODES, STRADDLE_TYPES
from backend.exit_supervisor import DLC, DLC_MAX_LOSS
from backend.pbs_entry import PBS, expiry_closing_history
from backend.pbs_engine import pbs_view
from backend.live_broker import inr
from backend.market_calendar import IST
from backend.market_data import iso
from backend.straddle_engine import PATTERNS, detect_patterns
from backend.strategy_engine import ENGINE_VERSION, STRATEGIES, SCORABLE, DEFAULTS, WEIGHTS, MIN_WEIGHT_SHARE, condor_check, fill_price, leg_plan, preview, score_strategy
from backend.theta_stall import theta_stall as compute_theta_stall
from backend.exit_engine import SETTINGS as EXIT_SETTINGS

Index = Literal['NIFTY', 'BANKNIFTY']
Strategy = Literal['PLAIN_STRADDLE', 'IRON_CONDOR', 'DYNAMIC_LEG_CUTTING', 'PROGRESSIVE_BOUNDARY_STRADDLE', 'DOUBLE_DIAGONAL']
Mode = Literal['MANUAL', 'AUTO_CONFIRM', 'AUTO']
PbsRisk = Literal['UNASSESSED', 'NONE', 'LOW', 'MEDIUM', 'HIGH']


class ExecuteBody(BaseModel):
    strategy: Strategy
    index: Index
    expiry: str
    lots: int = Field(1, ge=1, le=50)
    short_offset: float | None = Field(None, gt=0, le=5000)
    wing_width: float | None = Field(None, gt=0, le=5000)
    max_loss: float | None = Field(None, gt=0, le=10_000_000)
    adjust_mode: Mode = 'MANUAL'
    patterns: list[str] | None = None
    max_adjustments: int = Field(3, ge=0, le=10)
    cooldown_minutes: int = Field(30, ge=1, le=240)
    sell_ce: float | None = Field(None, gt=0)
    buy_ce: float | None = Field(None, gt=0)
    sell_pe: float | None = Field(None, gt=0)
    buy_pe: float | None = Field(None, gt=0)
    pbs_approval: str | None = Field(None, max_length=64)


class Item(BaseModel):
    close_leg_id: str | None = None
    action: Literal['BUY', 'SELL'] | None = None
    option_type: Literal['CE', 'PE'] | None = None
    strike: float | None = None
    lots: int | None = Field(None, ge=1, le=50)
    expiry: str | None = Field(None, pattern=r'^\d{4}-\d{2}-\d{2}$')


class ApplyBody(BaseModel):
    items: list[Item] = Field(min_length=1, max_length=8)
    source: str = Field('MANUAL', pattern=r'^(MANUAL|SUGGESTION:[A-Z_]{3,30})$')


class CloseLegsBody(BaseModel):
    leg_ids: list[str] = Field(min_length=1, max_length=8)


class SettingsBody(BaseModel):
    mode: Literal['PAPER', 'LIVE', 'REPLAY'] | None = None
    confirm: str | None = Field(None, max_length=20)
    daily_loss_limit: float | None = Field(None, gt=0, le=10_000_000)
    max_open_runs: int | None = Field(None, ge=1, le=20)
    margin_buffer_pct: float | None = Field(None, ge=0, le=100)


class PaperResetBody(BaseModel):
    confirm: str = Field(max_length=20)
    capital: float | None = Field(None, ge=10_000, le=100_000_000)


class ModeBody(BaseModel):
    adjust_mode: Mode
    patterns: list[str] | None = None
    max_loss: float | None = Field(None, gt=0, le=10_000_000)


def mount_strategy(app, market, premium, regime, indicators, execution):
    def guard(request):
        app.state.guard(request)

    def fail(exc):
        return JSONResponse(status_code=exc.status, content={'schema_version': '1.0', 'error': {'code': exc.code, 'message': exc.code, 'detail': exc.detail}})

    def theta_stall_data(index):
        try:
            return compute_theta_stall(premium, market, index)
        except Exception:
            return None

    def premium_rank(index):
        """Current rolling-ATM straddle percentile rank against validated EOD history (1Y, then 5Y)."""
        try:
            o = premium.overview(index)
        except Exception:
            return None, None
        e = next((x for x in o['expiries'] if x['expiry'] == o.get('default_expiry')), None)
        if not e:
            return None, None
        cells = [c for c in e['comparison'].get('cells', []) if c.get('metric') == 'straddle_pct_spot' and c.get('family') == 'all_nearest']
        for window in ('1Y', '5Y'):
            c = next((c for c in cells if c.get('window') == window and c.get('percentile_rank') is not None), None)
            if c:
                return dict(window=window, percentile_rank=c['percentile_rank'], current_pct=c['current_pct'], mean_pct=c.get('mean'),
                            source=e['comparison'].get('source'), trading_dte=e.get('trading_dte')), e
        return None, e

    def regime_latest(index, horizon):
        with regime.lock:
            a = regime.latest.get((index, horizon))
        return {k: a.get(k) for k in ('direction', 'conviction', 'scores', 'volatility_level', 'volatility_trend', 'assessed_at', 'reliability')} if a else None

    def market_patterns(index):
        with market.lock:
            info = next((e for e in premium.tracked(index) if 'NEAREST_AFTER_TODAY' in e['roles']), None)
            now = market.clock()
        if not info:
            return []
        session = now.astimezone(IST).date()
        anchor = premium.anchor_for((session, index, info['expiry']))
        return detect_patterns(premium.rows(session, index, info['expiry'], 'ROLLING_ATM'), premium.rows(session, index, info['expiry'], 'FIXED_STRIKE'),
                               anchor[0] if anchor else None, info.get('trading_dte'), regime_latest(index, 'INTRADAY_2_4H'))

    def build_preview(key, index, expiry, lots, params, max_loss, available=None, chosen=None):
        with market.lock:
            strikes, atm, spot_q = execution.chain(index, expiry)
            if atm is None:
                return dict(status='SPOT_OR_CHAIN_UNAVAILABLE', legs=[])
            plan = leg_plan(key, atm, sorted(strikes), params)
            if chosen:
                plan, bad = condor_check(chosen, strikes)
                if bad:
                    return dict(status=bad, legs=[], strikes=sorted(strikes), atm=atm)
            rows = []
            for action, kind, strike in plan:
                token = (strikes.get(strike) or {}).get(kind)
                q = execution.quote(token) if token else None
                price, basis = fill_price(action, q)
                live_q = q and q['data_status'] == 'LIVE'
                tick = float(market.contracts.get(token, {}).get('tick_size') or 0.05)
                rows.append(dict(action=action, option_type=kind, strike=strike, tradingsymbol=market.contracts.get(token, {}).get('tradingsymbol'),
                                 price=price if live_q else None, indicative_price=price, price_basis=basis,
                                 limit=execution.broker.limit_price(action, q, tick) if live_q else None,
                                 quote_status=q['data_status'] if q else 'NOT_AVAILABLE'))
            lot = execution.lot_size((strikes.get(atm) or {}).get('CE'))
        if not lot:
            return dict(status='LOT_SIZE_UNKNOWN', legs=rows)
        p = preview(key, rows, lot, lots, max_loss)
        for r in rows:
            r['quantity'] = lot * lots
            r['est_cash_rupees'] = round((r['price'] if r['action'] == 'SELL' else -r['price']) * lot * lots, 2) if r['price'] is not None else None
        return dict(p, legs=rows, atm=atm, strikes=sorted(strikes), margin=execution.margin_preview(rows, lot * lots, key, available),
                    charges=execution.charges_estimate(index, rows, lot))

    @app.get('/api/v1/strategy-lab/overview')
    def lab(index: Index = 'NIFTY', expiry: str | None = None, lots: int = Query(1, ge=1, le=50)) -> dict:
        with market.lock:
            now = market.clock()
            tracked = premium.tracked(index)
            spot_q = execution.quote(market.spots.get(index))
            opened, session_type = market.calendar.state(now)
        front = next((e for e in tracked if 'NEAREST_AFTER_TODAY' in e['roles']), tracked[0] if tracked else None)
        if expiry and expiry not in {e['expiry'] for e in tracked}:
            raise HTTPException(422, 'Expiry is not tracked; choose one of the listed expiries')
        chosen = next((e for e in tracked if e['expiry'] == expiry), front)
        vix = market.vix()
        rank, _ = premium_rank(index)
        intraday, nxt = regime_latest(index, 'INTRADAY_2_4H'), regime_latest(index, 'NEXT_SESSION')
        patterns = market_patterns(index)
        stats = execution.stats() if execution.db is not None else {}
        stall = theta_stall_data(index)
        ctx = dict(vix=vix['value'] if vix['data_status'] in ('LIVE', 'DELAYED', 'MARKET_CLOSED') else None, intraday=intraday, patterns=patterns,
                   premium_rank=rank if chosen and front and chosen['expiry'] == front['expiry'] else None,
                   dte=chosen.get('trading_dte') if chosen else None, stats=stats, theta_stall=stall)
        params = DEFAULTS[index]
        account = execution.paper_account() if execution.db is not None and execution.mode == 'PAPER' else None
        available = account['available_rupees'] if account else None
        strategies = []
        for key in STRATEGIES:
            if key in SCORABLE:
                s = score_strategy(key, ctx)
            else:
                s = dict(key=key, **STRATEGIES[key], score=None, label=None, status='NOT_SCORED', factors=[], missing=[], note='This strategy does not use fit scoring.',
                         weight_used=0, weight_share=0)
            s['preview'] = build_preview(key, index, chosen['expiry'], lots, params, DLC_MAX_LOSS if key == DLC else None, available) if chosen else dict(status='NO_EXPIRY', legs=[])
            s['stats'] = stats.get(key)
            strategies.append(s)
        blockers = execution.blockers()
        day = execution.day_pnl() if execution.db is not None else None
        return dict(schema_version='1.0', engine_version=ENGINE_VERSION, index=index, server_time=iso(now), session_type=session_type, is_market_open=opened,
                    market=dict(spot=spot_q['ltp'] if spot_q else None, spot_status=spot_q['data_status'] if spot_q else 'NOT_AVAILABLE',
                                spot_change_pct=100 * (spot_q['ltp'] / spot_q['close'] - 1) if spot_q and spot_q.get('close') else None,
                                vix=vix, premium=rank, regime=dict(intraday=intraday, next_session=nxt),
                                active_patterns=[dict(pattern=p['pattern'], urgency=p['urgency']) for p in patterns]),
                    expiries=[dict(expiry=e['expiry'], trading_dte=e.get('trading_dte'), expiry_family=e.get('expiry_family'), roles=e['roles']) for e in tracked],
                    expiry=chosen['expiry'] if chosen else None, trading_dte=chosen.get('trading_dte') if chosen else None,
                    lots=lots, defaults=params, strategies=strategies, indicators=indicators.panel(index),
                    theta_stall=dict(verdict=stall.get('verdict'), count=stall.get('count'), total=stall.get('total')) if stall and stall.get('status') == 'OK' else None,
                    execution=dict(mode=execution.mode, live_orders='ENABLED_ON_SERVER' if execution.broker.enabled else 'DISABLED_ON_SERVER',
                                   can_execute=not blockers, blockers=blockers, day=day, paper_account=account, limits=execution.limits()),
                    method=dict(weights=WEIGHTS, min_weight_share=MIN_WEIGHT_SHARE, patterns=list(PATTERNS),
                                fills='Paper fills: sell at the bid, buy at the ask (LTP only when depth is missing); quotes must be LIVE. '
                                      'Real orders: LIMIT through the touch by the buffer, BUY legs first; unfilled remainders are cancelled.',
                                margin='Kite basket margin for the orders (hedge benefit counted); Real also counts existing Kite positions. Checked against Zerodha funds (Real) or paper funds (Paper) plus a safety buffer.',
                                charges='Zerodha F&O charges (brokerage, STT, exchange, SEBI, stamp, GST) on every Paper and Real fill.',
                                score_note='Fit scores are weighted rules, not probabilities of profit, and are not calibrated.'))

    @app.post('/api/v1/strategy-lab/pbs-entry')
    def pbs_entry(request: Request, index: Index = 'NIFTY', expiry: date = Query(...),
                  lots: int = Query(1, ge=1, le=50), global_risk: PbsRisk = 'UNASSESSED',
                  max_loss: float | None = Query(None, gt=0, le=10_000_000),
                  gap_override: bool = False, entry_override: bool = False):
        guard(request)
        with execution.lock:
            return execution.pbs_entry.issue(index, expiry.isoformat(), lots, global_risk, max_loss,
                                             gap_override=gap_override, entry_override=entry_override)

    @app.get('/api/v1/strategy-lab/pbs-expiry-history')
    def pbs_expiry_history(family: Literal['weekly', 'monthly']):
        snapshot = premium.history.current()
        if snapshot is None:
            return dict(as_of=None, source='NSE_EXPIRY_DAY_CONTROLS', reconciled=False,
                        reason='EXPIRY_HISTORY_UNAVAILABLE', observations=[])
        return expiry_closing_history(snapshot.as_of, family)

    @app.post('/api/v1/strategy-lab/execute')
    def execute(body: ExecuteBody, request: Request):
        guard(request)
        if body.strategy != 'DYNAMIC_LEG_CUTTING' and body.adjust_mode != 'MANUAL':
            return fail(ExecutionError('PBS_MANUAL_ONLY' if body.strategy == PBS else 'AUTO_ONLY_FOR_DYNAMIC_LEG_CUTTING', 422))
        score = next((s for s in lab(body.index, body.expiry, body.lots)['strategies'] if s['key'] == body.strategy), None)
        config = dict(adjust_mode=body.adjust_mode, max_loss=body.max_loss, max_adjustments=body.max_adjustments, cooldown_minutes=body.cooldown_minutes,
                      patterns=[p for p in (body.patterns if body.patterns is not None else PATTERNS) if p in PATTERNS],
                      short_offset=body.short_offset, wing_width=body.wing_width)
        chosen = dict(sell_ce=body.sell_ce, buy_ce=body.buy_ce, sell_pe=body.sell_pe, buy_pe=body.buy_pe)
        if body.strategy == 'IRON_CONDOR' and any(v is not None for v in chosen.values()):
            config['strikes'] = chosen
        try:
            run = execution.execute(body.strategy, body.index, body.expiry, body.lots, config,
                                    dict(score=score['score'], label=score['label'], factors=score['factors']) if score else None,
                                    pbs_approval=body.pbs_approval)
        except ExecutionError as exc:
            return fail(exc)
        return execution.view(run)

    @app.get('/api/v1/strategy-lab/condor')
    def condor_preview(index: Index = 'NIFTY', expiry: str = Query(...), lots: int = Query(1, ge=1, le=50),
                       sell_ce: float = Query(..., gt=0), buy_ce: float = Query(..., gt=0), sell_pe: float = Query(..., gt=0), buy_pe: float = Query(..., gt=0)) -> dict:
        """Live credit, max loss per side, breakevens, margin and charges for your own four iron-condor strikes."""
        if execution.tracked_info(index, expiry) is None:
            raise HTTPException(422, 'Expiry is not tracked; choose one of the listed expiries')
        account = execution.paper_account() if execution.db is not None and execution.mode == 'PAPER' else None
        return build_preview('IRON_CONDOR', index, expiry, lots, DEFAULTS[index], None, account['available_rupees'] if account else None,
                             dict(sell_ce=sell_ce, buy_ce=buy_ce, sell_pe=sell_pe, buy_pe=buy_pe))

    @app.get('/api/v1/execution/confirmations')
    def confirmations() -> dict:
        """Loss exits waiting for your answer (the popup), across every open run of both books."""
        if execution.db is None:
            return dict(status='EXECUTION_STORAGE_UNAVAILABLE', items=[])
        out = []
        for r in execution.load_runs('OPEN', mode=None):
            if r['strategy'] == DLC:
                continue
            e = execution.pending_confirm(r['id'])
            if e:
                v = execution.view(r)
                out.append(dict(e, run_id=r['id'], strategy=r['strategy'], index_symbol=r['index_symbol'], expiry=str(r['expiry']), mode=r['mode'],
                                live_net_rupees=v['totals']['net_pnl_rupees'], legs=[dict(tradingsymbol=l['tradingsymbol'], side=l['side'], quantity=l['quantity'], ltp=l['ltp'])
                                                                                     for l in v['legs'] if l['status'] == 'OPEN']))
        return dict(status='OK', items=out)

    @app.get('/api/v1/execution/runs')
    def list_runs(status: Literal['OPEN', 'CLOSED', 'ALL'] = 'OPEN', limit: int = Query(20, ge=1, le=100),
                  book: Literal['PAPER', 'LIVE', 'CURRENT', 'ALL'] = 'CURRENT') -> dict:
        if execution.db is None:
            return dict(status='EXECUTION_STORAGE_UNAVAILABLE', runs=[])
        mode = execution.mode if book == 'CURRENT' else (None if book == 'ALL' else book)
        return dict(status='OK', mode=execution.mode, book=mode or 'ALL', runs=[execution.view(r) for r in execution.load_runs(status, limit, mode=mode)])

    @app.get('/api/v1/execution/runs/{run_id}')
    def run_detail(run_id: str):
        try:
            run = execution.run(run_id)
        except ExecutionError as exc:
            return fail(exc)
        analysis = execution.analysis(run)
        view = execution.view(run)
        pbs_data = None
        if run['strategy'] == PBS and run['status'] == 'OPEN':
            config = run.get('config') or {}
            pbs_state = config.get('pbs_state') or config.get('pbs')
            if pbs_state:
                spot = view['spot'] or pbs_state['entry_spot']
                qty = min((leg['quantity'] for leg in view['legs'] if leg['status'] == 'OPEN'), default=1) or 1
                pnl_points = (view['totals']['pnl_rupees'] or 0) / qty
                pbs_data = pbs_view(pbs_state, spot, pnl_points)
        return dict(view, analysis=analysis, suggestions=execution.suggestions_for(run, analysis), exit=execution.exit_view(run),
                    broker_activity=execution.broker_orders_for(run_id) if run['mode'] == 'LIVE' else [],
                    events=execution.events_for(run_id), adjustable=run['strategy'] in STRADDLE_TYPES or run['strategy'] == 'DOUBLE_DIAGONAL',
                    diagonal=execution.dd_view(run) if run['strategy'] == 'DOUBLE_DIAGONAL' else None,
                    pbs=pbs_data,
                    auto_supported=False, adjust_modes=list(ADJUST_MODES))

    @app.get('/api/v1/execution/summary')
    def summary(index: Index = 'NIFTY') -> dict:
        if execution.db is None:
            return dict(status='EXECUTION_STORAGE_UNAVAILABLE')
        return dict(status='OK', mode=execution.mode, book=execution.mode, live_orders='ENABLED_ON_SERVER' if execution.broker.enabled else 'DISABLED_ON_SERVER',
                    day=execution.day_pnl(), stats=execution.stats(), paper_account=execution.paper_account() if execution.mode == 'PAPER' else None,
                    open_runs=len(execution.load_runs('OPEN', mode=execution.mode)), max_open_runs=execution.max_open_runs, blockers=execution.blockers(),
                    limits=execution.limits(),
                    indicators=indicators.panel(index), engine=execution.status())

    @app.get('/api/v1/execution/settings')
    def get_settings(refresh: bool = False) -> dict:
        return dict(execution.settings(force=refresh), history=execution.mode_history(), limits=execution.limits(),
                    paper_account=execution.paper_account(), charges=schedule(execution.rates))

    @app.put('/api/v1/execution/settings')
    def put_settings(body: SettingsBody, request: Request):
        guard(request)
        try:
            execution.set_limits(daily_loss_limit=body.daily_loss_limit, max_open_runs=body.max_open_runs, margin_buffer_pct=body.margin_buffer_pct)
            if body.mode is not None:
                execution.set_execution_mode(body.mode, body.confirm)
        except ExecutionError as exc:
            return fail(exc)
        return get_settings()

    @app.get('/api/v1/paper/account')
    def paper_account() -> dict:
        return dict(execution.paper_account(), accounts=execution.paper_accounts_list())

    @app.post('/api/v1/paper/account/reset')
    def paper_reset(body: PaperResetBody, request: Request):
        guard(request)
        if body.confirm.strip().upper() != 'RESET':
            return fail(ExecutionError('CONFIRMATION_REQUIRED', 422, dict(type='RESET')))
        try:
            execution.reset_paper(body.capital)
        except ExecutionError as exc:
            return fail(exc)
        return paper_account()

    @app.get('/api/v1/journal')
    def journal(book: Literal['PAPER', 'LIVE'] = 'PAPER', account_id: str | None = None, limit: int = Query(200, ge=1, le=2000)):
        try:
            return execution.journal(book, account_id, limit)
        except ExecutionError as exc:
            return fail(exc)

    @app.get('/api/v1/markets/context')
    def markets_context(index: Index = 'NIFTY') -> dict:
        """Markets tab side panel: ATM straddle against EOD history (1Y and 5Y ranks), both regime horizons and indicators."""
        rank, e = premium_rank(index)
        ranks = {}
        if e:
            for c in e['comparison'].get('cells', []):
                if c.get('metric') == 'straddle_pct_spot' and c.get('family') == 'all_nearest' and c.get('window') in ('1Y', '5Y'):
                    ranks[c['window']] = dict(percentile_rank=c.get('percentile_rank'), current_pct=c.get('current_pct'), mean_pct=c.get('mean'),
                                              n_valid=c.get('n_valid'), status=c.get('status'))
        intraday = (e or {}).get('intraday', {}).get('rolling', {}) if e else {}
        return dict(index=index, expiry=(e or {}).get('expiry'), trading_dte=(e or {}).get('trading_dte'), premium=rank, ranks=ranks,
                    premium_direction=intraday.get('direction'), premium_status=(e or {}).get('comparison', {}).get('status') if e else 'NOT_AVAILABLE',
                    premium_reason=(e or {}).get('comparison', {}).get('reason') if e else 'NO_TRACKED_EXPIRY',
                    regime=dict(intraday=regime_latest(index, 'INTRADAY_2_4H'), next_session=regime_latest(index, 'NEXT_SESSION')),
                    patterns=[dict(pattern=p['pattern'], urgency=p['urgency']) for p in market_patterns(index)], indicators=indicators.panel(index))

    @app.get('/api/v1/desk/status')
    def desk_status() -> dict:
        """Top bar: index levels, VIX, Kite and market state, execution mode and the funds of the current book."""
        with market.lock:
            now = market.clock()
            opened, session_type = market.calendar.state(now)
            idx = {}
            for i in DEFAULTS:
                q = execution.quote(market.spots.get(i))
                idx[i] = dict(spot=q['ltp'] if q else None, change_pct=100 * (q['ltp'] / q['close'] - 1) if q and q.get('close') else None,
                              data_status=q['data_status'] if q else 'NOT_AVAILABLE')
        vix = market.vix()
        live = execution.mode == 'LIVE'
        if live:
            f = execution.broker.funds() if market.authenticated else dict(status='KITE_NOT_AUTHENTICATED')
            funds = dict(book='LIVE', label='ZERODHA FUNDS', status=f.get('status'), available_rupees=f.get('available_rupees'))
        else:
            a = execution.paper_account() if execution.db is not None else dict(status='EXECUTION_STORAGE_UNAVAILABLE')
            funds = dict(book='PAPER', label='PAPER FUNDS', status=a.get('status'), available_rupees=a.get('available_rupees'), equity_rupees=a.get('equity_rupees'))
        open_runs = execution.load_runs('OPEN', limit=None) if execution.db is not None else []
        return dict(server_time=iso(now), indices=idx, vix=dict(value=vix['value'], change_pct=vix['change_pct'], data_status=vix['data_status']),
                    kite=dict(configured=market.settings.configured, authenticated=bool(market.authenticated), stream_status=market.stream_status,
                              error_code=market.error_code),
                    market=dict(open=bool(opened), session_type=session_type), mode=execution.mode, funds=funds,
                    open_live_runs=sum(r['mode'] == 'LIVE' for r in open_runs),
                    square_off_pending=sum(execution.square_off_due(r, now) for r in open_runs))

    @app.get('/api/v1/session/checks')
    def session_checks(refresh: bool = False) -> dict:
        """Sign-in page: what is ready for Paper and for Real. Paper needs Kite (live quotes and margin); Real needs all."""
        with market.lock:
            now = market.clock()
            opened, session_type = market.calendar.state(now)
            contracts = len(market.contracts)
            options = sum(1 for c in market.contracts.values() if c.get('instrument_type') in ('CE', 'PE'))
        auth = bool(market.authenticated)
        feed = auth and market.stream_status == 'CONNECTED'
        ip = execution.broker.ip_status(refresh)
        funds = execution.broker.funds(refresh) if auth else dict(status='KITE_NOT_AUTHENTICATED')
        checks = [
            dict(key='KITE_SESSION', label='Kite session', ok=auth, paper=True, real=True,
                 detail='Logged in for today' if auth else 'Log in with Kite'),
            dict(key='LIVE_FEED', label='Live feed', ok=feed, paper=True, real=True,
                 detail='Streaming' if feed else 'Feed ' + str(market.stream_status).lower().replace('_', ' ')),
            dict(key='INSTRUMENTS', label='Instruments loaded', ok=options > 0, paper=True, real=True,
                 detail='%d contracts (%d options)' % (contracts, options) if options else 'Loads after Kite login'),
            dict(key='STATIC_IP', label='Static IP match', ok=ip['status'] == 'MATCH', paper=False, real=True,
                 detail={'MATCH': 'Server IP %s is registered' % ip['current_ip'], 'NOT_CONFIGURED': 'KITE_STATIC_IP is not set on the server',
                         'INVALID_CONFIG': 'KITE_STATIC_IP is not a valid address', 'UNVERIFIED': 'Could not read the server public IP',
                         'MISMATCH': 'Server is on %s; Zerodha has %s' % (ip['current_ip'], ', '.join(ip['registered']))}[ip['status']]),
            dict(key='FUNDS', label='Funds readable', ok=funds.get('status') == 'OK', paper=False, real=True,
                 detail=('Zerodha available ' + inr(funds['available_rupees'])) if funds.get('status') == 'OK' else (funds.get('message') or funds.get('status'))),
            dict(key='REAL_SWITCH', label='Real orders enabled on server', ok=execution.broker.enabled, paper=False, real=True,
                 detail='KITE_LIVE_ORDERS_ENABLED=true' if execution.broker.enabled else 'Off on the server (KITE_LIVE_ORDERS_ENABLED)'),
            dict(key='MARKET_OPEN', label='Market open', ok=bool(opened), paper=False, real=False,
                 detail=('Open' if opened else 'Closed') + ' · ' + str(session_type).lower().replace('_', ' ')),
        ]
        return dict(server_time=iso(now), checks=checks, authenticated=auth, mode=execution.mode,
                    paper_ready=all(c['ok'] for c in checks if c['paper']), real_ready=all(c['ok'] for c in checks if c['real']),
                    paper_account=execution.paper_account() if execution.db is not None else None,
                    funds=funds, confirm_text='REAL', note='Market open is shown for information: orders are only accepted while it is open.')

    @app.get('/api/v1/execution/broker/positions')
    def broker_positions() -> dict:
        return execution.reconcile()

    @app.get('/api/v1/execution/broker/activity')
    def broker_activity(limit: int = Query(50, ge=1, le=200)) -> dict:
        return dict(rows=execution.broker_orders_for(limit=limit))

    def mutate(request, action):
        guard(request)
        try:
            run = action()
        except ExecutionError as exc:
            return fail(exc)
        return run_detail(run['id'])

    @app.post('/api/v1/execution/runs/{run_id}/apply')
    def apply(run_id: str, body: ApplyBody, request: Request):
        return mutate(request, lambda: execution.apply(run_id, [i.model_dump(exclude_none=True) for i in body.items], body.source))

    @app.post('/api/v1/execution/runs/{run_id}/legs/close')
    def close_legs(run_id: str, body: CloseLegsBody, request: Request):
        return mutate(request, lambda: execution.apply(run_id, [dict(close_leg_id=i) for i in body.leg_ids], 'MANUAL'))

    @app.post('/api/v1/execution/runs/{run_id}/close')
    def close_run(run_id: str, request: Request):
        return mutate(request, lambda: execution.close(run_id))

    @app.put('/api/v1/execution/runs/{run_id}/mode')
    def set_mode(run_id: str, body: ModeBody, request: Request):
        return mutate(request, lambda: execution.set_mode(run_id, body.adjust_mode, body.patterns, body.max_loss))

    @app.post('/api/v1/execution/runs/{run_id}/actions/{action_id}/{decision}')
    def resolve(run_id: str, action_id: str, decision: Literal['confirm', 'reject'], request: Request):
        return mutate(request, lambda: execution.resolve_action(run_id, action_id, decision == 'confirm'))
