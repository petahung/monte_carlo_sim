# Strategy Research Lessons Learned

> Purpose: Single record of frozen winning strategies, mathematical/economic attribution, rejected strategies (with DSR/PBO-honest reasons), empirical findings, and open verification gaps.
> Last Updated: 2026-12-22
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

### 1.1 Frozen Benchmark Top 5 (Evaluation Baseline — Approved 2026-12-19; Same-Beta Reference)
> **Live Production Governance Override (2026-12-21):** Per `STRATEGY_BENCHMARK_SPEC.md` §1 (Item 2) and §4 below, the ex-post `×1.113` Same-Beta multiplier is **evaluation-only** and has been **removed from live production** (`index.html` & `gas/BetaMonitor.gs`), which run strictly ex-ante unadjusted **`KF-Smooth↑ (1.0×, k=0.50)`**. The table below preserves the original Phase 1–2 Same-Beta (`1.12×`) evaluation benchmark for historical attribution.
> Unified Protocol: `1986-09-25 ~ 2026-12-16` (`40.2y`), `t-1` signals, `5 bps` one-way cost, `0.75%` borrow spread, `δ=15%`, `1,000` paired `20y` MC paths (`L=126d`). Structure: **3 Rate-Aware + 2 Rate-Static (fixed `c` / fixed `σ_tgt`)**; **3 quadratic (`1/σ²`, KF-paired) + 2 linear (`1/σ`, Dual-HV-paired)**.

| Rank | Strategy [Vol Core] | Formula / Frozen Params | Hist Mul / CAGR | Sharpe / Calmar | Hist MDD (`01–26`) | Avg Beta / TO% | MC P5 / P50 CAGR | MC MDD P50 / P95 |
| :---: | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **#1** | **`S2b-β` Rate-Kelly 同β** [`KF-Smooth↑×1.113`] *(Live: `1.0×` raw)* | `μ=16%, k=0.50, s=0.75%, L=1.6×` | **617.2× / 17.45%** | **0.694 / 0.487** | **-35.8%** (`-35.1%`) | `1.12×` / `187%` | **9.3% / 17.8%** | `-38.0% / -53.2%` |
| **#2** | **`S2a` Rate-Kelly 原版** [`Dual-HV`] | `μ=16%, k=0.50, s=0.75%, L=1.6×` | `489.9× / 16.77%` | `0.677 / 0.456` | `-36.7%` (`-36.7%`) | `1.12×` / `206%` | `9.2% / 17.0%` | `-37.5% / -53.7%` |
| **#3** | **`S2m` Moreira-Muir 1/σ²** [`KF-Smooth↑×1.113`] *(Live: `1.0×` raw)* | `c=0.055, L=1.6×` *(fixed `c` ≡ implicit `k(μ−r_f)`, no dynamic `r_f`)* | `369.2× / 15.94%` | `0.657 / 0.435` | `-36.7%` (**`-32.0%`**) | `1.08×` / `221%` | `8.5% / 16.6%` | `-37.5% / -53.6%` |
| **#4** | **`S4` Rate-Lo 防禦版** [`SR=0.65, Dual-HV`] | `μ=16%, SR=0.65, s=0.75%, L=1.6×` | `197.9× / 14.15%` | `0.658 / 0.371` | `-38.1%` (**`-31.2%`**) | `0.89×` / `110%` | `7.8% / 14.4%` | **`-31.8% / -46.8%`** |
| **#5** | **`S3a` Lo 防禦版** [`20%/1.2×, Dual-HV`] | `σ_tgt=20%, L=1.2×` *(no `μ`, no `r_f`)* | `197.7× / 14.15%` | `0.662 / 0.356` | `-39.8%` (`-31.9%`) | `0.87×` / **`86%`** | `7.6% / 14.4%` | `-33.2% / -47.9%` |

*(Historical §1.1 Python benchmark spec: `obs_window=10d`, `φ=0.98`, `Q_base=0.0005`, `Q_crisis_mult=25×`, upward-only `e > 2√S` trigger, χ² log-std bias `-0.0566037` / `R=0.0587503`, causal expanding `x_bar` after 60d initialized at `ln(0.22)`, output `1.113 × exp(x_hat + 0.5·P)`. Live `index.html` / `gas/BetaMonitor.gs` run unadjusted `1.0×` with fixed `x_bar = ln(0.22)` and `BIAS_10 = -0.0576032`; note `R_10` in live JS is currently `0.1243626` (`0.5·ψ₁(4.5)`) vs exact `0.0621813` (`0.25·ψ₁(4.5)`) — tracked for Phase 4 parity alignment in §5.2.)*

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

### 3.3 Open Verification Gaps (Completed — Phase 1–2, 2026-12-18)
> Evidence Base: `ndx_strategy_report.html` (`1986-09-25 ~ 2026-12-16`, `40.2y`, `5–20 bps` one-way cost, `0.75%`/`1.50%` spread, `1,000` paired Stationary Block Bootstrap paths × `20y`, `L = 126`, plus `300`-path strict in-path filter audit).

* [x] **Same-Beta & Conservatism Alignment (`Avg Beta = 1.12×`):**
  * **`KF-Smooth↑ 同β (×1.113)` dominates `Dual-HV (δ=15%)` on all metrics simultaneously:** Hist CAGR `17.45%` vs `16.77%` (`+0.68pp`), Sharpe `0.694` vs `0.677`, **full-table highest Calmar `0.487`** vs `0.456`, shallower MDD `-35.8%` vs `-36.7%`, lower turnover `187%` vs `206%` (`2001–26`: `15.88%` / Sh `0.676` / MDD `-35.1%` vs `14.46%` / Sh `0.631` / `-36.7%`).
  * **`KF-Fast 同β (×1.113)` loses its edge once Beta-matched:** CAGR `16.71%` (`-0.06pp`), Sharpe `0.672`, MDD `-37.4%`, turnover `463%` (`23.5` trades/yr) — proving its unadjusted lead was leverage + timing-luck.
  * **Zero-parameter envelope `max(KF-Smooth↑, HV125)` underperforms:** CAGR `16.38%`, Sharpe `0.642`, MDD `-38.2%` (double-slow lag).
* [x] **MC Paired Win-Rate (`1,000` identical paths vs `Dual-HV δ=15%`):**
  * `KF-Smooth↑ 同β (×1.113)` wins **72.1%** CAGR (`Δ+0.74%`), **67.7%** Sharpe (`Δ+0.022`), **54.0%** shallower MDD (`Δ-0.3%`).
  * `KF-Fast 同β` wins `59.2%` CAGR / `58.1%` Sharpe / `55.0%` MDD at 2.5× turnover.
  * `VXN-EMA5-Hybrid` wins only `2.0%` CAGR / `23.8%` Sharpe, but `69.3%` shallower MDD (`Δ-0.8%`).
* [x] **`5–20 bps` Slippage Stress Test:**
  * At `20 bps` one-way: `KF-Smooth↑ 同β` retains `17.12%` CAGR / `0.682` Sharpe (decay `-0.33pp`), beating `Dual-HV` (`16.41%` / `0.663`) by `+0.71pp` CAGR.
  * High-turnover candidates decay sharply: `KF-Fast` `-0.70pp` (`KF-Fast 同β` `-0.81pp` → Sh `0.640` < `Dual-HV`), `VXN-Hybrid` `-0.60pp`, `GJR-GARCH` `-1.19pp` (Sh `0.626`).
* [x] **Smoothed `VXN-Hybrid` Variant (`EMA-5` / `EMA-10` / `δ=20%`):**
  * `VXN-EMA5-Hybrid` cuts turnover from `349%` → `224%` (`2001–26`: `416%` → `221%`, trades `18.8` → `11.5`/yr) while retaining shallow MDD (`-34.1%` vs `-33.0%`), but still trails `Dual-HV` on CAGR (`-1.09pp`) and Sharpe (`-0.018`). Classified as defensive MDD-reducer only.
* [x] **Sensitivity to `mu` (`10%–16%`) / Spread (`1.50%`) & `GJR-GARCH` / `HAR-RV` Face-off:**
  * `KF-Smooth↑ 同β` beats `Dual-HV` across all `μ ∈ {10%, 12%, 14%, 16%}` (e.g., `μ=10%`: `12.63%`/Sh `0.679` vs `11.93%`/Sh `0.631`; `μ=12%`: `14.55%`/Sh `0.694` vs `13.86%`/Sh `0.650`) and at `1.50%` borrow spread (`17.06%` vs `16.58%`).
  * `GJR-GARCH(1,1)` achieves the **best Forward-21d QLIKE (`0.2854` full / `0.2646` `2001–26`)**, but its `98.8 bps` daily jump explodes turnover to `680%` (`32` trades/yr) and deepens MDD to `-49.3%` (`-44.4%` Same-Beta) — confirming **best QLIKE ≠ best tradable control signal**. `HAR-RV` suffers deep MDD (`-58.0%` raw / `-52.2%` Same-Beta) and weak QLIKE (`0.3620`).
* [x] **Path-Consistent Execution Check (`300` paired paths, `252d` in-path warmup + `20y`):**
  * Recomputing `Dual-HV` / `KF-Smooth↑` / `KF-Fast` strictly inside each synthetic path shifts median Sharpe symmetrically by `-0.019` to `-0.024` across all three (`Dual-HV` `0.667→0.645`, `KF-Smooth↑` `0.679→0.650`, `KF-Fast` `0.709→0.685`) with **zero ranking reversal**, confirming block-stitch boundaries do not distort estimator comparisons.

### 3.4 Deferred Follow-up Items (Completed — Phase 3–4, 2026-12-19)
* [x] **Cross-Market Zero-Tuning Sanity Check (10 Broad Indices, Deduplicated Clean Data):**
  > Evidence Base: `ndx_strategy_report.html` Tab 4 (`scripts/run_cross_market_check.py`, **strictly OOS after first 6 trading years `1,512d`**; frozen `k=0.50`, `s=0.75%`, `δ=15%`, `L_max=1.6×`, `KF-Smooth↑×1.113`, `5 bps` cost, `500` paired `10Y` OOS MC paths, `L=126d`). Replaced unavailable `000300.SS` with `000001.SS` (SSE Composite) and short `^STOXX50E` with `^FTSE` (1984~) + `^FCHI` (1990~).
  * **Estimator Generalization (`KF-Smooth↑ ×1.113` vs `Dual-HV`):** `KF-Smooth↑ ×1.113` beats `Dual-HV` on MC paired Sharpe in **8 / 10 global markets** (`S&P 500 TR 66.4%`, `VT 57.6%`, `TAIEX TR 85.0%`, `0050.TW 89.6%`, `Nikkei 225 85.4%`, `Hang Seng 62.0%`, `SSE Composite 84.2%`, `CAC 40 72.6%`; trails only `DAX TR 20.0%` and `FTSE 100 42.8%`).
  * **Highlight Secular-Bear / Emerging-Market Tests:** `Nikkei 225` (`54.4y` OOS, `μ_6y=11.0%`) beats `1× B&H` on all metrics (`CAGR 7.1%` vs `6.2%`, `Sh 0.24` vs `0.18`, `MDD -59.7%` vs `-81.9%`); `SSE Composite` (`22.3y` OOS, `μ_6y=5.0%`) cuts MDD `-28.1%` vs `-72.0%` at higher Sharpe (`0.24` vs `0.23`); `S&P 500 TR` (`32.9y` OOS, `μ_6y=14.2%`) beats `1× B&H` (`12.0%` vs `10.7%`, `Sh 0.56` vs `0.51`, `MDD -52.6%` vs `-55.3%`).
* [x] **Causal $\mu$-Estimation A/B Diagnostic Screen (`scripts/run_mu_ab_experiment.py`, 11 Markets = NDX + 10 Global Indices, Single-Path `5 bps` OOS post-6Y, `KF-Smooth↑ ×1.113`):**
  * **Pure rolling $\mu_t$ underperforms on single-path diagnostic across all 11 markets (consistent with Merton's Blur + pro-cyclical chasing):** Equal-weighted 11-market average `Sharpe / MDD / Avg β / Avg TO`:
    * `Roll 5Y`: **`0.209` / `-56.6%` / `β 0.87×` / `TO 247%`** (worst Sharpe & highest turnover; NDX degrades to `0.58 / -71%`; negative Sharpe on SSE `-0.11`, FTSE `-0.15`, CAC `-0.25`)
    * `Roll 10Y`: `0.302` / `-50.5%` / `β 0.91×` / `TO 210%` (NDX `0.60 / -65%`)
    * `Expanding`: `0.335` / `-50.9%` / `β 1.01×` / `TO 201%` (NDX `0.68 / -56%`)
    * `Bayesian Shrinkage (→ rf+6%, T₀=10Y)`: **`0.357` / `-44.8%` / `β 0.95×` / `TO 219%`** (shallowest average MDD of all $\mu$ methods; NDX `0.69 / -41%`, immune to negative-window lockouts)
    * `First-6Y Static`: `0.361` / `-45.2%` / `β 0.99×` / `TO 162%` (lowest turnover among Rate-Kelly variants)
    * `Fixed 16%` *(hindsight-anchored reference on NDX, not strictly OOS)*: `0.372` / `-58.4%` / `β 1.29×` / `TO 177%` (strongest on NDX `0.73 / -36%`, but elevates average Beta to `1.29×` and over-leverages stagnant price indices)
    * `Lo 20%/1.2×` *($\mu$-free defensive control; note different estimator `Dual-HV` & lower cap `L_max=1.2×`)*: **`0.399` / `-47.4%` / `β 0.95×` / `TO 80%`** (highest cross-market Sharpe at less than half the turnover)
  * **Actionable Design Rule & Open Scope:** Deprioritize rolling 5Y/10Y `μ_t` based on this single-path `5 bps` diagnostic (full MC + `20 bps` stress only required if rolling `μ_t` is ever reconsidered); keep fixed `μ=16%` for NDX production Rate-Kelly, and prefer `μ`-free `Lo 20%/1.2×`, fixed-`c` `Moreira-Muir (KF)`, or Bayesian shrinkage (`→ rf + 6%`) for multi-market deployment.

### 3.5 Pre-Registered Research Backlog (2026-12-22)
* [ ] **Track A — Full-Strategy Parameter Sensitivity & Misspecification Stress Test (4-Batch Plan, Pending Execution):**
  > Scope: All Top 5 (with unadjusted ex-ante `KF raw, k=0.50`), Phase 1–2 dynamic candidates (`Lo 28%/1.6×`, `MA200×Lo`, `KF-Fast`, `VXN-EMA5`), and traditional controls (`100% B&H`, `Beta Drift`, `433`). Run via local batched script (`--batch 1|2|3|4`); exact parameter grids, pass standards, and secular-bear regimes are defined in [`STRATEGY_BENCHMARK_SPEC.md` §3.2](../STRATEGY_BENCHMARK_SPEC.md#32-mandatory-robustness--misspecification-stress-tests).
  * **Batches 1–3:** Core parameter plateau sweeps, trigger/deadband whipsaw cost curves (`5–20 bps`), and estimator/filter internal stability.
  * **Batch 4:** Severe misspecification stress across secular-bear/lost-decade regimes and formal Top 5 ranking re-audit (specifically unadjusted `KF raw k=0.50` vs. `Dual-HV`).
* [x] **Track B — Multi-Observation State-Space Kalman Filter `KF-Multi` (`HV10 + VXN + IRX`) — Completed & Rejected (2026-12-22):**
  * **Evidence Base:** `scripts/run_kf_multi_verify.js` (strictly `t-1`, exact `R_10 = 0.25·ψ₁(4.5) = 0.06218128`, Joseph-form covariance update, `k=0.50`, `μ=16%`, `s=0.75%`, `δ=15%`, `L_max=1.6×`, `5–20 bps`, `1,000` paired `20y` MC paths `L=126d` at `5bp` & `20bp` + **200-path strict in-path filter recomputation check** with `252d` warmup; full 3D `2001-01-24 ~ 2026-12-21` & full history `1986-09-25 ~ 2026-12-21` with pre-2001 2D fallback).
  * **Result (Best QLIKE ≠ Best Control Signal):** Achieved repo-best Forward-21d QLIKE (`0.2728` on `2001–26` vs. `VXN-EMA5-Hybrid` `0.3030`, `1D KF raw` `0.3149`, `Dual-HV` `0.3295`) and lowest turnover (`151%`), yet failed Phase 2 & Paired MC gates decisively on `2001–26`: `5bp`/`20bp` CAGR `15.18%`/`14.92%` (Sh `0.631`/`0.621`, MDD `-41.0%`) vs. `1D KF raw` `16.77%`/`16.41%` (Sh `0.686`/`0.674`, MDD `-43.5%`), `Dual-HV` `14.84%`/`14.49%` (Sh `0.650`/`0.637`, MDD `-34.6%`), `VXN-EMA5-Hybrid` `12.88%`/`12.48%` (Sh `0.603`/`0.586`, MDD `-33.8%`). Paired MC win-rates (CAGR/Sh/MDD) at `5bp` (`20bp`): **`1.5/2.4/21.7%`** (`2.3/3.5/22.4%`) vs. `1D KF raw`; Same-Beta (`1.17×`) strictly vs. `1D KF 同β`: `14.32%`/`13.98%` (Sh `0.641`/`0.627`, MDD `-35.5%`) vs. `15.81%`/`15.35%` (Sh `0.692`/`0.674`, MDD `-33.4%`), paired C/S/M win-rates **`2.7/6.2/17.2%`** (`4.0/8.5/18.0%` at `20bp`). Strict 200-path in-path recomputation confirmed zero ranking reversal (`KF-Multi A` Med CAGR `15.61%` / Sh `0.638` vs. `1D KF raw` `16.45%` / Sh `0.659`; C/S/M win-rate `16.5/21.0/44.5%`). Variant B (`IRX` 21d `+50 bps` shock coupling) produced identical results. **Not promoted to `index.html` or `gas/BetaMonitor.gs`** (see §4).

---

## 4. Rejected & Excluded Strategies Log

| Strategy | Stage / Decision | Primary Rejection Reason | Key Metrics vs. Baseline | Re-evaluation Condition |
| :--- | :--- | :--- | :--- | :--- |
| **H-Model (黃正傳)** | Pre-screen excluded (not counted in P1) | Core signals (volume-price sequence & TX basis) depend heavily on Taiwan futures microstructure and rules are non-public; forcing NDX proxies risks overfitting and DSR penalty. Leverage-without-stop-loss principle is already covered by half-Kelly + `L_max`. | N/A (author self-reported; no independent OOS replication) | Only if clean, independent ES basis data is acquired and pre-registered before testing. |
| **Proportional Spider-Web (`δ = 5%`)** | Appendix Control Benchmark (`O3`, excluded from P1 championship) | Contrarian averaging-down exposure conflicts with trend-following volatility hedging; lacks fundamental stop-loss and thickens left-tail risk in sustained drawdowns. | Pending Experiment 1 appendix run (beta-matched, `L_max = 1.6x`, `5 bps` one-way cost) | Keep as permanent educational/control contrast. |
| **`KF-Fast` (`5d, Q=4e-3`)** | Phase 1–2 — Downgraded / Rejected as primary core | Fails Same-Beta matching and `20 bps` slippage stress test; weaker QLIKE (`0.3261` on `1986-09-25~2026-12-16`) + `392%–463%` turnover (`20–23.5` trades/yr) indicates timing-luck and excessive operational/tax friction. | Same-Beta (`1986-09-25~2026-12-16`): `16.71%` CAGR / Sh `0.672` / MDD `-37.4%` (`20bp`: Sh `0.640` vs `Dual-HV` `0.663`) | Only if fully automated zero-commission execution with intraday vol proxy (GK) improves QLIKE below `0.295`. |
| **`GJR-GARCH(1,1)` & `HAR-RV`** | Phase 1–2 — Rejected as trading signal (kept as econometric benchmarks) | `GJR-GARCH` has best QLIKE (`0.2854`) but `98.8 bps` daily jump triggers `680%` turnover (`32` trades/yr) and `-49.3%` MDD; `HAR-RV` has `-58.0%` MDD (`-52.2%` Same-Beta). | `GJR` `20bp`: Sh `0.626`, MDD `-49.3%`; `HAR`: Sh `0.656`, MDD `-58.0%` | Only if post-smoothed with a low-pass filter that keeps turnover `<200%` without lagging crises. |
| **Downside Semivariance (`S6a`) & `^SKEW>140` (`S6b`)** | Phase 1–2 — Rejected | `S6a` underperforms symmetric counterparts on Sharpe and deepens MDD; `S6b` adds `+30–55pp` turnover for negligible Sharpe (`+0.01`) and zero historical MDD reduction (`-43.5%`/`-36.7%`). | `S6a Down-KF`: Sh `0.655` / MDD `-53.0%`; `S6b KF+SKEW`: `18.55%` / MDD `-43.5%` / TO `209%` | Re-test only if real-time NDX options skew (not S&P `^SKEW`) becomes available. |
| **`max(KF-Smooth↑, HV125)` Envelope** | Phase 1–2 — Rejected | Double-slow structure lags both crisis exits and recoveries; loses on CAGR, Sharpe, and MDD vs `Dual-HV`. | `16.38%` CAGR / Sh `0.642` / MDD `-38.2%` (MC Sh win-rate `18.6%` vs `Dual-HV`) | Not recommended; use ex-ante unadjusted `KF-Smooth↑` (`1.0×, k=0.50`) per §1.1 & §4 governance override instead. |
| **Global Multi-Factor Static `1.6×`** *(30% `0050` + 52.5% `VT` + 17.5% Avantis 5-ETF; external ref)* | External Control (2026-12-20, Meta Muse) — Rejected; frozen §1.1 unchanged | (1) No dynamic de-leveraging yields unacceptable crisis left-tail (`-74.6%` median / `-92.4%` P5 MDD in 20y proxy pool, even assuming daily re-levering & zero margin calls). (2) 5-ETF factor tilt adds minimal marginal CAGR (`+0.8pp` 5y / `+0.1pp` 20y) for high maintenance overhead. (3) Look-through at `1.6×` hides heavy single-name/country concentration (~`29.7%` NAV TSMC, ~`51.7%` NAV Taiwan); 5y outperformance is Taiwan/AI regime-dependent (`Ex-TW` drops `-5.0pp` in 5y but slightly leads `+0.1pp` in 20y). | **Track A** *(actual ETFs, `2021-10~2026-12`, 5y)*: `17.3%` CAGR (P5 `-5.2%`), Sh `0.59`, MDD `-42.3%` (P5 `-62.0%`) vs scaled `Dual-HV` RK (`12.1%`, `-47.7%`; win `66%`/`78%`); `Ex-Factor` `16.5%`, `Ex-TW` `12.3%`. **Track B** *(proxy, `2007-08~2026-12`, 20y)*: `8.9%` CAGR (P5 `-4.7%`), Sh `0.39`, MDD `-74.6%` (P5 `-92.4%`) vs scaled `Dual-HV` RK (`22.0%`, `-49.8%`; win `1%`/`2%`); `Ex-Factor` `8.8%`, `Ex-TW` `9.0%`. | Do not adopt static `1.6×` or 5-ETF factor tilt. If revisiting global diversification + dynamic sizing, test repo-frozen `μ`-free cores (`S2m` / `S3a`, §1.1 & §3.4) on `VT` (or `VT+0050`) vs static `1.0×–1.12×` Beta (not `L_max=3.0×`), with `5–20 bps` stress, margin-call rules, and look-through concentration audit. |
| **`×1.113` Same-Beta Production Multiplier** | Post-Phase 4 Governance (2026-12-21) — Removed from live production; retained as evaluation-only diagnostic | `1.113` was solved ex-post on the full 40y NDX sample to match `Dual-HV` average Beta (`1.12×`). Applying an ex-post fitted scalar directly in live trading (or rounding `0.50 / 1.113² ≈ 0.40` into `k`) introduces in-sample calibration leakage. Phase 1–2 estimator ranking remains valid, while live `gas/BetaMonitor.gs` and `index.html` now run strictly ex-ante unadjusted `KF-Smooth↑` (`1.0×`, `k=0.50`). | `KF raw (k=0.50)` (`1986-09-25~2026-12-21`, `5 bps`): `18.69%` CAGR / Sh `0.700` / Cal `0.424` / MDD `-44.1%` / Avg β `1.20×` / TO `167%` vs `KF×1.113` (`17.44%` / Sh `0.701` / Cal `0.487` / MDD `-35.8%` / Avg β `1.12×`). | Only reintroduce a safety scalar if estimated strictly causally (expanding `t-1` ratio) or chosen ex-ante purely from investor risk budget without referencing full-sample Beta matching. |
| **`KF-Multi` (3D `HV10 + VXN + IRX`, Variants A/B)** | Track B Step 1 (2026-12-22) — Rejected; not promoted | Despite repo-best Forward-21d QLIKE (`0.2728`, exact `R_10=0.06218`), fast `VXN` compression on bear-market rallies + online VRP state ($b_t$) absorbing sustained `VXN` elevation causes premature re-leveraging into secondary selloffs, degrading both raw and Same-Beta trading performance (confirmed by 200-path strict in-path recomputation). Confirms best QLIKE ≠ best tradable control signal. | `2001–26` (`5bp`/`20bp`): `15.18%`/`14.92%` CAGR, Sh `0.631`/`0.621`, Cal `0.370`, MDD `-41.0%`, TO `151%` (MC P5 `7.1%`/`6.9%`, paired C/S/M win-rate **`1.5/2.4/21.7%`** [`20bp`: `2.3/3.5/22.4%`] vs `1D KF raw` `16.77%`/`16.41%` Sh `0.686`/`0.674`; `59.8/37.4/2.8%` [`20bp`: `61.8/40.5/2.9%`] vs `Dual-HV` `14.84%`/`14.49%` Sh `0.650`/`0.637`; vs `VXN-EMA5-Hybrid` `12.88%`/`12.48%` Sh `0.603`/`0.586`); Same-Beta (`1.17×`): `14.32%`/`13.98%` Sh `0.641`/`0.627` MDD `-35.5%` vs `1D KF 同β` `15.81%`/`15.35%` Sh `0.692`/`0.674` MDD `-33.4%` (paired C/S/M **`2.7/6.2/17.2%`**, `20bp` `4.0/8.5/18.0%`). `1986-09-25~2026-12-21` (`5bp`/`20bp`): raw `17.72%`/`17.36%` Sh `0.674`/`0.661` MDD `-41.0%` vs `1D KF raw` `18.84%`/`18.41%` Sh `0.713`/`0.698` MDD `-43.5%` (C/S/M `5.1/6.5/30.5%`, `20bp` `6.3/7.9/29.8%`); Same-Beta (`1.11×`): `16.20%`/`15.77%` Sh `0.662`/`0.645` MDD `-36.8%` vs `1D KF 同β` `17.27%`/`16.78%` Sh `0.697`/`0.678` MDD `-37.3%` (C/S/M `7.8/12.3/35.7%`, `20bp` `8.5/13.7/35.7%`; Variant B matches Variant A across all `5bp/20bp` cells). Strict 200-path in-path check (`2001+`, 3D `VXN` coverage asserted): `15.61%` / Sh `0.638` vs `1D KF raw` `16.45%` / Sh `0.659` (C/S/M `16.5/21.0/44.5%`; higher than stitched `1.5/2.4/21.7%` due to `126d` block-boundary state re-adaptation, `252d` warmup reset, and 200-path sampling variance, still decisively `< 50%`). | Only revisit if `VXN` is restricted strictly to an asymmetric upward-only tail brake (never allowed to pull $\hat{\sigma}$ below realized `HV10` during post-crash bounces) and passes Same-Beta + in-path MC paired win-rate `> 55%` vs `1D KF raw` & `1D KF 同β`. |
| *`[Future Entry Template]`* | *`Phase X — Rejected / Dropped`* | *`Specific gate failed (DSR / PBO / OOS / cost / GAS complexity)`* | *`P5 / Median CAGR / Sharpe / MDD / DSR`* | *`Exact condition required to revisit`* |

*(Note on `Global Multi-Factor Static 1.6×` external reference: Audited from primary report only—`1,000` paired Stationary Block Bootstrap paths, `L=126d`, `5 bps` cost, `0.75%` spread; unattached supplement claims—Track C, Basket+RK, RK `20 bps`, fixed-debt loan—and outdated remarks claiming `KF` vs `Dual-HV` is unresolved are omitted per §1.1 & §3.3. Control arm scaled legacy `Dual-HV` up to `L_max=3.0×` with `386%–591%` turnover, and Track B excludes the `2000–2002` NDX crash, so cross-strategy CAGR gaps are regime-bound; main reusable takeaways are the negative static-tail conclusion and look-through concentration screening.)*

---

## 5. Operational & Architectural Decisions
> Canonical system architecture, `Script Properties` contracts, StockerX Drive sync rules, and `doGet()` schema live in [`ARCHITECTURE_SPEC.md`](../ARCHITECTURE_SPEC.md) and [`gas/README.md`](../gas/README.md) (not duplicated here per Docs-as-Code).

### 5.1 GAS & CI/CD Operational Security Lessons (2026-12-21)
* **Never log GAS `Script Properties` via `Logger.log` / `console.log`:** Apps Script's built-in Executions log has **no manual delete button** (short-term retention until Google auto-purges; up to 30d in Cloud Logging if a standard GCP project is attached). Migrate properties via the GAS UI or a short-lived private file permanently deleted immediately; if any secret (e.g., `LineAccessToken`) is ever printed to Executions logs, reissue/rotate it immediately and clear local clipboard (`Set-Clipboard -Value $null` + `Win + V` history).
* **`clasp@2.4.2` OAuth & silent-failure traps:**
  * Google's granular OAuth consent screen leaves scope checkboxes unchecked by default during `clasp login` — **Select all** (specifically Apps Script project edit scope) must be checked, otherwise `clasp push` fails with `GaxiosError: Insufficient Permission`.
  * `clasp@2.4.2 push --force` exits `0` even on `Push failed / GaxiosError`; `.github/workflows/deploy_gas.yml` must assert zero error signatures **and** a matching `Pushed [1-9][0-9]* files?` line to prevent false-green CI runs.
  * After copying `~/.clasprc.json` into GitHub Secret `CLASPRC_JSON`, permanently delete the local file (`Remove-Item -Force`) and clear clipboard — do **not** run `clasp logout` (avoids risking server-side OAuth token revocation).
* **Public-repo PR boundary:** `.github/workflows/reject_external_prs.yml` (`pull_request_target`) was removed after GitHub blocked `pull_request_target` on public repos by default (`startup_failure` on every PR). Repository merge permissions and `main`-only secret access in `deploy_gas.yml` remain the primary boundary.

### 5.2 Filter Constant & Paired-Benchmark Verification Guardrails (2026-12-22)
* **Log-Std Observation Variance (`R_W`) & Pending Phase 4 Parity PR:** For `W`-day sample log-std $\ln(\text{HV}_W) = \frac{1}{2}\ln(\hat{\sigma}^2)$, exact $\chi^2$ observation variance is $\frac{1}{4}\psi_1(\frac{W-1}{2})$ (`0.06218128` for `W=10`), **not** $\frac{1}{2}\psi_1(\frac{W-1}{2})$ (`0.12436255`). Dedicated follow-up **Phase 4 Parity PR** tracked to: (1) reconcile historical Python benchmark constants (`-0.0566037 / 0.0587503` in §1.1) vs. exact $\chi^2(9)$ (`-0.0576032 / 0.0621813`), and (2) evaluate aligning live `index.html` and `gas/BetaMonitor.gs` (`R_10 = 0.12436255` → `0.06218128`) on live signals, turnover, and Top 5 ranking before changing production.
* **Paired MC Non-Regression & In-Path Check Discipline:** Verification scripts MUST always output all three paired MC win-rates (**CAGR, Sharpe, shallower MDD**) at both `5 bps` and `20 bps` (never drop `WinMDD` when adding a new control column), compare Same-Beta rows strictly against Same-Beta controls (`1D KF 同β` / `Dual-HV`), and include an in-path filter recomputation spot-check before closing a research track.

### 5.3 Live Execution Risk Trade-off: Annual Static `β=1.2` vs. Pure `Rate-Kelly (KF-Smooth↑)` (2026-12-22)
> Evidence Base: Same-Beta (`≈1.20×`) comparison on NDX `1986-03-26 ~ 2026-12-10` (`5 bps` one-way, `0.75%` spread, `20y` MC `L=126d`) — `data/rebalance_backtest_results.json` (`b12_cal_80_20_y`: `80% 1× / 20% 2×` annual rebalance; `b12_drift_80_20_5pct`: `±0.05` daily drift) vs. §1 unadjusted `KF-Smooth↑` (`k=0.50, δ=15%, L_max=1.6×`).

* **Quantified Baseline Gap (Same Average Beta `1.20×–1.23×`):**
  * **Annual `β=1.2` (`b12_cal_80_20_y`):** Hist `15.15%` CAGR / Sh `0.512` / Cal `0.171` / MDD **`-88.4%`** (2000–02 underwater `4,295` trading days ≈ `17y`; 2008 `-60.5%`; 2022 `-41.4%`) / Avg β `1.20×` / TO **`3.6%`** (`1.0` trade/yr); 20y MC P5/P50 CAGR `3.5% / 15.5%`, MC MDD P50/P95 `-63.8% / -87.2%`. (`b12_drift_80_20_5pct` behaves nearly identically: `14.98%` / MDD `-89.2%` / MC P5 `3.2%` / TO `3.8%`.)
  * **Unadjusted `Rate-Kelly (KF-Smooth↑)` (§1):** Hist `18.03%` CAGR / Sh `0.665` / Cal `0.414` / MDD **`-43.5%`** / Avg β `1.23×` / TO **`160%`** (`9.3` trades/yr; MC TO `227%`); 20y MC P5/P50 CAGR **`8.4% / 18.3%`**, MC MDD P50/P95 `-43.3% / -60.0%`. (See §4 for `1986-09-25~2026-12-21` raw `KF` parity: `18.69%` / Sh `0.700` / MDD `-44.1%` / Avg β `1.20×` / TO `167%`.)
* **Risks of Sticking Only to Annual `β=1.2` Rebalancing (Market Left-Tail Risk):**
  1. **Catastrophic drawdown & multi-decade underwater lock-in:** No volatility brake leaves `1.15–1.20×` exposure exposed to `-63.8%` median / `-87.2%` P95 20y MDD (`-88.4%` in 2000–02).
  2. **Pro-drawdown re-leveraging & off-brokerage debt margin risk:** Annual resets during unfinished bear markets sell `1×` to buy `2×`, compounding variance drag (`-0.5 f² σ²`) and magnifying collateral call risk when off-brokerage loans (`LOAN_*`) are present.
  3. **Sequence-of-returns & financing rate blindness:** 20y MC P5 drops to `3.5%` (vs. `8.4%`), and static `1.2×` ignores elevated `r_f + spread` carry costs during high-rate regimes.
* **Risks of Switching 100% to `Rate-Kelly (KF-Smooth↑)` (Model, Friction & Behavioral Risk):**
  1. **Tier 1 `μ = 16%` misspecification ([`STRATEGY_BENCHMARK_SPEC.md`](../STRATEGY_BENCHMARK_SPEC.md#31-three-tier-parameter-taxonomy) §3.1; see §3.4 above):** Fixed `μ=16%` is anchored to NDX's historical bull regime; across 11 global markets it raises Avg β to `1.29×` and deepens average MDD to `-58.4%` (underperforming `μ`-free `Lo 20%/1.2×` at `-47.4%` / Sh `0.399`).
  2. **V-shaped whipsaw & slower unadjusted crisis braking (§2.1 & §3.2):** Sudden crash-and-rebound regimes risk de-leveraging near bottoms and lagging early recoveries; unadjusted `KF-Smooth↑` trailed `Dual-HV` in 4/5 historical crises (e.g., 2008 took `229d` vs. `10d` to reach `≤0.75×`) and still carries `-60.0%` 20y MC P95 MDD.
  3. **~45× higher turnover friction & tax drag:** `160%–227%` annual turnover (`9.3` trades/yr vs. `3.6%`) exposes live execution to TW ETF transaction tax (`0.1%`), bid-ask/premium-discount spreads, FX conversion, and taxable capital-gains realization beyond the `5–20 bps` backtest model (§3.3).
  4. **Behavioral abandonment & portfolio basis risk:** Manually selling in panic and levering to `1.6×` in calm highs risks selective execution failure; NDX-only volatility signals do not hedge non-NDX holdings (TW equities, single stocks, crypto, bonds).
* **Operational Compromise & Re-evaluation Condition:**
  * Run `beta_drift,rate_kelly_kf` in parallel for a **1–2 quarter shadow period** before committing to full dynamic delegation; optionally lower `Config` `mu` (e.g., `0.12`), widen `deadband` (`0.20–0.25`), or pair with `μ`-free `lo_20_12` (`86%` TO, `-47.9%` MC P95 MDD, §1.1) for defensive accounts.
  * **Re-evaluate** live parameter posture once §3.5 Track A (Batch 1–4 misspecification & secular-bear stress tests) completes.
