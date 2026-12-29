# Strategy Benchmark & Robustness Specification

> **Role:** Quantitative Research Constitution (SSOT for backtest protocol, estimator evaluation, promotion gates, and parameter-misspecification robustness).
> **Companion Specs:** [`ARCHITECTURE_SPEC.md`](./ARCHITECTURE_SPEC.md) (GAS & execution architecture) · [`reports/LESSONS_LEARNED.md`](./reports/LESSONS_LEARNED.md) (empirical results, frozen Top 5, rejected log, and pre-registered backlog).
> **Docs-as-Code Rule:** Empirical tables and frozen numbers live exclusively in `reports/LESSONS_LEARNED.md`; this file defines invariants, gates, and stress-testing standards without duplicating result tables.

---

## 1. Core Backtest Invariants (Non-Negotiable)

1. **Strict Causality (Zero Look-Ahead Bias):**
   - Day `t` volatility estimates, interest rates (`^IRX`), implied volatility (`^VXN`), and rebalance triggers MUST use strictly `<= t-1` closing data.
   - Monte Carlo robustness checks MUST verify in-path filter recomputation (no full-sample leakage across block-bootstrap stitch boundaries).
2. **Zero Ex-Post Constants in Production:**
   - Full-sample calibration scalars (e.g., the `×1.113` Same-Beta multiplier) are **evaluation-only diagnostics** and MUST NOT be embedded in live production code (`gas/BetaMonitor.gs`, `index.html`) or smuggled into `kelly_k` / `mm_c`.
   - Live strategies MUST use only ex-ante parameters or strictly causal (`<= t-1`) online state estimators.
3. **Standardized Friction & Financing Protocol:**
   - **Transaction Cost:** `5 bps` one-way baseline; `20 bps` one-way stress test.
   - **Live Execution Friction Stress (`R1–R3`, mandatory for production promotion):** TW ETF sell tax `0.1%` (`10 bps` on ETF sell notional, `R1`), `t-2` execution delay (`R2`), and combined `t-2 + 0.1%` sell tax (`R3`).
   - **Financing Spread:** `0.75%` annual borrow spread baseline (`r_borrow = r_f + spread`); `1.50%` stress test.
   - **Exposure Caps & Deadband:** `L_max = 1.60×` (defensive cap `1.20×`), non-negative (`w_t >= 0`), absolute Beta deadband `δ = 0.15×` baseline.
4. **Paired Monte Carlo Protocol:**
   - Stationary Block Bootstrap with `L = 126` trading days: `1,000` paired `20y` paths on NDX; `500` paired `10y` strictly OOS paths on cross-market indices.
   - **Authoritative In-Path Rule (Stateful Strategies):** For any strategy with path-dependent states (e.g., `KF`, expanding `μ`, rolling peak, or price-grid anchor), Stitched MC is diagnostic-only due to cross-block state leakage; **authoritative ranking and promotion decisions MUST use `>= 200` paired `20y` Strict In-Path Recompute MC paths** (`+252d` in-path warmup).
   - Always report all three **paired win-rates** (CAGR, Sharpe, shallower MDD on identical paths) at both `5 bps` and `20 bps` alongside marginal P5 / P50 / P95 quantiles (with `MDD P95` denoting worst-5% severity).

---

## 2. Phase 1–4 Validation & Promotion Gates

Any candidate strategy or volatility estimator MUST pass Phases 1–4 before promotion to `index.html` and `gas/BetaMonitor.gs`:

| Phase | Gate Focus | Mandatory Metrics & Pass Criteria |
| :---: | :--- | :--- |
| **Phase 0** | Data & Financing Integrity | Deduplicated daily series from `data/`; exact `t-1` alignment for `NDX`, `^IRX`, `^VXN`. Missing pre-2001 `^VXN` (`< 2001-01-23`) must degrade causally without truncating `1986–2000`. |
| **Phase 1** | Estimator Forecast Quality | Report Forward-21d **QLIKE (`↓`)** and daily volatility jump (`bps`). Explicitly distinguish unbiased forecast accuracy (QLIKE) from conservative envelopes (`Dual-HV`). |
| **Phase 2** | Same-Beta Matching & Cost Stress | Mandatory **Same-Beta Matching** (aligned average effective Beta) to separate timing skill from leverage. Must survive `5–20 bps` cost stress with manageable turnover (`< 250%/yr` preferred for semi-automated execution). |
| **Phase 3** | Cross-Market OOS Sanity | Zero-tuning OOS test across 10 broad global indices (post-6y warmup); candidate estimator should beat control in `>= 6 / 10` markets on paired MC Sharpe. |
| **Phase 4** | Parameter Freeze & Parity | `0.000%` numerical parity across `index.html`, `gas/BetaMonitor.gs`, and Python/Node verification scripts; CI V8 tests pass. |

---

## 3. Parameter Misspecification & Robustness Specification

Except for `100% Buy & Hold`, every dynamic or rebalancing strategy embeds assumptions. All promoted strategies and Phase 1–2 candidates MUST be audited against their parameter taxonomy and misspecification consequences.

### 3.1 Three-Tier Parameter Taxonomy

| Tier | Parameter Class | Examples | Primary Failure Mode When Misspecified |
| :---: | :--- | :--- | :--- |
| **Tier 1 (Highest Risk)** | Market Return Forecasts | `μ` (`Rate-Kelly`, `Rate-Lo`); `c` (`Moreira-Muir`, implicitly freezes `k(μ − r_f)`) | Chronic over-leveraging & severe MDD in low-return / secular-bear regimes (Merton's Blur). |
| **Tier 2 (Moderate Risk)** | Microstructure & Trigger Thresholds | Deadband `δ`, `Beta Drift ±thr`, `433 ↑/↓`, `MA200` lookback, `KF` (`φ, Q_base, Q_mult, X_BAR`), `Dual-HV` windows | Whipsaw (back-and-forth rebalancing) cost explosion if too tight; delayed de-leveraging in crashes if too loose; regime overfitting. |
| **Tier 3 (Non-Forecast)** | Investor Risk Constraints | `L_max`, `σ_tgt` (`Lo Dual`), `100% B&H` (sole true zero-parameter benchmark) | Suboptimal personal risk/return trade-off, not market-forecast failure. |

### 3.2 Mandatory Robustness & Misspecification Stress Tests

1. **Core Parameter Plateau Sweep (±25% to ±50%):**
   - Perturb each strategy's primary parameters (`μ ∈ 8%–20%`, `c ∈ 0.035–0.075`, `SR ∈ 0.50–0.80`, `σ_tgt ∈ 15%–30%`, `Beta Drift ±thr`, `433 ↑/↓`).
   - **Pass Standard:** Smooth plateau — within ±25% of default, Sharpe should not collapse by `> 0.05` and MDD should not deepen by `> 10pp` due to a fragile cliff.
2. **Trigger Threshold & Whipsaw Cost Curve (`5 bps` vs `20 bps`):**
   - Sweep deadband `δ ∈ {0.05, 0.10, 0.15, 0.20, 0.25, 0.30}` and control thresholds (`Beta Drift`, `433`, `MA200`).
   - Report trades/yr, annual turnover %, `20 bps` CAGR drag, and MDD to verify anti-whipsaw protection without sacrificing crash response.
3. **Estimator & Filter Internal Stability:**
   - Sweep `KF` (`φ ∈ {0.95, 0.98, 0.99}`, `Q_base`, `Q_mult`, `X_BAR = ln(0.22)` vs. causal expanding mean), `Dual-HV` windows (`{10,21,30} × {63,125,250}`), `MA` lengths (`100–250d`), and `VXN-EMA` (`1–10d`).
   - Verify strategy edge is structural, not an artifact of a single magic constant.
4. **Severe Misspecification Stress (Secular-Bear / Lost-Decade Regimes):**
   - Freeze default NDX assumptions (`μ = 16%`, `c = 0.055`, etc.) and run unadjusted across low-return / secular-bear histories: `NDX 2000–2012`, `Nikkei 225`, `FTSE 100`, and `SSE Composite`.
   - Report worst MDD, underwater duration (years), and CAGR delta vs. `1× B&H` and `Lo Dual (20%/1.2×)` to quantify the exact downside cost of wrong forecasts.

> Completed workstreams (`Track A` Batches 1–4, `Track B KF-Multi`, `P1-A E3/E5/E4b`, `P2` Execution Friction & `QLD/TQQQ` Parity, `E2a/E2b IMM`, `O3` Spider-Web) and the 2027 Active Backlog are tracked in [`docs/MASTER_PLAN.md`](./docs/MASTER_PLAN.md) and [`reports/LESSONS_LEARNED.md` §3.5](./reports/LESSONS_LEARNED.md#35-pre-registered-research-backlog-2026-12-22--2026-12-23).

---

## 4. Governance, Pre-Registration & Audit Rules

1. **Pre-Registration & Falsification Criterion:** Any new strategy or multi-observation estimator (e.g., `KF-Multi` using `[HV10, VXN, IRX]`) MUST have its exact observation vector, state equations, missing-data handling, promotion gates, **and explicit Falsification Criterion** (what empirical result refutes the hypothesis) recorded in `reports/LESSONS_LEARNED.md` *before* parameter tuning or UI integration.
2. **Anti-Confirmation-Bias & Comparison Symmetry:**
   - **Same-Beta Solver Disclosure:** Whenever Same-Beta alignment alters exposure distributions (e.g., setting an `L_min` floor vs. applying a `vol_scale` multiplier), explicitly disclose the resulting exposure bounds and non-equivalence alongside unadjusted (`L_min = 0`) results.
   - **Steel-Man Controls & Tuning-Budget Parity:** Test a credible strong version of competing hypotheses (not only straw-man baselines) and explicitly disclose any parameter-tuning asymmetry between established champions and newly tested controls.
   - **Scope Precision:** State rejection conclusions strictly for the tested strategy family and regime (e.g., ungated price-only grids vs. circuit-breaker-gated variants) with falsifiable re-evaluation conditions.
3. **Symmetric Logging:** Rejected or downgraded candidates MUST be logged in `reports/LESSONS_LEARNED.md` §4 with stage, primary rejection reason, quantitative gap vs. baseline, and explicit re-evaluation condition.
4. **CI Audit Integration:** `.github/workflows/` (`scripts/run_audit.py`) reads this file alongside `ARCHITECTURE_SPEC.md` and `reports/LESSONS_LEARNED.md` on every PR to enforce causality, Same-Beta attribution, cost stress, and security boundaries.
