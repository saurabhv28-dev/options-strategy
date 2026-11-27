"""Past-only, same-DTE statistics for indicative NIFTY EOD premiums."""
from calendar import monthrange
from datetime import date, timedelta
from statistics import mean, median, stdev

METRICS = ("ce_pct_spot", "pe_pct_spot", "straddle_pct_spot")
WINDOWS = ("5Y", "1Y", "3M", "4W")


def boundary(asof, window):
    d = date.fromisoformat(asof)
    if window == "4W":
        return str(d - timedelta(weeks=4))
    months = {"5Y":60, "1Y":12, "3M":3}[window]
    y, m = divmod(d.year * 12 + d.month - 1 - months, 12)
    return str(date(y, m + 1, min(d.day, monthrange(y, m + 1)[1])))


def distribution(rows, asof, window, dte, family, metric, spot, limits, current=None, qualified=False):
    start = boundary(asof, window)
    history = [r for r in rows if start <= r["trade_date"] < asof and r["dte"] == dte
               and (family == "all_nearest" or family == r["family"]) and r["quality_status"] == "VALID"]
    values = sorted(float(r[metric]) for r in history)
    n = len(values)
    low, rank_min, tail_min = limits
    result = dict(asof_date=asof,window=window,dte=dte,family=family,metric=metric,n_valid=n,
                  unique_cycles=len({r["expiry_date"] for r in history}),
                  earliest=min((r["trade_date"] for r in history),default=None),
                  latest=max((r["trade_date"] for r in history),default=None),
                  quality="VERY_LOW_SAMPLE" if n<low else "LOW_SAMPLE" if n<rank_min else "LIMITED_TAIL_SAMPLE" if n<tail_min else "OK",
                  coverage_quality="QUALIFIED" if qualified else "PARTIAL")
    for key in ("mean","median","stddev","minimum","maximum","p10","p25","p50","p75","p90","p95","equivalent_mean_points","equivalent_median_points","deviation_pct","percentile_rank"):
        result[key] = None
    if n:
        avg = mean(values)
        result.update(mean=avg,median=median(values),p50=median(values),stddev=stdev(values) if n>1 else None,
                      minimum=values[0],maximum=values[-1],equivalent_mean_points=spot*avg/100,
                      equivalent_median_points=spot*median(values)/100)
        for p in (10,25,75,90,95):
            if n >= (tail_min if p==95 else rank_min):
                pos=(n-1)*p/100
                i=int(pos)
                result["p"+str(p)]=values[i]+(pos-i)*(values[min(n-1,i+1)]-values[i])
        if qualified and current is not None and n>=low and avg>0:
            result["deviation_pct"]=100*(current/avg-1)
            if n>=rank_min:
                result["percentile_rank"]=100*sum(v<=current for v in values)/n
    return result
