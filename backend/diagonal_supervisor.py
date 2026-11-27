"""Double diagonal lifecycle on the execution service (mixin): setup preview, Paper entry, weekly re-entry, hard rules
every 2 seconds, monitoring every minute, recommendations and the multi-week dashboard.

Unlike the intraday strategies this run is held overnight and across weeks, so the 3:15 PM square-off does not apply to
it. Its own hard rules (applied in every mode, even at a loss) are:
  * the run's max loss on its cumulative net P&L (all weekly cycles plus the hedges, after charges),
  * a weekly short is bought back at 2x its sell price,
  * legs that expire today are closed at 3:15 PM (no settlement risk); on the hedges' expiry day everything closes,
  * the overnight limit: from 2:50 PM, if an overnight gap scenario would lose more than the limit, the weekly shorts are
    closed at 3:15 PM and the hedges are kept.
Profit booking of the weekly shorts is automatic in AUTO and suggested in MANUAL; defensive rolls and re-entry are
always your decision. The strategy is Paper only: a Real-money entry is refused.
"""
import time as _time
from datetime import date, datetime, timedelta, timezone

from backend import diagonal_engine as E
from backend.market_calendar import IST

R = E.RULES
HARD_SOURCES = ('DD:SHORT_STOP', 'DD:OVERNIGHT', 'STOP_LOSS', 'DD:EXPIRY_DAY')


def _err(code, status=409, detail=None):
    from backend.execution_service import ExecutionError
    return ExecutionError(code, status, detail)


class DiagonalManager:
    # ------------------------------------------------------------ subscriptions for previews
    def dd_watch(self, tokens):
        now = _time.monotonic()
        if not hasattr(self, '_dd_watch'):
            self._dd_watch = {}
        for t in tokens:
            if t:
                self._dd_watch[t] = now + 180
        for t in [t for t, until in self._dd_watch.items() if until < now]:
            self._dd_watch.pop(t, None)

    def dd_watched(self):
        now = _time.monotonic()
        return {t for t, until in getattr(self, '_dd_watch', {}).items() if until >= now}

    # ------------------------------------------------------------ market context
    def dd_listed(self, index):
        with self.market.lock:
            return {e['expiry']: dict(dte=e.get('trading_dte'), family=e.get('expiry_family')) for e in self.market.expiries(index)}

    def dd_default_expiries(self, index, listed, today):
        later = [e for e in sorted(listed) if e > today]
        weekly = later[0] if later else None
        hedge = None
        if weekly:
            wd = listed[weekly].get('dte') or 0
            monthly = [e for e in later if e > weekly and listed[e].get('family') == 'monthly']
            hedge = next((e for e in monthly if (listed[e].get('dte') or 0) - wd >= R['min_hedge_gap_days']), monthly[0] if monthly else None)
        return weekly, hedge

    def dd_row(self, index, expiry, kind, strike, action, lots):
        """Quote row for one leg (market.lock held)."""
        strikes = self.premium.strike_map(index, expiry)
        token = (strikes.get(float(strike)) or {}).get(kind) if strike is not None else None
        q = self.quote(token) if token else None
        price, basis = self.dd_fill_price(action, q)
        live = bool(q and q['data_status'] == 'LIVE')
        c = self.market.contracts.get(token, {}) if token else {}
        lot = self.lot_size(token) if token else None
        return dict(role='HEDGE' if action == 'BUY' else 'WEEKLY', action=action, option_type=kind, strike=strike, expiry=expiry, lots=lots,
                    quantity=lots * lot if lot else None, lot_size=lot, token=token, tradingsymbol=c.get('tradingsymbol'),
                    price=price if live else None, indicative_price=price, price_basis=basis, quote_status=q['data_status'] if q else 'NOT_AVAILABLE',
                    bid=q.get('bid') if q else None, ask=q.get('ask') if q else None, ltp=q.get('ltp') if q else None, oi=q.get('oi') if q else None,
                    limit=self.broker.limit_price(action, q, float(c.get('tick_size') or 0.05)) if live else None)

    @staticmethod
    def dd_fill_price(action, q):
        from backend.strategy_engine import fill_price
        return fill_price(action, q)

    def dd_regimes(self, index):
        out = []
        if self.regime is None:
            return out
        try:
            with self.regime.lock:
                for h, label in (('NEXT_SESSION', 'Next session'), ('MULTI_SESSION_3_5', '3-5 sessions')):
                    a = self.regime.latest.get((index, h))
                    if a:
                        out.append(dict(direction=a.get('direction'), conviction=a.get('conviction'), volatility_trend=a.get('volatility_trend'), horizon_label=label))
        except Exception:
            pass
        return out

    # ------------------------------------------------------------ analytics shared by preview and open runs
    def dd_analyse(self, index, eng_legs, spot, local, costs=0.0):
        legs = E.enrich(eng_legs, spot, local)
        curve, weekly = E.expiry_curve(legs, spot)
        cov = E.coverage(legs, spot)
        if weekly:
            w, wm = E.weekly_horizon(legs)
            tail = [E.change_at(legs, spot * (1 + k / 100), minutes_ahead=wm, settle={w}, vol_mult=0.01) for k in (-15, -10, -6, -3, 3, 6, 10, 15)]
            cov['worst_no_time_value_rupees'] = round(min(tail), 2)
        return dict(legs=legs, greeks=E.greeks(legs, spot), stress=E.stress_now(legs, spot), gap=E.gap_risk(legs, spot, index, local),
                    curve=curve, coverage=cov, economics=E.economics(legs, spot, costs), term=E.term_structure(legs))

    @staticmethod
    def _iv_out(legs):
        return [dict(strike=l['strike'], kind=l['kind'], expiry=l['expiry'], side=l['side'], iv=round(100 * l['iv'], 2), iv_source=l['iv_source']) for l in legs]

    # ------------------------------------------------------------ setup preview
    def dd_preview(self, index, sel, available=None):
        now = self.market.clock()
        local = now.astimezone(IST)
        today = str(local.date())
        listed = self.dd_listed(index)
        dw, dh = self.dd_default_expiries(index, listed, today)
        we, he = sel.get('weekly_expiry') or dw, sel.get('hedge_expiry') or dh
        out = dict(engine_version=E.ENGINE_VERSION, index=index, server_time=now.isoformat(), rules=dict((k, (str(v) if hasattr(v, 'hour') else v)) for k, v in R.items()),
                   expiries=[dict(expiry=e, trading_dte=x['dte'], expiry_family=x['family']) for e, x in sorted(listed.items())],
                   weekly_expiry=we, hedge_expiry=he, strategy=dict(key=E.KEY, **E.INFO))
        if not we or not he:
            return dict(out, status='NO_EXPIRIES', legs=[], errors=['NO_EXPIRIES'], warnings=[])
        with self.market.lock:
            spot_q = self.quote(self.market.spots.get(index))
            ws, hs = sorted(self.premium.strike_map(index, we)), sorted(self.premium.strike_map(index, he))
        spot = spot_q['ltp'] if spot_q else None
        out.update(spot=spot, spot_status=spot_q['data_status'] if spot_q else 'NOT_AVAILABLE', weekly_strikes=ws, hedge_strikes=hs)
        if not spot or not ws or not hs:
            return dict(out, status='SPOT_OR_CHAIN_UNAVAILABLE', legs=[], errors=['SPOT_OR_CHAIN_UNAVAILABLE'], warnings=[])
        d = E.default_strikes(spot, ws, hs, index)
        pick = {k: float(sel[k]) if sel.get(k) is not None else d[k] for k in ('buy_ce', 'sell_ce', 'sell_pe', 'buy_pe')}
        lots = {k: int(sel.get(k + '_lots') or sel.get('lots') or 1) for k in ('buy_ce', 'sell_ce', 'sell_pe', 'buy_pe')}
        full = dict(pick, hedge_expiry=he, weekly_expiry=we, **{k + '_lots': v for k, v in lots.items()})
        errors, warnings = E.validate(full, dict(listed=listed, strikes={we: set(ws), he: set(hs)}, today=today, spot=spot, max_lots=50))
        out.update(defaults=d, selection=full)
        with self.market.lock:
            rows = [self.dd_row(index, he, 'CE', pick['buy_ce'], 'BUY', lots['buy_ce']), self.dd_row(index, we, 'CE', pick['sell_ce'], 'SELL', lots['sell_ce']),
                    self.dd_row(index, we, 'PE', pick['sell_pe'], 'SELL', lots['sell_pe']), self.dd_row(index, he, 'PE', pick['buy_pe'], 'BUY', lots['buy_pe'])]
        self.dd_watch([r['token'] for r in rows])
        lot = next((r['lot_size'] for r in rows if r['lot_size']), None)
        for r in rows:
            r['est_cash_rupees'] = round((r['price'] if r['action'] == 'SELL' else -r['price']) * r['quantity'], 2) if r['price'] is not None and r['quantity'] else None
        public = [{k: v for k, v in r.items() if k != 'token'} for r in rows]
        out.update(legs=public, lot_size=lot, errors=errors, warnings=warnings)
        if any(r['price'] is None for r in rows) or not lot:
            return dict(out, status='QUOTES_INCOMPLETE')
        hedge_cost = sum(r['price'] * r['quantity'] for r in rows if r['action'] == 'BUY')
        credit = sum(r['price'] * r['quantity'] for r in rows if r['action'] == 'SELL')
        charges = self.charges_estimate(index, [dict(action=r['action'], price=r['price'], quantity=r['quantity']) for r in rows], lot)
        liq, spread_cost = E.liquidity([dict(leg='%s %s %g %s' % (r['action'], r['expiry'], r['strike'], r['option_type']), side=r['action'], bid=r['bid'], ask=r['ask'],
                                             price=r['price'], qty=r['quantity'], oi=r['oi']) for r in rows])
        costs = (charges['round_trip_rupees'] or 0) + spread_cost / 2
        eng = [dict(side=r['action'], kind=r['option_type'], strike=r['strike'], expiry=r['expiry'], dte=listed[r['expiry']]['dte'], qty=r['quantity'],
                    price=r['price'], entry=r['price'], role=r['role']) for r in rows]
        a = self.dd_analyse(index, eng, spot, local, costs)
        vix = self.market.vix()
        fit = E.fit_score(dict(vix=vix['value'] if vix.get('data_status') in ('LIVE', 'DELAYED', 'MARKET_CLOSED') else None, regimes=self.dd_regimes(index),
                               term=a['term'], coverage=a['coverage']['verdict'], carry_ratio=a['economics'].get('carry_ratio')))
        orders = [dict(tradingsymbol=r['tradingsymbol'], side=r['action'], quantity=r['quantity'], price=r['limit'] or r['price']) for r in rows]
        if self.mode == 'PAPER':
            acct = available if available is not None else self.paper_account()['available_rupees']
            margin = self.broker.paper_affordability(orders, acct, cache_key=('DD', tuple((o['tradingsymbol'], o['side'], o['quantity']) for o in orders)))
        else:
            margin = dict(status='PAPER_ONLY_STRATEGY')
        blockers = self.blockers() + (['PAPER_ONLY_STRATEGY'] if self.mode == 'LIVE' else [])
        return dict(out, status='OK', hedge_cost_rupees=round(hedge_cost, 2), weekly_credit_rupees=round(credit, 2), net_cash_rupees=round(credit - hedge_cost, 2),
                    charges=charges, liquidity=liq, exit_spread_cost_rupees=round(spread_cost / 2, 2), costs_rupees=round(costs, 2),
                    greeks=a['greeks'], stress=a['stress'], gap=a['gap'], curve=a['curve'], coverage=a['coverage'], economics=a['economics'], term=a['term'],
                    iv=self._iv_out(a['legs']), fit=fit, margin=margin, suggested_max_loss=round(max(1000.0, -1.1 * a['coverage'].get('worst_no_time_value_rupees', -1000)), -2),
                    blockers=blockers, can_execute=not blockers and not errors)

    # ------------------------------------------------------------ entry (Paper only)
    def dd_execute(self, index, sel, cfg):
        if self.db is None:
            raise _err('EXECUTION_STORAGE_UNAVAILABLE', 503)
        if self.mode == 'LIVE':
            raise _err('PAPER_ONLY_STRATEGY', 422, dict(hint='The double diagonal runs in Paper until its risk and margin figures are validated'))
        if not cfg.get('max_loss') or float(cfg['max_loss']) <= 0:
            raise _err('MAX_LOSS_REQUIRED', 422)
        blocked = self.blockers()
        if blocked:
            raise _err(blocked[0], 409, dict(blockers=blocked))
        p = self.dd_preview(index, sel)
        if p.get('errors'):
            raise _err(p['errors'][0], 422, dict(errors=p['errors']))
        if p['status'] != 'OK':
            raise _err(p['status'], 409)
        limit = float(cfg.get('overnight_limit') or cfg['max_loss'])
        if -p['gap']['worst_rupees'] > limit:
            raise _err('OVERNIGHT_RISK_ABOVE_LIMIT', 409, dict(gap=p['gap'], overnight_limit=limit))
        from backend.execution_storage import runs
        from uuid import uuid4
        s = p['selection']
        with self.lock:
            with self.market.lock:
                fills = [self._fill(index, s['hedge_expiry'], 'BUY', 'CE', s['buy_ce'], s['buy_ce_lots']),
                         self._fill(index, s['weekly_expiry'], 'SELL', 'CE', s['sell_ce'], s['sell_ce_lots']),
                         self._fill(index, s['weekly_expiry'], 'SELL', 'PE', s['sell_pe'], s['sell_pe_lots']),
                         self._fill(index, s['hedge_expiry'], 'BUY', 'PE', s['buy_pe'], s['buy_pe_lots'])]
                spot_q = self.quote(self.market.spots.get(index))
            aff = self.broker.paper_affordability([dict(tradingsymbol=f['tradingsymbol'], side=f['side'], quantity=f['quantity'], price=f['limit'] or f['price']) for f in fills],
                                                  self.paper_account()['available_rupees'])
            if aff['status'] != 'OK':
                raise _err(aff['status'], 409, aff)
            run_id, now = str(uuid4()), self.market.clock()
            hedge_iv = {x['kind']: x['iv'] for x in p['iv'] if x['side'] == 'BUY'}
            config = dict(adjust_mode='MANUAL', manage=cfg.get('manage') or 'MANUAL', max_loss=float(cfg['max_loss']), overnight_limit=limit,
                          weekly_target_pct=float(cfg.get('weekly_target_pct') or R['weekly_target_pct']), short_stop_mult=float(cfg.get('short_stop_mult') or R['short_stop_mult']),
                          lots=min(s['sell_ce_lots'], s['sell_pe_lots']), hedge_expiry=s['hedge_expiry'], weekly_expiry=s['weekly_expiry'], cycle=1,
                          strikes={k: s[k] for k in ('buy_ce', 'sell_ce', 'sell_pe', 'buy_pe')}, leg_lots={k: s[k + '_lots'] for k in ('buy_ce', 'sell_ce', 'sell_pe', 'buy_pe')},
                          entry_spot=spot_q['ltp'] if spot_q else None, hedge_iv_entry=hedge_iv, hedge_cost=p['hedge_cost_rupees'],
                          margin_at_entry=dict(required_rupees=aff['margin']['required_rupees'], available_rupees=aff['available_rupees'], book='PAPER'),
                          margin_blocked=aff['margin']['required_rupees'], holding='MULTI_WEEK')
            score = dict(score=p['fit']['score'], label=p['fit']['label'], factors=p['fit']['factors'])
            with self.db.begin() as con:
                con.execute(runs.insert().values(id=run_id, strategy=E.KEY, index_symbol=index, expiry=date.fromisoformat(s['hedge_expiry']), mode='PAPER', status='OPEN',
                                                 config=config, entry_score=score, opened_at=now, engine_version=E.ENGINE_VERSION))
                for f in fills:
                    self._insert_leg(con, run_id, f, now, 0, 'ENTRY')
                self.event(con, run_id, 'ENTRY', dict(message='Paper double diagonal opened: cycle 1 (weekly %s, hedges %s)' % (s['weekly_expiry'], s['hedge_expiry']),
                                                      spot=config['entry_spot'], mode='PAPER', cycle=1,
                                                      fills=[dict(side=f['side'], tradingsymbol=f['tradingsymbol'], quantity=f['quantity'], price=f['price'], basis=f['basis']) for f in fills],
                                                      gap=p['gap'], coverage=p['coverage']['verdict']), 'FILLED', now)
            self.refresh_tokens()
        return self.run(run_id)

    # ------------------------------------------------------------ position pieces
    def dd_hedges(self, run, kind=None):
        return [l for l in run['legs'] if l['status'] == 'OPEN' and l['side'] == 'BUY' and l['expiry'] == str(run['expiry']) and (kind is None or l['option_type'] == kind)]

    def dd_shorts(self, run, kind=None):
        return [l for l in run['legs'] if l['status'] == 'OPEN' and l['side'] == 'SELL' and (kind is None or l['option_type'] == kind)]

    def dd_check_open(self, run, it, exp):
        """A new leg on a double diagonal: inside the hedges' expiry, and every short covered by an open hedge."""
        listed = self.dd_listed(run['index_symbol'])
        today = str(self.market.clock().astimezone(IST).date())
        if exp not in listed:
            raise _err('EXPIRY_NOT_LISTED', 422, dict(expiry=exp))
        if exp > str(run['expiry']):
            raise _err('WEEKLY_AFTER_HEDGE_EXPIRY', 422)
        if it.get('action') == 'SELL':
            if exp <= today:
                raise _err('WEEKLY_EXPIRES_TODAY', 422)
            kind, strike = it['option_type'], float(it['strike'])
            hedges = self.dd_hedges(run, kind)
            covered = [h for h in hedges if (h['strike'] >= strike if kind == 'CE' else h['strike'] <= strike)]
            if not covered:
                raise _err('SHORT_OUTSIDE_HEDGE', 422, dict(option_type=kind, strike=strike))
            lots = int(it.get('lots') or run['config']['lots'])
            if sum(l['lots'] for l in self.dd_shorts(run, kind)) + lots > sum(h['lots'] for h in covered):
                raise _err('SHORTS_EXCEED_HEDGE', 422, dict(option_type=kind))

    def dd_eng_legs(self, run, v):
        listed = self.dd_listed(run['index_symbol'])
        out = []
        for l in v['legs']:
            if l['status'] != 'OPEN' or l['ltp'] is None:
                continue
            out.append(dict(side=l['side'], kind=l['option_type'], strike=l['strike'], expiry=l['expiry'], dte=(listed.get(l['expiry']) or {}).get('dte'),
                            qty=l['quantity'], price=l['ltp'], entry=l['entry_price'], role='HEDGE' if l['expiry'] == str(run['expiry']) and l['side'] == 'BUY' else 'WEEKLY',
                            id=l['id']))
        return out

    def dd_cycles(self, run, v):
        """Each weekly cycle (legs grouped by their weekly expiry): credit, realized and open P&L, charges and outcome."""
        groups = {}
        for l in v['legs']:
            if l['side'] == 'BUY' and l['expiry'] == str(run['expiry']):
                continue
            groups.setdefault(l['expiry'], []).append(l)
        out = []
        for n, (exp, ls) in enumerate(sorted(groups.items()), start=1):
            credit = sum(l['entry_price'] * l['quantity'] for l in ls if l['side'] == 'SELL')
            realized = sum(l['pnl_rupees'] or 0 for l in ls if l['status'] == 'CLOSED')
            open_pnl = sum(l['pnl_rupees'] or 0 for l in ls if l['status'] == 'OPEN')
            charges = sum((l.get('entry_charges') or 0) + (l.get('exit_charges') or 0) for l in ls)
            how = sorted({str(l['closed_by']) for l in ls if l['status'] == 'CLOSED' and l.get('closed_by')})
            out.append(dict(cycle=n, weekly_expiry=exp, status='OPEN' if any(l['status'] == 'OPEN' for l in ls) else 'CLOSED', credit_rupees=round(credit, 2),
                            realized_rupees=round(realized, 2), open_rupees=round(open_pnl, 2), charges_rupees=round(charges, 2),
                            net_rupees=round(realized + open_pnl - charges, 2), kept_pct=round(100 * (realized + open_pnl) / credit, 1) if credit else None, closed_by=how,
                            legs=[dict(id=l['id'], side=l['side'], option_type=l['option_type'], strike=l['strike'], lots=l['lots'], entry=l['entry_price'],
                                       exit=l.get('exit_price'), ltp=l.get('ltp'), status=l['status'], closed_by=l.get('closed_by')) for l in ls]))
        return out

    # ------------------------------------------------------------ hard rules (fast lane, every 2 s)
    def dd_close_legs(self, run, leg_ids, source, now, reason):
        key = (run['id'], source)
        if not leg_ids or not self._due(key, now):
            return False
        try:
            self.apply(run['id'], [dict(close_leg_id=i) for i in leg_ids], source)
            self._note(run['id'], 'EXIT', reason, code=source, rule='HARD')
        except Exception as exc:
            self._failed(key, now)
            self._alert_once(run['id'], 'EXIT_FAILED_' + source, '%s could not complete: %s. Retrying.' % (reason, getattr(exc, 'code', type(exc).__name__)))
            raise
        return True

    def dd_fast(self, run, v, now):
        cfg, rid = run['config'], run['id']
        net = v['totals']['net_pnl_rupees']
        today = str(self._local(now).date())
        if cfg.get('max_loss') and net is not None and net <= -float(cfg['max_loss']):
            self.hard_close(run, 'STOP_LOSS', now, 'Cycle net P&L ₹%.0f reached the max loss ₹%.0f (all weekly cycles and the hedges)' % (net, float(cfg['max_loss'])))
            return
        if self.after(R['expiry_close'], now):
            if str(run['expiry']) == today:
                self.hard_close(run, 'DD:EXPIRY_DAY', now, 'Hedges expire today: everything closes at 3:15 PM')
                return
            expiring = [l['id'] for l in run['legs'] if l['status'] == 'OPEN' and l['expiry'] == today]
            if expiring and self.dd_close_legs(run, expiring, 'DD:EXPIRY_DAY', now, 'Weekly legs expiring today are closed at 3:15 PM, never left to settlement'):
                return
            st = self.xs(run)
            if (st.get('dd') or {}).get('overnight_breach') and self.dd_shorts(run):
                self.dd_close_legs(run, [l['id'] for l in self.dd_shorts(run)], 'DD:OVERNIGHT', now,
                                   'Overnight limit: a %.1f%% gap would lose ₹%.0f, over the ₹%.0f limit. Weekly shorts closed; hedges kept.' %
                                   (st['dd']['gap']['gap_pct'], -st['dd']['gap']['worst_rupees'], float(cfg.get('overnight_limit') or cfg['max_loss'])))
                return
        mult = float(cfg.get('short_stop_mult') or R['short_stop_mult'])
        hit = [l for l in v['legs'] if l['status'] == 'OPEN' and l['side'] == 'SELL' and l['ltp'] is not None and l['ltp'] >= mult * l['entry_price']]
        if hit:
            l = hit[0]
            self.dd_close_legs(run, [l['id']], 'DD:SHORT_STOP', now, 'Weekly short stop: %s %g %s at %.1f is %.1fx its sell price %.1f' %
                               (l['expiry'], l['strike'], l['option_type'], l['ltp'], l['ltp'] / l['entry_price'], l['entry_price']))

    # ------------------------------------------------------------ monitoring (minute lane)
    def dd_metrics(self, run, v=None, now=None):
        now = now or self.market.clock()
        v = v or self.view(run)
        eng = self.dd_eng_legs(run, v)
        if not eng or not v['spot']:
            return None
        local = self._local(now)
        a = self.dd_analyse(run['index_symbol'], eng, v['spot'], local)
        cfg = run['config']
        shorts = [l for l in a['legs'] if l['side'] == 'SELL']
        hedges = [l for l in a['legs'] if l['role'] == 'HEDGE']
        capture = E.weekly_capture(shorts)
        tested = E.tested_side(v['spot'], shorts)
        hedge_dte = min((l['dte'] for l in hedges if l['dte'] is not None), default=None)
        hedge_cost = sum(l['entry'] * l['qty'] for l in hedges)
        hedge_now = sum(l['price'] * l['qty'] for l in hedges)
        iv0 = cfg.get('hedge_iv_entry') or {}
        iv_drop = None
        if iv0 and hedges:
            rel = [1 - (100 * l['iv']) / iv0[l['kind']] for l in hedges if iv0.get(l['kind']) and l['iv_source'] == 'IMPLIED']
            iv_drop = round(max(rel), 3) if rel else None
        regimes = self.dd_regimes(run['index_symbol'])
        pressure = bool(tested) or any(r['direction'] in ('BULLISH', 'BEARISH') and r.get('conviction') == 'HIGH' for r in regimes) or \
            any(r.get('volatility_trend') == 'EXPANDING' for r in regimes)
        target = R['weekly_target_risk_pct'] if pressure else float(cfg.get('weekly_target_pct') or R['weekly_target_pct'])
        limit = float(cfg.get('overnight_limit') or cfg['max_loss'])
        breach = self.after(R['pre_close_check'], now) and bool(shorts) and -a['gap']['worst_rupees'] > limit
        return dict(at=now.isoformat(), spot=v['spot'], greeks=a['greeks'], gap=a['gap'], stress=a['stress'], coverage=a['coverage'], term=a['term'],
                    economics=a['economics'], curve=a['curve'], iv=self._iv_out(a['legs']), capture=None if capture is None else round(capture, 3), tested=tested,
                    target_pct=target, pressure=pressure, hedge_dte=hedge_dte, hedge_cost=round(hedge_cost, 2), hedge_value=round(hedge_now, 2),
                    hedge_left=round(hedge_now / hedge_cost, 3) if hedge_cost else None, hedge_iv_drop=iv_drop, overnight_limit=limit,
                    overnight_breach=breach, overnight_after=str(R['pre_close_check']), shorts_open=len(shorts))

    def dd_minute(self, run, now):
        if run['status'] != 'OPEN' or not self.session_open(now):
            return
        st = self.xs(run)
        m = self.dd_metrics(run, now=now)
        if m is None:
            return
        was = (st.get('dd') or {}).get('overnight_breach')
        st['dd'] = {k: m[k] for k in m if k not in ('curve', 'stress')}
        self.save_xs(run['id'])
        self._dd_log(run['id'], now, m)
        if m['overnight_breach'] and not was:
            self._alert_once(run['id'], 'OVERNIGHT_LIMIT_%s' % self._local(now).date(),
                             'Overnight check: a %.1f%% gap would lose ₹%.0f (limit ₹%.0f). The weekly shorts close at 3:15 PM unless the risk comes down.' %
                             (m['gap']['gap_pct'], -m['gap']['worst_rupees'], m['overnight_limit']))
        # profit booking of the weekly shorts: automatic in AUTO, a suggestion in MANUAL
        if run['config'].get('manage') == 'AUTO' and m['capture'] is not None and m['shorts_open'] and 100 * m['capture'] >= m['target_pct']:
            shorts = self.dd_shorts(run)
            self.apply(run['id'], [dict(close_leg_id=l['id']) for l in shorts], 'DD:WEEKLY_TARGET')
            self._note(run['id'], 'EXIT', 'Weekly shorts booked: %.0f%% of their credit captured (target %.0f%%%s)' %
                       (100 * m['capture'], m['target_pct'], ', lowered under pressure' if m['pressure'] else ''), code='DD:WEEKLY_TARGET', rule='PROFIT')

    def _dd_log(self, run_id, now, m):
        from backend.execution_storage import marks
        import sqlalchemy as sa
        minute = now.replace(second=0, microsecond=0)
        log = dict(capture=m['capture'], tested=m['tested'], gap=m['gap']['worst_rupees'], delta=m['greeks']['delta_rupees_per_point'],
                   theta=m['greeks']['theta_rupees_per_day'], vega=m['greeks']['vega_rupees_per_vol_point'], coverage=m['coverage'].get('verdict'), breach=m['overnight_breach'])
        try:
            with self.db.begin() as con:
                row = con.execute(sa.select(marks.c.id, marks.c.record).where(marks.c.run_id == run_id, marks.c.minute == minute)).first()
                if row is not None:
                    con.execute(marks.update().where(marks.c.id == row.id).values(record=dict(row.record or {}, dd=log)))
        except sa.exc.SQLAlchemyError:
            pass

    # ------------------------------------------------------------ recommendations
    def dd_next_weekly(self, run, listed=None):
        listed = listed or self.dd_listed(run['index_symbol'])
        today = str(self.market.clock().astimezone(IST).date())
        return next((e for e in sorted(listed) if today < e <= str(run['expiry'])), None)

    def dd_reentry_plan(self, run, v):
        """Strikes for the next weekly at the same distance from the index as cycle 1, kept inside the hedges."""
        cfg = run['config']
        exp = self.dd_next_weekly(run)
        if not exp or not v['spot']:
            return None
        e0, k = cfg.get('entry_spot') or v['spot'], cfg.get('strikes') or {}
        with self.market.lock:
            ws = sorted(self.premium.strike_map(run['index_symbol'], exp))
        snap = lambda t: min(ws, key=lambda s: (abs(s - t), s)) if ws else None
        sc = snap(v['spot'] * (k.get('sell_ce', e0 * 1.01) / e0))
        sp = snap(v['spot'] * (k.get('sell_pe', e0 * 0.99) / e0))
        hc, hp = self.dd_hedges(run, 'CE'), self.dd_hedges(run, 'PE')
        if hc and sc is not None:
            sc = min(sc, max(h['strike'] for h in hc))
        if hp and sp is not None:
            sp = max(sp, min(h['strike'] for h in hp))
        return dict(weekly_expiry=exp, sell_ce=sc if hc else None, sell_pe=sp if hp else None, lots=int(cfg.get('lots') or 1))

    def dd_suggestions(self, run):
        v = self.view(run)
        st = self.xs(run)
        m = st.get('dd') or self.dd_metrics(run, v) or {}
        cfg = run['config']
        shorts = self.dd_shorts(run)
        out = []

        def close(l):
            return dict(close_leg_id=l['id'], action='BUY' if l['side'] == 'SELL' else 'SELL', option_type=l['option_type'], strike=l['strike'], lots=l['lots'], expiry=l['expiry'])

        if shorts and m.get('capture') is not None and 100 * m['capture'] >= m.get('target_pct', R['weekly_target_pct']):
            out.append(dict(source='DD_BOOK_WEEKLY', kind='PROFIT', urgency='HIGH', title='Book the weekly shorts (%.0f%% of the credit captured)' % (100 * m['capture']),
                            reason='Target %.0f%%%s. The rest of the premium is small next to the gap and gamma risk of holding it.' %
                                   (m['target_pct'], ' (lowered: the position is under pressure)' if m.get('pressure') else ''),
                            risk='Gives up the remaining premium.', items=[close(l) for l in shorts]))
        for side in m.get('tested') or []:
            l = next((x for x in shorts if x['option_type'] == side), None)
            if not l:
                continue
            hedge = self.dd_hedges(run, side)
            with self.market.lock:
                ws = sorted(self.premium.strike_map(run['index_symbol'], l['expiry']))
            further = [s for s in ws if (s > l['strike'] if side == 'CE' else s < l['strike'])]
            if hedge:
                lim = max(h['strike'] for h in hedge) if side == 'CE' else min(h['strike'] for h in hedge)
                further = [s for s in further if (s <= lim if side == 'CE' else s >= lim)]
            step = (v['spot'] or l['strike']) * 0.01
            target = (l['strike'] + step) if side == 'CE' else (l['strike'] - step)
            roll = min(further, key=lambda s: abs(s - target)) if further else None
            out.append(dict(source='DD_CLOSE_TESTED', kind='DEFENSIVE', urgency='HIGH', title='Close the tested weekly %s %g' % (side, l['strike']),
                            reason='The index is within %.1f%% of (or past) the short strike. The hedge limits the damage; closing stops it.' % R['test_buffer_pct'],
                            risk='Books the loss on this short; the other side and the hedges stay.', items=[close(l)]))
            if roll is not None:
                out.append(dict(source='DD_ROLL_TESTED', kind='DEFENSIVE', urgency='MEDIUM', title='Roll the weekly %s from %g to %g' % (side, l['strike'], roll),
                                reason='Moves the short away from the index on the same weekly expiry and collects a smaller premium.',
                                risk='Keeps short exposure; the new short is still inside the %s hedge.' % side,
                                items=[close(l), dict(action='SELL', option_type=side, strike=roll, lots=l['lots'], expiry=l['expiry'])]))
        if not shorts:
            plan = self.dd_reentry_plan(run, v)
            ok, why = self.dd_reentry_allowed(run, v)
            if plan and ok:
                items = [dict(action='SELL', option_type=k, strike=plan['sell_' + k.lower()], lots=plan['lots'], expiry=plan['weekly_expiry'])
                         for k in ('CE', 'PE') if plan['sell_' + k.lower()] is not None]
                out.append(dict(source='DD_REENTER', kind='REENTRY', urgency='MEDIUM', title='Sell the next weekly (%s): %s' %
                                (plan['weekly_expiry'], ' / '.join('%g %s' % (i['strike'], i['option_type']) for i in items)),
                                reason='Same distance from the index as the first cycle, inside the hedges. Checked against the overnight limit before it is placed.',
                                risk='Adds short premium for another week.', items=items, roll=plan))
            elif why:
                out.append(dict(source='DD_REENTRY_BLOCKED', kind='NOTE', urgency=None, title='No new weekly yet', reason=why, risk='', items=[]))
        hd, left = m.get('hedge_dte'), m.get('hedge_left')
        if (hd is not None and hd <= R['hedge_exit_dte']) or (left is not None and left < R['hedge_decay_left']):
            out.append(dict(source='DD_END_CYCLE', kind='DEFENSIVE', urgency='MEDIUM', title='End this monthly cycle',
                            reason='The hedges have %s trading days left and are worth %s of their cost: they protect less every day.' %
                                   ('?' if hd is None else hd, '?' if left is None else '%.0f%%' % (100 * left)),
                            risk='Closes everything; start a new cycle with next month\'s hedges.', items=[close(l) for l in run['legs'] if l['status'] == 'OPEN']))
        if m.get('hedge_iv_drop') is not None and m['hedge_iv_drop'] >= R['iv_drop_warn']:
            out.append(dict(source='DD_HEDGE_IV_DROP', kind='NOTE', urgency='MEDIUM', title='Hedge volatility is down %.0f%% since entry' % (100 * m['hedge_iv_drop']),
                            reason='The hedges lose value when implied volatility falls, even if the index does not move.', risk='', items=[]))
        opened = [l for l in run['legs'] if l['status'] == 'OPEN']
        if opened:
            out.append(dict(source='CLOSE_ALL', kind='ALTERNATIVE', urgency=None, title='Close the entire position',
                            reason='Exit every open leg at market and book the cycle\'s result.', risk='Locks in the current result.', items=[close(l) for l in opened]))
        self.dd_price_items(run, out)
        return out

    def dd_price_items(self, run, suggestions):
        with self.market.lock:
            for s in suggestions:
                for it in s['items']:
                    strikes = self.premium.strike_map(run['index_symbol'], it.get('expiry') or str(run['expiry']))
                    token = (strikes.get(float(it['strike'])) or {}).get(it['option_type'])
                    q = self.quote(token) if token else None
                    price, basis = self.dd_fill_price(it['action'], q)
                    lot = self.lot_size(token) if token else None
                    it.update(tradingsymbol=self.market.contracts.get(token, {}).get('tradingsymbol') if token else None, est_price=price, price_basis=basis,
                              quantity=it['lots'] * lot if lot else None, quote_status=q['data_status'] if q else 'NOT_AVAILABLE',
                              est_cash_rupees=round((price if it['action'] == 'SELL' else -price) * it['lots'] * lot, 2) if price is not None and lot else None)
                cash = [it['est_cash_rupees'] for it in s['items']]
                s['net_cash_rupees'] = round(sum(cash), 2) if cash and all(c is not None for c in cash) else None

    # ------------------------------------------------------------ weekly re-entry (controlled)
    def dd_reentry_allowed(self, run, v, override=False):
        cfg = run['config']
        local = self._local()
        if self.after(R['no_new_shorts_after']):
            return False, 'No new weekly shorts after 2:45 PM; the next session can sell the next weekly.'
        if int(cfg.get('cycle') or 1) >= R['max_cycles']:
            return False, 'This set of hedges has already carried %d weekly cycles.' % R['max_cycles']
        net = v['totals']['net_pnl_rupees']
        if net is not None and net <= -R['reentry_loss_guard'] * float(cfg['max_loss']):
            return False, 'The cycle has lost ₹%.0f, over half its max loss: no new weekly on these hedges.' % -net
        hd = min((date.fromisoformat(l['expiry']) for l in self.dd_hedges(run)), default=None)
        if not self.dd_hedges(run):
            return False, 'No hedges are open.'
        listed = self.dd_listed(run['index_symbol'])
        if (listed.get(str(hd)) or {}).get('dte') is not None and listed[str(hd)]['dte'] <= R['hedge_exit_dte']:
            return False, 'The hedges have %d trading days left; end this cycle instead.' % listed[str(hd)]['dte']
        if not override:
            today = local.date()
            stopped = [l for l in run['legs'] if l.get('closed_by') in HARD_SOURCES and l.get('exit_at') and
                       datetime.fromisoformat(l['exit_at'].replace('Z', '+00:00')).astimezone(IST).date() == today]
            if stopped:
                return False, 'A hard stop closed a weekly short today (%s). Wait for the next session, or override.' % stopped[0]['closed_by']
        return True, None

    def dd_roll(self, run_id, weekly_expiry, sell_ce=None, sell_pe=None, lots=None, override=False, dry_run=False):
        run = self.run(run_id)
        if run['strategy'] != E.KEY or run['status'] != 'OPEN':
            raise _err('NOT_AN_OPEN_DOUBLE_DIAGONAL', 409)
        if run['mode'] != 'PAPER':
            raise _err('PAPER_ONLY_STRATEGY', 422)
        if sell_ce is None and sell_pe is None:
            raise _err('NO_ITEMS', 422)
        v = self.view(run)
        ok, why = self.dd_reentry_allowed(run, v, override)
        if not ok:
            raise _err('REENTRY_NOT_ALLOWED', 409, dict(reason=why))
        lots = int(lots or run['config'].get('lots') or 1)
        items = []
        for kind, strike in (('CE', sell_ce), ('PE', sell_pe)):
            if strike is None:
                continue
            if self.dd_shorts(run, kind):
                raise _err('WEEKLY_SHORT_ALREADY_OPEN', 409, dict(option_type=kind))
            it = dict(action='SELL', option_type=kind, strike=float(strike), lots=lots, expiry=weekly_expiry)
            self.dd_check_open(run, it, weekly_expiry)
            items.append(it)
        # overnight check on the position as it would be after the re-entry
        listed = self.dd_listed(run['index_symbol'])
        eng = self.dd_eng_legs(run, v)
        with self.market.lock:
            for it in items:
                row = self.dd_row(run['index_symbol'], weekly_expiry, it['option_type'], it['strike'], 'SELL', lots)
                if row['price'] is None:
                    raise _err('QUOTE_NOT_LIVE', 409, dict(strike=it['strike'], option_type=it['option_type']))
                eng.append(dict(side='SELL', kind=it['option_type'], strike=it['strike'], expiry=weekly_expiry, dte=listed[weekly_expiry]['dte'],
                                qty=row['quantity'], price=row['price'], entry=row['price'], role='WEEKLY'))
                it['est_price'] = row['price']
        a = self.dd_analyse(run['index_symbol'], eng, v['spot'], self._local())
        limit = float(run['config'].get('overnight_limit') or run['config']['max_loss'])
        check = dict(gap=a['gap'], coverage=a['coverage'], greeks=a['greeks'], economics=a['economics'], overnight_limit=limit, items=items,
                     credit_rupees=round(sum(e['price'] * e['qty'] for e in eng[-len(items):]), 2))
        if -a['gap']['worst_rupees'] > limit:
            raise _err('OVERNIGHT_RISK_ABOVE_LIMIT', 409, check)
        if dry_run:
            return dict(check, status='OK')
        from backend.execution_storage import runs
        self.apply(run_id, [{k: it[k] for k in ('action', 'option_type', 'strike', 'lots', 'expiry')} for it in items], 'DD:WEEKLY')
        run = self.run(run_id)
        cfg = dict(run['config'], cycle=int(run['config'].get('cycle') or 1) + 1, weekly_expiry=weekly_expiry)
        with self.db.begin() as con:
            con.execute(runs.update().where(runs.c.id == run_id).values(config=cfg))
            self.event(con, run_id, 'NOTE', dict(message='Weekly cycle %d sold (%s)%s' % (cfg['cycle'], weekly_expiry, ' · override of the same-day stop rule' if override else ''),
                                                 cycle=cfg['cycle'], gap=a['gap']), 'INFO')
        st = self.xs(run)
        st.pop('dd', None)
        return self.run(run_id)

    def dd_settings(self, run_id, manage=None, max_loss=None, overnight_limit=None, weekly_target_pct=None):
        from backend.execution_storage import runs
        run = self.run(run_id)
        if run['strategy'] != E.KEY:
            raise _err('NOT_AN_OPEN_DOUBLE_DIAGONAL', 409)
        cfg = dict(run['config'])
        for k, val in (('manage', manage), ('max_loss', max_loss), ('overnight_limit', overnight_limit), ('weekly_target_pct', weekly_target_pct)):
            if val is not None:
                cfg[k] = val
        with self.db.begin() as con:
            con.execute(runs.update().where(runs.c.id == run_id).values(config=cfg))
            self.event(con, run_id, 'MODE', dict(message='Settings: manage %s, max loss ₹%.0f, overnight limit ₹%.0f, weekly target %.0f%%' %
                                                 (cfg.get('manage'), float(cfg['max_loss']), float(cfg.get('overnight_limit') or cfg['max_loss']), float(cfg.get('weekly_target_pct') or 60))), 'SET')
        return self.run(run_id)

    # ------------------------------------------------------------ dashboard
    def dd_view(self, run):
        v = self.view(run)
        hedges = [l for l in v['legs'] if l['side'] == 'BUY' and l['expiry'] == str(run['expiry'])]
        cycles = self.dd_cycles(run, v)
        hedge_cost = sum(l['entry_price'] * l['quantity'] for l in hedges)
        hedge_pnl = sum(l['pnl_rupees'] or 0 for l in hedges)
        weekly_credit = sum(c['credit_rupees'] for c in cycles)
        weekly_pnl = sum(c['realized_rupees'] + c['open_rupees'] for c in cycles)
        realized = sum(l['pnl_rupees'] or 0 for l in v['legs'] if l['status'] == 'CLOSED')
        unrealized = sum(l['pnl_rupees'] or 0 for l in v['legs'] if l['status'] == 'OPEN')
        t = v['totals']
        m = self.dd_metrics(run, v) if run['status'] == 'OPEN' else None
        if m and m.get('curve') and t['net_pnl_rupees'] is not None:
            for r in m['curve']:     # at weekly expiry, as the cycle's cumulative net
                r['cycle_net_rupees'] = round(r['pnl_rupees'] + t['net_pnl_rupees'], 2)
                r['cycle_net_iv_down_rupees'] = round(r['pnl_iv_down_rupees'] + t['net_pnl_rupees'], 2)
        cfg = run['config']
        listed = self.dd_listed(run['index_symbol'])
        return dict(hedge_expiry=str(run['expiry']), hedge_dte=(listed.get(str(run['expiry'])) or {}).get('dte'), weekly_expiry=cfg.get('weekly_expiry'), cycle=cfg.get('cycle'),
                    manage=cfg.get('manage'), max_loss=cfg.get('max_loss'), overnight_limit=cfg.get('overnight_limit'), weekly_target_pct=cfg.get('weekly_target_pct'),
                    short_stop_mult=cfg.get('short_stop_mult'),
                    hedges=[dict(id=l['id'], option_type=l['option_type'], strike=l['strike'], lots=l['lots'], entry=l['entry_price'], ltp=l['ltp'], status=l['status'],
                                 pnl_rupees=l['pnl_rupees']) for l in hedges],
                    cycles=cycles,
                    totals=dict(hedge_cost_rupees=round(hedge_cost, 2), hedge_pnl_rupees=round(hedge_pnl, 2), weekly_premium_sold_rupees=round(weekly_credit, 2),
                                weekly_pnl_rupees=round(weekly_pnl, 2), realized_rupees=round(realized, 2), unrealized_rupees=round(unrealized, 2),
                                charges_rupees=round(t['charges_paid_rupees'], 2), est_exit_charges_rupees=t['est_exit_charges_rupees'], net_rupees=t['net_pnl_rupees'],
                                max_loss_used_pct=round(100 * max(0.0, -(t['net_pnl_rupees'] or 0)) / float(cfg['max_loss']), 1) if cfg.get('max_loss') else None,
                                margin_blocked_rupees=cfg.get('margin_blocked')),
                    risk=m, rules=dict(short_stop='Weekly short bought back at %gx its sell price' % float(cfg.get('short_stop_mult') or R['short_stop_mult']),
                                       expiry='Legs expiring today close at 3:15 PM; on the hedges\' expiry day everything closes',
                                       overnight='From %s, if a %.1f%% gap would lose more than ₹%.0f the weekly shorts close at 3:15 PM' %
                                                 (R['pre_close_check'].strftime('%H:%M'), R['gap_pct'].get(run['index_symbol'], 2.0), float(cfg.get('overnight_limit') or cfg['max_loss'])),
                                       max_loss='Whole run closes at a cumulative net loss of ₹%.0f' % float(cfg['max_loss']),
                                       reentry='Next weekly only by your choice, after 2:45 PM never, not on a day a hard stop fired (unless you override), '
                                               'and only if the overnight gap check passes'))
