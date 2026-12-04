"""PBS Leg-Recycle variant: backtest 4 strategies on real/synth feeds and produce HTML report.

Strategies:
  1. PLAIN_STRADDLE       – sell ATM straddle, hold until square-off or end of feed
  2. DYNAMIC_LEG_CUTTER   – sell ATM straddle, cut losing leg on big move, re-enter on reversal
  3. PBS_SIMPLE           – progressive boundary straddle, exit both legs on breach
  4. PBS_LEG_RECYCLE      – PBS but on breach: cut losing leg only, when remaining leg
                           loses 10pts from that moment re-sell the cut leg at current
                           premium and redefine boundaries. Total SL=3000, max profit=2000.

Usage:
  python -I pbs_legrecycle_backtest.py <feeds_dir> <output_dir>
  e.g. python -I pbs_legrecycle_backtest.py C:\options-strategy\backend\synth\real_feeds C:\options-strategy\output\pbs-legrecycle
"""
import csv, json, math, sys, time
from datetime import datetime, time as dtime
from pathlib import Path

SLIPPAGE = 0.5
LOT_SIZE = 25
SQUAREOFF = dtime(15, 15, 0)
CHECK_INTERVAL = 2

# PBS parameters
PBS_DISTANCE_FACTOR = 0.30
PBS_MILESTONES = [(0.10, 0.70, '10%'), (0.15, 0.90, '15%')]

# DLC parameters
DLC_STOP_PCT = 50       # cut leg when premium rises 50% above entry
DLC_REENTRY_DROP = 0.15 # re-enter when cut leg premium drops 15% from peak after cut

# PBS Leg-Recycle parameters
RECYCLE_REMAINING_DROP = 10  # points: when remaining leg loses this much, re-sell cut leg
RECYCLE_TOTAL_SL = 3000      # rupees
RECYCLE_MAX_PROFIT = 2000    # rupees


def load_feed(path):
    rows = []
    with open(path, newline='') as f:
        for r in csv.DictReader(f):
            rows.append(dict(
                timestamp=datetime.strptime(r['timestamp'], '%Y-%m-%d %H:%M:%S'),
                spot=float(r['spot']),
                call_strike=float(r['call_strike']),
                call_ltp=float(r['call_ltp']),
                call_qty=int(float(r['call_qty'])),
                put_strike=float(r['put_strike']),
                put_ltp=float(r['put_ltp']),
                put_qty=int(float(r['put_qty'])),
            ))
    return rows


def pbs_boundaries(spot, combined_premium):
    d = PBS_DISTANCE_FACTOR * combined_premium
    return dict(entry_spot=spot, combined_premium=combined_premium, distance=round(d, 2),
                lower=round(spot - d, 2), upper=round(spot + d, 2), milestones_hit=[], stage='INITIAL')


def pbs_check_milestones(state, spot, pnl_pts):
    state = dict(state, milestones_hit=list(state.get('milestones_hit') or []))
    prem = state['combined_premium']
    if prem <= 0:
        return state
    for pct, factor, label in PBS_MILESTONES:
        if pnl_pts >= pct * prem and label not in state['milestones_hit']:
            state['milestones_hit'].append(label)
            nd = round(state['distance'] * factor, 2)
            state['lower'] = max(state['lower'], round(spot - nd, 2))
            state['upper'] = min(state['upper'], round(spot + nd, 2))
            state['distance'] = nd
    if '15%' in state['milestones_hit']:
        state['stage'] = '15%'
    elif '10%' in state['milestones_hit']:
        state['stage'] = '10%'
    return state


def pbs_breach(state, spot):
    if spot <= state['lower']:
        return 'LOWER'
    if spot >= state['upper']:
        return 'UPPER'
    return None


# ─── Strategy runners ───

def run_plain_straddle(rows):
    entry = rows[0]
    ce_entry = entry['call_ltp'] - SLIPPAGE
    pe_entry = entry['put_ltp'] - SLIPPAGE
    credit = ce_entry + pe_entry
    path, peak, worst = [], 0.0, 0.0
    exit_reason = 'END_OF_FEED'
    exit_row = rows[-1]
    for i, r in enumerate(rows):
        pnl_pts = credit - (r['call_ltp'] + r['put_ltp'])
        pnl_rs = pnl_pts * LOT_SIZE
        peak = max(peak, pnl_rs)
        worst = min(worst, pnl_rs)
        if i % 60 == 0:
            path.append(dict(second=i, time=r['timestamp'].strftime('%H:%M:%S'),
                             spot=r['spot'], pnl_rupees=round(pnl_rs, 2)))
        if r['timestamp'].time() >= SQUAREOFF:
            exit_reason = 'SQUAREOFF'
            exit_row = r
            break
    exit_cost = exit_row['call_ltp'] + SLIPPAGE + exit_row['put_ltp'] + SLIPPAGE
    final_pts = credit - exit_cost
    return dict(strategy='PLAIN_STRADDLE', exit_reason=exit_reason,
                net_rupees=round(final_pts * LOT_SIZE, 2), peak=round(peak, 2),
                worst=round(worst, 2), drawdown=round(peak - final_pts * LOT_SIZE, 2),
                path=path, events=[], entry_credit=round(credit, 2),
                duration_sec=(exit_row['timestamp'] - rows[0]['timestamp']).total_seconds())


def run_dynamic_leg_cutter(rows):
    entry = rows[0]
    ce_entry = entry['call_ltp'] - SLIPPAGE
    pe_entry = entry['put_ltp'] - SLIPPAGE
    credit = ce_entry + pe_entry
    ce_held, pe_held = True, True
    ce_cut_peak = pe_cut_peak = 0
    ce_reentries, pe_reentries = 0, 0
    ce_sell_price, pe_sell_price = ce_entry, pe_entry
    total_realized = 0.0  # realized from cut legs
    events, path = [], []
    exit_reason = 'END_OF_FEED'
    exit_row = rows[-1]
    peak, worst = 0.0, 0.0

    for i, r in enumerate(rows):
        ce_ltp, pe_ltp = r['call_ltp'], r['put_ltp']
        # current open P&L
        open_pnl = 0.0
        if ce_held:
            open_pnl += (ce_sell_price - ce_ltp) * LOT_SIZE
        if pe_held:
            open_pnl += (pe_sell_price - pe_ltp) * LOT_SIZE
        total_pnl = total_realized + open_pnl
        peak = max(peak, total_pnl)
        worst = min(worst, total_pnl)

        if i % 60 == 0:
            path.append(dict(second=i, time=r['timestamp'].strftime('%H:%M:%S'),
                             spot=r['spot'], pnl_rupees=round(total_pnl, 2)))

        if i % CHECK_INTERVAL != 0:
            continue

        # Cut logic: if held leg premium rises 50% above sell price
        if ce_held and ce_ltp >= ce_sell_price * (1 + DLC_STOP_PCT / 100):
            total_realized += (ce_sell_price - (ce_ltp + SLIPPAGE)) * LOT_SIZE
            ce_held = False
            ce_cut_peak = ce_ltp
            events.append(dict(second=i, event='CUT_CE', ltp=ce_ltp))
        if pe_held and pe_ltp >= pe_sell_price * (1 + DLC_STOP_PCT / 100):
            total_realized += (pe_sell_price - (pe_ltp + SLIPPAGE)) * LOT_SIZE
            pe_held = False
            pe_cut_peak = pe_ltp
            events.append(dict(second=i, event='CUT_PE', ltp=pe_ltp))

        # Re-entry: cut leg premium dropped 15% from peak since cut
        if not ce_held and ce_ltp <= ce_cut_peak * (1 - DLC_REENTRY_DROP) and ce_reentries < 2:
            ce_sell_price = ce_ltp - SLIPPAGE
            ce_held = True
            ce_reentries += 1
            events.append(dict(second=i, event='REENTRY_CE', ltp=ce_ltp))
        elif not ce_held:
            ce_cut_peak = max(ce_cut_peak, ce_ltp)

        if not pe_held and pe_ltp <= pe_cut_peak * (1 - DLC_REENTRY_DROP) and pe_reentries < 2:
            pe_sell_price = pe_ltp - SLIPPAGE
            pe_held = True
            pe_reentries += 1
            events.append(dict(second=i, event='REENTRY_PE', ltp=pe_ltp))
        elif not pe_held:
            pe_cut_peak = max(pe_cut_peak, pe_ltp)

        if r['timestamp'].time() >= SQUAREOFF:
            exit_reason = 'SQUAREOFF'
            exit_row = r
            break

    # Close remaining legs
    final_realized = total_realized
    if ce_held:
        final_realized += (ce_sell_price - (exit_row['call_ltp'] + SLIPPAGE)) * LOT_SIZE
    if pe_held:
        final_realized += (pe_sell_price - (exit_row['put_ltp'] + SLIPPAGE)) * LOT_SIZE

    return dict(strategy='DYNAMIC_LEG_CUTTER', exit_reason=exit_reason,
                net_rupees=round(final_realized, 2), peak=round(peak, 2),
                worst=round(worst, 2), drawdown=round(peak - final_realized, 2),
                path=path, events=events, entry_credit=round(credit, 2),
                cuts=len([e for e in events if e['event'].startswith('CUT')]),
                reentries=len([e for e in events if e['event'].startswith('REENTRY')]),
                duration_sec=(exit_row['timestamp'] - rows[0]['timestamp']).total_seconds())


def run_pbs_simple(rows):
    entry = rows[0]
    ce_entry = entry['call_ltp'] - SLIPPAGE
    pe_entry = entry['put_ltp'] - SLIPPAGE
    credit = ce_entry + pe_entry
    combined = entry['call_ltp'] + entry['put_ltp']
    pbs = pbs_boundaries(entry['spot'], combined)
    path, events = [], []
    peak, worst = 0.0, 0.0
    exit_reason = 'END_OF_FEED'
    exit_row = rows[-1]
    last_check = -CHECK_INTERVAL

    for i, r in enumerate(rows):
        pnl_pts = credit - (r['call_ltp'] + r['put_ltp'])
        pnl_rs = pnl_pts * LOT_SIZE
        peak = max(peak, pnl_rs)
        worst = min(worst, pnl_rs)
        if i % 60 == 0:
            path.append(dict(second=i, time=r['timestamp'].strftime('%H:%M:%S'),
                             spot=r['spot'], pnl_rupees=round(pnl_rs, 2),
                             lower=pbs['lower'], upper=pbs['upper']))
        if i - last_check >= CHECK_INTERVAL:
            last_check = i
            pbs = pbs_check_milestones(pbs, r['spot'], pnl_pts)
            breach = pbs_breach(pbs, r['spot'])
            if breach:
                exit_reason = 'PBS_BREACH_' + breach
                exit_row = r
                events.append(dict(second=i, event='BREACH', direction=breach))
                break
        if r['timestamp'].time() >= SQUAREOFF:
            exit_reason = 'SQUAREOFF'
            exit_row = r
            break

    exit_cost = exit_row['call_ltp'] + SLIPPAGE + exit_row['put_ltp'] + SLIPPAGE
    final_pts = credit - exit_cost
    return dict(strategy='PBS_SIMPLE', exit_reason=exit_reason,
                net_rupees=round(final_pts * LOT_SIZE, 2), peak=round(peak, 2),
                worst=round(worst, 2), drawdown=round(peak - final_pts * LOT_SIZE, 2),
                path=path, events=events, entry_credit=round(credit, 2),
                pbs_final=dict(lower=pbs['lower'], upper=pbs['upper'], stage=pbs['stage']),
                duration_sec=(exit_row['timestamp'] - rows[0]['timestamp']).total_seconds())


def run_pbs_leg_recycle(rows):
    """PBS + leg recycle: on breach cut losing leg, when remaining loses 10pts re-sell and redefine."""
    entry = rows[0]
    ce_entry = entry['call_ltp'] - SLIPPAGE
    pe_entry = entry['put_ltp'] - SLIPPAGE
    credit = ce_entry + pe_entry
    combined = entry['call_ltp'] + entry['put_ltp']
    pbs = pbs_boundaries(entry['spot'], combined)

    ce_held, pe_held = True, True
    ce_sell_price, pe_sell_price = ce_entry, pe_entry
    total_realized = 0.0
    remaining_ltp_at_cut = None  # LTP of the remaining leg when the other was cut
    remaining_leg = None  # 'CE' or 'PE'
    recycle_count = 0
    path, events = [], []
    peak, worst = 0.0, 0.0
    exit_reason = 'END_OF_FEED'
    exit_row = rows[-1]
    last_check = -CHECK_INTERVAL

    for i, r in enumerate(rows):
        ce_ltp, pe_ltp = r['call_ltp'], r['put_ltp']
        spot = r['spot']

        # Compute running P&L
        open_pnl = 0.0
        if ce_held:
            open_pnl += (ce_sell_price - ce_ltp) * LOT_SIZE
        if pe_held:
            open_pnl += (pe_sell_price - pe_ltp) * LOT_SIZE
        total_pnl = total_realized + open_pnl
        peak = max(peak, total_pnl)
        worst = min(worst, total_pnl)

        if i % 60 == 0:
            path.append(dict(second=i, time=r['timestamp'].strftime('%H:%M:%S'),
                             spot=spot, pnl_rupees=round(total_pnl, 2),
                             lower=pbs['lower'], upper=pbs['upper'],
                             ce_held=ce_held, pe_held=pe_held))

        # Hard SL check
        if total_pnl <= -RECYCLE_TOTAL_SL:
            exit_reason = 'STOP_LOSS_3000'
            exit_row = r
            events.append(dict(second=i, event='STOP_LOSS', pnl=round(total_pnl, 2)))
            break

        # Max profit check
        if total_pnl >= RECYCLE_MAX_PROFIT:
            exit_reason = 'MAX_PROFIT_2000'
            exit_row = r
            events.append(dict(second=i, event='MAX_PROFIT', pnl=round(total_pnl, 2)))
            break

        if r['timestamp'].time() >= SQUAREOFF:
            exit_reason = 'SQUAREOFF'
            exit_row = r
            break

        if i - last_check < CHECK_INTERVAL:
            continue
        last_check = i

        # State: both legs held — run PBS logic
        if ce_held and pe_held:
            pnl_pts = credit - (ce_ltp + pe_ltp)
            pbs = pbs_check_milestones(pbs, spot, pnl_pts)
            breach = pbs_breach(pbs, spot)
            if breach:
                # Cut LOSING leg only
                if breach == 'UPPER':
                    # Spot went up → CE is losing (premium increased)
                    losing_leg = 'CE'
                else:
                    # Spot went down → PE is losing
                    losing_leg = 'PE'

                if losing_leg == 'CE':
                    total_realized += (ce_sell_price - (ce_ltp + SLIPPAGE)) * LOT_SIZE
                    ce_held = False
                    remaining_leg = 'PE'
                    remaining_ltp_at_cut = pe_ltp
                    events.append(dict(second=i, event='BREACH_CUT_CE', spot=spot,
                                       ce_ltp=ce_ltp, pe_ltp=pe_ltp,
                                       lower=pbs['lower'], upper=pbs['upper']))
                else:
                    total_realized += (pe_sell_price - (pe_ltp + SLIPPAGE)) * LOT_SIZE
                    pe_held = False
                    remaining_leg = 'CE'
                    remaining_ltp_at_cut = ce_ltp
                    events.append(dict(second=i, event='BREACH_CUT_PE', spot=spot,
                                       ce_ltp=ce_ltp, pe_ltp=pe_ltp,
                                       lower=pbs['lower'], upper=pbs['upper']))
                recycle_count += 1

        # State: one leg cut, waiting for remaining leg to lose 10pts
        elif remaining_leg is not None:
            if remaining_leg == 'CE':
                remaining_current = ce_ltp
            else:
                remaining_current = pe_ltp
            loss_since_cut = remaining_current - remaining_ltp_at_cut

            if loss_since_cut >= RECYCLE_REMAINING_DROP:
                # Re-sell the cut leg at current premium and redefine boundaries
                new_combined = ce_ltp + pe_ltp
                if remaining_leg == 'CE':
                    # PE was cut, re-sell PE
                    pe_sell_price = pe_ltp - SLIPPAGE
                    pe_held = True
                    events.append(dict(second=i, event='RECYCLE_PE', spot=spot,
                                       new_pe_sell=round(pe_sell_price, 2),
                                       new_combined=round(new_combined, 2)))
                else:
                    # CE was cut, re-sell CE
                    ce_sell_price = ce_ltp - SLIPPAGE
                    ce_held = True
                    events.append(dict(second=i, event='RECYCLE_CE', spot=spot,
                                       new_ce_sell=round(ce_sell_price, 2),
                                       new_combined=round(new_combined, 2)))
                # Redefine PBS boundaries based on current premium
                pbs = pbs_boundaries(spot, new_combined)
                remaining_leg = None
                remaining_ltp_at_cut = None

    # Close remaining open legs
    final = total_realized
    if ce_held:
        final += (ce_sell_price - (exit_row['call_ltp'] + SLIPPAGE)) * LOT_SIZE
    if pe_held:
        final += (pe_sell_price - (exit_row['put_ltp'] + SLIPPAGE)) * LOT_SIZE

    return dict(strategy='PBS_LEG_RECYCLE', exit_reason=exit_reason,
                net_rupees=round(final, 2), peak=round(peak, 2),
                worst=round(worst, 2), drawdown=round(peak - final, 2),
                path=path, events=events, entry_credit=round(credit, 2),
                recycles=recycle_count,
                pbs_final=dict(lower=pbs['lower'], upper=pbs['upper'], stage=pbs['stage']),
                duration_sec=(exit_row['timestamp'] - rows[0]['timestamp']).total_seconds())


RUNNERS = [run_plain_straddle, run_dynamic_leg_cutter, run_pbs_simple, run_pbs_leg_recycle]
STRATEGY_NAMES = {
    'PLAIN_STRADDLE': 'Plain Straddle',
    'DYNAMIC_LEG_CUTTER': 'Dynamic Leg Cutter',
    'PBS_SIMPLE': 'PBS Simple',
    'PBS_LEG_RECYCLE': 'PBS Leg-Recycle',
}
STRATEGY_COLORS = {
    'PLAIN_STRADDLE': '#6366f1',
    'DYNAMIC_LEG_CUTTER': '#f59e0b',
    'PBS_SIMPLE': '#10b981',
    'PBS_LEG_RECYCLE': '#ef4444',
}


def render_html(all_results, feeds_meta):
    """Generate a self-contained HTML report."""
    # Aggregate stats per strategy
    stats = {}
    for s in ['PLAIN_STRADDLE', 'DYNAMIC_LEG_CUTTER', 'PBS_SIMPLE', 'PBS_LEG_RECYCLE']:
        rs = [r for r in all_results if r['strategy'] == s]
        nets = [r['net_rupees'] for r in rs]
        wins = sum(1 for n in nets if n >= 0)
        losses = len(nets) - wins
        total = sum(nets)
        avg = total / len(nets) if nets else 0
        worst_dd = max((r['drawdown'] for r in rs), default=0)
        avg_dur = sum(r['duration_sec'] for r in rs) / len(rs) if rs else 0
        stats[s] = dict(total=round(total, 2), avg=round(avg, 2), wins=wins, losses=losses,
                        win_rate=round(100 * wins / len(nets), 1) if nets else 0,
                        best=round(max(nets, default=0), 2), worst_trade=round(min(nets, default=0), 2),
                        worst_drawdown=round(worst_dd, 2), avg_duration_min=round(avg_dur / 60, 1),
                        count=len(rs))

    # Per-feed comparison table
    feeds = sorted(set(r.get('feed', '') for r in all_results))
    feed_rows = []
    for f in feeds:
        row = {'feed': f}
        for s in ['PLAIN_STRADDLE', 'DYNAMIC_LEG_CUTTER', 'PBS_SIMPLE', 'PBS_LEG_RECYCLE']:
            match = next((r for r in all_results if r.get('feed') == f and r['strategy'] == s), None)
            row[s] = match['net_rupees'] if match else None
        best_s = max((s for s in ['PLAIN_STRADDLE', 'DYNAMIC_LEG_CUTTER', 'PBS_SIMPLE', 'PBS_LEG_RECYCLE'] if row.get(s) is not None),
                     key=lambda s: row[s], default=None)
        row['best'] = best_s
        feed_rows.append(row)

    # Strategy with best total
    best_strategy = max(stats, key=lambda s: stats[s]['total'])

    # Path data for charts (JSON for inline JS)
    chart_data = {}
    for f in feeds:
        chart_data[f] = {}
        for s in ['PLAIN_STRADDLE', 'DYNAMIC_LEG_CUTTER', 'PBS_SIMPLE', 'PBS_LEG_RECYCLE']:
            match = next((r for r in all_results if r.get('feed') == f and r['strategy'] == s), None)
            if match and match.get('path'):
                chart_data[f][s] = match['path']

    html = f'''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>PBS Leg-Recycle Backtest Report</title>
<style>
:root {{ --bg: #0f172a; --card: #1e293b; --text: #e2e8f0; --muted: #94a3b8; --accent: #3b82f6;
         --green: #22c55e; --red: #ef4444; --border: #334155; }}
* {{ margin: 0; padding: 0; box-sizing: border-box; }}
body {{ font-family: 'Inter', -apple-system, sans-serif; background: var(--bg); color: var(--text);
        padding: 24px; max-width: 1400px; margin: 0 auto; }}
h1 {{ font-size: 28px; margin-bottom: 8px; }}
.subtitle {{ color: var(--muted); margin-bottom: 32px; font-size: 14px; }}
.winner-banner {{ background: linear-gradient(135deg, #1e3a5f, #1e293b); border: 1px solid var(--accent);
                  border-radius: 12px; padding: 24px; margin-bottom: 32px; text-align: center; }}
.winner-banner h2 {{ color: var(--accent); font-size: 22px; }}
.winner-banner .amount {{ font-size: 36px; font-weight: 700; color: var(--green); margin: 8px 0; }}
.cards {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 16px; margin-bottom: 32px; }}
.card {{ background: var(--card); border-radius: 12px; padding: 20px; border: 1px solid var(--border); }}
.card h3 {{ font-size: 16px; margin-bottom: 12px; display: flex; align-items: center; gap: 8px; }}
.card .dot {{ width: 12px; height: 12px; border-radius: 50%; display: inline-block; }}
.stat {{ display: flex; justify-content: space-between; padding: 6px 0; border-bottom: 1px solid var(--border); font-size: 14px; }}
.stat:last-child {{ border-bottom: none; }}
.stat .label {{ color: var(--muted); }}
.stat .value {{ font-weight: 600; }}
.pos {{ color: var(--green); }}
.neg {{ color: var(--red); }}
table {{ width: 100%; border-collapse: collapse; margin-bottom: 32px; font-size: 14px; }}
th, td {{ padding: 10px 12px; text-align: right; border-bottom: 1px solid var(--border); }}
th {{ background: var(--card); color: var(--muted); font-weight: 600; position: sticky; top: 0; }}
td:first-child, th:first-child {{ text-align: left; }}
tr:hover {{ background: rgba(59, 130, 246, 0.05); }}
.best-cell {{ font-weight: 700; text-decoration: underline; }}
.chart-section {{ margin-bottom: 32px; }}
.chart-section h3 {{ margin-bottom: 16px; }}
canvas {{ background: var(--card); border-radius: 8px; border: 1px solid var(--border); }}
.feed-chart {{ margin-bottom: 24px; }}
.legend {{ display: flex; gap: 20px; margin-bottom: 12px; flex-wrap: wrap; }}
.legend-item {{ display: flex; align-items: center; gap: 6px; font-size: 13px; color: var(--muted); }}
.legend-dot {{ width: 10px; height: 10px; border-radius: 50%; }}
footer {{ text-align: center; color: var(--muted); font-size: 12px; padding: 32px 0 16px; }}
</style>
</head>
<body>
<h1>PBS Leg-Recycle Backtest Report</h1>
<p class="subtitle">Comparative backtest across {len(feeds)} feed sessions &middot; {len(all_results)} total runs &middot; Generated {datetime.now().strftime("%Y-%m-%d %H:%M")}</p>

<div class="winner-banner">
  <h2>Best Strategy: {STRATEGY_NAMES[best_strategy]}</h2>
  <div class="amount">&#8377;{stats[best_strategy]["total"]:,.0f} total P&amp;L</div>
  <p style="color:var(--muted)">{stats[best_strategy]["wins"]}W / {stats[best_strategy]["losses"]}L across {stats[best_strategy]["count"]} feeds &middot; {stats[best_strategy]["win_rate"]}% win rate &middot; Avg &#8377;{stats[best_strategy]["avg"]:,.0f}/trade</p>
</div>

<div class="cards">
'''
    for s in ['PLAIN_STRADDLE', 'DYNAMIC_LEG_CUTTER', 'PBS_SIMPLE', 'PBS_LEG_RECYCLE']:
        st = stats[s]
        color = STRATEGY_COLORS[s]
        total_cls = 'pos' if st['total'] >= 0 else 'neg'
        html += f'''  <div class="card">
    <h3><span class="dot" style="background:{color}"></span>{STRATEGY_NAMES[s]}</h3>
    <div class="stat"><span class="label">Total P&L</span><span class="value {total_cls}">&#8377;{st["total"]:,.0f}</span></div>
    <div class="stat"><span class="label">Avg P&L</span><span class="value">&#8377;{st["avg"]:,.0f}</span></div>
    <div class="stat"><span class="label">Win Rate</span><span class="value">{st["win_rate"]}%</span></div>
    <div class="stat"><span class="label">W / L</span><span class="value">{st["wins"]} / {st["losses"]}</span></div>
    <div class="stat"><span class="label">Best Trade</span><span class="value pos">&#8377;{st["best"]:,.0f}</span></div>
    <div class="stat"><span class="label">Worst Trade</span><span class="value neg">&#8377;{st["worst_trade"]:,.0f}</span></div>
    <div class="stat"><span class="label">Worst Drawdown</span><span class="value neg">&#8377;{st["worst_drawdown"]:,.0f}</span></div>
    <div class="stat"><span class="label">Avg Duration</span><span class="value">{st["avg_duration_min"]:.0f} min</span></div>
  </div>
'''

    html += '''</div>

<h2 style="margin-bottom:16px">Per-Feed Comparison (Net P&amp;L &#8377;)</h2>
<table>
<tr><th>Feed</th><th>Plain Straddle</th><th>Dynamic Cutter</th><th>PBS Simple</th><th>PBS Leg-Recycle</th></tr>
'''
    for row in feed_rows:
        html += '<tr>'
        html += f'<td>{row["feed"]}</td>'
        for s in ['PLAIN_STRADDLE', 'DYNAMIC_LEG_CUTTER', 'PBS_SIMPLE', 'PBS_LEG_RECYCLE']:
            v = row.get(s)
            if v is None:
                html += '<td>-</td>'
            else:
                cls = 'pos' if v >= 0 else 'neg'
                best_cls = ' best-cell' if row['best'] == s else ''
                html += f'<td class="{cls}{best_cls}">&#8377;{v:,.0f}</td>'
        html += '</tr>\n'

    # Totals row
    html += '<tr style="font-weight:700;border-top:2px solid var(--border)">'
    html += '<td>TOTAL</td>'
    for s in ['PLAIN_STRADDLE', 'DYNAMIC_LEG_CUTTER', 'PBS_SIMPLE', 'PBS_LEG_RECYCLE']:
        v = stats[s]['total']
        cls = 'pos' if v >= 0 else 'neg'
        html += f'<td class="{cls}">&#8377;{v:,.0f}</td>'
    html += '</tr>\n</table>\n'

    # P&L charts per feed
    html += '<div class="chart-section"><h2 style="margin-bottom:16px">P&amp;L Curves by Feed</h2>\n'
    html += '<div class="legend">'
    for s in ['PLAIN_STRADDLE', 'DYNAMIC_LEG_CUTTER', 'PBS_SIMPLE', 'PBS_LEG_RECYCLE']:
        html += f'<div class="legend-item"><span class="legend-dot" style="background:{STRATEGY_COLORS[s]}"></span>{STRATEGY_NAMES[s]}</div>'
    html += '</div>\n'

    for fi, f in enumerate(feeds[:20]):  # limit charts
        html += f'<div class="feed-chart"><h3 style="font-size:14px;color:var(--muted);margin-bottom:8px">{f}</h3>'
        html += f'<canvas id="chart{fi}" width="1200" height="200"></canvas></div>\n'

    html += '</div>\n'

    # Inject chart data as JSON
    html += f'<script>\nconst CHART_DATA = {json.dumps(chart_data)};\n'
    html += f'const COLORS = {json.dumps(STRATEGY_COLORS)};\n'
    html += f'const FEEDS = {json.dumps(feeds[:20])};\n'
    html += '''
function drawChart(canvasId, feedKey) {
  const canvas = document.getElementById(canvasId);
  if (!canvas) return;
  const ctx = canvas.getContext('2d');
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  canvas.width = w * dpr; canvas.height = h * dpr;
  ctx.scale(dpr, dpr);
  const data = CHART_DATA[feedKey];
  if (!data) return;
  let allVals = [];
  for (const s in data) { data[s].forEach(p => allVals.push(p.pnl_rupees)); }
  if (!allVals.length) return;
  const mn = Math.min(...allVals, 0), mx = Math.max(...allVals, 0);
  const pad = {l:60, r:20, t:10, b:30};
  const cw = w - pad.l - pad.r, ch = h - pad.t - pad.b;
  const range = Math.max(mx - mn, 100);
  const scaleY = v => pad.t + ch - (v - mn) / range * ch;
  // zero line
  ctx.strokeStyle = '#334155'; ctx.lineWidth = 1; ctx.setLineDash([4,4]);
  ctx.beginPath(); ctx.moveTo(pad.l, scaleY(0)); ctx.lineTo(w - pad.r, scaleY(0)); ctx.stroke();
  ctx.setLineDash([]);
  // axes labels
  ctx.fillStyle = '#64748b'; ctx.font = '11px sans-serif'; ctx.textAlign = 'right';
  ctx.fillText('₹' + Math.round(mx), pad.l - 8, scaleY(mx) + 4);
  ctx.fillText('₹' + Math.round(mn), pad.l - 8, scaleY(mn) + 4);
  ctx.fillText('₹0', pad.l - 8, scaleY(0) + 4);
  for (const s in data) {
    const pts = data[s];
    if (pts.length < 2) continue;
    ctx.strokeStyle = COLORS[s]; ctx.lineWidth = 1.5; ctx.beginPath();
    pts.forEach((p, i) => {
      const x = pad.l + (i / (pts.length - 1)) * cw;
      const y = scaleY(p.pnl_rupees);
      i === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y);
    });
    ctx.stroke();
  }
}
FEEDS.forEach((f, i) => drawChart('chart' + i, f));
</script>
'''

    html += f'''
<footer>
  PBS Leg-Recycle Backtest &middot; {len(feeds)} feeds &middot; Lot size {LOT_SIZE} &middot; Slippage {SLIPPAGE} pts/side &middot;
  Recycle: remaining leg drop {RECYCLE_REMAINING_DROP}pts, SL &#8377;{RECYCLE_TOTAL_SL}, TP &#8377;{RECYCLE_MAX_PROFIT}
</footer>
</body></html>'''
    return html


def main():
    if len(sys.argv) < 3:
        print('Usage: python -I pbs_legrecycle_backtest.py <feeds_dir> <output_dir>')
        sys.exit(1)

    feeds_dir = Path(sys.argv[1])
    output_dir = Path(sys.argv[2])
    output_dir.mkdir(parents=True, exist_ok=True)

    # Load manifest
    manifest_path = feeds_dir / 'manifest.json'
    if not manifest_path.exists():
        print(f'No manifest.json in {feeds_dir}')
        sys.exit(1)
    manifest = json.loads(manifest_path.read_text())

    all_results = []
    started = time.perf_counter()

    for entry in manifest:
        fname = entry['filename']
        fpath = feeds_dir / fname
        if not fpath.exists():
            print(f'  SKIP {fname}: file not found')
            continue
        rows = load_feed(fpath)
        if len(rows) < 100:
            print(f'  SKIP {fname}: too few rows ({len(rows)})')
            continue
        feed_label = fname.replace('.csv', '')
        for runner in RUNNERS:
            try:
                result = runner(rows)
                result['feed'] = feed_label
                result['dte'] = entry.get('dte_bucket', '?')
                result['regime'] = entry.get('regime', '?')
                all_results.append(result)
                print(f'  {feed_label} {result["strategy"]}: {result["net_rupees"]:+.0f}', flush=True)
            except Exception as exc:
                print(f'  FAIL {feed_label} {runner.__name__}: {exc}', flush=True)

    elapsed = time.perf_counter() - started
    print(f'\nCompleted {len(all_results)} runs in {elapsed:.1f}s')

    # Save JSON results
    results_path = output_dir / 'results.json'
    results_path.write_text(json.dumps(all_results, default=str, indent=2))

    # Save CSV summary
    csv_path = output_dir / 'summary.csv'
    with csv_path.open('w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=['feed', 'dte', 'regime', 'strategy', 'net_rupees',
                                           'peak', 'worst', 'drawdown', 'exit_reason', 'duration_sec'],
                           extrasaction='ignore')
        w.writeheader()
        w.writerows(all_results)

    # Render HTML report
    html = render_html(all_results, manifest)
    report_path = output_dir / 'report.html'
    report_path.write_text(html, encoding='utf-8')
    print(f'Report: {report_path}')


if __name__ == '__main__':
    main()
