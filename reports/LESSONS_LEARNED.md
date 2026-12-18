# Strategy Research Lessons Learned

> Purpose: Single record of frozen winning strategies, mathematical/economic attribution, rejected strategies (with DSR/PBO-honest reasons), empirical findings, and open verification gaps.
> Last Updated: 2026-12-18
> Companion Specs: `STRATEGY_BENCHMARK_SPEC.md`, `ARCHITECTURE_SPEC.md`
> Evidence Base: `kalman_vs_dual_hv.html` (NDX `1986-03-26 ~ 2026-12-10`, 40.5y, `5 bps` one-way cost, `0.75%` spread, Stationary Block Bootstrap `1,200` paths × `20y`, `L = 126`)

---

## 1. Empirical A/B Snapshot (`Rate-Kelly`, 1986–2026)

| Strategy / Volatility Core | Avg Vol | Daily Jump | Fwd-21d QLIKE (↓) | Hist CAGR | Sharpe | Calmar | MDD | Avg Beta | Trades/yr | Turnover (Hist / MC) | MC CAGR (P5 / P50) | MC Sharpe | MC MDD (P50 / P95) | Status |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **`Dual-HV` (`δ=15%`)** *(Control)* | 25.60% | 44.0 bps | 0.3187 | 16.34% | 0.657 | 0.445 | -36.7% | 1.12× | 9.6 | 208% / 286% | 8.6% / 16.3% | 0.652 | -38.0% / -52.6% | Conservative envelope benchmark |
| **`Dual-HV` (`δ=10%`)** | 25.60% | 44.0 bps | 0.3187 | 16.17% | 0.649 | **0.473** | -34.2% | 1.13× | 14.3 | 243% / — | 8.5% / 16.2% | 0.649 | -37.5% / -51.6% | Full-table highest Calmar |
| **`KF-Smooth↑` (`10d, φ=.98, Q=5e-4, δ=15%`)** | 22.25% | **27.3 bps** | **0.3062** | 18.03% | 0.665 | 0.414 | -43.5% | 1.23× | **9.3** | **160% / 227%** | 8.4% / 18.3% | 0.675 | -43.3% / -60.0% | Smooth / low turnover; needs same-Beta check |
| **`KF-Fast` (`5d, φ=.98, Q=4e-3, δ=15%`)** | 22.34% | 66.5 bps | 0.3369 | **18.53%** | **0.691** | 0.420 | -44.1% | 1.23× | 20.0 | 394% / 456% | **9.3% / 18.8%** | **0.703** | -41.9% / -57.9% | High Sharpe & P5, high turnover & weaker QLIKE |
| **`VXN-Hybrid` (`max(VXN, σ_dual), δ=15%`)** | 26.90% | 69.6 bps | **0.2994** | 15.17% | 0.640 | 0.459 | **-33.0%** | 1.08× | 15.8 | 349% / — | 7.9% / 15.0% | 0.635 | -36.8% / -51.3% | Shallowest `1.6×` MDD; high turnover |
| **`100% NDX (B&H)`** | — | — | — | 13.79% | 0.506 | 0.166 | -82.9% | 1.00× | 0.0 | 0% / 0% | 3.1% / 14.3% | 0.538 | -54.8% / -81.3% | Passive benchmark |

*(Note: Shallowest overall MC MDD P95 in the report is `Lo 防禦 20%/1.2× [Dual-HV]` at `-47.6%`, due to lower `L_max = 1.2x`.)*

---

## 2. Key Empirical Findings & Peer-Review Corrections (2026-12-17)

### 2.1 KF-Smooth↑ vs. Dual-HV: Leverage Effect vs. Timing Skill
* **Exposure-level confound:** `KF-Smooth↑` estimates lower average vol (`22.25%` vs. `25.60%`), raising average effective Beta from `1.12×` to `1.23×` (`+0.11×`). This yields `+1.69pp` CAGR but only `+0.008` Sharpe, while MDD deepens (`-36.7%` → `-43.5%`) and Calmar drops (`0.445` → `0.414`). **Same-Beta matching is required before claiming KF outperforms Dual-HV on risk-timing skill.**
* **Crisis micro-inspection (`Rate-Kelly, δ=15%`):** `KF-Smooth↑` trailed `Dual-HV` in 4 of 5 major crises (and reacted slower to de-leverage):
  * `1987`: `-31.7%` vs. `-20.1%` (`-11.6pp`); MDD `-37.5%` vs. `-26.5%`
  * `2000–2002`: `-43.4%` vs. `-19.4%` (`-24.0pp`); MDD `-43.5%` vs. `-19.6%`
  * `2008`: `-40.6%` vs. `-35.5%` (`-5.2pp`); MDD `-41.8%` vs. `-36.7%`; days to `≤0.75×`: `229d` vs. `10d`
  * `2020`: `-8.6%` vs. `-12.7%` (`+4.1pp`); MDD `-23.8%` vs. `-22.6%`
  * `2022`: `-37.7%` vs. `-34.1%` (`-3.7pp`); MDD `-38.8%` vs. `-34.6%`

### 2.2 KF-Fast Turnover & Forecast-vs-Backtest Divergence
* **Friction math:** At `5 bps` one-way, `KF-Fast` (`394%` hist / `456%` MC turnover) incurs `~0.20%–0.23%/yr` vs. `KF-Smooth↑` (`160%` / `227%`) at `~0.08%–0.11%/yr` — a difference of only `~0.12%/yr`, smaller than the `+0.50%–0.56%/yr` return spread. At `20 bps` stress slippage, the extra `~0.34%–0.35%/yr` drag removes most of the lead.
* **Operational & tax drag:** `20.0–21.0` trades/yr (~once every 2.5 weeks) doubles manual broker + StockerX CSV workload vs. `KF-Smooth↑` (`9.3` trades/yr) and adds unmodeled capital gains tax drag in taxable accounts.
* **QLIKE divergence:** `KF-Fast` achieves the highest Sharpe (`0.691`) and MC P5 (`9.3%`) despite **worse** Forward-21d QLIKE (`0.3369` vs. `KF-Smooth↑` `0.3062` and `Dual-HV` `0.3187`). This flags a timing-luck / overfitting risk that must be checked via estimator tests (`GJR-GARCH`, `HAR-RV`) and sub-period stability.

### 2.3 Corrections to External Critique (Meta Muse)
* **QLIKE & level bias:** Contrary to the claim that QLIKE ignores level bias, QLIKE is a strictly proper variance scoring rule that penalizes under-forecasting more heavily than over-forecasting. The `3.35pp` gap (`22.25%` vs. `25.60%`) reflects `Dual-HV`'s **upward-biased conservative envelope** (`max(21d, 125d)` stays elevated ~6 months after spikes), not necessarily systematic KF under-estimation. Scaling `KF` by `25.60 / 22.25` is a **conservatism-alignment test**, not an unbiased calibration.
* **`VXN-Hybrid` scope & turnover caveat:** Calmar `0.459` is highest within the `δ=15%` subset, **not** the full table (`Dual-HV δ=10%` is `0.473`). Its `349%` turnover (`15.8` trades/yr) is >2× `KF-Smooth↑`, so slippage/friction robustness must be tested before promoting it.
* **Separate `KF-Smooth↑` from `KF-Fast`:** `KF-Smooth↑` trades crisis speed for low turnover (`160%`); `KF-Fast` trades high turnover (`394%`) for sharper turns and higher MC P5 (`9.3%`). They cannot be evaluated as a single uniform behavior.

---

## 3. Attribution Breakdown (Core Framework)

### 3.1 Mathematical Attribution
* **Continuous Kelly with Financing Cost (`Rate-Kelly`):**
  $$g(f) \approx r_f + f(\mu - r_f - s) - \frac{1}{2} f^2 \sigma^2, \quad f^* = \frac{\mu - r_f - s}{\sigma^2}$$
  Variance drag grows with $\sigma^2$ while excess return scales linearly with $f$. Reducing leverage when $\sigma$ or $r_f$ rises directly mitigates compounding drag.
* **Half-Kelly & Cap (`0.5 f*`, `L_max = 1.6x`):** Protects against estimation error in $\mu$ and $\sigma$ and prevents over-betting.

### 3.2 Economic Assumptions (Invalidation Conditions)
* **Volatility Clustering:** Past volatility predicts near-term volatility; if returns revert toward i.i.d., dynamic scaling loses its edge.
* **High-Vol Risk-Adjusted Deterioration:** Variance ($\sigma^2$) spikes faster than short-term expected return during systemic selloffs, justifying de-leveraging.
* **No Directional Forecasting:** Exposure is priced from observable risk ($\sigma$) and funding cost ($r_f$).

### 3.3 Open Verification Gaps (Required Before Final Freeze — Phase 1–2)
* [ ] **Same-Beta & Conservatism Alignment:** Match `KF-Smooth↑` and `KF-Fast` average effective Beta to `Dual-HV` (`1.12×`) via safety multiplier (or `max(KF, σ_slow)` / `μ` adjustment) and re-compare CAGR, MDD, Calmar, and crisis drawdowns.
* [ ] **MC Paired Win-Rate:** Report paired path win-rates across all `1,200` Bootstrap paths (not just marginal quantiles).
* [ ] **`10–20 bps` Slippage Stress Test:** Test net advantage decay for high-turnover candidates (`KF-Fast` `394%`, `VXN-Hybrid` `349%`).
* [ ] **Smoothed `VXN-Hybrid` Variant:** Test EMA-smoothed `VXN` inside `max(VXN_ema, σ_dual)` or wider `δ` to cut `349%` turnover while preserving MDD protection (`-33.0%`).
* [ ] **Sensitivity to `mu` / Spread & `GJR-GARCH` / `HAR-RV` Face-off:** Stress-test conservative `mu` (`10%–12%`) and benchmark against standard econometric volatility models.
* [ ] **Path-Consistent Execution Check:** Verify filter state, swap spread, and trading slippage update strictly inside each Bootstrap path without cross-block or look-ahead leakage.

### 3.4 Deferred Follow-up Items (Post-Freeze — Phase 3–4, Non-Blocking for Phase 1)
* [ ] **Cross-Market Zero-Tuning Sanity Check (`^GSPC` / `VT`):** Apply the frozen `NDX` formula and hyperparameters unchanged to `S&P 500` (`^GSPC`) and optionally broader equity indices (e.g., `VT` or long-history non-US indices) **without re-tuning**.
  * **Pass Criteria:** Directional consistency only — confirm left-tail improvement (higher P5 / shallower MDD relative to same-market Buy & Hold and same-Beta benchmark), not identical CAGR.
  * **Purpose:** Rule out `NDX`-specific path luck / overfitting (e.g., whether `KF-Fast` Sharpe lead persists outside tech-heavy V-shaped rebounds) and observe behavior under lower-growth or sideways regimes.

---

## 4. Rejected & Excluded Strategies Log

| Strategy | Stage / Decision | Primary Rejection Reason | Key Metrics vs. Baseline | Re-evaluation Condition |
| :--- | :--- | :--- | :--- | :--- |
| **H-Model (黃正傳)** | Pre-screen excluded (not counted in P1) | Core signals (volume-price sequence & TX basis) depend heavily on Taiwan futures microstructure and rules are non-public; forcing NDX proxies risks overfitting and DSR penalty. Leverage-without-stop-loss principle is already covered by half-Kelly + `L_max`. | N/A (author self-reported; no independent OOS replication) | Only if clean, independent ES basis data is acquired and pre-registered before testing. |
| **Proportional Spider-Web (`δ = 5%`)** | Appendix Control Benchmark (`O3`, excluded from P1 championship) | Contrarian averaging-down exposure conflicts with trend-following volatility hedging; lacks fundamental stop-loss and thickens left-tail risk in sustained drawdowns. | Pending Experiment 1 appendix run (beta-matched, `L_max = 1.6x`, `5 bps` one-way cost) | Keep as permanent educational/control contrast. |
| *`[Future Entry Template]`* | *`Phase X — Rejected / Dropped`* | *`Specific gate failed (DSR / PBO / OOS / cost / GAS complexity)`* | *`P5 / Median CAGR / Sharpe / MDD / DSR`* | *`Exact condition required to revisit`* |

---

## 5. Operational & Architectural Decisions (Summary)
* **Portfolio Sync:** Option B — StockerX unencrypted CSV export → Google Drive (`StockerX_Imports/`) → GAS `syncPortfolioFromDrive_()` parser.
* **Secrets & Config:** Tokens strictly isolated in GAS `Script Properties`; parameters and holdings externalized to Google Sheets (`Config`, `Portfolio`, `State`).
* **Deployment Boundary:** GitHub remains public research/data/PWA; GAS remains private personal execution/alerts/read-only Widget JSON (`doGet()`).
