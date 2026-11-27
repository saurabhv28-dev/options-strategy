"""Offline five-year inventory, checkpoint reconciliation and gated batch runner."""
import argparse
import csv
import json
import sqlite3
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from .pilot import DATA_ERRORS, PAIR, cell, names, save, select, trading_dte
from .rolling import METRICS, WINDOWS, boundary, distribution
from .sources import csv_member, digest, iso, provenance, read_options, read_spot

VERSION = "gate-b-1/pilot-1.0"


def export(folder, name, rows, fields=None):
    fields = fields or list(dict.fromkeys(k for r in rows for k in r))
    save(folder / (name+".csv"), fields, rows)


def catalog(cfg):
    files = {}
    archive = Path(cfg["archive"])
    if (archive/"acquisition.jsonl").exists():
        for line in (archive/"acquisition.jsonl").read_text().splitlines():
            r=json.loads(line)
            if r["status"]=="ok":
                files[r["date"],"FO"]=(archive/"raw"/(r["date"]+".zip"),r)
    for root in [Path(cfg["q1"]),Path(cfg["history"]),Path(cfg["supplement"])]:
        for kind, sub in [("FO","options"),("SPOT","indices")]:
            for path in (root/sub).glob("????-??-??.csv*"):
                if path.suffix not in (".zip",".csv"):
                    continue
                key=(path.name[:10],kind)
                if kind=="FO" and path.suffix==".csv" and key in files:
                    continue
                files[key]=(path,{})
    mcp={}
    for path in Path(cfg["supplement"]).glob("index-*.sse"):
        msg=json.loads(next(l[5:] for l in path.read_text(encoding="utf8").splitlines() if l.startswith("data:")))
        payload=json.loads(msg["result"]["content"][0]["text"])
        for i,r in enumerate(payload.get("data",[]),1):
            if r["indexName"].upper()!="NIFTY 50" or not Decimal(str(r["close"]))>0:
                raise ValueError("Unexpected NSE index response")
            d=r["date"]
            mcp[d]=(Decimal(str(r["close"])),i)
            files.setdefault((d,"SPOT"),(path,{"url":"https://mcp.nseindia.in/bhavcopy/cm/mcp#get_index_history"}))
    annual = {}
    imported = []
    spot_history = []
    for path in sorted(Path(cfg.get("annual_spot", "data/raw/nifty_spot")).glob("NIFTY 50_Historical_PR_*.csv")):
        sha = digest(path)
        matches = recovered = 0
        with path.open(encoding="utf-8-sig", newline="") as stream:
            rows = csv.DictReader(stream)
            for i, r in enumerate(rows, 2):
                day = datetime.strptime(r["Date"], "%d %b %Y").date().isoformat()
                close = Decimal(r["Close"])
                if day in annual or r["Index Name"].strip() != "NIFTY 50" or not close.is_finite() or close <= 0:
                    raise ValueError(f"Invalid annual spot record {path.name} row {i}")
                annual[day] = close, i
                spot_history.append(dict(trade_date=day,nifty_close=close,spot_sha256=sha,spot_row=i,source_file=path.name))
                key = day, "SPOT"
                if key in files:
                    original = files[key][0]
                    try:
                        previous = mcp[day][0] if original.suffix == ".sse" else read_spot(original, day, {})[0]
                    except ValueError as exc:
                        files[key] = path, {"annual": True, "sha256": sha, "replacement_reason": str(exc), "rejected_path": str(original)}
                        recovered += 1
                        continue
                    if previous != close:
                        raise ValueError(f"Spot disagreement on {day}: annual {close}, existing {previous}")
                    matches += 1
                else:
                    files[key] = path, {"annual": True, "sha256": sha}
                    recovered += 1
        imported.append(dict(file=path.name,sha256=sha,rows=matches+recovered,matched=matches,added_to_catalog=recovered))
    return files,mcp,annual,imported,spot_history


def inspect_chain(path,day,spot,days):
    # Independent implementation reads original fields; futures identify monthly expiries.
    prices={}
    monthly=set()
    expiries=set()
    with csv_member(path) as (_,f):
        last_day = days[min(days.index(day)+5,len(days)-1)]
        for i,r in enumerate(csv.DictReader(f),2):
            if (r.get("SYMBOL") or r.get("TckrSymb"))!="NIFTY":
                continue
            instrument=r.get("INSTRUMENT") or r.get("FinInstrmTp")
            if instrument not in ("IDO","IDF","FUTIDX","OPTIDX"):
                continue
            e=iso(r.get("EXPIRY_DT") or r["FininstrmActlXpryDt"])
            if instrument in ("IDF","FUTIDX"):
                monthly.add(e)
                continue
            expiries.add(e)
            if day<=e<=last_day:
                k=Decimal(r.get("STRIKE_PR") or r["StrkPric"])
                side=r.get("OPTION_TYP") or r["OptnTp"]
                prices.setdefault((e,k),{})[side]=(i,Decimal(r.get("CLOSE") or r["ClsPric"]))
    if not monthly:
        raise ValueError("No monthly NIFTY futures for classification")
    e=min((x for x in expiries if x>day),default=None)
    if e is None or e not in days or days.index(e)-days.index(day)>5:
        return monthly, None, None
    strikes=[k for (exp,k),p in prices.items() if exp==e and set(p)=={"CE","PE"} and min(x[1] for x in p.values())>0]
    if not strikes:
        raise ValueError("Unmatched CE/PE")
    strike=min(strikes,key=lambda k:(abs(k-spot),k))
    return monthly,e,(strike,prices[e,strike])


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--end-date",required=True)
    p.add_argument("--start-date")
    p.add_argument("--config",type=Path,default=Path("configs/backfill.json"))
    p.add_argument("--out",type=Path,default=Path("reports/backfill_5y"))
    p.add_argument("--batch-size",type=int,default=25)
    p.add_argument("--dry-run",action="store_true")
    a=p.parse_args()
    cfg=json.loads(a.config.read_text())
    start=a.start_date or str(date.fromisoformat(boundary(a.end_date,"5Y"))+timedelta(days=1))
    if not cfg["calendar_start"]<=start<=a.end_date<=cfg["calendar_end"]:
        p.error("Extend verified calendar before changing the range")
    out=a.out
    out.mkdir(parents=True,exist_ok=True)
    files,mcp,annual,imported,spot_history=catalog(cfg)
    export(out,'imported_spot_history',sorted(spot_history,key=lambda r:r['trade_date']),['trade_date','nifty_close','spot_sha256','spot_row','source_file'])
    export(out,"spot_import",imported,["file","sha256","rows","matched","added_to_catalog"])
    days=[]
    calendar=[]
    d=date.fromisoformat(cfg["calendar_start"])
    while str(d)<=cfg["calendar_end"]:
        day=str(d)
        special=day in cfg["special"].split()
        opened=special or (d.weekday()<5 and day[5:] not in cfg["closed"][day[:4]].split())
        if opened:
            days.append(day)
        calendar.append(dict(trade_date=day,is_open=opened,special=special,source="https://nsearchives.nseindia.com/content/circulars/FAOP"+cfg["calendar_circulars"][day[:4]]+".pdf"))
        d+=timedelta(days=1)
    target=[d for d in days if start<=d<=a.end_date]
    manifest={}
    issues=[]
    for d in target:
        for kind in ("FO","SPOT"):
            path,meta=files.get((d,kind),(None,{}))
            ok=path and path.exists()
            manifest[d,kind]=dict(trade_date=d,dataset=kind,path=str(path or ""),status="AVAILABLE_UNPARSED" if ok else "MISSING",replacement_reason=meta.get("replacement_reason",""),rejected_path=meta.get("rejected_path",""),source=meta.get("url",""),sha256=meta.get("sha256",""),expected_format=("legacy" if d<"2024-07-08" else "udiff") if kind=="FO" else "NIFTY 50 close")
            if not ok:
                issues.append(dict(trade_date=d,category="MISSING_"+kind,detail="No authorized local file or NSE index response"))
    available=[d for d in target if all(manifest[d,k]["status"]!="MISSING" for k in ("FO","SPOT"))]
    annual_rows = {r["trade_date"]:r for r in spot_history}
    for day in target:
        if day not in annual_rows:
            continue
        entry=manifest[day,"SPOT"]
        if files[day,"SPOT"][1].get("annual"):
            source,meta=files[day,"SPOT"]
            entry.update(status="VALIDATED",parsed_date=day,member=source.name,file_name=source.name,
                         sha256=meta["sha256"],format="NIFTY 50 annual price index CSV",
                         local_origin=str(source.resolve()),selected_rows=1,size_bytes=source.stat().st_size)
    recovered=[]
    for day in target:
        if (day,"SPOT") in files and files[day,"SPOT"][1].get("annual"):
            r=dict(annual_rows[day])
            r["reason"]="REPLACED_INVALID_DAILY" if files[day,"SPOT"][1].get("replacement_reason") else "PREVIOUSLY_MISSING"
            recovered.append(r)
    export(out,"spot_recovery",recovered,["trade_date","nifty_close","spot_sha256","spot_row","source_file","reason"])
    if a.dry_run:
        export(out,"download_manifest",list(manifest.values()))
        print(len(available),len(target))
        return
    # Stratified checkpoint, including the exact pilot reconciliation dates.
    fixed={r["trade_date"] for r in csv.DictReader(open("configs/source_checks.csv"))} & set(available)
    other=[d for d in available if d not in fixed]
    n=min(25-len(fixed),len(other))
    checkpoint=sorted(fixed|{other[round(i*(len(other)-1)/max(n-1,1))] for i in range(n)})
    cfgsha=digest(a.config)
    db=sqlite3.connect(out/"gate_b.sqlite")
    db.execute("create table if not exists validated_session(day text, fo_hash text, spot_hash text, version text, config_hash text, result text, primary key(day,fo_hash,spot_hash,version,config_hash))")
    results={}
    audit=[]
    controls=[]
    def process(day):
        fo,metadata=files[day,"FO"]
        sp,sm=files[day,"SPOT"]
        fm=manifest[day,"FO"]
        im=manifest[day,"SPOT"]
        for path,info,m in ((fo,metadata,fm),(sp,sm,im)):
            provenance(path,m)
            if info.get("sha256") and info["sha256"]!=m["sha256"]:
                raise ValueError("Source receipt mismatch")
            if info.get("url"):
                m["source"]=info["url"]
            if info.get("downloaded_utc"):
                m["retrieved_utc"]=info["downloaded_utc"]
        key=(day,fm["sha256"],im["sha256"],VERSION,cfgsha)
        cached=db.execute("select result from validated_session where day=? and fo_hash=? and spot_hash=? and version=? and config_hash=?",key).fetchone()
        if cached:
            s=json.loads(cached[0])
        else:
            if sm.get("annual"):
                spot,row=annual[day]
                im.update(parsed_date=day,member=sp.name,format="NIFTY 50 annual price index CSV")
            elif sp.suffix==".sse":
                spot,row=mcp[day]
                im.update(parsed_date=day,member=sp.name,format="NSE MCP Nifty 50 history")
            else:
                spot,row=read_spot(sp,day,im)
            if day in mcp and spot!=mcp[day][0]:
                raise ValueError("Independent NSE spot mismatch")
            legs=read_options(fo,day,fm)
            monthly,e,independent=inspect_chain(fo,day,spot,days)
            pair=control=check=None
            for exp in [day,e]:
                if exp is None or not any(l.expiry==exp for l in legs):
                    continue
                r,_=select(legs,day,dict(expiry=exp,sessions=days,monthly=exp in monthly),spot,1)
                r.update(spot_row=row,config_sha256=cfgsha,option_sha256=fm["sha256"],spot_sha256=im["sha256"],algorithm_version=VERSION,family="monthly" if exp in monthly else "weekly")
                if exp==day:
                    control=r
                    continue
                strike,quotes=independent
                ce,pe=quotes["CE"],quotes["PE"]
                if (r["atm_strike"],r["ce_close"],r["pe_close"],r["ce_row"],r["pe_row"],r["dte"])!=(strike,ce[1],pe[1],ce[0],pe[0],days.index(exp)-days.index(day)):
                    raise ValueError("Independent contract reconciliation failed")
                if abs(r["straddle_pct_spot"]-100*(ce[1]+pe[1])/spot)>Decimal("0.000001"):
                    raise ValueError("Normalized premium mismatch")
                pair=r
                check={k:r[k] for k in ("trade_date","expiry_date","dte","family","nifty_close","atm_strike","ce_row","pe_row","ce_close","pe_close","option_sha256","spot_sha256","straddle_pct_spot")}
                check.update(status="MATCH",format=fm["format"],member=fm["member"])
            fm["status"]=im["status"]="VALIDATED"
            s=json.loads(json.dumps(dict(pair=pair,control=control,check=check,fo=fm,spot=im),default=lambda x:str(cell(x))))
            with db:
                db.execute("insert into validated_session values(?,?,?,?,?,?)",(*key,json.dumps(s)))
        fm.update(s["fo"])
        im.update(s["spot"])
        results[day]=s["pair"]
        if s["control"]: controls.append(s["control"])
        if s["check"]: audit.append(s["check"])
    failed=False
    for block in (checkpoint,[d for d in available if d not in checkpoint]):
        if block is not checkpoint and (failed or len(audit)<5 or len(available)/len(target)<cfg["minimum_coverage"]):
            break
        for j in range(0,len(block),a.batch_size):
            for day in block[j:j+a.batch_size]:
                try:
                    process(day)
                except DATA_ERRORS as exc:
                    issues.append(dict(trade_date=day,category="VALIDATION_FAILURE",detail=str(exc)))
                    failed=True
                    break
            if failed: break
        if failed: break
    pairs=[r for r in results.values() if r and r["quality_status"]=="VALID"]
    for day,r in results.items():
        if r and r["quality_status"]!="VALID":
            issues.append(dict(trade_date=day,category="QUALITY_EXCLUDED",detail=r["quality_flags"]))
    coverage=[]
    for r in calendar:
        d=r["trade_date"]
        if not start<=d<=a.end_date: continue
        pair=results.get(d)
        status=("CLOSED" if not r["is_open"] else "VALID" if pair and pair["quality_status"]=="VALID" else "QUALITY_EXCLUDED" if pair else "NO_ELIGIBLE_EXPIRY" if d in results else "MISSING_INPUT" if d not in available else "DEFERRED")
        if any(issue["trade_date"]==d and issue["category"]=="VALIDATION_FAILURE" for issue in issues):
            status="VALIDATION_FAILURE"
        coverage.append(dict(**r,status=status,dte=pair["dte"] if pair else None,expiry=pair["expiry_date"] if pair else None,family=pair["family"] if pair else None,fo=manifest.get((d,"FO"),{}).get("status"),spot=manifest.get((d,"SPOT"),{}).get("status")))
    export(out,"coverage_by_date",coverage)
    export(out,"download_manifest",list(manifest.values()))
    export(out,"atm_pairs_5y",pairs,PAIR+["family"])
    export(out,"expiry_controls",controls,PAIR+["family"])
    export(out,"source_audit",audit, list(audit[0]) if audit else ["trade_date","status"])
    export(out,"exceptions",issues,["trade_date","category","detail"])
    import collections
    counts=collections.Counter((r["trade_date"][:4],r["dte"] or "UNASSIGNED",r["family"] or "UNASSIGNED",r["status"]) for r in coverage if r["is_open"])
    export(out,"dte_yearly_coverage",[dict(year=y,dte=d,family=f,status=s,n=n) for (y,d,f,s),n in counts.items()])
    spot=float(annual[a.end_date][0]) if a.end_date in annual else float(mcp[a.end_date][0]) if a.end_date in mcp else float(read_spot(files[a.end_date,"SPOT"][0],a.end_date,{})[0])
    def qualified_window(day, window):
        records=[r for r in coverage if r["is_open"] and boundary(day,window)<=r["trade_date"]<day and r["status"]!="NO_ELIGIBLE_EXPIRY"]
        return bool(records) and sum(r["status"]=="VALID" for r in records)/len(records)>=cfg["minimum_coverage"]
    stats=[distribution(pairs,a.end_date,w,d,f,m,spot,cfg["sample_limits"],qualified=qualified_window(a.end_date,w)) for w in WINDOWS for d in range(1,6) for f in ("all_nearest","weekly","monthly") for m in METRICS]
    for stat in stats:
        in_window=[r for r in coverage if r["is_open"] and boundary(a.end_date,stat["window"])<=r["trade_date"]<a.end_date]
        unassigned=sum(r["status"] in ("DEFERRED","MISSING_INPUT") for r in in_window)
        stat["n_unassigned_sessions"]=unassigned
        stat["n_missing"]=None if unassigned else sum(r["status"]=="QUALITY_EXCLUDED" and r["dte"]==stat["dte"] and (stat["family"]=="all_nearest" or r["family"]==stat["family"]) for r in in_window)
        stat["algorithm_version"]=VERSION
    export(out,"dte_benchmarks",stats)
    anomalies=[]
    by_day={r["trade_date"]:r for r in pairs}
    for day in sorted(set(sorted(by_day)[-5:])|{a.end_date}):
        current=by_day.get(day)
        if current is None:
            anomalies.append(dict(asof_date=day,status="UNAVAILABLE",reason="Missing as-of ATM pair"))
            continue
        for w in WINDOWS:
            for family in ("all_nearest",current["family"]):
                for metric in METRICS:
                    value=float(current[metric])
                    ref=distribution(pairs,day,w,current["dte"],family,metric,float(current["nifty_close"]),cfg["sample_limits"],value,qualified_window(day,w))
                    entry=dict(asof_date=day,window=w,dte=current["dte"],family=family,metric=metric,current_pct=value,
                               history_n=ref["n_valid"],mean_pct=ref["mean"],status="AVAILABLE" if ref["deviation_pct"] is not None else "UNAVAILABLE",reason=ref["coverage_quality"]+" / "+ref["quality"],
                               deviation_pct=ref["deviation_pct"],percentile_rank=ref["percentile_rank"],algorithm_version=VERSION)
                    for lag in (1,3,5):
                        idx=days.index(day)-lag
                        prior=by_day.get(days[idx]) if idx>=0 else None
                        comparable=prior and prior["dte"]==current["dte"] and prior["family"]==current["family"]
                        entry[f"change_{lag}_sessions_pp"]=value-float(prior[metric]) if comparable else None
                        entry[f"change_{lag}_status"]="OK" if comparable else "MISSING_OR_NONCOMPARABLE"
                    anomalies.append(entry)
    export(out,"premium_anomalies",anomalies)
    qualified = not failed and len(results)==len(available) and len(pairs)/len(target)>=cfg["minimum_coverage"] and len(audit)>=10
    decision = "GO" if qualified else "BLOCKED"
    text=[f"# Gate B validation through {a.end_date}","",f"**{decision} for release.**",f"Requested {start} through {a.end_date}. {len(available)}/{len(target)} scheduled open sessions have both inputs in the inventory ({len(available)/len(target):.2%}). {len(results)} dates processed, {len(pairs)} valid pairs, {len(audit)} independent pair checks and {len(controls)} expiry controls. See exceptions for specific missing dates.","",f"Imported {len(imported)} annual price-index CSVs. Matched {sum(r['matched'] for r in imported)} overlapping closes. Missing spot sessions: {sum(i['category']=='MISSING_SPOT' for i in issues)}. Missing F&O archives: {sum(i['category']=='MISSING_FO' for i in issues)}.","",f"## Observed normalized means at NIFTY {spot:,.2f}","","Each premium is divided by the same session’s spot before averaging. Equivalent points multiply that mean percentage by the reference index level divided by 100.","","| DTE | n | CE % / pts | PE % / pts | Straddle % / pts |","|---|---|---|---|---|"]
    for d in range(1,6):
        group=[r for r in stats if r["window"]=="5Y" and r["family"]=="all_nearest" and r["dte"]==d]
        text.append("| "+" | ".join([str(d),str(group[0]["n_valid"])]+[f"{r['mean']:.4f}% / {r['equivalent_mean_points']:.2f}" if r["n_valid"] else "Unavailable" for r in group])+" |")
    text+=["","Daily rows link to SHA-256 digests and CSV record numbers. Monthly classification matches actual NIFTY index-futures expiries. Percentiles use linear interpolation, sample standard deviation uses ddof=1. The four lookbacks exclude the as-of session. Tail statistics and anomaly ratios are suppressed for insufficient samples or coverage. See dte_benchmarks.csv for all windows and family partitions."]
    text+=["","## Shorter lookbacks on validated observations","","| Lookback | DTE | n | Mean CE % | Mean PE % | Mean straddle % | Sample quality |","|---|---|---|---|---|---|---|"]
    for w in WINDOWS[1:]:
        for d in range(1,6):
            group=[r for r in stats if r["window"]==w and r["family"]=="all_nearest" and r["dte"]==d]
            text.append("| "+" | ".join([w,str(d),str(group[0]["n_valid"])]+[f"{r['mean']:.4f}" if r["n_valid"] else "Unavailable" for r in group]+[group[0]["quality"]])+" |")
    text.extend(["","## Recovery and coverage","",
                 f"The annual exports supplied {sum(r['reason']=='PREVIOUSLY_MISSING' for r in recovered)} previously missing spot closes in the requested window and replaced {sum(r['reason']=='REPLACED_INVALID_DAILY' for r in recovered)} invalid daily files. Every replacement is listed in [spot recovery](spot_recovery.csv).",
                 "","| Session outcome | Count |","|---|---:|"])
    for status,count in sorted(collections.Counter(r["status"] for r in coverage if r["is_open"]).items()):
        text.append(f"| {status} | {count} |")
    text+=["","[Execution and test evidence](verification.md)  /  [NSE index-history service](https://www.nseindia.com/nse-mcp)"]
    (out/"backfill_validation.md").write_text("\n".join(text)+"\n",encoding="utf8")
    print(text[3])
    print(text[4])
    db.close()


if __name__=="__main__":
    main()
