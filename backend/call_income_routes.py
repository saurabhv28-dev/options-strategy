"""Call-income ETF accumulator routes."""
from datetime import date, datetime, timezone
from uuid import uuid4
from fastapi import HTTPException, Query
import sqlalchemy as sa
from backend.call_spread_engine import (
    KEY, INFO, ENGINE_VERSION, RULES, should_skip, pick_strikes, leg_plan,
    spread_credit, max_loss_points, preview, spread_pnl, fit_score,
)
from backend.etf_accumulator import (
    DEFAULTS as ETF_DEFAULTS, sweep_decision, buy_units, sell_units,
    holdings_summary, fifo_sell, xirr, etf_vs_sip, pledge_value,
    rough_historical_estimate,
)
from backend.call_income_storage import etf_config, etf_ledger, daily_sweeps, sip_benchmark
from backend.charges import basket_charges
from backend.execution_storage import runs, legs, events
from backend.market_calendar import IST
from backend.market_data import iso
from backend.strategy_engine import fill_price, snap


def mount_call_income(app, service, premium, regime, indicator, executor):
    """Mount call-income ETF accumulator routes onto the FastAPI app."""

    def _etf_settings():
        """Load ETF config from DB, falling back to defaults."""
        cfg = dict(ETF_DEFAULTS)
        if executor.db is None:
            return cfg
        try:
            with executor.db.connect() as con:
                for r in con.execute(sa.select(etf_config)):
                    if r.key in cfg:
                        cfg[r.key] = r.value
        except sa.exc.SQLAlchemyError:
            pass
        return cfg

    def _save_etf_setting(key, value):
        now = datetime.now(timezone.utc)
        with executor.db.begin() as con:
            con.execute(etf_config.delete().where(etf_config.c.key == key))
            con.execute(etf_config.insert().values(key=key, value=value, updated_at=now))

    def _etf_holdings():
        """Current ETF lots (FIFO order) from the ledger."""
        if executor.db is None:
            return []
        with executor.db.connect() as con:
            buys = list(con.execute(
                sa.select(etf_ledger).where(etf_ledger.c.action == 'BUY').order_by(etf_ledger.c.at)
            ).mappings())
            sells = list(con.execute(
                sa.select(etf_ledger).where(etf_ledger.c.action == 'SELL').order_by(etf_ledger.c.at)
            ).mappings())
        lots = [dict(units=int(float(b['units'])), price_per_unit=float(b['price_per_unit']),
                     at=iso(b['at'])) for b in buys]
        total_sold = sum(int(float(s['units'])) for s in sells)
        _, remaining = fifo_sell(lots, total_sold)
        return remaining

    def _cash_reserve():
        """Current cash reserve: initial + all sweeps that modified it."""
        cfg = _etf_settings()
        reserve = cfg.get('initial_reserve', ETF_DEFAULTS['initial_reserve'])
        if executor.db is None:
            return reserve
        with executor.db.connect() as con:
            row = con.execute(
                sa.select(daily_sweeps.c.reserve_after).order_by(daily_sweeps.c.trade_date.desc()).limit(1)
            ).first()
        if row:
            return float(row[0])
        return reserve

    def _month_sold_pct(today, holdings_value):
        """Percentage of holdings value sold this month so far."""
        if executor.db is None or holdings_value <= 0:
            return 0.0
        month_start = today.replace(day=1)
        with executor.db.connect() as con:
            rows = list(con.execute(
                sa.select(etf_ledger).where(
                    etf_ledger.c.action == 'SELL',
                    sa.func.date(etf_ledger.c.at) >= month_start,
                ).order_by(etf_ledger.c.at)
            ).mappings())
        total_sold_value = sum(float(r['total_rupees']) for r in rows)
        return round(total_sold_value / holdings_value * 100, 2) if holdings_value > 0 else 0.0

    # ---------------------------------------- strategy info + fit score
    @app.get('/api/v1/call-income/info')
    def call_income_info():
        return dict(key=KEY, engine_version=ENGINE_VERSION, **INFO, rules=RULES, etf_defaults=ETF_DEFAULTS)

    @app.get('/api/v1/call-income/score')
    def call_income_score(index: str = 'NIFTY'):
        with service.lock:
            vix_data = service.vix()
            vix = vix_data.get('value') if vix_data else None
            snap_data = service.snapshot(index)

        intraday = None
        try:
            intraday = regime.assessment(index).get('intraday')
        except Exception:
            pass

        gap_pct = None
        if snap_data.get('prev_close') and snap_data.get('spot'):
            gap_pct = round((snap_data['spot'] - snap_data['prev_close']) / snap_data['prev_close'] * 100, 2)

        is_event = False
        try:
            from backend.market_calendar import is_event_day
            is_event = is_event_day(date.today())
        except (ImportError, Exception):
            pass

        prem_rank = None
        try:
            prem_rank = premium.rank(index)
        except Exception:
            pass

        score, label, factors = fit_score(vix, intraday, gap_pct, prem_rank, is_event)
        skip, skip_reason = should_skip(intraday, gap_pct, is_event)

        return dict(
            index=index, score=score, label=label, factors=factors,
            skip=skip, skip_reason=skip_reason,
            note='Fit score: weighted rules, not a probability of profit.',
        )

    # ---------------------------------------- preview
    @app.get('/api/v1/call-income/preview')
    def call_income_preview(index: str = 'NIFTY', lots: int = Query(1, ge=1, le=50)):
        m = service
        with m.lock:
            info = next((e for e in premium.tracked(index) if 'NEAREST_AFTER_TODAY' in e['roles']), None)
            if not info:
                raise HTTPException(409, 'SPOT_OR_CHAIN_UNAVAILABLE')
            spot_q = m.quotes.get(m.spots.get(index))
            if not spot_q or not spot_q.get('ltp'):
                raise HTTPException(409, 'SPOT_NOT_LIVE')
            spot = spot_q['ltp']
            strikes_map = premium.strike_map(index, info['expiry'])
            sorted_strikes = sorted(strikes_map)

        sell_s, buy_s = pick_strikes(spot, sorted_strikes)
        if sell_s is None:
            raise HTTPException(409, 'No suitable strikes found for the call spread')

        with m.lock:
            sell_q = m.quotes.get(strikes_map.get(sell_s, {}).get('CE'))
            buy_q = m.quotes.get(strikes_map.get(buy_s, {}).get('CE'))

        sell_price = sell_q['ltp'] if sell_q else None
        buy_price = buy_q['ltp'] if buy_q else None
        lot_size = info.get('lot_size', 75)

        p = preview(sell_s, buy_s, sell_price, buy_price, lot_size, lots)

        sell_fp, sell_basis = fill_price('SELL', sell_q) if sell_q else (None, None)
        buy_fp, buy_basis = fill_price('BUY', buy_q) if buy_q else (None, None)

        p['legs'] = [
            dict(action='SELL', option_type='CE', strike=sell_s, price=sell_fp, price_basis=sell_basis,
                 tradingsymbol=sell_q.get('tradingsymbol') if sell_q else None,
                 quote_status=m.quote_status(sell_q) if sell_q else 'NOT_AVAILABLE'),
            dict(action='BUY', option_type='CE', strike=buy_s, price=buy_fp, price_basis=buy_basis,
                 tradingsymbol=buy_q.get('tradingsymbol') if buy_q else None,
                 quote_status=m.quote_status(buy_q) if buy_q else 'NOT_AVAILABLE'),
        ]
        p['expiry'] = info['expiry']
        p['index'] = index
        p['spot'] = spot

        if sell_fp and buy_fp:
            fills = [dict(side='SELL', price=sell_fp, quantity=lot_size * lots),
                     dict(side='BUY', price=buy_fp, quantity=lot_size * lots)]
            p['charges'] = basket_charges(fills, executor.rates)

        return p

    # ---------------------------------------- open spread (paper only)
    @app.post('/api/v1/call-income/open')
    def open_call_spread(body: dict):
        if executor.mode != 'PAPER':
            raise HTTPException(409, 'PAPER_ONLY_STRATEGY')

        index = body.get('index', 'NIFTY')
        lots = body.get('lots', 1)
        m = service
        now = m.clock()

        with m.lock:
            info = next((e for e in premium.tracked(index) if 'NEAREST_AFTER_TODAY' in e['roles']), None)
            if not info:
                raise HTTPException(409, 'SPOT_OR_CHAIN_UNAVAILABLE')
            spot_q = m.quotes.get(m.spots.get(index))
            if not spot_q or m.quote_status(spot_q) != 'LIVE':
                raise HTTPException(409, 'SPOT_NOT_LIVE')
            spot = spot_q['ltp']
            strikes_map = premium.strike_map(index, info['expiry'])

        sorted_strikes = sorted(strikes_map)
        sell_s, buy_s = pick_strikes(spot, sorted_strikes)
        if sell_s is None:
            raise HTTPException(409, 'No suitable strikes for the call spread')

        with m.lock:
            sell_token = strikes_map.get(sell_s, {}).get('CE')
            buy_token = strikes_map.get(buy_s, {}).get('CE')
            sell_q = m.quotes.get(sell_token)
            buy_q = m.quotes.get(buy_token)
            if not sell_q or m.quote_status(sell_q) != 'LIVE':
                raise HTTPException(409, 'QUOTE_NOT_LIVE')
            if not buy_q or m.quote_status(buy_q) != 'LIVE':
                raise HTTPException(409, 'QUOTE_NOT_LIVE')

        sell_fp, sell_basis = fill_price('SELL', sell_q)
        buy_fp, buy_basis = fill_price('BUY', buy_q)
        if sell_fp is None or buy_fp is None:
            raise HTTPException(409, 'QUOTE_NOT_LIVE')

        credit = spread_credit(sell_fp, buy_fp)
        if credit is not None and credit < RULES['min_credit']:
            raise HTTPException(409, 'Credit %.1f is below minimum %.1f' % (credit, RULES['min_credit']))

        lot_size = info.get('lot_size', 75)
        qty = lot_size * lots
        run_id = str(uuid4())
        config = dict(sell_strike=sell_s, buy_strike=buy_s, lots=lots, lot_size=lot_size,
                      entry_credit=credit, rules=dict(RULES, close_time=str(RULES['close_time']),
                                                       entry_start=str(RULES['entry_start']),
                                                       entry_end=str(RULES['entry_end'])))

        with executor.db.begin() as con:
            con.execute(runs.insert().values(
                id=run_id, strategy=KEY, index_symbol=index, expiry=info['expiry'],
                mode='PAPER', status='OPEN', config=config,
                opened_at=now, engine_version=ENGINE_VERSION,
            ))
            for action, opt_type, strike in leg_plan(sell_s, buy_s):
                fp, basis = (sell_fp, sell_basis) if action == 'SELL' else (buy_fp, buy_basis)
                token = strikes_map.get(strike, {}).get(opt_type)
                sym = (m.quotes.get(token) or {}).get('tradingsymbol', '')
                entry_charges = basket_charges(
                    [dict(side=action, price=fp, quantity=qty)], executor.rates
                )
                con.execute(legs.insert().values(
                    id=str(uuid4()), run_id=run_id, instrument_token=token or 0,
                    tradingsymbol=sym, strike=strike, option_type=opt_type,
                    side=action, lots=lots, lot_size=lot_size, quantity=qty,
                    entry_price=fp, entry_basis=basis, entry_at=now,
                    status='OPEN', segment=0, opened_by='ENTRY',
                    entry_charges=entry_charges['total'] if entry_charges else 0,
                ))
            con.execute(events.insert().values(
                id=str(uuid4()), run_id=run_id, at=now, kind='OPEN',
                record=dict(strategy=KEY, credit=credit, sell=sell_s, buy=buy_s,
                            spot=spot, lots=lots),
            ))

        executor.refresh_tokens()
        return executor.run(run_id)

    # ---------------------------------------- close spread
    @app.post('/api/v1/call-income/{run_id}/close')
    def close_call_spread(run_id: str):
        run = executor.run(run_id)
        if run['strategy'] != KEY:
            raise HTTPException(409, 'Not a call-income spread')
        if run['status'] != 'OPEN':
            raise HTTPException(409, 'RUN_CLOSED')

        m = service
        now = m.clock()
        total_pnl = 0.0

        with executor.db.begin() as con:
            for leg in run['legs']:
                if leg['status'] != 'OPEN':
                    continue
                with m.lock:
                    q = executor.exit_quote(leg['instrument_token'])
                fp, basis = fill_price('BUY' if leg['side'] == 'SELL' else 'SELL', q) if q else (None, None)
                if fp is None:
                    fp = q['ltp'] if q else 0
                    basis = 'LTP'
                pts = (leg['entry_price'] - fp) if leg['side'] == 'SELL' else (fp - leg['entry_price'])
                total_pnl += pts * leg['quantity']
                exit_charges = basket_charges(
                    [dict(side='BUY' if leg['side'] == 'SELL' else 'SELL', price=fp, quantity=leg['quantity'])],
                    executor.rates,
                )
                con.execute(legs.update().where(legs.c.id == leg['id']).values(
                    exit_price=fp, exit_basis=basis, exit_at=now, status='CLOSED',
                    closed_by='MANUAL', exit_charges=exit_charges['total'] if exit_charges else 0,
                ))
            con.execute(runs.update().where(runs.c.id == run_id).values(
                status='CLOSED', closed_at=now, realized_pnl=round(total_pnl, 2),
            ))
            con.execute(events.insert().values(
                id=str(uuid4()), run_id=run_id, at=now, kind='CLOSE',
                record=dict(reason='MANUAL', pnl=round(total_pnl, 2)),
            ))

        executor.refresh_tokens()
        return executor.run(run_id)

    # ---------------------------------------- ETF settings
    @app.get('/api/v1/call-income/etf/settings')
    def etf_settings():
        return _etf_settings()

    @app.put('/api/v1/call-income/etf/settings')
    def update_etf_settings(body: dict):
        allowed = set(ETF_DEFAULTS)
        for k, v in body.items():
            if k in allowed:
                _save_etf_setting(k, v)
        return _etf_settings()

    # ---------------------------------------- ETF holdings / ledger
    @app.get('/api/v1/call-income/etf/holdings')
    def etf_holdings():
        lots = _etf_holdings()
        summary = holdings_summary(lots)
        cfg = _etf_settings()
        etf_price = None
        try:
            with service.lock:
                q = service.quotes.get(service.spots.get(cfg['etf_symbol']))
                if q:
                    etf_price = q.get('ltp')
        except Exception:
            pass
        value = summary['total_units'] * etf_price if etf_price and summary['total_units'] else 0
        pl = pledge_value(summary['total_units'], etf_price, cfg.get('pledge_haircut_pct'))
        return dict(
            etf_symbol=cfg['etf_symbol'],
            **summary,
            current_price=etf_price,
            current_value=round(value, 2),
            unrealized_gain=round(value - summary['total_invested'], 2) if value else None,
            pledge=pl,
            reserve=_cash_reserve(),
            lots=lots[:20],
        )

    @app.get('/api/v1/call-income/etf/ledger')
    def get_etf_ledger(limit: int = Query(50, ge=1, le=200)):
        if executor.db is None:
            return []
        with executor.db.connect() as con:
            rows = list(con.execute(
                sa.select(etf_ledger).order_by(etf_ledger.c.at.desc()).limit(limit)
            ).mappings())
        return [dict(r, units=float(r['units']), price_per_unit=float(r['price_per_unit']),
                     total_rupees=float(r['total_rupees']), at=iso(r['at'])) for r in rows]

    # ---------------------------------------- daily sweep
    @app.get('/api/v1/call-income/sweeps')
    def get_sweeps(limit: int = Query(30, ge=1, le=100)):
        if executor.db is None:
            return []
        with executor.db.connect() as con:
            rows = list(con.execute(
                sa.select(daily_sweeps).order_by(daily_sweeps.c.trade_date.desc()).limit(limit)
            ).mappings())
        return [dict(r, gross_pnl=float(r['gross_pnl']), charges=float(r['charges']),
                     net_pnl=float(r['net_pnl']), amount_rupees=float(r['amount_rupees']),
                     etf_units=float(r['etf_units']) if r.get('etf_units') else None,
                     etf_price=float(r['etf_price']) if r.get('etf_price') else None,
                     reserve_before=float(r['reserve_before']),
                     reserve_after=float(r['reserve_after']),
                     at=iso(r['at'])) for r in rows]

    @app.post('/api/v1/call-income/sweep')
    def run_sweep(body: dict = None):
        """Execute the daily sweep: compute today's P&L and buy/sell ETF accordingly."""
        body = body or {}
        today = date.today()
        etf_price = body.get('etf_price')  # allow override for paper testing
        if etf_price is None:
            etf_price = 250.0  # fallback; in production read from Kite

        cfg = _etf_settings()
        now = datetime.now(timezone.utc)

        # check for duplicate
        with executor.db.connect() as con:
            existing = con.execute(
                sa.select(daily_sweeps).where(daily_sweeps.c.trade_date == today)
            ).first()
        if existing:
            raise HTTPException(409, 'Sweep already done for today')

        # sum today's closed call-income runs
        with executor.db.connect() as con:
            today_runs = list(con.execute(
                sa.select(runs).where(
                    runs.c.strategy == KEY,
                    runs.c.status == 'CLOSED',
                    sa.func.date(runs.c.closed_at) == today,
                )
            ).mappings())

        run_pnls = []
        gross = 0.0
        charges_total = 0.0
        for r in today_runs:
            rr = executor.run(r['id'])
            g = rr.get('realized_pnl') or 0
            c = rr.get('charges_rupees') or 0
            gross += g
            charges_total += c
            run_pnls.append(dict(run_id=r['id'], gross=g, charges=c, net=round(g - c, 2)))

        net = round(gross - charges_total, 2)
        reserve = _cash_reserve()
        lots = _etf_holdings()
        summary = holdings_summary(lots)
        holdings_value = summary['total_units'] * etf_price if etf_price else 0
        month_sold = _month_sold_pct(today, holdings_value)

        action, amount, reserve_after = sweep_decision(net, reserve, holdings_value, month_sold, cfg)

        etf_units = None
        sweep_id = str(uuid4())

        with executor.db.begin() as con:
            if action == 'BUY_ETF' and amount > 0:
                units, cost = buy_units(amount, etf_price)
                if units > 0:
                    etf_units = units
                    con.execute(etf_ledger.insert().values(
                        id=str(uuid4()), etf_symbol=cfg['etf_symbol'], action='BUY',
                        units=units, price_per_unit=etf_price, total_rupees=cost,
                        source='SWEEP', sweep_id=sweep_id, at=now,
                    ))
            elif action == 'SELL_ETF' and amount > 0:
                units, proceeds = sell_units(amount, etf_price, summary['total_units'])
                if units > 0:
                    etf_units = units
                    con.execute(etf_ledger.insert().values(
                        id=str(uuid4()), etf_symbol=cfg['etf_symbol'], action='SELL',
                        units=units, price_per_unit=etf_price, total_rupees=proceeds,
                        source='SELL_FOR_LOSS', sweep_id=sweep_id, at=now,
                    ))

            con.execute(daily_sweeps.insert().values(
                id=sweep_id, trade_date=today, gross_pnl=gross, charges=charges_total,
                net_pnl=net, action=action, amount_rupees=amount,
                etf_units=etf_units, etf_price=etf_price,
                reserve_before=reserve, reserve_after=reserve_after,
                strategy_runs=run_pnls, at=now,
            ))

        return dict(trade_date=str(today), net_pnl=net, action=action, amount=amount,
                    etf_units=etf_units, reserve_after=reserve_after)

    # ---------------------------------------- SIP comparison
    @app.get('/api/v1/call-income/etf/comparison')
    def etf_comparison():
        cfg = _etf_settings()
        lots = _etf_holdings()
        summary = holdings_summary(lots)

        etf_price = 250.0
        try:
            with service.lock:
                q = service.quotes.get(service.spots.get(cfg['etf_symbol']))
                if q and q.get('ltp'):
                    etf_price = q['ltp']
        except Exception:
            pass

        # ETF cashflows from ledger
        etf_cashflows = []
        if executor.db:
            with executor.db.connect() as con:
                for r in con.execute(sa.select(etf_ledger).order_by(etf_ledger.c.at)).mappings():
                    amt = float(r['total_rupees'])
                    d = r['at'].date() if hasattr(r['at'], 'date') else date.today()
                    if r['action'] == 'BUY':
                        etf_cashflows.append((d, -amt))
                    else:
                        etf_cashflows.append((d, amt))

        current_etf_value = summary['total_units'] * etf_price

        # SIP cashflows
        sip_cashflows = []
        sip_units = 0.0
        sip_monthly = cfg.get('sip_monthly_amount', ETF_DEFAULTS['sip_monthly_amount'])
        if executor.db:
            with executor.db.connect() as con:
                sip_rows = list(con.execute(
                    sa.select(sip_benchmark).order_by(sip_benchmark.c.month)
                ).mappings())
            for r in sip_rows:
                d = r['month'] if isinstance(r['month'], date) else date.fromisoformat(str(r['month']))
                sip_cashflows.append((d, -float(r['invested_rupees'])))
                sip_units += float(r['units'])

        current_sip_value = sip_units * etf_price

        today = date.today()
        if etf_cashflows or sip_cashflows:
            comparison = etf_vs_sip(etf_cashflows, sip_cashflows, current_etf_value, current_sip_value, today)
        else:
            comparison = dict(etf=dict(invested=0, current_value=0, gain=0, gain_pct=None, xirr_pct=None),
                              sip=dict(invested=0, current_value=0, gain=0, gain_pct=None, xirr_pct=None))

        return dict(
            etf_symbol=cfg['etf_symbol'],
            etf=dict(**summary, current_price=etf_price, current_value=round(current_etf_value, 2)),
            sip=dict(monthly_amount=sip_monthly, total_units=round(sip_units, 2), current_value=round(current_sip_value, 2)),
            comparison=comparison,
            pledge=pledge_value(summary['total_units'], etf_price, cfg.get('pledge_haircut_pct')),
        )

    # ---------------------------------------- positions (call-income runs)
    @app.get('/api/v1/call-income/runs')
    def call_income_runs(status: str = Query(None), limit: int = Query(20, ge=1, le=100)):
        all_runs = executor.load_runs(status=status, limit=limit)
        return [r for r in all_runs if r.get('strategy') == KEY]

    @app.get('/api/v1/call-income/runs/{run_id}')
    def call_income_run(run_id: str):
        run = executor.run(run_id)
        if run['strategy'] != KEY:
            raise HTTPException(404, 'Not a call-income spread')
        return executor.view(run) if run['status'] == 'OPEN' else run

    # ---------------------------------------- historical estimate
    @app.get('/api/v1/call-income/estimate')
    def historical_estimate():
        """Rough multi-year estimate from daily VIX (approximation, clearly labelled)."""
        return dict(
            status='NOT_AVAILABLE',
            note='Historical estimates require recorded 1-minute feed data (available since 23 Nov) '
                 'or daily VIX history. Use /api/v1/call-income/estimate/vix with VIX data for a rough approximation.',
            approximation=True,
        )
