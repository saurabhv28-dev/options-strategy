"""Progressive Boundary Straddle (PBS) engine: boundary calculation, milestone tracking and exit rules.

Sells an ATM call and put, captures premium decay, tightens price boundaries as profit increases,
and exits both legs together when a boundary is breached.  No leg cutting, rolling or auto re-entry.
"""

ENGINE_VERSION = 'pbs-1.0'

MILESTONES = (
    # (profit_pct_of_premium, distance_reduction_factor, label)
    (0.10, 0.70, '10%'),   # reduce distance to 70% of current
    (0.15, 0.90, '15%'),   # reduce remaining distance by another 10% (multiply by 0.90)
)


def initial_boundaries(entry_spot: float, combined_premium: float) -> dict:
    distance = 0.30 * combined_premium
    return dict(
        entry_spot=entry_spot,
        combined_premium=combined_premium,
        distance=round(distance, 2),
        lower=round(entry_spot - distance, 2),
        upper=round(entry_spot + distance, 2),
        milestones_hit=[],
        stage='INITIAL',
    )


def check_milestones(state: dict, current_spot: float, net_pnl_points: float) -> dict:
    """Check profit milestones and tighten boundaries.  Returns updated state dict (new object)."""
    state = dict(state)
    state['milestones_hit'] = list(state.get('milestones_hit') or [])
    premium = state['combined_premium']
    if premium <= 0:
        return state

    hit_any = False
    for pct, factor, label in MILESTONES:
        threshold = pct * premium
        if net_pnl_points >= threshold and label not in state['milestones_hit']:
            state['milestones_hit'].append(label)
            new_distance = round(state['distance'] * factor, 2)
            new_lower = round(current_spot - new_distance, 2)
            new_upper = round(current_spot + new_distance, 2)
            # never widen
            state['lower'] = max(state['lower'], new_lower)
            state['upper'] = min(state['upper'], new_upper)
            state['distance'] = new_distance
            hit_any = True

    if hit_any:
        if '15%' in state['milestones_hit']:
            state['stage'] = '15%'
        elif '10%' in state['milestones_hit']:
            state['stage'] = '10%'

    return state


def boundary_breach(state: dict, current_spot: float) -> str | None:
    """Returns 'LOWER' or 'UPPER' if breached, else None."""
    if current_spot <= state['lower']:
        return 'LOWER'
    if current_spot >= state['upper']:
        return 'UPPER'
    return None


def boundary_distances(state: dict, current_spot: float) -> dict:
    return dict(
        to_lower=round(current_spot - state['lower'], 2),
        to_upper=round(state['upper'] - current_spot, 2),
    )


def next_milestone_info(state: dict) -> dict | None:
    """What the next milestone is and how much profit is needed."""
    premium = state.get('combined_premium', 0)
    hit = state.get('milestones_hit') or []
    for pct, _, label in MILESTONES:
        if label not in hit:
            return dict(label=label, profit_needed=round(pct * premium, 2), pct=pct)
    return None


def pbs_view(state: dict, current_spot: float, net_pnl_points: float) -> dict:
    """Full monitoring view for the UI."""
    dists = boundary_distances(state, current_spot)
    nxt = next_milestone_info(state)
    prem = state.get('combined_premium') or 0
    return dict(
        entry_spot=state['entry_spot'],
        combined_premium=state['combined_premium'],
        lower=state['lower'],
        upper=state['upper'],
        distance=state['distance'],
        stage=state['stage'],
        milestones_hit=state.get('milestones_hit', []),
        to_lower=dists['to_lower'],
        to_upper=dists['to_upper'],
        net_pnl_points=round(net_pnl_points, 2),
        profit_pct=round(100 * net_pnl_points / prem, 2) if prem else None,
        next_milestone=nxt,
        breach=boundary_breach(state, current_spot),
    )
