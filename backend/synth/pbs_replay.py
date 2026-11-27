"""PBS (Progressive Boundary Straddle) replay runner for synthetic Bank Nifty feeds.

Reads a CSV feed (second-by-second spot + option prices), enters an ATM straddle at the first row,
runs the PBS engine's boundary/milestone logic every BREACH_CHECK_INTERVAL seconds, and exits both legs
together on a boundary breach or at 15:15 IST square-off.

Usage:
    python -m backend.synth.pbs_replay --feed feeds/feed_01_DTE5_volatile.csv
    python -m backend.synth.pbs_replay --all        # replay all 20 feeds
    python -m backend.synth.pbs_replay --feed feeds/feed_01_DTE5_volatile.csv --json  # JSON output
"""
import argparse, csv, json, sys
from datetime import datetime, time
from pathlib import Path

from backend.pbs_engine import initial_boundaries, check_milestones, boundary_breach, pbs_view

FEEDS_DIR = Path(__file__).parent / "feeds"
BREACH_CHECK_INTERVAL = 2   # seconds between boundary checks (matches live ~2s)
SQUAREOFF_TIME = time(15, 15, 0)
LOT_SIZE = 25
SLIPPAGE_PER_SIDE = 0.5  # points

# Bank Nifty lot size
BANK_NIFTY_LOT = 25


def load_feed(path: Path) -> list[dict]:
    rows = []
    with open(path, newline="") as f:
        reader = csv.DictReader(f)
        for r in reader:
            rows.append(dict(
                timestamp=datetime.strptime(r["timestamp"], "%Y-%m-%d %H:%M:%S"),
                spot=float(r["spot"]),
                call_strike=float(r["call_strike"]),
                call_ltp=float(r["call_ltp"]),
                call_qty=int(float(r["call_qty"])),
                put_strike=float(r["put_strike"]),
                put_ltp=float(r["put_ltp"]),
                put_qty=int(float(r["put_qty"])),
                pnl=float(r["pnl"]),
                spot_change=float(r["spot_change"]),
            ))
    return rows


def replay_feed(rows: list[dict], verbose: bool = False) -> dict:
    """Run PBS replay on a feed. Returns result dict."""
    if not rows:
        return dict(status="NO_DATA")

    # Entry at first row
    entry = rows[0]
    entry_spot = entry["spot"]
    entry_call = entry["call_ltp"]
    entry_put = entry["put_ltp"]
    combined_premium = entry_call + entry_put
    lot_size = entry["call_qty"] or BANK_NIFTY_LOT

    # Apply entry slippage (selling at bid = LTP - slippage)
    entry_call_fill = entry_call - SLIPPAGE_PER_SIDE
    entry_put_fill = entry_put - SLIPPAGE_PER_SIDE
    entry_credit = entry_call_fill + entry_put_fill

    # Initialise PBS state
    pbs = initial_boundaries(entry_spot, combined_premium)
    if verbose:
        print(f"  Entry: spot={entry_spot}, call={entry_call_fill:.2f}, put={entry_put_fill:.2f}, "
              f"credit={entry_credit:.2f}, boundaries=[{pbs['lower']:.2f}, {pbs['upper']:.2f}]")

    events = []
    path = []  # sampled every 60s for the summary
    exit_reason = None
    exit_row = None
    last_check_sec = -BREACH_CHECK_INTERVAL  # force first check
    milestones_log = []

    for i, row in enumerate(rows):
        ts = row["timestamp"]
        spot = row["spot"]
        call_ltp = row["call_ltp"]
        put_ltp = row["put_ltp"]

        # Current P&L (points, before slippage on exit)
        current_premium = call_ltp + put_ltp
        net_pnl_points = entry_credit - current_premium

        # Sample path every 60 seconds
        if i % 60 == 0:
            path.append(dict(
                second=i,
                time=ts.strftime("%H:%M:%S"),
                spot=spot,
                call_ltp=call_ltp,
                put_ltp=put_ltp,
                combined_premium=round(current_premium, 2),
                net_pnl_points=round(net_pnl_points, 2),
                lower=pbs["lower"],
                upper=pbs["upper"],
                stage=pbs["stage"],
            ))

        # Boundary check every BREACH_CHECK_INTERVAL seconds
        elapsed_sec = i
        if elapsed_sec - last_check_sec >= BREACH_CHECK_INTERVAL:
            last_check_sec = elapsed_sec

            # Check milestones (tighten boundaries)
            old_stage = pbs["stage"]
            pbs = check_milestones(pbs, spot, net_pnl_points)
            if pbs["stage"] != old_stage:
                milestones_log.append(dict(
                    second=i,
                    time=ts.strftime("%H:%M:%S"),
                    stage=pbs["stage"],
                    new_lower=pbs["lower"],
                    new_upper=pbs["upper"],
                    net_pnl=round(net_pnl_points, 2),
                ))
                if verbose:
                    print(f"  Milestone {pbs['stage']} at {ts.strftime('%H:%M:%S')}: "
                          f"boundaries=[{pbs['lower']:.2f}, {pbs['upper']:.2f}], pnl={net_pnl_points:.2f}")

            # Check boundary breach
            breach = boundary_breach(pbs, spot)
            if breach:
                exit_reason = f"BOUNDARY_{breach}"
                exit_row = row
                events.append(dict(
                    second=i,
                    time=ts.strftime("%H:%M:%S"),
                    event="BOUNDARY_BREACH",
                    direction=breach,
                    spot=spot,
                    net_pnl_points=round(net_pnl_points, 2),
                ))
                if verbose:
                    print(f"  BREACH {breach} at {ts.strftime('%H:%M:%S')}: spot={spot}, "
                          f"boundaries=[{pbs['lower']:.2f}, {pbs['upper']:.2f}], pnl={net_pnl_points:.2f}")
                break

        # 15:15 square-off check
        if ts.time() >= SQUAREOFF_TIME:
            exit_reason = "SQUAREOFF_1515"
            exit_row = row
            events.append(dict(
                second=i,
                time=ts.strftime("%H:%M:%S"),
                event="SQUAREOFF",
                spot=spot,
                net_pnl_points=round(net_pnl_points, 2),
            ))
            if verbose:
                print(f"  SQUAREOFF at {ts.strftime('%H:%M:%S')}: spot={spot}, pnl={net_pnl_points:.2f}")
            break

    # If we ran through the whole feed without exit
    if exit_reason is None:
        exit_reason = "END_OF_FEED"
        exit_row = rows[-1]

    # Calculate exit P&L with slippage (buying back at ask = LTP + slippage)
    exit_call = exit_row["call_ltp"] + SLIPPAGE_PER_SIDE
    exit_put = exit_row["put_ltp"] + SLIPPAGE_PER_SIDE
    exit_cost = exit_call + exit_put
    net_pnl_points_after_slippage = entry_credit - exit_cost
    net_pnl_rupees = net_pnl_points_after_slippage * lot_size

    # Duration
    entry_ts = rows[0]["timestamp"]
    exit_ts = exit_row["timestamp"]
    duration_sec = (exit_ts - entry_ts).total_seconds()

    # Peak P&L and max drawdown (from entry)
    peak_pnl = 0
    max_dd = 0
    worst_pnl = 0
    for i, row in enumerate(rows):
        p = entry_credit - (row["call_ltp"] + row["put_ltp"])
        if p > peak_pnl:
            peak_pnl = p
        dd = peak_pnl - p
        if dd > max_dd:
            max_dd = dd
        if p < worst_pnl:
            worst_pnl = p
        if row is exit_row:
            break

    return dict(
        status="OK",
        exit_reason=exit_reason,
        entry=dict(
            timestamp=entry_ts.strftime("%Y-%m-%d %H:%M:%S"),
            spot=entry_spot,
            call_strike=entry["call_strike"],
            put_strike=entry["put_strike"],
            call_fill=round(entry_call_fill, 2),
            put_fill=round(entry_put_fill, 2),
            credit=round(entry_credit, 2),
            combined_premium=round(combined_premium, 2),
        ),
        exit=dict(
            timestamp=exit_ts.strftime("%Y-%m-%d %H:%M:%S"),
            spot=exit_row["spot"],
            call_buyback=round(exit_call, 2),
            put_buyback=round(exit_put, 2),
            cost=round(exit_cost, 2),
        ),
        pbs_final=dict(
            lower=pbs["lower"],
            upper=pbs["upper"],
            distance=pbs["distance"],
            stage=pbs["stage"],
            milestones_hit=pbs.get("milestones_hit", []),
        ),
        pnl=dict(
            points=round(net_pnl_points_after_slippage, 2),
            rupees=round(net_pnl_rupees, 2),
            peak_points=round(peak_pnl, 2),
            worst_points=round(worst_pnl, 2),
            max_drawdown_points=round(max_dd, 2),
            slippage_total=round(SLIPPAGE_PER_SIDE * 4, 2),  # 2 legs × 2 sides
        ),
        duration_seconds=int(duration_sec),
        duration_display=f"{int(duration_sec // 3600)}h {int((duration_sec % 3600) // 60)}m",
        lot_size=lot_size,
        milestones=milestones_log,
        events=events,
        path_sample=path,
    )


def print_result(result: dict, feed_name: str):
    """Pretty-print a replay result."""
    if result["status"] != "OK":
        print(f"  {feed_name}: {result['status']}")
        return

    e = result["entry"]
    x = result["exit"]
    p = result["pnl"]
    print(f"  {feed_name}:")
    print(f"    Entry: {e['timestamp']} spot={e['spot']}, credit={e['credit']:.2f} "
          f"(call={e['call_fill']:.2f} + put={e['put_fill']:.2f})")
    print(f"    Exit:  {x['timestamp']} ({result['exit_reason']}) spot={x['spot']}, "
          f"cost={x['cost']:.2f}")
    print(f"    P&L:   {p['points']:+.2f} pts ({p['rupees']:+.0f} INR), "
          f"peak={p['peak_points']:.2f}, worst={p['worst_points']:.2f}, "
          f"MDD={p['max_drawdown_points']:.2f}")
    print(f"    PBS:   stage={result['pbs_final']['stage']}, "
          f"milestones={result['pbs_final']['milestones_hit']}, "
          f"duration={result['duration_display']}")


def main():
    parser = argparse.ArgumentParser(description="PBS Replay Runner for synthetic Bank Nifty feeds")
    parser.add_argument("--feed", type=str, help="Path to a single feed CSV")
    parser.add_argument("--all", action="store_true", help="Replay all 20 feeds")
    parser.add_argument("--json", action="store_true", help="Output JSON instead of text")
    parser.add_argument("--verbose", "-v", action="store_true", help="Verbose output")
    args = parser.parse_args()

    if args.feed:
        feed_path = Path(args.feed)
        if not feed_path.is_absolute():
            feed_path = FEEDS_DIR / feed_path
        if not feed_path.exists():
            feed_path = FEEDS_DIR / args.feed
        rows = load_feed(feed_path)
        result = replay_feed(rows, verbose=args.verbose)
        if args.json:
            print(json.dumps(result, indent=2))
        else:
            print_result(result, feed_path.name)

    elif args.all:
        manifest_path = FEEDS_DIR / "manifest.json"
        with open(manifest_path) as f:
            manifest = json.load(f)

        results = []
        print("=== PBS REPLAY RESULTS ===\n")
        for entry in manifest:
            feed_path = FEEDS_DIR / entry["filename"]
            rows = load_feed(feed_path)
            result = replay_feed(rows, verbose=args.verbose)
            result["feed_meta"] = entry
            results.append(result)
            if not args.json:
                print_result(result, entry["filename"])
                print()

        if args.json:
            print(json.dumps(results, indent=2))
        else:
            # Summary table
            print("\n=== SUMMARY ===")
            print(f"{'Feed':>35} {'Exit':>12} {'P&L pts':>10} {'P&L INR':>10} {'Duration':>10} {'Stage':>8}")
            print("-" * 90)
            wins = losses = 0
            total_pnl = 0
            for r in results:
                name = r["feed_meta"]["filename"].replace("feed_", "").replace(".csv", "")
                p = r["pnl"]
                total_pnl += p["rupees"]
                if p["rupees"] >= 0:
                    wins += 1
                else:
                    losses += 1
                print(f"{name:>35} {r['exit_reason']:>12} {p['points']:>+10.2f} {p['rupees']:>+10.0f} "
                      f"{r['duration_display']:>10} {r['pbs_final']['stage']:>8}")
            print("-" * 90)
            print(f"{'TOTAL':>35} {'':>12} {'':>10} {total_pnl:>+10.0f} "
                  f"{'':>10} W:{wins} L:{losses}")

        # Save results
        out_path = FEEDS_DIR / "replay_results.json"
        with open(out_path, "w") as f:
            json.dump(results, f, indent=2)
        if not args.json:
            print(f"\nDetailed results saved to {out_path}")

    else:
        parser.print_help()


if __name__ == "__main__":
    main()
