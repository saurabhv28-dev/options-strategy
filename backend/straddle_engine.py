"""M5 Straddle Adjustment Engine — pattern detection and optimal adjustment logic.

Reads M3 premium observations (rolling-ATM and fixed-strike series) and M4 regime assessments
to detect WHY a sold straddle is losing money and recommend the optimal adjustment for each pattern.

Six loss patterns detected:

1. GRADUAL_DRIFT — slow directional movement, no vol spike, premium divergence grows steadily.
   Signal: spot moves >0.3% from anchor over 30+ min with low intraday vol, fixed-strike straddle
   expanding while rolling-ATM is stable. This is what happened on 23 Nov 2026 (25600 straddle).

2. SUDDEN_MOVE — sharp/gap move with premium spike. IV explodes, both legs reprice violently.
   Signal: spot moves >0.8% in <=15 min, or opening gap >0.5%, with straddle premium expanding >10%.

3. VOL_EXPANSION — no direction but both premiums increase. Event-driven or pre-event IV pump.
   Signal: spot range <0.3% over 30 min but straddle premium expanding >5%, rolling-ATM expanding.

4. THETA_DECAY_TRAP — near expiry, slightly OTM on both legs, theta accelerates but re-entry costly.
   Signal: DTE <=1, straddle shrinking but losing leg premium still growing (one leg deep ITM decay
   offset by other leg's gamma risk), or both legs shrinking but strike is >1% away from spot.

5. WHIPSAW — spot oscillates around the strike, trapping both legs alternately.
   Signal: 3+ ATM strike changes in 60 min, spot crossing the strike multiple times, net premium
   change is small but mark-to-market swings are large.

6. GAMMA_SQUEEZE — near expiry with high OI at the anchor strike, spot pinned or about to break.
   Signal: DTE <=1, high OI concentration at the strike (from M4), spot within 0.3% of strike
   with sudden vol contraction (the pin) or sudden vol expansion (the break).

Each pattern carries a recommended adjustment strategy and urgency level.
"""
import math
from datetime import datetime, timedelta, timezone
from decimal import Decimal

ENGINE_VERSION = 'm5-straddle-1.0'
UTC = timezone.utc

PATTERNS = (
    'GRADUAL_DRIFT', 'SUDDEN_MOVE', 'VOL_EXPANSION',
    'THETA_DECAY_TRAP', 'WHIPSAW', 'GAMMA_SQUEEZE',
)

URGENCY = ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL')

ADJUSTMENTS = {
    'GRADUAL_DRIFT': dict(
        primary='SHIFT_STRADDLE',
        description='Roll the losing leg closer to ATM or shift both legs to new ATM. '
                    'The fixed-strike premium divergence is the earliest warning — act when it exceeds 15% of initial straddle.',
        actions=[
            'Cut the losing leg (the one gaining premium) and re-sell at current ATM',
            'Convert to a strangle by rolling losing leg further OTM for partial hedge',
            'Add a directional hedge (buy OTM option on losing side)',
        ],
        risk='Locking in the loss on the rolled leg; new position may drift further.',
    ),
    'SUDDEN_MOVE': dict(
        primary='HEDGE_OR_EXIT',
        description='Sharp move has already repriced the straddle. Priority is limiting further loss.',
        actions=[
            'Buy protective option on the direction of the move (convert losing leg to spread)',
            'Exit both legs if the move exceeds 2x the initial straddle premium collected',
            'If IV spike is extreme, wait 5–10 min for mean reversion before adjusting',
        ],
        risk='Chasing after a gap; IV crush may recover some loss if you wait.',
    ),
    'VOL_EXPANSION': dict(
        primary='WAIT_OR_HEDGE_VEGA',
        description='Both premiums increasing without direction — often pre-event. '
                    'Time is your enemy as theta cannot offset rising IV.',
        actions=[
            'Buy a further-OTM straddle/strangle to cap vega risk (calendar or ratio spread)',
            'Reduce position size by buying back partial lots',
            'If event timing is known, exit before the event and re-enter after IV crush',
        ],
        risk='Event may cause directional move on top of vol expansion.',
    ),
    'THETA_DECAY_TRAP': dict(
        primary='ROLL_TO_NEXT_EXPIRY',
        description='Near-expiry gamma risk. Theta is accelerating but so is gamma — '
                    'any small move now causes outsized P&L swings.',
        actions=[
            'Roll both legs to next weekly expiry to capture theta with less gamma',
            'Convert to iron butterfly (buy protective wings) to cap max loss',
            'If ITM on one side, let assignment happen and hedge with futures',
        ],
        risk='Rolling costs spread; next expiry may have different IV skew.',
    ),
    'WHIPSAW': dict(
        primary='WIDEN_TO_STRANGLE',
        description='Oscillating market is triggering repeated adjustments, each locking in a loss.',
        actions=[
            'Stop adjusting — widen to a strangle (move both legs OTM) to give the position room',
            'Add iron condor wings to define risk while keeping the core straddle',
            'Reduce lot size if whipsaw persists beyond 90 minutes',
        ],
        risk='Widening reduces theta collection; breakeven moves further out.',
    ),
    'GAMMA_SQUEEZE': dict(
        primary='EXIT_OR_PROTECT',
        description='Near-expiry OI concentration makes the position unstable. '
                    'Pin risk or breakout risk — either can cause rapid loss.',
        actions=[
            'Buy protective wings 1–2 strikes away (iron butterfly)',
            'Exit if spot breaks 0.5% from the strike — the pin has broken',
            'If pinned, let theta work but set tight stop-loss for breakout',
        ],
        risk='Illiquid options near expiry; slippage on adjustment can be high.',
    ),
}


def _r(v, d):
    return None if v is None else round(v, d)


def _num(v):
    if v is None:
        return None
    return float(v) if isinstance(v, Decimal) else float(v)


def _pct_change(a, b):
    if a is None or b is None or a == 0:
        return None
    return 100.0 * (b - a) / abs(a)


def _spot_move_pct(first_spot, current_spot):
    if first_spot is None or current_spot is None or first_spot == 0:
        return None
    return 100.0 * (current_spot - first_spot) / first_spot


def _minutes_between(t1, t2):
    if t1 is None or t2 is None:
        return None
    if isinstance(t1, str):
        t1 = datetime.fromisoformat(t1)
    if isinstance(t2, str):
        t2 = datetime.fromisoformat(t2)
    return abs((t2 - t1).total_seconds()) / 60.0


NOISE_BAND_PCT = 0.1  # spot must move this far (% of spot) past a strike or an ATM boundary for whipsaw to count it


def _count_strike_changes(rows, window_minutes=60, band_pct=NOISE_BAND_PCT):
    """Rolling-ATM strike changes in the window. A change counts only when spot is at least band_pct past the midpoint
    between the old and the new strike, so flickering at a boundary is not counted as whipsaw."""
    if len(rows) < 2:
        return 0
    cutoff = rows[-1]['minute']
    if isinstance(cutoff, str):
        cutoff = datetime.fromisoformat(cutoff)
    changes = 0
    for i in range(1, len(rows)):
        t = rows[i]['minute']
        if isinstance(t, str):
            t = datetime.fromisoformat(t)
        if (cutoff - t).total_seconds() > window_minutes * 60:
            continue
        a, b = rows[i-1].get('strike'), rows[i].get('strike')
        if a is None or b is None or a == b:
            continue
        spot = _num(rows[i].get('spot'))
        if spot is None or abs(spot - (float(a) + float(b)) / 2) >= spot * band_pct / 100:
            changes += 1
    return changes


def _spot_crossings(rows, strike, window_minutes=60, band_pct=NOISE_BAND_PCT):
    """Times spot crossed the strike in the window. Spot inside strike ± band_pct counts as no side, so a crossing
    needs a move from clearly above to clearly below (or back)."""
    if not rows or strike is None:
        return 0
    band = float(strike) * band_pct / 100
    cutoff = rows[-1]['minute']
    if isinstance(cutoff, str):
        cutoff = datetime.fromisoformat(cutoff)
    crossings = 0
    prev_side = None
    for r in rows:
        t = r['minute']
        if isinstance(t, str):
            t = datetime.fromisoformat(t)
        if (cutoff - t).total_seconds() > window_minutes * 60:
            continue
        spot = _num(r.get('spot'))
        if spot is None:
            continue
        side = 'above' if spot > strike + band else 'below' if spot < strike - band else None
        if side is None:
            continue
        if prev_side and side != prev_side:
            crossings += 1
        prev_side = side
    return crossings


def _max_swing(rows, field='straddle_points', window_minutes=60):
    if not rows:
        return 0.0
    cutoff = rows[-1]['minute']
    if isinstance(cutoff, str):
        cutoff = datetime.fromisoformat(cutoff)
    values = []
    for r in rows:
        t = r['minute']
        if isinstance(t, str):
            t = datetime.fromisoformat(t)
        if (cutoff - t).total_seconds() > window_minutes * 60:
            continue
        v = _num(r.get(field))
        if v is not None:
            values.append(v)
    if len(values) < 2:
        return 0.0
    return max(values) - min(values)


def detect_patterns(rolling_rows, fixed_rows, anchor_strike, trading_dte, regime=None):
    """Detect active loss patterns from M3 minute observations.

    Args:
        rolling_rows: list of M3 ROLLING_ATM minute rows (dicts with minute, spot, straddle_points, etc.)
        fixed_rows: list of M3 FIXED_STRIKE minute rows
        anchor_strike: the fixed-strike anchor (float)
        trading_dte: days to expiry (int or None)
        regime: latest M4 intraday assessment dict (optional)

    Returns:
        list of detected pattern dicts, sorted by urgency (CRITICAL first).
    """
    valid_rolling = [r for r in rolling_rows if r.get('status') == 'VALID']
    valid_fixed = [r for r in fixed_rows if r.get('status') == 'VALID']

    if len(valid_rolling) < 3 and len(valid_fixed) < 3:
        return []

    patterns = []

    first_r = valid_rolling[0] if valid_rolling else None
    last_r = valid_rolling[-1] if valid_rolling else None
    first_f = valid_fixed[0] if valid_fixed else None
    last_f = valid_fixed[-1] if valid_fixed else None

    # Common metrics
    duration_min = _minutes_between(
        first_r['minute'] if first_r else None,
        last_r['minute'] if last_r else None
    )
    spot_first = _num(first_r.get('spot')) if first_r else None
    spot_last = _num(last_r.get('spot')) if last_r else None
    spot_move = _spot_move_pct(spot_first, spot_last)

    straddle_first_f = _num(first_f.get('straddle_points')) if first_f else None
    straddle_last_f = _num(last_f.get('straddle_points')) if last_f else None
    fixed_change_pct = _pct_change(straddle_first_f, straddle_last_f)

    straddle_first_r = _num(first_r.get('straddle_pct_spot')) if first_r else None
    straddle_last_r = _num(last_r.get('straddle_pct_spot')) if last_r else None
    rolling_change_pct = _pct_change(straddle_first_r, straddle_last_r)

    # Lookback metrics for recent moves
    recent_rolling = valid_rolling[-15:] if len(valid_rolling) >= 15 else valid_rolling
    recent_15m_spot_move = _spot_move_pct(
        _num(recent_rolling[0].get('spot')) if recent_rolling else None,
        spot_last
    )
    recent_15m_duration = _minutes_between(
        recent_rolling[0]['minute'] if recent_rolling else None,
        last_r['minute'] if last_r else None
    )

    # 30-min spot range for vol expansion detection
    last_30 = [r for r in valid_rolling if _minutes_between(r['minute'], last_r['minute'] if last_r else None) is not None
               and _minutes_between(r['minute'], last_r['minute']) <= 30]
    spot_range_30m = 0.0
    if last_30:
        spots = [_num(r.get('spot')) for r in last_30 if _num(r.get('spot')) is not None]
        if spots and spots[0]:
            spot_range_30m = abs(100.0 * (max(spots) - min(spots)) / spots[0]) if spots[0] else 0.0

    straddle_change_30m = None
    if last_30 and len(last_30) >= 2:
        straddle_change_30m = _pct_change(
            _num(last_30[0].get('straddle_pct_spot')),
            _num(last_30[-1].get('straddle_pct_spot'))
        )

    # Premium divergence: fixed-strike expanding relative to rolling-ATM
    premium_divergence = None
    if fixed_change_pct is not None and rolling_change_pct is not None:
        premium_divergence = fixed_change_pct - rolling_change_pct

    # Strike changes and crossings for whipsaw detection
    strike_changes = _count_strike_changes(valid_rolling)
    crossings = _spot_crossings(valid_rolling, anchor_strike) if anchor_strike else 0
    max_straddle_swing = _max_swing(valid_fixed, 'straddle_points')

    # CE/PE split for drift direction detection
    ce_first_f = _num(first_f.get('ce_ltp')) if first_f else None
    ce_last_f = _num(last_f.get('ce_ltp')) if last_f else None
    pe_first_f = _num(first_f.get('pe_ltp')) if first_f else None
    pe_last_f = _num(last_f.get('pe_ltp')) if last_f else None
    ce_change = _pct_change(ce_first_f, ce_last_f)
    pe_change = _pct_change(pe_first_f, pe_last_f)

    near_expiry = trading_dte is not None and trading_dte <= 1

    # ---- Pattern 1: GRADUAL_DRIFT ----
    if (spot_move is not None and abs(spot_move) > 0.3
            and duration_min is not None and duration_min >= 30
            and premium_divergence is not None and premium_divergence > 5
            and (spot_range_30m < 0.6 or spot_range_30m is None)):
        drift_direction = 'BEARISH' if spot_move < 0 else 'BULLISH'
        losing_leg = 'PE' if spot_move < 0 else 'CE'
        urgency = 'HIGH' if abs(spot_move) > 0.6 else 'MEDIUM'
        if fixed_change_pct is not None and fixed_change_pct > 15:
            urgency = 'HIGH'
        patterns.append(dict(
            pattern='GRADUAL_DRIFT',
            urgency=urgency,
            confidence=min(0.95, 0.5 + abs(spot_move) / 2 + (premium_divergence or 0) / 50),
            signals=dict(
                spot_move_pct=round(spot_move, 3),
                duration_minutes=round(duration_min, 1),
                fixed_straddle_change_pct=_r(fixed_change_pct, 2),
                rolling_straddle_change_pct=_r(rolling_change_pct, 2),
                premium_divergence_pct=_r(premium_divergence, 2),
                drift_direction=drift_direction,
                losing_leg=losing_leg,
                ce_change_pct=_r(ce_change, 2),
                pe_change_pct=_r(pe_change, 2),
            ),
            adjustment=ADJUSTMENTS['GRADUAL_DRIFT'],
            regime_alignment=_regime_alignment(regime, drift_direction),
        ))

    # ---- Pattern 2: SUDDEN_MOVE ----
    if (recent_15m_spot_move is not None and abs(recent_15m_spot_move) > 0.8
            and recent_15m_duration is not None and recent_15m_duration <= 15):
        move_direction = 'BEARISH' if recent_15m_spot_move < 0 else 'BULLISH'
        urgency = 'CRITICAL' if abs(recent_15m_spot_move) > 1.5 else 'HIGH'
        patterns.append(dict(
            pattern='SUDDEN_MOVE',
            urgency=urgency,
            confidence=min(0.95, 0.6 + abs(recent_15m_spot_move) / 3),
            signals=dict(
                recent_move_pct=round(recent_15m_spot_move, 3),
                move_duration_minutes=round(recent_15m_duration, 1),
                move_direction=move_direction,
                fixed_straddle_change_pct=_r(fixed_change_pct, 2),
            ),
            adjustment=ADJUSTMENTS['SUDDEN_MOVE'],
            regime_alignment=_regime_alignment(regime, move_direction),
        ))

    # ---- Pattern 3: VOL_EXPANSION ----
    if (spot_range_30m < 0.3
            and straddle_change_30m is not None and straddle_change_30m > 5
            and duration_min is not None and duration_min >= 30):
        urgency = 'HIGH' if straddle_change_30m > 10 else 'MEDIUM'
        patterns.append(dict(
            pattern='VOL_EXPANSION',
            urgency=urgency,
            confidence=min(0.9, 0.4 + straddle_change_30m / 20),
            signals=dict(
                spot_range_30m_pct=round(spot_range_30m, 3),
                straddle_expansion_30m_pct=round(straddle_change_30m, 2),
                rolling_straddle_change_pct=_r(rolling_change_pct, 2),
                regime_vol_level=regime.get('volatility_level') if regime else None,
                regime_vol_trend=regime.get('volatility_trend') if regime else None,
            ),
            adjustment=ADJUSTMENTS['VOL_EXPANSION'],
            regime_alignment=None,
        ))

    # ---- Pattern 4: THETA_DECAY_TRAP ----
    if near_expiry and anchor_strike is not None and spot_last is not None:
        distance_pct = abs(100.0 * (spot_last - anchor_strike) / anchor_strike)
        if distance_pct > 1.0:
            urgency = 'HIGH' if distance_pct > 2.0 else 'MEDIUM'
            patterns.append(dict(
                pattern='THETA_DECAY_TRAP',
                urgency=urgency,
                confidence=min(0.85, 0.4 + distance_pct / 5),
                signals=dict(
                    trading_dte=trading_dte,
                    spot_distance_from_strike_pct=round(distance_pct, 2),
                    anchor_strike=anchor_strike,
                    current_spot=round(spot_last, 2),
                    fixed_straddle_change_pct=_r(fixed_change_pct, 2),
                ),
                adjustment=ADJUSTMENTS['THETA_DECAY_TRAP'],
                regime_alignment=None,
            ))

    # ---- Pattern 5: WHIPSAW ----
    if strike_changes >= 3 or crossings >= 3:
        urgency = 'MEDIUM'
        swing_ratio = 0.0
        if straddle_first_f and straddle_first_f > 0:
            swing_ratio = max_straddle_swing / straddle_first_f
        if swing_ratio > 0.15:
            urgency = 'HIGH'
        patterns.append(dict(
            pattern='WHIPSAW',
            urgency=urgency,
            confidence=min(0.85, 0.3 + strike_changes / 10 + crossings / 10),
            signals=dict(
                strike_changes_60m=strike_changes,
                spot_crossings_60m=crossings,
                max_straddle_swing_points=round(max_straddle_swing, 2),
                net_premium_change_pct=_r(fixed_change_pct, 2),
            ),
            adjustment=ADJUSTMENTS['WHIPSAW'],
            regime_alignment=None,
        ))

    # ---- Pattern 6: GAMMA_SQUEEZE ----
    if near_expiry and anchor_strike is not None and spot_last is not None:
        pin_distance_pct = abs(100.0 * (spot_last - anchor_strike) / anchor_strike)
        if pin_distance_pct < 0.3:
            vol_contracting = (regime and regime.get('volatility_trend') == 'CONTRACTING')
            vol_expanding = (regime and regime.get('volatility_trend') == 'EXPANDING')
            if vol_contracting or vol_expanding:
                # Expanding volatility near the strike is the risk; a pin with falling volatility is usually the straddle's
                # best case, so it is a suggestion (MEDIUM, never automatic) rather than an automatic close.
                urgency = 'CRITICAL' if vol_expanding else 'MEDIUM'
                patterns.append(dict(
                    pattern='GAMMA_SQUEEZE',
                    urgency=urgency,
                    confidence=0.6 if vol_contracting else 0.75,
                    signals=dict(
                        trading_dte=trading_dte,
                        pin_distance_pct=round(pin_distance_pct, 2),
                        anchor_strike=anchor_strike,
                        current_spot=round(spot_last, 2),
                        vol_trend=regime.get('volatility_trend') if regime else None,
                        regime_state='PIN' if vol_contracting else 'BREAKOUT_RISK',
                    ),
                    adjustment=ADJUSTMENTS['GAMMA_SQUEEZE'],
                    regime_alignment=None,
                ))

    rank = {u: i for i, u in enumerate(URGENCY)}
    patterns.sort(key=lambda p: (rank.get(p['urgency'], 0), p['confidence']), reverse=True)

    return patterns


def _regime_alignment(regime, direction):
    if not regime or not direction:
        return None
    regime_dir = regime.get('direction')
    if regime_dir == 'INSUFFICIENT_EVIDENCE':
        return dict(aligned=None, regime_direction=regime_dir, note='Regime has insufficient evidence')
    aligned = regime_dir == direction
    return dict(
        aligned=aligned,
        regime_direction=regime_dir,
        note=f'Regime confirms {direction.lower()} bias' if aligned
             else f'Regime says {regime_dir} — pattern may reverse',
    )


def straddle_health(rolling_rows, fixed_rows, anchor_strike, initial_premium=None):
    """Current straddle P&L and health metrics."""
    valid_fixed = [r for r in fixed_rows if r.get('status') == 'VALID']
    valid_rolling = [r for r in rolling_rows if r.get('status') == 'VALID']

    if not valid_fixed and not valid_rolling:
        return dict(status='NO_DATA')

    last_f = valid_fixed[-1] if valid_fixed else None
    first_f = valid_fixed[0] if valid_fixed else None
    last_r = valid_rolling[-1] if valid_rolling else None

    result = dict(status='OK')

    if last_f:
        current_straddle = _num(last_f.get('straddle_points'))
        initial = _num(first_f.get('straddle_points')) if first_f else initial_premium
        result['current_straddle_points'] = _r(current_straddle, 2)
        result['initial_straddle_points'] = _r(initial, 2)
        if current_straddle and initial:
            pnl = initial - current_straddle
            result['unrealized_pnl_points'] = round(pnl, 2)
            result['pnl_pct_of_premium'] = round(100.0 * pnl / initial, 2)
            result['is_losing'] = pnl < 0
        result['ce_ltp'] = _num(last_f.get('ce_ltp'))
        result['pe_ltp'] = _num(last_f.get('pe_ltp'))

    if last_r:
        result['current_spot'] = _num(last_r.get('spot'))
        result['rolling_atm_straddle_pct'] = _num(last_r.get('straddle_pct_spot'))

    if anchor_strike:
        result['anchor_strike'] = anchor_strike
        if last_r and last_r.get('spot'):
            result['spot_distance_from_strike'] = round(_num(last_r['spot']) - anchor_strike, 2)
            result['spot_distance_pct'] = round(100.0 * (_num(last_r['spot']) - anchor_strike) / anchor_strike, 2)

    return result


def adjustment_summary(patterns, health):
    """Top-level recommendation combining all detected patterns."""
    if not patterns:
        return dict(
            status='NO_PATTERN',
            recommendation='Position is within normal parameters. No adjustment needed.',
            urgency='LOW',
        )

    top = patterns[0]
    active_count = len(patterns)

    if active_count == 1:
        return dict(
            status='SINGLE_PATTERN',
            primary_pattern=top['pattern'],
            recommendation=top['adjustment']['description'],
            primary_action=top['adjustment']['primary'],
            urgency=top['urgency'],
            actions=top['adjustment']['actions'],
            risk=top['adjustment']['risk'],
        )

    return dict(
        status='MULTIPLE_PATTERNS',
        primary_pattern=top['pattern'],
        recommendation=f'{active_count} patterns detected. Priority: {top["pattern"].replace("_", " ").title()} '
                        f'({top["urgency"]}). {top["adjustment"]["description"]}',
        primary_action=top['adjustment']['primary'],
        urgency=top['urgency'],
        actions=top['adjustment']['actions'],
        risk=top['adjustment']['risk'],
        secondary_patterns=[p['pattern'] for p in patterns[1:]],
    )
