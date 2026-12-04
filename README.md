# NIFTY ATM EOD pilot

For a fresh Windows checkout, follow the [Options Desk intern setup guide](docs/INTERN_SETUP.md).

The M0–M1 React/FastAPI/PostgreSQL application is now available alongside the unchanged pipeline. Run `docker compose up --build -d`, then open [Options Intelligence](http://localhost:5173). See [application setup, architecture and validation](docs/FOUNDATION.md).

M4 Market Regime Intelligence assesses direction (bullish/sideways/bearish evidence scores, not probabilities) and volatility (level and trend) for NIFTY and BANK NIFTY over the next 2–4 trading hours, the next session and the next 3–5 sessions, with every input explained and every assessment stored for later comparison with actual outcomes, at [Market Regimes](http://localhost:5173/regimes). See [M4 design and operation](docs/MARKET_REGIMES.md) and [M4 validation](reports/m4/M4_VALIDATION.md).

M3 Premium Intelligence adds live ATM call/put/straddle premiums normalized by the index, one-minute rolling-ATM and fixed-strike tracking, and indicative comparisons with the validated 5Y/1Y/3M/4W EOD history at [Premium Intelligence](http://localhost:5173/premiums). See [M3 design and operation](docs/PREMIUM_INTELLIGENCE.md) and [M3 validation](reports/m3/M3_VALIDATION.md).

Phase 1A.0 reconstructs NIFTY at-the-money calls and puts for three actual expiry cycles. Open [the validation report](reports/pilot/pilot_validation.md) for the coverage, daily results, five DTE means, reconciliation and decision. Each weekly or monthly observation uses the exchange's closing price and contemporaneous Nifty 50 spot close.

## Reproduce the report

Use Python 3.12 or later from this directory. The pilot runs offline with the standard library.

```powershell
python -m unittest discover -s tests -v
python -m app.cli pilot-run --config configs/pilot_cycles.yaml
```

`pilot-report --output reports/pilot` also rebuilds the complete report from the original inputs. Both commands run the synthetic tests before scoring the gate. Exit code 0 indicates GO. The same input bytes, config and independent checks produce the same artifacts. The tests also run with `python -m pytest` when the test extra is installed.

## Inputs and acquisition

The delivered run used 18 F&O ZIPs and 18 original daily NSE index CSVs already cached in the local research folder. A direct request for the 12 June 2024 legacy archive timed out before returning any bytes. All 36 local files matched their existing NSE provenance receipts. Only the files for the three configured windows were imported. The manifest records each original URL, local path, retrieval time and digest.

- Place original F&O ZIPs in `data/raw/pilot`. An uncompressed CSV with the same name minus the final `.zip` also works. Use the original exchange filenames shown in the manifest.
- Place original `ind_close_all_DDMMYYYY.csv` reports in `data/spot`, or import them with `python -m app.cli ingest-spot --path PATH_TO_INDEX_REPORTS`. Override both locations with `--raw-dir` and `--spot-dir`.
- An optional adjacent `.provenance.json` receipt contains `sha256`, `url`, `retrieved_utc` and optionally `local_origin`. A supplied receipt must match the file hash. A file supplied without a receipt retains its local origin and calculated hash.
- For a feed permitting automated acquisition, supply a CSV with columns `trade_date,dataset,url`, with dataset `FO` or `SPOT`. Use `python -m app.cli pilot-download --authorized-manifest PATH_TO_FEED_MANIFEST`. The command accepts only configured dates, validates the payload before installing it, spaces requests and stops on access denial or rate limiting. Rerun for recoverable missing files. Replace a corrupt cached file with a verified original before retrying. Normal report generation never requests network access. [NSE F&O reports](https://www.nseindia.com/all-reports-derivatives) · [NIFTY Indices historical data](https://www.niftyindices.com/reports/historical-data)

The config uses the JSON-compatible subset of YAML 1.2 so the standard library can read it. Its ordered session lists were checked against the original daily reports and F&O holiday circulars. Every listed expiry was also observed in NIFTY contracts. To change pilot cycles, update the independently verified dates, session lists and [expected reconciliation values](configs/source_checks.csv) together.

## Calculation and quality rules

- Trading DTE counts open sessions after trade date through actual expiry. A cycle's last date is retained as a separate control. On an earlier expiry session, a later eligible expiry can contribute to the 1–5 DTE output.
- Only legacy `OPTIDX` / `NIFTY` or UDiFF `FO` / `NSE` / `IDO` / `NIFTY` rows qualify. UDiFF uses `FininstrmActlXpryDt` and traces the listed `XpryDt` separately. The selector verifies the target is the nearest future expiry within the pilot window.
- Within that expiry choose the closest strike with both sides and positive exchange closes. An equal-distance tie takes the lower strike. Missing sides and invalid closes at closer strikes are flagged. Duplicate contract identities invalidate the date. Each selected leg must have positive reported trading volume meeting `minimum_leg_contracts` and nonnegative reported OI. A low-activity ATM pair stays in the audit, excluded from the means. An absent settlement is flagged separately.
- Volume retains the exchange contract count from `CONTRACTS` or `TtlTradgVol`. OI retains the reported `OPEN_INT` or `OpnIntrst` value. The pilot does not aggregate OI or compare activity across lot-size regimes. Option closing price and settlement have separate columns. Missing measurements remain blank.
- Straddle points equal CE close plus PE close. Each percent-of-spot measure equals 100 times the corresponding daily premium divided by that date's index close. The premium ratio divides CE close by PE close. ATM distance is the absolute strike-to-spot difference. Calculations use decimal arithmetic. CSV ratios and means are rounded to at most ten decimal places for display.
- `pilot_source_trace.csv` identifies the call, put and spot records for every selected pair and control. Record numbers are one-based with the header at 1. To reproduce a summary cell, filter valid selected pairs to the matching DTE and compute the named statistic. A configuration SHA-256 and calculator version identify the method used.

Raw inputs and locally generated market-data outputs are excluded from Git. There is no bulk processing command. The five-year stage requires a separate request following review of this pilot.
