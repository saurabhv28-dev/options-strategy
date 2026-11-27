import csv
import json
import statistics
from collections import defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path
from zipfile import BadZipFile

from .sources import VERSION, digest, provenance, read_options, read_spot

SOURCE = "trade_date dataset file_name acquisition source local_origin retrieved_utc sha256 size_bytes member format parsed_date status total_rows nifty_option_rows selected_rows detail algorithm_version".split()
PAIR = ("trade_date expiry_date dte underlying expiry_family is_monthly_expiry nifty_close atm_strike "
        "ce_close pe_close straddle_points ce_pct_spot pe_pct_spot straddle_pct_spot call_put_premium_ratio "
        "atm_distance_points atm_distance_pct ce_settlement pe_settlement ce_volume pe_volume ce_oi pe_oi "
        "quality_status quality_flags ce_row pe_row spot_row option_sha256 spot_sha256 config_sha256 algorithm_version").split()
COVER = "trade_date expiry_date dte expected_format observed_format fo_status spot_status outcome calendar_source".split()
TRACE = "trade_date expiry_date dte role source_file sha256 member record_number strike close listed_expiry algorithm_version".split()
EXCEPTION = "trade_date expiry_date dataset reason detail".split()
METRICS = "ce_close pe_close straddle_points ce_pct_spot pe_pct_spot straddle_pct_spot".split()
SUMMARY = ["dte", "n", "expected_dates", "excluded_dates", *["mean_" + x for x in METRICS],
           "median_straddle_points", "median_straddle_pct_spot", "quality", "algorithm_version"]
DATA_ERRORS = (ValueError, OSError, KeyError, TypeError, BadZipFile, csv.Error, EOFError)


def load_config(path):
    config = json.loads(path.read_text(encoding="utf-8-sig"))
    cycles = config["cycles"]
    if len(cycles) != 3 or len({c["expiry"] for c in cycles}) != 3:
        raise ValueError("Gate A requires exactly three distinct expiry cycles")
    for c in cycles:
        days = c["sessions"]
        if len(days) != 6 or days != sorted(set(days)) or days[-1] != c["expiry"]:
            raise ValueError("Each cycle needs six ordered, independently verified sessions through expiry")
        for d in days:
            date.fromisoformat(d)
        if c["format"] not in ("legacy", "udiff") or not isinstance(c["monthly"], bool):
            raise ValueError("Invalid cycle metadata")
    if config["minimum_leg_contracts"] < 1:
        raise ValueError("Positive trading activity is required")
    return config


def names(day, fmt):
    d = date.fromisoformat(day)
    fo = ("fo" + d.strftime("%d%b%Y").upper() + "bhav.csv.zip" if fmt == "legacy"
          else d.strftime("BhavCopy_NSE_FO_0_0_0_%Y%m%d_F_0000.csv.zip"))
    return fo, d.strftime("ind_close_all_%d%m%Y.csv")


def trading_dte(day, expiry, sessions):
    if day not in sessions or expiry not in sessions or expiry < day:
        raise ValueError("DATE_OUTSIDE_SESSION_CALENDAR")
    return sum(day < session <= expiry for session in sessions)


def select(legs, day, cycle, spot, min_contracts):
    sessions, target = cycle["sessions"], cycle["expiry"]
    control = day == target
    expiries = {leg.expiry for leg in legs if day < leg.expiry <= target}
    if not control and (not expiries or min(expiries) != target):
        raise ValueError("TARGET_IS_NOT_NEAREST_FUTURE_EXPIRY")
    groups = defaultdict(dict)
    for leg in legs:
        if leg.expiry != target:
            continue
        if leg.side in groups[leg.strike]:
            raise ValueError(f"DUPLICATE_CONTRACT {leg.strike} {leg.side}")
        groups[leg.strike][leg.side] = leg
    flags = []
    for k in sorted(groups, key=lambda k: (abs(k - spot), k)):
        pair = groups[k]
        if set(pair) != {"CE", "PE"}:
            flags.append("CLOSER_STRIKE_MISSING_LEG")
            continue
        if any(x.close is None or x.close <= 0 for x in pair.values()):
            flags.append("CLOSER_STRIKE_INVALID_CLOSE")
            continue
        break
    else:
        raise ValueError("NO_VALID_COMMON_STRIKE " + "|".join(sorted(set(flags))))
    ce, pe = pair["CE"], pair["PE"]
    poor = []
    for leg in (ce, pe):
        if leg.volume is None or leg.volume < min_contracts:
            poor.append(leg.side + "_LOW_OR_MISSING_VOLUME")
        if leg.oi is None or leg.oi < 0:
            poor.append(leg.side + "_INVALID_OI")
        if leg.settlement is None:
            flags.append(leg.side + "_MISSING_SETTLEMENT")
    points = ce.close + pe.close
    pct = lambda x: 100 * x / spot
    distance = abs(k - spot)
    result = dict(trade_date=day, expiry_date=target, dte=trading_dte(day, target, sessions),
                  underlying="NIFTY", expiry_family="nearest_eligible" if not control else "expiry_control",
                  is_monthly_expiry=cycle["monthly"], nifty_close=spot, atm_strike=k, ce_close=ce.close,
                  pe_close=pe.close, straddle_points=points, ce_pct_spot=pct(ce.close),
                  pe_pct_spot=pct(pe.close), straddle_pct_spot=pct(points), call_put_premium_ratio=ce.close / pe.close,
                  atm_distance_points=distance, atm_distance_pct=pct(distance), ce_settlement=ce.settlement,
                  pe_settlement=pe.settlement, ce_volume=ce.volume, pe_volume=pe.volume, ce_oi=ce.oi,
                  pe_oi=pe.oi, quality_status="EXCLUDED" if poor else "VALID",
                  quality_flags="|".join(sorted(set(flags + poor))) or "OK", ce_row=ce.row, pe_row=pe.row,
                  algorithm_version=VERSION)
    return result, (ce, pe)


def cell(value):
    if isinstance(value, Decimal):
        return format(round(value, 10), "f").rstrip("0").rstrip(".") if value % 1 else format(value, ".0f")
    return value


def save(path, fields, rows):
    temp = path.with_suffix(".tmp")
    with temp.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows({k: cell(v) for k, v in row.items()} for row in rows)
    temp.replace(path)


def summarize(pairs):
    rows = []
    for dte in range(1, 6):
        bucket = [r for r in pairs if r["dte"] == dte and r["quality_status"] == "VALID"]
        row = dict(dte=dte, n=len(bucket), expected_dates=3, excluded_dates=3-len(bucket),
                   quality="LOW_SAMPLE" if bucket else "NO_DATA", algorithm_version=VERSION)
        if bucket:
            row.update({"mean_" + key: statistics.mean(r[key] for r in bucket) for key in METRICS})
            for key in ("straddle_points", "straddle_pct_spot"):
                row["median_" + key] = statistics.median(r[key] for r in bucket)
        rows.append(row)
    return rows


def load_day(folder, filename, day, kind, sources):
    path = folder / filename
    if kind == "FO" and not path.exists() and path.with_suffix("").exists():
        path = path.with_suffix("")
    m = dict(trade_date=day, dataset=kind, file_name=path.name, status="MISSING", algorithm_version=VERSION)
    sources.append(m)
    if not path.exists():
        m["detail"] = "Missing local file"
        history = folder / "download_status.json"
        if history.exists():
            m["detail"] = json.loads(history.read_text()).get(filename, m["detail"])
        return None, m
    try:
        provenance(path, m)
        value = (read_options if kind == "FO" else read_spot)(path, day, m)
        m["status"] = "OK"
        return value, m
    except DATA_ERRORS as exc:
        m.update(status="INVALID", detail=str(exc))
        return None, m


def run(config_file, raw, spot_dir, out, checks, test_result):
    from .report import validate
    config = load_config(config_file)
    config_hash = digest(config_file)
    pairs, controls, coverage, sources, trace, errors = [], [], [], [], [], []
    # Shared boundary dates are read once, and may serve both a control and a benchmark.
    dates = sorted({d for c in config["cycles"] for d in c["sessions"]})
    for day in dates:
        cycles = [c for c in config["cycles"] if day in c["sessions"]]
        fo_name, index_name = names(day, cycles[0]["format"])
        legs, fo = load_day(raw, fo_name, day, "FO", sources)
        spot, index = load_day(spot_dir, index_name, day, "SPOT", sources)
        for c in cycles:
            target = c["expiry"]
            dte = trading_dte(day, target, c["sessions"])
            entry = dict(trade_date=day, expiry_date=target, dte=dte, expected_format=c["format"],
                         observed_format=fo.get("format"), fo_status=fo["status"], spot_status=index["status"],
                         calendar_source=c["calendar"], outcome="MISSING_OR_INVALID_SOURCE")
            coverage.append(entry)
            for m in (fo, index):
                if m["status"] != "OK":
                    errors.append(dict(trade_date=day, expiry_date=target, dataset=m["dataset"], reason=m["status"], detail=m["detail"]))
            if legs is None or spot is None:
                continue
            try:
                if fo["format"] != c["format"]:
                    raise ValueError("UNEXPECTED_FILE_ERA")
                result, selected = select(legs, day, c, spot[0], config["minimum_leg_contracts"])
            except ValueError as exc:
                entry["outcome"] = "NO_PAIR"
                errors.append(dict(trade_date=day, expiry_date=target, dataset="PAIR", reason="NO_PAIR", detail=str(exc)))
                continue
            result.update(spot_row=spot[1], option_sha256=fo["sha256"], spot_sha256=index["sha256"], config_sha256=config_hash)
            (pairs if dte else controls).append(result)
            entry["outcome"] = result["quality_status"] if dte else "CONTROL_" + result["quality_status"]
            fo["selected_rows"] = fo.get("selected_rows", 0) + 2
            if result["quality_flags"] != "OK":
                errors.append(dict(trade_date=day, expiry_date=target, dataset="PAIR", reason=result["quality_status"], detail=result["quality_flags"]))
            for role, m, row, strike, price, listed in [
                    ("SPOT", index, spot[1], None, spot[0], None),
                    *((x.side, fo, x.row, x.strike, x.close, x.listed_expiry) for x in selected)]:
                trace.append(dict(trade_date=day, expiry_date=target, dte=dte, role=role, source_file=m["file_name"],
                                  sha256=m["sha256"], member=m["member"], record_number=row, strike=strike,
                                  close=price, listed_expiry=listed, algorithm_version=VERSION))
        print(json.dumps({"session": day, "fo": fo["status"], "spot": index["status"], "done": dates.index(day)+1, "total": len(dates)}))
    summary = summarize(pairs)
    out.mkdir(parents=True, exist_ok=True)
    for name, fields, rows in [("sources", SOURCE, sources), ("selected_pairs", PAIR, pairs), ("controls", PAIR, controls),
                               ("coverage", COVER, coverage), ("source_trace", TRACE, trace), ("exceptions", EXCEPTION, errors),
                               ("dte_summary", SUMMARY, summary)]:
        save(out / f"pilot_{name}.csv", fields, rows)
    return validate(out, config, pairs, controls, checks, summary, sources, errors, coverage, test_result)
