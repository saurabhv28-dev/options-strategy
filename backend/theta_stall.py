"""Theta Stall detection — live advisory signals for the Review page sidebar.

Three rules checked every minute against live premium data:
  Rule 2: Early decay stall — straddle drops < 1% in first 60 min with spot range < 0.5%
  Rule 3: Premium oscillation — premium swing/net-fall ratio > 3 after 90 min
  Rule 4: Low VIX + high DTE — VIX < 16 and DTE > 3
"""
from datetime import datetime, time, timedelta, timezone

import sqlalchemy as sa

from backend.feed_storage import feed_bars, feed_instruments
from backend.market_calendar import IST
from backend.market_data import iso, stamp


def archived_theta_stall(recorder, market, index, session, expiry, strike):
    """Review completed minute closes for a single recorded CE/PE pair."""
    now = market.clock().astimezone(IST)
    hours = market.calendar.sessions.get(str(session))
    base = dict(status='NO_DATA', expiry=str(expiry), session_date=str(session), strikes=[], strike=strike,
                source='RECORDED_MINUTE_CLOSES', data_through=None, first_minute=None,
                valid_minutes=0, expected_minutes=0, signals=[], premium_moves=[], verdict='WAIT', count=0, total=3)
    if not hours or not hours['open'] or (hours.get('special') and not hours.get('verified_hours')):
        return dict(base, reason='Session hours are unavailable.')
    start = datetime.combine(session, time.fromisoformat(hours['start']), IST)
    finish = datetime.combine(session, time.fromisoformat(hours['end']), IST)
    finish = min(finish, now.replace(second=0, microsecond=0))
    if finish <= start:
        return dict(base, reason='Waiting for the first completed minute.')
    base['expected_minutes'] = int((finish - start).total_seconds() / 60)
    db = recorder.bind_for(session) if hasattr(recorder, 'bind_for') else recorder.db
    if db is None:
        return dict(base, reason='Market feed archive is unavailable.')
    instrument, bar = feed_instruments.c, feed_bars.c
    option = sa.and_(instrument.name == index, instrument.expiry == expiry,
                     instrument.kind.in_(('CE', 'PE')))
    reference = sa.or_(sa.and_(instrument.kind == 'INDEX', instrument.name == index), instrument.kind == 'VIX')
    statement = (sa.select(bar.minute, instrument.kind, instrument.strike, bar.close)
                 .select_from(feed_bars.join(feed_instruments, sa.and_(bar.session_date == instrument.session_date,
                                                                     bar.instrument_token == instrument.instrument_token)))
                 .where(bar.session_date == session, bar.minute >= stamp(start), bar.minute < stamp(finish),
                        bar.ticks > 0, bar.close > 0, sa.or_(option, reference))
                 .order_by(bar.minute))
    pairs, spots, vix = {}, {}, {}
    with db.connect() as connection:
        for minute, kind, option_strike, price in connection.execute(statement):
            if minute.tzinfo is None:
                minute = minute.replace(tzinfo=timezone.utc)
            minute = minute.astimezone(IST)
            if kind == 'INDEX':
                spots[minute] = float(price)
            elif kind == 'VIX':
                vix[minute] = float(price)
            elif option_strike is not None:
                pairs.setdefault(float(option_strike), {}).setdefault(minute, {})[kind] = float(price)
    series = {
        level: [dict(minute=minute, strike=level, spot=spots.get(minute), ce_ltp=legs['CE'],
                     pe_ltp=legs['PE'], straddle_points=legs['CE'] + legs['PE'])
                for minute, legs in minutes.items() if 'CE' in legs and 'PE' in legs]
        for level, minutes in pairs.items()
    }
    strikes = sorted(level for level, rows in series.items() if rows)
    if not strikes:
        return dict(base, reason='No matching call and put minute closes were recorded for this expiry.')
    if strike is None and spots:
        last_spot = next(reversed(spots.values()))
        strike = min(strikes, key=lambda level: (abs(level - last_spot), level))
    if strike not in strikes:
        return dict(base, strikes=strikes, reason='Choose a strike with recorded call and put prices.')
    rows = series[strike]
    last = rows[-1]['minute']
    vix_value = vix.get(last)
    signals = [_rule_early_decay(rows, base['expected_minutes'], start),
               _rule_swing_ratio(rows, base['expected_minutes']),
               _rule_vix_dte(vix_value, market.calendar.dte(session, expiry))]
    return dict(base, status='OK', strikes=strikes, strike=strike, signals=signals,
                valid_minutes=len(rows), first_minute=iso(rows[0]['minute']), data_through=iso(last),
                premium_moves=_premium_moves(rows), **_verdict(signals))


def _verdict(signals):
    fired = sum(signal['fired'] for signal in signals)
    verdict = ('STALL' if fired == len(signals) else 'CAUTION' if fired else
               'CLEAR' if all(signal['ready'] for signal in signals) else 'WAIT')
    return dict(verdict=verdict, count=fired)


def theta_stall(premium_engine, market_service, index='NIFTY', strike=None):
    """Compute theta stall signals from live data. Returns dict for the API response."""
    m = market_service
    with m.lock:
        now = m.clock()
    session_date = now.astimezone(IST).date()
    ist_now = now.astimezone(IST)

    # Get tracked expiry (nearest)
    with m.lock:
        infos = premium_engine.tracked(index)
    tracked = None
    for info in infos:
        if 'NEAREST_AFTER_TODAY' in info.get('roles', []) or 'NEAREST_LISTED' in info.get('roles', []):
            tracked = info
            break
    if not tracked and infos:
        tracked = infos[0]
    if not tracked:
        return dict(status='NO_EXPIRY', signals=[], verdict='WAIT', count=0, total=3,
                    premium_moves=[], strikes=[], strike=None, updated_at=iso(now))

    expiry = tracked['expiry']
    trading_dte = tracked.get('trading_dte')

    # Collect available strikes from FIXED_STRIKE series
    fixed_rows = premium_engine.rows(session_date, index, expiry, 'FIXED_STRIKE')
    fixed_valid = [r for r in fixed_rows if r.get('status') == 'VALID' and r.get('strike') is not None]
    available_strikes = sorted(set(int(r['strike']) for r in fixed_valid))

    if strike is not None:
        rows = [r for r in fixed_rows if r.get('strike') is not None and int(r['strike']) == strike]
        valid = [r for r in rows if r.get('status') == 'VALID' and r.get('straddle_points') is not None]
        active_strike = strike
    else:
        rows = premium_engine.rows(session_date, index, expiry, 'ROLLING_ATM')
        valid = [r for r in rows if r.get('status') == 'VALID' and r.get('straddle_points') is not None]
        active_strike = int(valid[-1]['strike']) if valid and valid[-1].get('strike') else None

    # Get VIX
    vix_data = m.vix()
    vix_value = vix_data.get('value')

    # Minutes since market open (9:15 IST)
    market_open = ist_now.replace(hour=9, minute=15, second=0, microsecond=0)
    minutes_elapsed = max(0, (ist_now - market_open).total_seconds() / 60)

    signals = []
    fired = 0

    # --- Rule 2: Early Decay Stall ---
    r2 = _rule_early_decay(valid, minutes_elapsed)
    signals.append(r2)
    if r2['fired']:
        fired += 1

    # --- Rule 3: Premium Oscillation ---
    r3 = _rule_swing_ratio(valid, minutes_elapsed)
    signals.append(r3)
    if r3['fired']:
        fired += 1

    # --- Rule 4: Low VIX + High DTE ---
    r4 = _rule_vix_dte(vix_value, trading_dte)
    signals.append(r4)
    if r4['fired']:
        fired += 1

    # Verdict
    if fired == 0:
        verdict = 'CLEAR'
    elif fired <= 2:
        verdict = 'CAUTION'
    else:
        verdict = 'STALL'

    # Premium movement: largest 5-min rises
    moves = _premium_moves(valid, window_minutes=5)

    return dict(
        status='OK',
        index=index,
        expiry=expiry,
        trading_dte=trading_dte,
        strike=active_strike,
        strikes=available_strikes,
        session_date=str(session_date),
        updated_at=iso(now),
        minutes_elapsed=round(minutes_elapsed),
        vix=round(vix_value, 2) if vix_value is not None else None,
        signals=signals,
        verdict=verdict,
        count=fired,
        total=3,
        premium_moves=moves,
    )


def _rule_early_decay(valid, minutes_elapsed, market_open=None):
    """Rule 2: Flag if straddle drops < 1% in first 60 min AND spot range < 0.5%."""
    name = 'early_decay'
    label = 'Early decay'
    threshold = '< 1%'

    if minutes_elapsed < 60 or len(valid) < 10:
        return dict(name=name, label=label, fired=False, ready=False,
                    value=None, display='—', threshold=threshold,
                    detail='Activates after 60 min')

    first = valid[0]
    first_time = _parse_minute(first['minute'])
    target = (market_open or first_time) + timedelta(minutes=60)
    at_60 = next((r for r in valid if _parse_minute(r['minute']) == target), None)
    if at_60 is None or (market_open and first_time != market_open):
        return dict(name=name, label=label, fired=False, ready=False,
                    value=None, display='—', threshold=threshold,
                    detail='Requires recorded premiums at the open and 60 minutes later.')

    open_prem = first['straddle_points']
    prem_at_60 = at_60['straddle_points']
    if open_prem and open_prem > 0:
        decay_pct = (open_prem - prem_at_60) / open_prem * 100
    else:
        decay_pct = 0

    spots = [r['spot'] for r in valid if r.get('spot') and _parse_minute(r['minute']) <= target]
    if not spots:
        return dict(name=name, label=label, fired=False, ready=False,
                    value=None, display='—', threshold=threshold, detail='Opening spot range is unavailable.')
    spot_range = (max(spots) - min(spots)) / min(spots) * 100

    fired = decay_pct < 1.0 and spot_range < 0.5
    return dict(
        name=name, label=label, fired=fired, ready=True,
        value=round(decay_pct, 1), display=f'{decay_pct:.1f}%', threshold=threshold,
        spot_range=round(spot_range, 2),
        detail=f'Opening-hour premium change {-decay_pct:+.1f}%. Recorded spot range {spot_range:.2f}%.',
    )


def _rule_swing_ratio(valid, minutes_elapsed):
    """Rule 3: Flag if premium swing/net-fall ratio > 3 after 90 min."""
    name = 'swing_ratio'
    label = 'Swing ratio'
    threshold = '> 3x'

    if minutes_elapsed < 90 or len(valid) < 15:
        return dict(name=name, label=label, fired=False, ready=False,
                    value=None, display='—', threshold=threshold,
                    detail='Activates after 90 min')

    premiums = [r['straddle_points'] for r in valid if r.get('straddle_points')]
    if len(premiums) < 2:
        return dict(name=name, label=label, fired=False, ready=True,
                    value=None, display='—', threshold=threshold, detail='Insufficient data')

    net_fall = premiums[0] - premiums[-1]
    swing = max(premiums) - min(premiums)

    if abs(net_fall) < 0.01:
        ratio = 99.0 if swing > 0 else 0
    else:
        ratio = swing / abs(net_fall)

    fired = ratio > 3.0
    return dict(
        name=name, label=label, fired=fired, ready=True,
        value=round(ratio, 1), display=f'{ratio:.1f}x', threshold=threshold,
        detail=f'Recorded premium range {swing:.1f} pts divided by absolute net change {abs(net_fall):.1f} pts.',
    )


def _rule_vix_dte(vix_value, trading_dte):
    """Rule 4: Flag if VIX < 16 AND DTE > 3."""
    name = 'vix_dte'
    label = 'Low VIX + DTE'
    threshold = 'VIX < 16, sessions left > 3'

    if vix_value is None or trading_dte is None:
        return dict(name=name, label=label, fired=False, ready=False,
                    value=None, display='—', threshold=threshold,
                    detail='VIX or DTE unavailable')

    fired = vix_value < 16 and trading_dte > 3
    display = f'{vix_value:.1f} · {trading_dte} left'
    return dict(
        name=name, label=label, fired=fired, ready=True,
        value=dict(vix=round(vix_value, 1), dte=trading_dte),
        display=display, threshold=threshold,
        detail=f'VIX {vix_value:.1f}. {trading_dte} trading sessions after this session through expiry.',
    )


def _premium_moves(valid, window_minutes=5):
    """Rank exact, non-overlapping windows of consecutive same-strike observations."""
    by_minute = {_parse_minute(row['minute']): row for row in valid}
    offsets = [timedelta(minutes=minute) for minute in range(1, window_minutes + 1)]
    moves = []
    for t_start, start in by_minute.items():
        t_end = t_start + offsets[-1]
        window = [by_minute.get(t_start + offset) for offset in offsets]
        if any(row is None or row['strike'] != start['strike'] for row in window):
            continue
        end = window[-1]
        opening, closing = start['straddle_points'], end['straddle_points']
        if opening <= 0 or closing <= opening:
            continue
        rise = closing - opening
        moves.append((t_start, t_end, rise, dict(
            window=f'{t_start.strftime("%H:%M")}–{t_end.strftime("%H:%M")}',
            start_premium=round(opening, 2), end_premium=round(closing, 2),
            call_delta=_leg_change(start, end, 'ce_ltp'), put_delta=_leg_change(start, end, 'pe_ltp'),
            premium_rise=round(rise, 2),
            rise_pct=round(100 * rise / opening, 2),
        )))

    selected = []
    for move in sorted(moves, key=lambda item: (-item[2], item[0])):
        if all(move[1] <= other[0] or move[0] >= other[1] for other in selected):
            selected.append(move)
        if len(selected) == 5:
            break
    return [item[3] for item in selected]


def _leg_change(start, end, key):
    before, after = start.get(key), end.get(key)
    return round(after - before, 2) if before is not None and after is not None else None


def _parse_minute(value):
    if isinstance(value, datetime):
        return value.astimezone(IST)
    if isinstance(value, str):
        return datetime.fromisoformat(value).astimezone(IST)
    return value
