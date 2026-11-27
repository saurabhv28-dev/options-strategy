# Gate B validation through 2026-11-20

**GO for release.**
Requested 2021-11-21 through 2026-11-20. 1238/1242 scheduled open sessions have both inputs in the inventory (99.68%). 1238 dates processed, 1231 valid pairs, 1231 independent pair checks and 261 expiry controls. See exceptions for specific missing dates.

Imported 7 annual price-index CSVs. Matched 960 overlapping closes. Missing spot sessions: 0. Missing F&O archives: 4.

## Observed normalized means at NIFTY 25,800.60

Each premium is divided by the same session’s spot before averaging. Equivalent points multiply that mean percentage by the reference index level divided by 100.

| DTE | n | CE % / pts | PE % / pts | Straddle % / pts |
|---|---|---|---|---|
| 1 | 259 | 0.3664% / 94.54 | 0.3365% / 86.81 | 0.7029% / 181.35 |
| 2 | 260 | 0.5143% / 132.70 | 0.4622% / 119.25 | 0.9765% / 251.95 |
| 3 | 260 | 0.6421% / 165.66 | 0.5558% / 143.41 | 1.1979% / 309.07 |
| 4 | 257 | 0.7475% / 192.85 | 0.6468% / 166.89 | 1.3943% / 359.74 |
| 5 | 195 | 0.8093% / 208.82 | 0.6970% / 179.83 | 1.5064% / 388.65 |

Daily rows link to SHA-256 digests and CSV record numbers. Monthly classification matches actual NIFTY index-futures expiries. Percentiles use linear interpolation, sample standard deviation uses ddof=1. The four lookbacks exclude the as-of session. Tail statistics and anomaly ratios are suppressed for insufficient samples or coverage. See dte_benchmarks.csv for all windows and family partitions.

## Shorter lookbacks on validated observations

| Lookback | DTE | n | Mean CE % | Mean PE % | Mean straddle % | Sample quality |
|---|---|---|---|---|---|---|
| 1Y | 1 | 51 | 0.3880 | 0.3782 | 0.7662 | LIMITED_TAIL_SAMPLE |
| 1Y | 2 | 52 | 0.5779 | 0.5014 | 1.0792 | LIMITED_TAIL_SAMPLE |
| 1Y | 3 | 52 | 0.6710 | 0.5678 | 1.2388 | LIMITED_TAIL_SAMPLE |
| 1Y | 4 | 51 | 0.7542 | 0.6708 | 1.4250 | LIMITED_TAIL_SAMPLE |
| 1Y | 5 | 38 | 0.7637 | 0.6939 | 1.4575 | LIMITED_TAIL_SAMPLE |
| 3M | 1 | 12 | 0.3310 | 0.3568 | 0.6878 | LOW_SAMPLE |
| 3M | 2 | 13 | 0.4950 | 0.4635 | 0.9585 | LOW_SAMPLE |
| 3M | 3 | 13 | 0.6476 | 0.4948 | 1.1424 | LOW_SAMPLE |
| 3M | 4 | 13 | 0.7141 | 0.6035 | 1.3176 | LOW_SAMPLE |
| 3M | 5 | 9 | 0.7053 | 0.7181 | 1.4234 | LOW_SAMPLE |
| 4W | 1 | 3 | 0.2927 | 0.4747 | 0.7675 | VERY_LOW_SAMPLE |
| 4W | 2 | 4 | 0.5329 | 0.6379 | 1.1709 | VERY_LOW_SAMPLE |
| 4W | 3 | 3 | 0.6614 | 0.6551 | 1.3165 | VERY_LOW_SAMPLE |
| 4W | 4 | 4 | 0.7485 | 0.8077 | 1.5562 | VERY_LOW_SAMPLE |
| 4W | 5 | 3 | 0.8147 | 0.9416 | 1.7563 | VERY_LOW_SAMPLE |

## Recovery and coverage

The annual exports supplied 279 previously missing spot closes in the requested window and replaced 3 invalid daily files. Every replacement is listed in [spot recovery](spot_recovery.csv).

| Session outcome | Count |
|---|---:|
| MISSING_INPUT | 4 |
| NO_ELIGIBLE_EXPIRY | 7 |
| VALID | 1231 |

[Execution and test evidence](verification.md)  /  [NSE index-history service](https://www.nseindia.com/nse-mcp)
