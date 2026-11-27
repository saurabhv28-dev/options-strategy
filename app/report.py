import csv
from decimal import Decimal
from statistics import mean

from .sources import VERSION


def table(headers, rows):
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    lines.extend("| " + " | ".join(str(x) for x in row) + " |" for row in rows)
    return "\n".join(lines)


def validate(out, config, pairs, controls, checks_path, summary, sources, errors, coverage, tests):
    actual = {(r["trade_date"], r["expiry_date"]): r for r in pairs + controls}
    checked, discrepancies = [], []
    with checks_path.open(encoding="utf-8-sig", newline="") as f:
        for expected in csv.DictReader(f):
            key = expected["trade_date"], expected["expiry_date"]
            r = actual.get(key)
            if r is None:
                diff = ["pair missing"]
            else:
                diff = [k for k in expected if k not in ("trade_date", "expiry_date")
                        and Decimal(expected[k]) != Decimal(r[k])]
                if r["quality_status"] != "VALID":
                    diff.append("quality")
            if diff:
                discrepancies.append((key, diff))
            checked.append((expected, "MATCH" if not diff else ", ".join(diff)))
    valid = [r for r in pairs if r["quality_status"] == "VALID"]
    matches = {e["trade_date"] for e, result in checked if result == "MATCH" and e["dte"] != "0"}
    checked_formats = {c["observed_format"] for c in coverage if c["trade_date"] in matches}
    checked_buckets = {e["dte"] for e, result in checked if result == "MATCH" and e["trade_date"] in matches}
    control_match = any(e["dte"] == "0" and result == "MATCH" for e, result in checked)
    complete = (len(valid) >= 12 and all(r["n"] for r in summary) and len(matches) >= 5
                and checked_formats == {"legacy", "udiff"} and len(checked_buckets) >= 3 and control_match
                and all(r["dte"] for r in pairs) and len({r["trade_date"] for r in pairs}) == len(pairs)
                and len({r["expiry_date"] for r in valid}) == 3 and not discrepancies and tests["passed"])
    decision = "GO" if complete else "BLOCKED" if any(m["status"] == "MISSING" for m in sources) else "NO-GO"
    lines = ["# NIFTY ATM EOD pilot validation", "",
             f"**{decision} for review of the five-year backfill.** {len(valid)}/15 eligible dates passed quality checks. "
             f"The three expiry cycles produced {len(controls)} separate expiry-day controls. "
             f"{len(matches)} eligible dates matched the independent source checks.", "",
             "The figures are indicative end-of-day closes. Index and option closing observations can occur at different times. "
             "Each DTE bucket has at most three observations. The pilot establishes extraction quality only.", "",
             "## Source coverage", "",
             table(["Actual expiry", "Reason for selection", "Observed format", "F&O / spot files", "Valid pairs", "0 DTE"],
                   [(c["expiry"], c["reason"], ", ".join(sorted({x["observed_format"] for x in coverage if x["expiry_date"] == c["expiry"] and x["observed_format"]})),
                     " / ".join(str(sum(x[k]=="OK" for x in coverage if x["expiry_date"]==c["expiry"])) for k in ("fo_status","spot_status")),
                     sum(x["expiry_date"]==c["expiry"] for x in valid),
                     next(x["outcome"] for x in coverage if x["expiry_date"]==c["expiry"] and x["dte"]==0)) for c in config["cycles"]]), "",
             "The manifest records the origin, retrieval timestamp when supplied, SHA-256, internal filename, observed date, and row counts. "
             "The checked-in calendar lists the six verified open sessions per cycle. F&O and index file dates corroborate open sessions. "
             "DTE counts listed sessions strictly after the trade date through expiry. September 5 and 8, 2025 both had trading data despite settlement holidays. "
             "[2024 F&O holidays](https://nsearchives.nseindia.com/content/circulars/FAOP59723.pdf) · "
             "[2025 F&O holidays](https://nsearchives.nseindia.com/content/circulars/FAOP65588.pdf) · "
             "[Expiry change](https://nsearchives.nseindia.com/content/circulars/FAOP68747.pdf) · "
             "[Settlement circular](https://nsearchives.nseindia.com/content/circulars/CMPT70030.pdf)", "",
             "## Pilot only, not a historical benchmark", "",
             table(["Trading DTE", "Valid dates", "Mean CE pts", "Mean PE pts", "Mean straddle pts", "Mean straddle % of spot", "Quality"],
                   [(r["dte"], r["n"], *[f"{r[k]:.4f}" if k in r else "—" for k in
                    ("mean_ce_close","mean_pe_close","mean_straddle_points","mean_straddle_pct_spot")], r["quality"]) for r in summary]), "",
             "The percentage column averages each date's straddle divided by its own spot close. "
             "[All means and medians](pilot_dte_summary.csv) · [Daily pairs with volume, OI and provenance](pilot_selected_pairs.csv)", "",
             "## Selected ATM pairs", "",
             table(["Session", "Expiry", "DTE", "NIFTY close", "ATM", "CE", "PE", "Straddle pts", "% spot", "CE / PE volume", "CE / PE OI", "Flags"],
                   [(r["trade_date"], r["expiry_date"], r["dte"], r["nifty_close"], r["atm_strike"], r["ce_close"],
                     r["pe_close"], r["straddle_points"], f"{r['straddle_pct_spot']:.4f}",
                     f"{r['ce_volume']} / {r['pe_volume']}", f"{r['ce_oi']} / {r['pe_oi']}", r["quality_flags"]) for r in pairs]), "",
             "## Independent source-row checks", "",
             "Expected values were transcribed directly from the original CSV records and the Nifty 50 index row before running the selector. "
             "For each example, adjacent available strikes were compared against spot and remaining open sessions were counted against the expiry. "
             "Record numbers count the header as record 1. The table shows expected values and the comparison with the generated result.", "",
             table(["Trade date", "Expiry", "DTE", "Spot", "ATM", "CE row / close", "PE row / close", "CE + PE", "Check"],
                   [(e["trade_date"],e["expiry_date"],e["dte"],e["nifty_close"],e["atm_strike"],e["ce_row"]+" / "+e["ce_close"],
                     e["pe_row"]+" / "+e["pe_close"],e["straddle_points"],result) for e,result in checked]), "",
             f"Unresolved check discrepancies: {len(discrepancies)}. [Row identifiers and source hashes](pilot_source_trace.csv) · "
             "[Expiry-day controls](pilot_controls.csv)", "", "## Monthly and weekly diagnostic", "",
             table(["DTE", "Weekly n", "Weekly mean straddle %", "Monthly n", "Monthly mean straddle %"],
                   [family_row(d,valid) for d in range(1,6)]), "",
             "Only one monthly cycle was sampled. Differences also reflect the sample dates and market conditions.", "",
             "## Tests and exceptions", "",
             f"Offline tests: {tests['description']}. Calculator version: `{VERSION}`. "
             f"Daily source or quality exceptions: {len(errors)}. Missing files: {sum(m['status']=='MISSING' for m in sources)}. "
             "[Daily coverage](pilot_coverage.csv) · [Source files and checksums](pilot_sources.csv) · [Exception details](pilot_exceptions.csv)", "",
             "A GO recommendation requires at least 12 valid dates, every DTE bucket, both formats in the reconciliation, "
             "at least five matched eligible dates across three or more buckets, a checked expiry-day exclusion, passing tests and zero unresolved check discrepancies. "
             "The next stage requires separate approval."]
    (out / "pilot_validation.md").write_text("\n".join(lines)+"\n", encoding="utf-8")
    return decision


def family_row(d, valid):
    row = [d]
    for monthly in (False, True):
        values = [r["straddle_pct_spot"] for r in valid if r["dte"] == d and r["is_monthly_expiry"] == monthly]
        row.extend((len(values), f"{mean(values):.4f}" if values else "—"))
    return row
