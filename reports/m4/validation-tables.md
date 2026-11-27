Run `63f0f06f2ce48ace347ac07aecde98d9` · rule m4-rules-1.0 · history artifact `c11ef7700e4bf38c` · fitted parameters: NONE

| Index · horizon | Sessions | Called / resolved | Engine accuracy (95% CI) | Always-majority (hindsight) | Persistence | p vs majority | Sign of bull/bear calls | p vs 50% |
|---|---|---|---|---|---|---|---|---|
| NIFTY · Next session | 2020-07-23 → 2026-11-20 | 1572 / 1572 | 36.8% (34%–39%) | 41.1% (sideways) | 37.1% | 1.000 | 54.6% (n=746) | 0.007 |
| NIFTY · Next 3–5 sessions | 2020-07-23 → 2026-11-20 | 1568 / 1568 | 36.1% (34%–39%) | 37.1% (sideways) | 33.6% | 0.806 | 53.1% (n=708) | 0.053 |
| BANKNIFTY · Next session | 2023-10-19 → 2026-11-17 | 760 / 761 | 37.8% (34%–41%) | 44.1% (sideways) | 34.0% | 1.000 | 49.7% (n=374) | 0.562 |
| BANKNIFTY · Next 3–5 sessions | 2023-10-19 → 2026-11-17 | 753 / 753 | 35.6% (32%–39%) | 42.2% (sideways) | 34.3% | 1.000 | 48.4% (n=335) | 0.744 |

Non-overlapping 3–5 session windows (every 5th assessment):

| Index | n | Accuracy (95% CI) | p vs majority |
|---|---|---|---|
| NIFTY | 314 | 35.0% (30%–40%) | 0.889 |
| BANKNIFTY | 151 | 37.8% (30%–46%) | 0.958 |

Realized direction base rates and engine call rates:

| Index · horizon | Realized B / S / Be | Called B / S / Be | By conviction (LOW · MODERATE · HIGH) | Full-evidence period |
|---|---|---|---|---|
| NIFTY · Next session | 32.7% / 41.1% / 26.2% | 27.5% / 52.5% / 19.9% | 35.3% (n=416) · 40.6% (n=542) · 34.4% (n=614) | 37.5% (n=1231, from 2021-11-22) |
| NIFTY · Next 3–5 sessions | 37.0% / 37.1% / 25.9% | 28.1% / 54.9% / 17.0% | 35.4% (n=359) · 34.5% (n=475) · 37.5% (n=734) | 34.3% (n=1229, from 2021-11-22) |
| BANKNIFTY · Next session | 29.9% / 44.1% / 26.1% | 26.6% / 50.8% / 22.6% | 36.0% (n=197) · 38.4% (n=245) · 38.4% (n=318) | 37.8% (n=760, from 2023-10-19) |
| BANKNIFTY · Next 3–5 sessions | 30.8% / 42.2% / 27.0% | 24.6% / 55.5% / 19.9% | 33.1% (n=157) · 32.6% (n=236) · 38.6% (n=360) | 35.6% (n=753, from 2023-10-19) |

Volatility:

| Index · horizon | Level accuracy (95% CI) | Level persistence | Level majority | Spearman (level pct vs realized vol) | Trend accuracy (95% CI) | Trend persistence | Trend majority |
|---|---|---|---|---|---|---|---|
| NIFTY · Next session | 45.6% (43%–48%) | 46.4% | 47.0% | 0.34 | 43.8% (41%–46%) | 41.6% | 40.3% |
| NIFTY · Next 3–5 sessions | 53.3% (51%–56%) | 51.7% | 44.8% | 0.43 | 57.0% (54%–59%) | 51.0% | 57.5% |
| BANKNIFTY · Next session | 39.8% (36%–43%) | 42.8% | 47.4% | 0.33 | 40.4% (37%–44%) | 37.9% | 38.6% |
| BANKNIFTY · Next 3–5 sessions | 48.5% (45%–52%) | 52.7% | 40.6% | 0.44 | 56.5% (53%–60%) | 53.1% | 53.7% |

Calibration (NIFTY next session): realized frequency of each class by its evidence-score band

| Score band | Bullish: n · realized | Sideways: n · realized | Bearish: n · realized |
|---|---|---|---|
| 0–20 | 538 · 34.8% | 75 · 38.7% | 755 · 22.0% |
| 20–40 | 529 · 31.0% | 529 · 40.5% | 467 · 28.5% |
| 40–60 | 333 · 31.5% | 775 · 42.4% | 236 · 35.6% |
| 60–80 | 165 · 33.3% | 181 · 38.1% | 110 · 26.4% |
| 80–100 | 7 · 42.9% | 12 · 41.7% | 4 · 0.0% |

In-sample evidence diagnostics (NIFTY next session; NOT used to change any rule):

| Evidence | Directional votes | Sign accuracy | Mean signed outcome (σ) | Strong sideways votes | Realized sideways |
|---|---|---|---|---|---|
| implied_vs_realized | 0 | — | — | 415 | 52.5% |
| last_session | 874 | 55.1% | +0.089 | 358 | 46.7% |
| momentum_5 | 946 | 55.3% | +0.050 | 282 | 41.1% |
| oi_flow | 1151 | 52.3% | +0.052 | 39 | 46.2% |
| pcr_change | 725 | 53.1% | +0.091 | 109 | 37.6% |
| pcr_extreme | 128 | 38.3% | -0.305 | 932 | 42.4% |
| premium_level | 0 | — | — | 366 | 44.3% |
| range_20 | 1074 | 55.5% | +0.055 | 241 | 40.2% |
| realized_vol | 0 | — | — | 724 | 44.3% |
| trend_20 | 958 | 55.0% | +0.040 | 308 | 37.0% |

By year (direction accuracy, NEXT_SESSION / MULTI_SESSION_3_5):

- NIFTY: 2020 38.9% / 38.0% · 2021 32.3% / 44.0% · 2022 38.7% / 31.1% · 2023 40.2% / 35.0% · 2024 35.7% / 28.5% · 2025 34.9% / 34.1% · 2026 37.9% / 44.2%
- BANKNIFTY: 2023 51.0% / 40.8% · 2024 38.6% / 28.5% · 2025 39.4% / 38.6% · 2026 31.9% / 39.3%
