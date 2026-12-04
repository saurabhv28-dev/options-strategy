"""P0.3: Calibrate premium decay — real vs synthetic comparison.

Measures actual intraday straddle contraction by DTE + time-of-day from real
feeds, compares against synthetic feeds, and outputs calibration report.
"""
import csv, json, statistics
from collections import defaultdict
from pathlib import Path

REAL_DIR = Path(r"C:\options-strategy\backend\synth\real_feeds")
SYNTH_DIR = Path(r"C:\options-strategy\backend\synth\feeds")

TIME_POCKETS = [
    ("09:15-10:00", "09:15:00", "10:00:00"),
    ("10:00-11:00", "10:00:00", "11:00:00"),
    ("11:00-12:00", "11:00:00", "12:00:00"),
    ("12:00-13:00", "12:00:00", "13:00:00"),
    ("13:00-14:00", "13:00:00", "14:00:00"),
    ("14:00-15:00", "14:00:00", "15:00:00"),
    ("15:00-15:30", "15:00:00", "15:30:00"),
]

WINDOW_SIZES = [120, 300, 900, 1800]  # 2min, 5min, 15min, 30min


def load_feed(path: Path) -> list[dict]:
    rows = []
    with open(path) as f:
        for r in csv.DictReader(f):
            rows.append(dict(
                timestamp=r["timestamp"],
                time=r["timestamp"].split(" ")[1],
                spot=float(r["spot"]),
                ce=float(r["call_ltp"]),
                pe=float(r["put_ltp"]),
                straddle=float(r["call_ltp"]) + float(r["put_ltp"]),
            ))
    return rows


def measure_decay_windows(rows: list[dict], windows: list[int]) -> dict:
    """Measure straddle contraction over various time windows."""
    n = len(rows)
    results = {}
    for w in windows:
        contractions = []
        for i in range(n - w):
            s0 = rows[i]["straddle"]
            s1 = rows[i + w]["straddle"]
            if s0 > 0:
                pct = (s0 - s1) / s0 * 100
                contractions.append(pct)
        if contractions:
            results[f"{w}s"] = dict(
                mean=round(statistics.mean(contractions), 3),
                median=round(statistics.median(contractions), 3),
                p25=round(sorted(contractions)[len(contractions) // 4], 3),
                p75=round(sorted(contractions)[3 * len(contractions) // 4], 3),
                std=round(statistics.stdev(contractions), 3) if len(contractions) > 1 else 0,
                n=len(contractions),
            )
    return results


def measure_hourly_decay(rows: list[dict]) -> dict:
    """Measure straddle level at start of each time pocket."""
    pocket_straddles = {}
    for label, start, end in TIME_POCKETS:
        pocket_rows = [r for r in rows if start <= r["time"] < end]
        if pocket_rows:
            pocket_straddles[label] = dict(
                mean_straddle=round(statistics.mean(r["straddle"] for r in pocket_rows), 2),
                start_straddle=round(pocket_rows[0]["straddle"], 2),
                end_straddle=round(pocket_rows[-1]["straddle"], 2),
                n=len(pocket_rows),
            )
    return pocket_straddles


def measure_full_day_decay(rows: list[dict]) -> dict:
    """Full-session decay metrics."""
    if not rows:
        return {}
    s0 = rows[0]["straddle"]
    s_end = rows[-1]["straddle"]
    s_min = min(r["straddle"] for r in rows)
    s_max = max(r["straddle"] for r in rows)
    return dict(
        open_straddle=round(s0, 2),
        close_straddle=round(s_end, 2),
        min_straddle=round(s_min, 2),
        max_straddle=round(s_max, 2),
        total_decay_pct=round((s0 - s_end) / s0 * 100, 2) if s0 > 0 else 0,
        max_drawup_pct=round((s_max - s0) / s0 * 100, 2) if s0 > 0 else 0,
    )


def analyze_feeds(feed_dir: Path, manifest_path: Path, source_type: str) -> dict:
    """Analyze all feeds in a directory."""
    with open(manifest_path) as f:
        manifest = json.load(f)

    by_dte = defaultdict(list)
    all_results = []

    for entry in manifest:
        fname = entry["filename"]
        dte = entry["dte_bucket"]
        fpath = feed_dir / fname
        if not fpath.exists():
            continue

        rows = load_feed(fpath)
        if not rows:
            continue

        windows = measure_decay_windows(rows, WINDOW_SIZES)
        hourly = measure_hourly_decay(rows)
        full_day = measure_full_day_decay(rows)

        result = dict(
            filename=fname,
            source_type=source_type,
            dte_bucket=dte,
            regime=entry.get("regime", "unknown"),
            trade_date=entry.get("trade_date", ""),
            n_rows=len(rows),
            windows=windows,
            hourly=hourly,
            full_day=full_day,
        )
        all_results.append(result)
        by_dte[dte].append(result)

    # Aggregate by DTE
    dte_summary = {}
    for dte in ["DTE5", "DTE4", "DTE3", "DTE2", "DTE1"]:
        feeds = by_dte.get(dte, [])
        if not feeds:
            continue

        total_decays = [f["full_day"]["total_decay_pct"] for f in feeds]
        open_straddles = [f["full_day"]["open_straddle"] for f in feeds]

        # Aggregate window stats
        agg_windows = {}
        for w_key in [f"{w}s" for w in WINDOW_SIZES]:
            w_medians = [f["windows"][w_key]["median"] for f in feeds if w_key in f["windows"]]
            if w_medians:
                agg_windows[w_key] = dict(
                    median_of_medians=round(statistics.median(w_medians), 3),
                    mean_of_medians=round(statistics.mean(w_medians), 3),
                    min_median=round(min(w_medians), 3),
                    max_median=round(max(w_medians), 3),
                )

        dte_summary[dte] = dict(
            n_feeds=len(feeds),
            total_decay_pct=dict(
                mean=round(statistics.mean(total_decays), 2),
                median=round(statistics.median(total_decays), 2),
                min=round(min(total_decays), 2),
                max=round(max(total_decays), 2),
            ),
            open_straddle=dict(
                mean=round(statistics.mean(open_straddles), 2),
                min=round(min(open_straddles), 2),
                max=round(max(open_straddles), 2),
            ),
            windows=agg_windows,
        )

    return dict(
        source_type=source_type,
        n_feeds=len(all_results),
        dte_summary=dte_summary,
        feeds=all_results,
    )


def print_comparison(real: dict, synth: dict):
    """Print side-by-side comparison."""
    print(f"\n{'='*80}")
    print("PREMIUM DECAY CALIBRATION: REAL vs SYNTHETIC")
    print(f"{'='*80}")

    print(f"\nReal feeds: {real['n_feeds']}")
    print(f"Synthetic feeds: {synth['n_feeds']}")

    print(f"\n{'DTE':<6} {'Source':<10} {'Feeds':>5} {'OpenStrd':>10} {'TotDecay%':>10} "
          f"{'5m-med%':>8} {'15m-med%':>9} {'30m-med%':>9}")
    print("-" * 78)

    for dte in ["DTE5", "DTE4", "DTE3", "DTE2", "DTE1"]:
        for src_name, src in [("REAL", real), ("SYNTH", synth)]:
            s = src["dte_summary"].get(dte)
            if not s:
                continue
            w5 = s["windows"].get("300s", {}).get("median_of_medians", 0)
            w15 = s["windows"].get("900s", {}).get("median_of_medians", 0)
            w30 = s["windows"].get("1800s", {}).get("median_of_medians", 0)
            print(f"{dte:<6} {src_name:<10} {s['n_feeds']:>5} "
                  f"{s['open_straddle']['mean']:>10.0f} "
                  f"{s['total_decay_pct']['median']:>9.1f}% "
                  f"{w5:>7.2f}% {w15:>8.2f}% {w30:>8.2f}%")
        print()

    # Detailed per-feed decay for DTE1 (most important)
    print(f"\nDTE1 Detail — Full-session decay:")
    print(f"{'Feed':<55} {'Open':>6} {'Close':>6} {'Decay%':>8}")
    print("-" * 78)
    for src_name, src in [("REAL", real), ("SYNTH", synth)]:
        for f in src["feeds"]:
            if f["dte_bucket"] == "DTE1":
                fd = f["full_day"]
                print(f"  {f['filename']:<53} {fd['open_straddle']:>6.0f} "
                      f"{fd['close_straddle']:>6.0f} {fd['total_decay_pct']:>7.1f}%")
        print()


def main():
    print("Analyzing real feeds...")
    real = analyze_feeds(
        REAL_DIR,
        REAL_DIR / "manifest.json",
        "REAL",
    )

    print("Analyzing synthetic feeds...")
    synth = analyze_feeds(
        SYNTH_DIR,
        SYNTH_DIR / "manifest.json",
        "SYNTHETIC",
    )

    print_comparison(real, synth)

    # Save full calibration data
    out_path = Path(r"C:\options-strategy\output\decay_calibration.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    # Strip individual feed rows to keep file small
    for f in real["feeds"]:
        f.pop("windows", None)
        f.pop("hourly", None)
    for f in synth["feeds"]:
        f.pop("windows", None)
        f.pop("hourly", None)
    with open(out_path, "w") as f:
        json.dump(dict(real=real, synthetic=synth), f, indent=2)
    print(f"\nCalibration data saved to {out_path}")


if __name__ == "__main__":
    main()
