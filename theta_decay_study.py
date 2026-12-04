"""Study: low-theta range days where ATM straddle barely decays despite flat spot.
Runs against the feed_bars / feed_instruments PostgreSQL database.
"""
import csv, json, os, sys, statistics
from datetime import datetime, timedelta, time as dtime

try:
    import psycopg2
except ImportError:
    import subprocess
    subprocess.check_call([sys.executable, "-m", "pip", "install", "psycopg2-binary", "-q"])
    import psycopg2

DB = dict(host="127.0.0.1", port=5433, dbname="intelligence",
          user="options", password="local-research-only")

NIFTY_SPOT_TOKEN = 256265
BANKNIFTY_SPOT_TOKEN = 260105
INDIA_VIX_TOKEN = 264969

def run_study():
    conn = psycopg2.connect(**DB)
    cur = conn.cursor()

    # 1. Find all session dates that have NIFTY option data
    cur.execute("""
        SELECT DISTINCT session_date FROM feed_instruments
        WHERE name = 'NIFTY' AND kind IN ('CE','PE')
        ORDER BY session_date
    """)
    nifty_dates = [r[0] for r in cur.fetchall()]

    # Also check BANKNIFTY
    cur.execute("""
        SELECT DISTINCT session_date FROM feed_instruments
        WHERE name = 'BANKNIFTY' AND kind IN ('CE','PE')
        ORDER BY session_date
    """)
    bnf_dates = [r[0] for r in cur.fetchall()]

    print(f"NIFTY session dates: {len(nifty_dates)} ({nifty_dates[0] if nifty_dates else 'none'} to {nifty_dates[-1] if nifty_dates else 'none'})")
    print(f"BANKNIFTY session dates: {len(bnf_dates)} ({bnf_dates[0] if bnf_dates else 'none'} to {bnf_dates[-1] if bnf_dates else 'none'})")

    all_results = []

    for index_name, spot_token, dates in [
        ('NIFTY', NIFTY_SPOT_TOKEN, nifty_dates),
        ('BANKNIFTY', BANKNIFTY_SPOT_TOKEN, bnf_dates),
    ]:
        for sd in dates:
            result = analyse_session(cur, sd, index_name, spot_token)
            if result:
                all_results.append(result)

    conn.close()

    # Sort by date
    all_results.sort(key=lambda r: (r['session_date'], r['index']))

    # Write CSV
    if all_results:
        keys = list(all_results[0].keys())
        with open('theta_decay_analysis.csv', 'w', newline='') as f:
            w = csv.DictWriter(f, fieldnames=keys)
            w.writeheader()
            w.writerows(all_results)

    # Write JSON for detailed analysis
    with open('theta_decay_analysis.json', 'w') as f:
        json.dump(all_results, f, indent=2, default=str)

    # Print summary
    print(f"\n{'='*80}")
    print(f"Total sessions analysed: {len(all_results)}")

    # Classify days
    range_bound = [r for r in all_results if r['spot_range_pct'] < 0.5]
    low_decay_range = [r for r in range_bound if r['straddle_decay_pct'] < 2.0]
    normal_decay_range = [r for r in range_bound if r['straddle_decay_pct'] >= 2.0]

    print(f"Range-bound days (spot range < 0.5%): {len(range_bound)}")
    print(f"  Low decay (<2% straddle shrink): {len(low_decay_range)}")
    print(f"  Normal decay (>=2% straddle shrink): {len(normal_decay_range)}")

    if low_decay_range:
        print(f"\n--- LOW-DECAY RANGE-BOUND DAYS (the 'don't sell' days) ---")
        for r in low_decay_range:
            print(f"  {r['session_date']} {r['index']}: spot range {r['spot_range_pct']:.2f}%, "
                  f"straddle {r['straddle_open']:.1f} -> {r['straddle_close']:.1f} "
                  f"(decay {r['straddle_decay_pct']:.1f}%), "
                  f"VIX={r.get('vix_open','?')}, "
                  f"premium_range/net={r.get('premium_range_net_ratio','?')}")

    if normal_decay_range:
        print(f"\n--- NORMAL THETA-DECAY RANGE-BOUND DAYS ---")
        for r in normal_decay_range:
            print(f"  {r['session_date']} {r['index']}: spot range {r['spot_range_pct']:.2f}%, "
                  f"straddle {r['straddle_open']:.1f} -> {r['straddle_close']:.1f} "
                  f"(decay {r['straddle_decay_pct']:.1f}%), "
                  f"VIX={r.get('vix_open','?')}")

    # Comparison statistics
    if low_decay_range and normal_decay_range:
        print(f"\n--- COMPARISON ---")
        for label, group in [("Low-decay", low_decay_range), ("Normal-decay", normal_decay_range)]:
            vix_vals = [r['vix_open'] for r in group if r.get('vix_open') and r['vix_open'] > 0]
            prem_range = [r['premium_range_net_ratio'] for r in group if r.get('premium_range_net_ratio') and r['premium_range_net_ratio'] > 0]
            dte_vals = [r['dte'] for r in group if r.get('dte') is not None]
            iv_mid = [r.get('implied_iv_proxy', 0) for r in group]
            straddle_as_pct = [r['straddle_open_pct_spot'] for r in group if r.get('straddle_open_pct_spot')]
            print(f"  {label} ({len(group)} days):")
            if vix_vals:
                print(f"    VIX open: mean={statistics.mean(vix_vals):.1f}, median={statistics.median(vix_vals):.1f}")
            if prem_range:
                print(f"    Premium range/net ratio: mean={statistics.mean(prem_range):.1f}, median={statistics.median(prem_range):.1f}")
            if dte_vals:
                print(f"    DTE: mean={statistics.mean(dte_vals):.1f}, median={statistics.median(dte_vals):.1f}")
            if straddle_as_pct:
                print(f"    Straddle as % of spot: mean={statistics.mean(straddle_as_pct):.2f}%, median={statistics.median(straddle_as_pct):.2f}%")

    return all_results


def analyse_session(cur, session_date, index_name, spot_token):
    """Analyse one session date for one index."""
    # Get nearest expiry
    cur.execute("""
        SELECT DISTINCT expiry FROM feed_instruments
        WHERE session_date = %s AND name = %s AND kind IN ('CE','PE')
        ORDER BY expiry
    """, (session_date, index_name))
    expiries = [r[0] for r in cur.fetchall()]
    if not expiries:
        return None
    nearest_expiry = expiries[0]
    dte = (nearest_expiry - session_date).days

    # Get spot bars
    cur.execute("""
        SELECT minute, open, high, low, close FROM feed_bars
        WHERE session_date = %s AND instrument_token = %s
        ORDER BY minute
    """, (session_date, spot_token))
    spot_bars = cur.fetchall()
    if len(spot_bars) < 30:
        return None

    spot_open = float(spot_bars[0][1])
    spot_close = float(spot_bars[-1][4])
    spot_high = max(float(r[2]) for r in spot_bars)
    spot_low = min(float(r[3]) for r in spot_bars)
    spot_range_pct = (spot_high - spot_low) / spot_open * 100

    # ATM strike
    step = 50 if index_name == 'NIFTY' else 100
    atm_strike = round(spot_open / step) * step

    # Find CE/PE tokens
    cur.execute("""
        SELECT instrument_token, kind, strike, tradingsymbol
        FROM feed_instruments
        WHERE session_date = %s AND name = %s AND expiry = %s
              AND strike = %s AND kind IN ('CE','PE')
    """, (session_date, index_name, nearest_expiry, atm_strike))
    instruments = {r[1]: (r[0], float(r[2]), r[3]) for r in cur.fetchall()}

    if 'CE' not in instruments or 'PE' not in instruments:
        for offset in [step, -step, 2*step, -2*step]:
            alt = atm_strike + offset
            cur.execute("""
                SELECT instrument_token, kind, strike, tradingsymbol
                FROM feed_instruments
                WHERE session_date = %s AND name = %s AND expiry = %s
                      AND strike = %s AND kind IN ('CE','PE')
            """, (session_date, index_name, nearest_expiry, alt))
            found = {r[1]: (r[0], float(r[2]), r[3]) for r in cur.fetchall()}
            if 'CE' in found and 'PE' in found:
                instruments = found
                atm_strike = alt
                break
        if 'CE' not in instruments or 'PE' not in instruments:
            return None

    ce_token = instruments['CE'][0]
    pe_token = instruments['PE'][0]

    # Join spot + CE + PE bars
    cur.execute("""
        SELECT s.minute, s.close AS spot, c.close AS call_ltp, p.close AS put_ltp
        FROM feed_bars s
        JOIN feed_bars c ON c.minute = s.minute AND c.instrument_token = %s AND c.session_date = %s
        JOIN feed_bars p ON p.minute = s.minute AND p.instrument_token = %s AND p.session_date = %s
        WHERE s.instrument_token = %s AND s.session_date = %s
        ORDER BY s.minute
    """, (ce_token, session_date, pe_token, session_date, spot_token, session_date))
    joined = cur.fetchall()
    if len(joined) < 20:
        return None

    straddle_values = [float(r[2]) + float(r[3]) for r in joined]
    spot_values = [float(r[1]) for r in joined]
    timestamps = [r[0] for r in joined]

    straddle_open = straddle_values[0]
    straddle_close = straddle_values[-1]
    straddle_high = max(straddle_values)
    straddle_low = min(straddle_values)
    straddle_net_change = straddle_open - straddle_close
    straddle_range = straddle_high - straddle_low
    straddle_decay_pct = straddle_net_change / straddle_open * 100 if straddle_open else 0

    # Premium range / net change ratio (high means oscillation without decay)
    premium_range_net_ratio = straddle_range / abs(straddle_net_change) if straddle_net_change != 0 else 999

    # Straddle as % of spot (proxy for IV level)
    straddle_open_pct_spot = straddle_open / spot_open * 100

    # Hourly decay pattern — split into segments
    total_minutes = len(joined)
    third = total_minutes // 3
    if third > 0:
        first_third_decay = straddle_values[0] - straddle_values[third]
        second_third_decay = straddle_values[third] - straddle_values[2*third]
        last_third_decay = straddle_values[2*third] - straddle_values[-1]
    else:
        first_third_decay = second_third_decay = last_third_decay = 0

    # Early session check: first 60 minutes
    early_bars = min(60, len(straddle_values))
    early_straddle_change = straddle_values[0] - straddle_values[early_bars-1]
    early_decay_pct = early_straddle_change / straddle_open * 100 if straddle_open else 0

    # VIX data
    vix_open = vix_close = 0
    cur.execute("""
        SELECT minute, close FROM feed_bars
        WHERE session_date = %s AND instrument_token = %s
        ORDER BY minute
    """, (session_date, INDIA_VIX_TOKEN))
    vix_bars = cur.fetchall()
    if vix_bars:
        vix_open = float(vix_bars[0][1])
        vix_close = float(vix_bars[-1][1])

    # IV proxy: straddle / spot * sqrt(365/DTE) — rough
    implied_iv_proxy = 0
    if dte > 0 and spot_open > 0:
        implied_iv_proxy = (straddle_open / spot_open) * (365 / dte) ** 0.5 * 100

    return {
        'session_date': str(session_date),
        'index': index_name,
        'dte': dte,
        'expiry': str(nearest_expiry),
        'atm_strike': atm_strike,
        'spot_open': round(spot_open, 2),
        'spot_close': round(spot_close, 2),
        'spot_high': round(spot_high, 2),
        'spot_low': round(spot_low, 2),
        'spot_range_pct': round(spot_range_pct, 3),
        'spot_change_pct': round((spot_close - spot_open) / spot_open * 100, 3),
        'straddle_open': round(straddle_open, 2),
        'straddle_close': round(straddle_close, 2),
        'straddle_high': round(straddle_high, 2),
        'straddle_low': round(straddle_low, 2),
        'straddle_net_change': round(straddle_net_change, 2),
        'straddle_decay_pct': round(straddle_decay_pct, 2),
        'straddle_range': round(straddle_range, 2),
        'premium_range_net_ratio': round(premium_range_net_ratio, 2),
        'straddle_open_pct_spot': round(straddle_open_pct_spot, 3),
        'early_decay_pct': round(early_decay_pct, 2),
        'first_third_decay': round(first_third_decay, 2),
        'second_third_decay': round(second_third_decay, 2),
        'last_third_decay': round(last_third_decay, 2),
        'vix_open': round(vix_open, 2),
        'vix_close': round(vix_close, 2),
        'vix_change': round(vix_close - vix_open, 2) if vix_open else 0,
        'implied_iv_proxy': round(implied_iv_proxy, 1),
        'num_bars': len(joined),
    }


if __name__ == '__main__':
    run_study()
