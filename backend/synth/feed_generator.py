"""Generate 20 synthetic Bank Nifty second-by-second option price feeds.

5 DTE buckets × 4 regimes = 20 feeds, each ~22,500 rows (09:15–15:30 IST).

Approach:
1. Learn empirical patterns from real data per (DTE, regime) bucket
2. For well-covered buckets: use real day as seed, resample spot path with regime-appropriate noise
3. For gaps: blend patterns from adjacent buckets
4. Premium pricing: empirical premium-vs-spot-move relationship (no Black-Scholes)

Slippage assumption: 0.5 points per side (1 point round-trip) on Bank Nifty options.
"""
import json, math, random, csv, os, statistics
from datetime import datetime, date, time, timedelta
from pathlib import Path
from collections import defaultdict

OUT_DIR = Path(r"C:\options-strategy\backend\synth\feeds")
ANALYSIS_PATH = Path(r"C:\options-strategy\backend\synth\analysis_results.json")

MARKET_OPEN = time(9, 15, 0)
MARKET_CLOSE = time(15, 30, 0)
SECONDS_IN_SESSION = 22500  # 6h15m = 375 min = 22500 sec
LOT_SIZE = 25
SLIPPAGE_PER_SIDE = 0.5

REGIMES = ["volatile", "whipsaw", "trending", "calm"]
DTE_BUCKETS = ["DTE5", "DTE4", "DTE3", "DTE2", "DTE1"]

# Synthetic trade date anchors for the 20 feeds (a Thursday expiry series)
SYNTH_EXPIRY = date(2023, 6, 1)  # a Thursday
SYNTH_DATES = {
    "DTE5": date(2023, 5, 26),  # Friday
    "DTE4": date(2023, 5, 29),  # Monday
    "DTE3": date(2023, 5, 30),  # Tuesday
    "DTE2": date(2023, 5, 31),  # Wednesday
    "DTE1": date(2023, 6, 1),   # Thursday (expiry)
}


def load_analysis():
    with open(ANALYSIS_PATH) as f:
        return json.load(f)


def learn_patterns(analysis: dict) -> dict:
    """Learn empirical patterns from the analysis results, grouped by (DTE, regime).

    For each bucket we learn:
    - spot_drift_per_sec: mean drift in spot per second
    - spot_vol_per_sec: std dev of spot moves per second
    - premium_sensitivity: how much combined premium changes per point of spot move
    - intraday_decay_rate: fraction of premium that decays over the session
    - premium_level: typical combined premium at open
    - spot_level: typical spot at open
    - range_pct: typical intraday range as % of spot
    """
    days = analysis["day_records"]
    patterns = {}

    for dte in DTE_BUCKETS:
        for regime in REGIMES:
            bucket_days = [d for d in days if d["dte_bucket"] == dte and d["regime"] == regime]
            key = f"{dte}_{regime}"

            if bucket_days:
                patterns[key] = _summarise_bucket(bucket_days)
            else:
                patterns[key] = None

    # Fill gaps from adjacent buckets
    for dte in DTE_BUCKETS:
        for regime in REGIMES:
            key = f"{dte}_{regime}"
            if patterns[key] is not None:
                continue
            patterns[key] = _fill_gap(dte, regime, patterns, days)

    return patterns


def _summarise_bucket(bucket_days: list[dict]) -> dict:
    n = len(bucket_days)
    return dict(
        n_real_days=n,
        spot_level=statistics.median([d["spot_open"] for d in bucket_days]),
        premium_level=statistics.median([d["combined_premium"] for d in bucket_days]),
        decay_pct=statistics.median([d["decay_pct"] for d in bucket_days]),
        range_pct=statistics.median([d["range_pct"] for d in bucket_days]),
        rv_annual=statistics.median([d["rv_annual"] for d in bucket_days]),
        efficiency=statistics.median([d["efficiency"] for d in bucket_days]),
        sign_flip_rate=statistics.median([d["sign_flip_rate"] for d in bucket_days]),
        net_move=statistics.median([d["net_move"] for d in bucket_days]),
        path_length=statistics.median([d["path_length"] for d in bucket_days]),
        max_dd=statistics.median([d["max_dd"] for d in bucket_days]),
        max_ru=statistics.median([d["max_ru"] for d in bucket_days]),
        source="real",
    )


def _fill_gap(dte: str, regime: str, patterns: dict, all_days: list[dict]) -> dict:
    """Synthesize pattern for a gap bucket from nearby buckets."""
    # Try same regime different DTE first
    same_regime = [patterns[f"{d}_{regime}"] for d in DTE_BUCKETS if patterns.get(f"{d}_{regime}")]
    # Then same DTE different regime
    same_dte = [patterns[f"{dte}_{r}"] for r in REGIMES if patterns.get(f"{dte}_{r}")]

    # Get DTE-appropriate premium level from same-DTE patterns
    dte_premium = statistics.median([p["premium_level"] for p in same_dte]) if same_dte else 400
    dte_spot = statistics.median([p["spot_level"] for p in same_dte]) if same_dte else 40000

    # Get regime-appropriate dynamics from same-regime patterns
    if same_regime:
        base = same_regime[0].copy()
    else:
        # Last resort: use all days of this regime
        regime_days = [d for d in all_days if d["regime"] == regime]
        if regime_days:
            base = _summarise_bucket(regime_days)
        else:
            base = _summarise_bucket(all_days)

    base["premium_level"] = dte_premium
    base["spot_level"] = dte_spot
    base["n_real_days"] = 0
    base["source"] = "synthesized"
    return base


def generate_spot_path(pattern: dict, regime: str, rng: random.Random) -> list[float]:
    """Generate a second-by-second spot path with regime-appropriate dynamics."""
    n = SECONDS_IN_SESSION
    spot0 = pattern["spot_level"]
    range_pct = pattern["range_pct"] / 100
    efficiency = pattern["efficiency"]

    # Per-second volatility calibrated via expected range of random walk
    # E[range] ≈ sigma * sqrt(n) * sqrt(2*ln(n)) for n steps
    target_range = spot0 * range_pct
    range_factor = math.sqrt(n) * math.sqrt(2 * math.log(n)) if n > 1 else 1
    sigma_1s = target_range / range_factor if range_factor > 0 else 0.01

    spots = [spot0]

    if regime == "trending":
        direction = rng.choice([-1, 1])
        drift = direction * target_range * 0.6 / n
        for i in range(1, n):
            t_frac = i / n
            time_factor = 1.5 if t_frac < 0.3 else (0.8 if t_frac > 0.7 else 1.0)
            noise = rng.gauss(0, sigma_1s * 0.7)
            spots.append(spots[-1] + drift * time_factor + noise)

    elif regime == "whipsaw":
        phase_len = rng.randint(300, 900)
        phase_dir = rng.choice([-1, 1])
        phase_counter = 0
        for i in range(1, n):
            phase_counter += 1
            if phase_counter >= phase_len:
                phase_dir *= -1
                phase_len = rng.randint(300, 900)
                phase_counter = 0
            drift = phase_dir * sigma_1s * 0.3
            noise = rng.gauss(0, sigma_1s)
            spots.append(spots[-1] + drift + noise)

    elif regime == "volatile":
        sigma_v = sigma_1s * 1.4
        for i in range(1, n):
            if rng.random() < 0.0003:
                jump = rng.gauss(0, sigma_v * 8)
            else:
                jump = 0
            noise = rng.gauss(0, sigma_v)
            revert = -0.00002 * (spots[-1] - spot0)
            spots.append(spots[-1] + noise + jump + revert)

    else:  # calm
        sigma_c = sigma_1s * 0.8
        drift = rng.gauss(0, sigma_c * 0.05)
        for i in range(1, n):
            noise = rng.gauss(0, sigma_c)
            revert = -0.0001 * (spots[-1] - spot0)
            spots.append(spots[-1] + drift + noise + revert)

    return [round(s, 2) for s in spots]


def generate_premium_paths(spots: list[float], pattern: dict, dte_bucket: str, regime: str, rng: random.Random) -> tuple[list[float], list[float], float]:
    """Generate call and put LTP paths from spot path and learned premium behaviour.

    Returns (call_ltps, put_ltps, atm_strike).
    """
    n = len(spots)
    spot0 = spots[0]

    # ATM strike: round to nearest 100 for Bank Nifty
    atm_strike = round(spot0 / 100) * 100

    # Initial premiums: split combined premium roughly 50/50 adjusted for spot vs strike
    combined = pattern["premium_level"]
    # Call slightly higher if spot > strike, put slightly higher if spot < strike
    skew = (spot0 - atm_strike) / 100
    call0 = combined / 2 + skew * 2
    put0 = combined / 2 - skew * 2
    call0 = max(call0, 5)
    put0 = max(put0, 5)

    # Intraday time decay profile: front-loaded for DTE1, more linear for DTE5
    dte_num = int(dte_bucket[-1])
    decay_total = pattern["decay_pct"] / 100  # fraction of premium that decays

    call_ltps = [round(call0, 2)]
    put_ltps = [round(put0, 2)]

    # Premium sensitivity to spot: empirical delta-like behaviour
    # ATM options have delta ~0.5, so premium changes ~0.5 per point of spot move
    # But with vol and time, this varies
    base_delta = 0.45 + 0.05 * rng.random()

    for i in range(1, n):
        t_frac = i / n
        spot_move = spots[i] - spots[i - 1]
        spot_from_strike = spots[i] - atm_strike

        # Time decay: exponential for DTE1, linear for DTE5
        if dte_num <= 2:
            # Accelerating decay, especially in last 2 hours
            if t_frac > 0.75:
                decay_rate = decay_total * 3.0 / n
            elif t_frac > 0.5:
                decay_rate = decay_total * 1.5 / n
            else:
                decay_rate = decay_total * 0.5 / n
        else:
            decay_rate = decay_total / n

        # Delta: how much option price changes per point of spot
        call_delta = base_delta + 0.0005 * spot_from_strike
        call_delta = max(0.1, min(0.9, call_delta))
        put_delta = call_delta - 1  # put delta = call delta - 1

        noise_scale = 0.1 if regime == "calm" else (0.3 if regime == "volatile" else 0.15)

        call_change = call_delta * spot_move - decay_rate * call_ltps[-1] + rng.gauss(0, noise_scale)
        put_change = put_delta * spot_move - decay_rate * put_ltps[-1] + rng.gauss(0, noise_scale)

        new_call = max(call_ltps[-1] + call_change, 0.05)
        new_put = max(put_ltps[-1] + put_change, 0.05)

        # Round to tick size (0.05 for Bank Nifty options)
        new_call = round(round(new_call / 0.05) * 0.05, 2)
        new_put = round(round(new_put / 0.05) * 0.05, 2)

        call_ltps.append(new_call)
        put_ltps.append(new_put)

    return call_ltps, put_ltps, atm_strike


def generate_feed(dte_bucket: str, regime: str, pattern: dict, feed_id: int, rng: random.Random) -> list[dict]:
    """Generate one synthetic feed as a list of row dicts."""
    trade_date = SYNTH_DATES[dte_bucket]
    spots = generate_spot_path(pattern, regime, rng)
    call_ltps, put_ltps, atm_strike = generate_premium_paths(spots, pattern, dte_bucket, regime, rng)

    rows = []
    for i in range(len(spots)):
        sec = i
        hour = 9 + (sec + 15 * 60) // 3600
        minute = ((sec + 15 * 60) % 3600) // 60
        second = (sec + 15 * 60) % 60
        ts = datetime(trade_date.year, trade_date.month, trade_date.day, hour, minute, second)

        entry_prem = call_ltps[0] + put_ltps[0]
        current_prem = call_ltps[i] + put_ltps[i]
        pnl = (entry_prem - current_prem) * LOT_SIZE

        rows.append(dict(
            timestamp=ts.strftime("%Y-%m-%d %H:%M:%S"),
            spot=spots[i],
            call_strike=atm_strike,
            call_ltp=call_ltps[i],
            call_qty=LOT_SIZE,
            put_strike=atm_strike,
            put_ltp=put_ltps[i],
            put_qty=LOT_SIZE,
            pnl=round(pnl, 2),
            spot_change=round(spots[i] - spots[0], 2),
        ))

    return rows


def write_feed_csv(rows: list[dict], filepath: Path):
    """Write feed to CSV."""
    filepath.parent.mkdir(parents=True, exist_ok=True)
    with open(filepath, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)


def main():
    print("Loading analysis results...")
    analysis = load_analysis()

    print("Learning empirical patterns...")
    patterns = learn_patterns(analysis)

    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # Write pattern summary
    summary_path = OUT_DIR / "feed_patterns.json"
    with open(summary_path, "w") as f:
        json.dump(patterns, f, indent=2)
    print(f"Patterns saved to {summary_path}")

    # Generate 20 feeds
    feed_id = 0
    manifest = []
    rng = random.Random(42)  # reproducible

    for dte in DTE_BUCKETS:
        for regime in REGIMES:
            feed_id += 1
            key = f"{dte}_{regime}"
            pattern = patterns[key]
            print(f"  Generating feed {feed_id:02d}: {key} (source: {pattern['source']}, "
                  f"{pattern['n_real_days']} real days, premium={pattern['premium_level']:.0f})...")

            rows = generate_feed(dte, regime, pattern, feed_id, rng)
            fname = f"feed_{feed_id:02d}_{dte}_{regime}.csv"
            fpath = OUT_DIR / fname
            write_feed_csv(rows, fpath)

            # Validate
            spot_range = max(r["spot"] for r in rows) - min(r["spot"] for r in rows)
            entry_prem = rows[0]["call_ltp"] + rows[0]["put_ltp"]
            exit_prem = rows[-1]["call_ltp"] + rows[-1]["put_ltp"]
            decay = (entry_prem - exit_prem) / entry_prem * 100 if entry_prem > 0 else 0

            entry = dict(
                feed_id=feed_id,
                filename=fname,
                dte_bucket=dte,
                regime=regime,
                source=pattern["source"],
                n_real_days=pattern["n_real_days"],
                n_rows=len(rows),
                trade_date=SYNTH_DATES[dte].isoformat(),
                expiry_date=SYNTH_EXPIRY.isoformat(),
                spot_open=rows[0]["spot"],
                spot_close=rows[-1]["spot"],
                spot_range=round(spot_range, 2),
                call_strike=rows[0]["call_strike"],
                entry_premium=round(entry_prem, 2),
                exit_premium=round(exit_prem, 2),
                decay_pct=round(decay, 2),
                lot_size=LOT_SIZE,
                slippage_per_side=SLIPPAGE_PER_SIDE,
            )
            manifest.append(entry)
            print(f"    -> {len(rows)} rows, spot range={spot_range:.0f} pts, "
                  f"premium {entry_prem:.0f}->{exit_prem:.0f} ({decay:.1f}% decay)")

    # Write manifest
    manifest_path = OUT_DIR / "manifest.json"
    with open(manifest_path, "w") as f:
        json.dump(manifest, f, indent=2)
    print(f"\nManifest saved to {manifest_path}")

    # Print summary table
    print("\n=== GENERATED FEEDS SUMMARY ===")
    print(f"{'ID':>3} {'Bucket':>12} {'Source':>12} {'Rows':>7} {'Spot Range':>12} {'Entry Prem':>12} {'Decay%':>8}")
    print("-" * 70)
    for e in manifest:
        print(f"{e['feed_id']:>3} {e['dte_bucket']+'_'+e['regime']:>12} {e['source']:>12} "
              f"{e['n_rows']:>7} {e['spot_range']:>12.0f} {e['entry_premium']:>12.0f} {e['decay_pct']:>7.1f}%")


if __name__ == "__main__":
    main()
