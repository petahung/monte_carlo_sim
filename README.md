# NDX Monte Carlo Simulator

**English** | [繁體中文](README.zh-TW.md)

A single-file, client-side Monte Carlo simulator for Nasdaq-100 (NDX) portfolios with support for leveraged ETFs, rebalancing strategies, DCA, withdrawals, and margin loans.

> **Risk Disclaimer**
> For educational and research purposes only. Not investment advice. Leveraged investing involves significant risk and may result in losses exceeding your principal. Past performance does not guarantee future results.

---

## Features

- **Bootstrap sampling** — Moving Block Bootstrap (MBB, default L=126d), Stationary Bootstrap (Politis & Romano), daily (i.i.d.), and whole-calendar-year Annual Block resampling from historical NDX data (1985–present)
- **Leveraged ETFs** — synthetic NDX 2× and 3× with daily compounding, embedded borrowing cost (`(L − 1) × r_f`), and current product expense ratio
- **14 rebalancing strategies** — 7 static/rule-based (none, fixed interval, beta threshold, smart, defensive/aggressive flexible, glide path) + 7 causal dynamic volatility/rate strategies (Top 5: Rate-Kelly KF & Dual-HV, Moreira-Muir 1/σ², Rate-Lo, Lo Dual 20%/1.2×; plus 2 controls: Lo Dual 28%/1.6×, MA200 × Lo Dual), all with uniform 5 bps one-way turnover cost
- **DCA** — periodic investment at monthly / quarterly / annual intervals
- **Withdrawals** — fixed-rate (% p.a.) or fixed-amount periodic withdrawals
- **Margin loan** — LTV-based monthly withdrawals with exact margin call liquidation
- **Initial debt** — models mortgage / securities lending with optional forced liquidation and underwater-path tracking
- **Historical data tab** — annual NDX returns, USD M2 supply, risk-free rate, and rolling Kelly fraction charts
- **Comparison tab** — fan chart, box plots, and side-by-side stats for multiple configurations
- **Export** — all tabs exportable as PNG or PDF with embedded risk disclaimer
- **No server required** — pure static HTML/JS, open `index.html` directly in any browser
- **Mobile responsive** — slide-in sidebar layout for small screens

---

## Quick Start

```
# Clone
git clone https://github.com/petahung/monte_carlo_sim.git
cd monte_carlo_sim

# Open in browser — no build step needed
open index.html        # macOS
start index.html       # Windows
```

---

## Repository Structure

```
index.html                          Main simulator (self-contained)
ndx_strategy_report.html            Unified Phase 1–4 quantitative research report
STRATEGY_BENCHMARK_SPEC.md          Quantitative research constitution & promotion gates
ARCHITECTURE_SPEC.md                GitHub + GAS + StockerX + Widget architecture spec

data/
  ndx_leveraged.csv                 Synthetic NDX 2× / 3× series (1985–present; SSOT)
  irx_history.csv                   ^IRX (13-week T-bill) risk-free rate history
  vxn_history.csv                   ^VXN (NDX implied volatility) history
  *_leveraged.csv                   Cross-market & preset index leveraged series
  QLD.csv / TQQQ.csv                Actual QLD (2×) & TQQQ (3×) historical data
  presets.json                      Frontend asset preset metadata

scripts/
  update_all.ps1                    Runs the complete 17-step local data refresh
  update_data.py                    Updates and embeds the NDX series
  update_irx_data.py                Updates ^IRX in data/
  update_vxn_data.py                Updates ^VXN in data/
  update_skew_data.py               Updates ^SKEW in data/
  update_ticker_data.py             Updates preset ticker / leveraged series in data/
  build_leveraged_etf.py            Rebuilds synthetic leveraged series from raw CSVs
  run_phase12_verify.py             Phase 1–2 backtest, Same-Beta & cost-stress suite
  run_cross_market_check.py         Phase 3 cross-market OOS verification
  run_audit.py                      Automated PR LLM audit runner

gas/
  BetaMonitor.gs                    Google Apps Script daily monitor, alerts & doGet()
  README.md                         GAS Script Properties, Config & CI/CD setup guide

reports/
  LESSONS_LEARNED.md                Frozen Top 5, empirical findings & rejected log

.github/workflows/
  update_data.yml                   Daily scheduled market data refresh into data/
  deploy_gas.yml                    GAS V8 parity tests + clasp CI/CD deployment
  llm_audit.yml                     Automated PR strategy & code audit
```

---

## Data Sources

| Dataset | Source |
|---------|--------|
| NDX / global indices, QLD / TQQQ | Yahoo Finance (daily automated refresh via `.github/workflows/update_data.yml` and `scripts/update_data.py` / `scripts/update_ticker_data.py`) |
| `^IRX`, `^VXN`, `^SKEW` | Yahoo Finance and fallback sources (updated by `scripts/update_irx_data.py`, `scripts/update_vxn_data.py`, and `scripts/update_skew_data.py`) |
| Historical NDX backfill (1985–) | [Investing.com](https://www.investing.com/indices/nasdaq-100-historical-data) (merged via `scripts/build_leveraged_etf.py`) |
| USD M2 supply | [FRED M2SL](https://fred.stlouisfed.org/series/M2SL) (annual series embedded in `index.html`) |
| Risk-free rate | `data/irx_history.csv` (`^IRX`, with pre-history money market backfill) |

---

## Updating & Rebuilding Market Data

Daily market data in `data/` is refreshed automatically via GitHub Actions (`.github/workflows/update_data.yml`). To update locally or rebuild synthetic leveraged series:

```powershell
# Install/update the Python dependencies used by the 17 update steps
python -m pip install yfinance pandas requests

# PowerShell (full local update)
.\update_all.ps1

# Or run individual Python steps directly
python scripts/update_data.py
python scripts/update_irx_data.py
python scripts/update_vxn_data.py
python scripts/update_skew_data.py
python scripts/build_leveraged_etf.py
```

`update_all.ps1` runs the same 17 update steps as `.github/workflows/update_data.yml`; it refreshes the risk/volatility indices, NDX, and the preset leveraged series in `data/`, then optionally offers to commit and push `data/` plus `index.html`.

`scripts/build_leveraged_etf.py` merges raw NDX CSVs, deduplicates by date, and outputs `data/ndx_leveraged.csv` with synthetic 2× / 3× columns using daily compounding (expense ratio and borrowing cost applied).

---

## Simulation Methodology

### Returns model
Each simulation draws `years × 252` daily **simple percentage returns** from the historical series using bootstrap resampling (Annual Bootstrap splices full calendar years `≥ 200` trading days intact end-to-end without 252-day truncation or wrap-around). Synthetic leveraged returns apply daily multiplicative leverage:

```
r_2x = 2 × r_ndx − 1 × r_f / 252 − er_2x / 252
r_3x = 3 × r_ndx − 2 × r_f / 252 − er_3x / 252
```

Where `r_f` is the annualized risk-free rate and `er` is the annual product expense ratio (QLD `0.95%`, TQQQ `0.88%`).

> **Model Simplifications & Disclosures**
> - **Borrow spread distinction**: Synthetic 2×/3× LETF return series (`v1`/`v2`) use pure `r_f` without an additional swap/repo spread (slightly optimistic vs real-world ETFs), whereas **dynamic rate-aware strategies (`Rate-Kelly` / `Rate-Lo`) explicitly apply a `0.75%` annual borrow spread (`r_borrow = r_f + 0.75%`)** when sizing leverage (`w > 1`).
> - **Constant current expense ratio**: Current QLD (`0.95%`) / TQQQ (`0.88%`) expense ratios are backfilled across the entire 1985–present history.
> - **Price Return vs Total Return**: Embedded NDX is Price Return (excluding ~0.6%–1.0%/yr dividends), whereas presets labeled `TR` (`S&P500 TR`, `TAIEX TR`, `0050 TR`) are Total Return.
> - **Uniform rebalancing cost**: All rebalancing strategies (static 2–7 and dynamic 8–14) deduct a uniform **5 bps (0.05%) one-way** transaction cost on portfolio turnover; Buy & Hold (Strategy 1) incurs zero rebalancing turnover.

### Kelly Fraction
The rolling optimal leverage is estimated over trailing 5/10/15/20-year windows using the continuous-time Kelly criterion on annualized arithmetic mean and sample variance of daily simple returns:

```
f* = (μ − r_f) / σ²
```

(The Data tab chart includes a toggle to compare with/without subtracting `r_f`; Half Kelly `f*/2` sacrifices 25% of **excess** geometric growth rate `g − r_f` while halving volatility.)

---

## Rebalancing Strategies

The simulator provides **14 rebalancing strategies** (7 static/rule-based + 7 causal dynamic volatility/rate strategies: Top 5 + 2 controls) across 4 asset slots: 1× base index (`v0`), 2× leveraged ETF (`v1`), 3× leveraged ETF (`v2`), and cash (`v3`). Unless noted otherwise, standard rebalancing redistributes **gross asset value** (`gross = v0 + v1 + v2 + v3 = net equity + total loan balance`) according to target weights without modifying outstanding loan balances, deducting **5 bps one-way** transaction cost on turnover.

### Overview

| # | Strategy | Trigger | Configurable Parameters | Key Behavior |
|---|----------|---------|-------------------------|--------------|
| 1 | **None** | Never | None | Pure buy & hold baseline |
| 2 | **Fixed Interval** | Every fixed number of trading days | Interval: Monthly (21d) / Quarterly (63d) / Semi-annual (126d) / Annual (252d, default) | Periodically resets gross assets back to initial target weights |
| 3 | **Beta Threshold** | Live gross-asset Beta deviates beyond threshold (min 5-day cooldown) | Beta drift threshold: `0.05`–`1.00` (default `0.30`) | Rebalances only when exposure drifts significantly, reducing unnecessary turnover |
| 4 | **Smart Rebalancing** | Year-end (every 252 trading days) | Up-year transfer ratio (`10%–100%`, default `40%`)<br>Down-year top-up ratio (`1%–10%`, default `2%`) | Locks cash-flow-clean leveraged gains into cash in up years; uses cash to buy leveraged dips in down years |
| 5 | **Flexible — Defensive** | Year-end (every 252 trading days) | Same as Strategy 4 | Moves leveraged gains to cash in up years; sells 1× index to top up leverage in down years, **preserving the cash buffer** |
| 6 | **Flexible — Aggressive** | Year-end (every 252 trading days) | Same as Strategy 4 | Rotates leveraged gains into 1× index in up years (maintaining Beta); tops up leverage from cash at **1.5× scale** in down years |
| 7 | **Glide Path** | Fixed interval | End-of-horizon target allocation (must sum to 100%) & rebalancing interval (same as Strategy 2) | Linearly transitions target weights from initial allocation to final allocation over time (e.g. high leverage gradually de-risked) |
| 8–14 | **Dynamic Volatility / Rate (Top 5 + 2 Controls)** | Daily (`t−1` lagged signals) when `|w_target − w_actual| ≥ δ` (default absolute Beta band `δ = 0.15×`) | Strategy-specific (`μ, k, spread, c, SR, σ_tgt, bearMult`) + `L_max`, `δ` | Causal path-consistent unadjusted `KF-Smooth↑` (for `1/σ²` family) or dual-window HV `max(HV21, HV125)` (for `1/σ` family) with `^IRX` / `MA200` (Rate-Kelly KF & Dual-HV, Moreira-Muir 1/σ² fixed `c`, Rate-Lo, Lo Dual 20%/1.2×, plus 2 controls). See [`STRATEGY_BENCHMARK_SPEC.md`](./STRATEGY_BENCHMARK_SPEC.md) & [`reports/LESSONS_LEARNED.md`](./reports/LESSONS_LEARNED.md). |

### Strategy Details

1. **None**
   No rebalancing is performed; each position drifts purely with its own returns. Preserves full compounding of leveraged positions in sustained bull markets, but effective portfolio Beta can drift widely.

2. **Fixed Interval**
   Every 21 / 63 / 126 / 252 trading days, gross assets (`gross`) are reallocated back to the initial target weights (net of 5 bps one-way turnover cost).

3. **Beta Threshold**
   Computes live gross-asset Beta daily and compares it against the initial target Beta:

   ```
   curBeta = (1×v0 + 2×v1 + 3×v2) / (v0 + v1 + v2 + v3)
   tgtBeta = 1×w0 + 2×w1 + 3×w2
   Trigger: daysSinceLastRebal ≥ 5 AND |curBeta − tgtBeta| > betaThr
   ```

   When triggered, gross assets are reallocated back to initial target weights and the cooldown counter resets.

4. **Smart Rebalancing**
   Evaluated once at year-end (every 252 trading days) by comparing year-end leveraged value (`levNow = v1 + v2`) against the **cash-flow-adjusted annual cost basis** (`levStart = ys1 + ys2`, adjusted for intra-year DCA inflows, withdrawals, forced liquidations, and reinvested cash interest), then resetting the baseline after adjustment:
   - **Up year (`levNow > levStart`)**: Takes `(levNow − levStart) × gainPct` from `v1` / `v2` (proportional to their basis shares, capped at available leveraged value) and moves it into **cash**.
   - **Down year (`levNow ≤ levStart`)**: Moves `min(gross × downPct, cash)` from **cash** into `v1` / `v2` according to their initial target ratio.

5. **Flexible — Defensive**
   Prioritizes **protecting the cash buffer**, evaluated at year-end:
   - **Up year (`levNow > levStart`)**: Computes positive gains separately against cash-flow-adjusted basis (`g1 = max(0, v1 − ys1)`, `g2 = max(0, v2 − ys2)`), deducts `(g1 + g2) × gainPct` proportionally from each winning leveraged slot, and moves it into **cash**.
   - **Down year (`levNow ≤ levStart`)**: Leaves cash untouched; instead sells `min(gross × downPct, v0)` from the **1× base index** and buys `v1` / `v2` according to their initial target ratio (requires a 1× allocation to fund top-ups).

6. **Flexible — Aggressive**
   Aims to **keep market exposure (Beta) high**, evaluated at year-end:
   - **Up year (`levNow > levStart`)**: Computes `(g1 + g2) × gainPct` the same way as the Defensive strategy, but rotates the realized leveraged profit into the **1× base index** instead of cash so it continues compounding in equities.
   - **Down year (`levNow ≤ levStart`)**: Deploys **cash** at a **1.5× top-up scale** (`min(gross × downPct × 1.5, cash)`) into `v1` / `v2` according to their initial target ratio.

7. **Glide Path**
   Designed for Lifecycle Investing scenarios. On each fixed rebalancing interval, target weights are linearly interpolated from the initial allocation toward `glideEnd` based on elapsed progress `f = min(d / totalDays, 1)` and normalized:

   ```
   target_i(t) = alloc_i × (1 − f) + glideEnd_i × f
   ```

   Gross assets are then reallocated to `target(t)`.

---

## Periodic Withdrawals

Models retirement drawdown or systematic cash-flow needs (Systematic Withdrawal Rate, SWR).

> **Note**: Periodic Withdrawals and Margin Loan withdrawals are mutually exclusive — enabling one automatically disables the other.

### Withdrawal Modes

| Mode | Parameters | Calculation | Characteristics |
|------|------------|-------------|-----------------|
| **Fixed Rate (`% p.a.`)** | Annual withdrawal rate (default `4%`) | Deducted daily based on current net equity `tv`:<br>`wAmt = tv × (annualRate / 100) / 252` | Scales dynamically with portfolio net equity; far less likely to deplete assets early, though cash flow fluctuates with market value |
| **Fixed Amount (`per period`)** | Amount per period & interval (Monthly 21d default / Quarterly 63d / Annual 252d) | Fixed amount `wAmt` withdrawn on each scheduled interval (not inflation-adjusted) | Predictable cash flow, but exposed to higher Sequence of Returns Risk during early bear markets |

### Liquidation & Ruin Rules

- **Proportional liquidation**: Each withdrawal reduces all 4 asset slots proportionally by `v_i × (1 − wAmt / gross)`, preserving current portfolio weights.
- **Depletion (bankruptcy)**: If `gross ≤ wAmt` on a withdrawal day, assets are insufficient to cover the withdrawal and the simulation path terminates immediately (counted as failed; final net equity = `0`).
- **Interaction with "Repay Initial Debt First"**: When enabled alongside initial debt, liquidation proceeds pay down the initial debt balance first; only any remaining amount (and subsequent withdrawals after debt is cleared) is counted toward cumulative withdrawals.

---

## Initial Debt

Models leveraged investing funded by external borrowing, such as mortgage cash-out refinancing, personal loans, securities-backed lending, or margin debt.

### Principal & Interest Mechanics

- **Day-0 deployment**: The initial debt amount is added to initial capital on day 0 and invested across the initial asset allocation:
  ```
  startAssets = initVal + initDebt
  startNetEquity = startAssets − initDebt = initVal
  ```
- **Floating interest**: Accrues daily at **daily risk-free rate + 2% annual spread**, compounded directly into the loan balance (no external cash interest payment):
  ```
  initLoanBal_t = initLoanBal_(t-1) × (1 + rf_daily + 0.02 / 252)
  ```
- **Coexistence with Margin Loan**: If Margin Loan withdrawals are also active, `initLoanBal` and `marginLoanBal` accrue interest and are tracked independently with separate liquidation checks.
- **Final equity & Beta reporting**: Final net equity is `max(0, gross − totalLoan)`. Results separately report **Net-Equity Beta** (`exposure / net equity`, averaged strictly over positive-equity days) and **Gross-Asset Beta** (`exposure / gross assets`).

### Forced Liquidation Modes (Liquidation Toggle)

| Mode | Intended Use Case | Margin Call / Deleveraging Rule | Bankruptcy & Survival Condition |
|------|-------------------|----------------------------------|---------------------------------|
| **Forced Liquidation OFF (default)** | Mortgages, personal loans, or credit lines without mark-to-market margin calls | No forced selling during drawdowns; portfolio stays invested even if net equity temporarily goes negative | Path terminates only if `gross ≤ 0`; survival requires terminal `finalTv > 0`. The UI additionally reports the fraction of paths that ever went underwater (`曾負淨值`). |
| **Forced Liquidation ON** | Securities-backed loans or brokerage margin debt subject to LTV maintenance | Configurable **Liquidation Trigger LTV** (`0%–100%`, default `70%`). Whenever `loan > gross × liqLtv`, assets are sold proportionally to restore LTV to `r_tgt = liqLtv × 0.9` using the exact algebraic solution `repay = min((loan − gross × r_tgt) / (1 − r_tgt), gross, loan)` | Gross assets ≤ total debt (`gross ≤ initLoanBal + marginLoanBal`, i.e. net equity ≤ 0) or LTV remains above trigger after liquidation |

### Repay Initial Debt First

Available whenever `initDebt > 0` and at least one of **DCA**, **Periodic Withdrawals**, or **Margin Loan** is enabled:

- **With DCA**: Each periodic contribution pays down `initLoanBal` first; any surplus (and subsequent contributions after debt reaches zero) is invested according to target weights. Total contributions still count toward total invested capital.
- **With Periodic Withdrawals**: Proceeds from periodic asset sales pay down `initLoanBal` first; normal cumulative withdrawals resume once the initial debt is paid off.
- **With Margin Loan**: Each month (every 21 trading days), instead of borrowing additional margin debt, assets are sold proportionally up to the monthly withdrawal amount to pay down `initLoanBal` (not counted in cumulative withdrawals). Normal margin-loan withdrawals resume once `initLoanBal` reaches zero.

### Daily Simulation Processing Order

Each trading day executes steps in the following sequence:

1. Apply daily asset returns and cash risk-free interest (if cash interest reinvestment is enabled, distribute cash interest across risk assets by target weights)
2. Accrue daily compounded interest on initial debt and margin loan, then check bankruptcy
3. Execute the selected rebalancing strategy
4. Check forced liquidation (margin loan and initial debt evaluated independently against their respective LTV thresholds)
5. Execute DCA contribution (paying initial debt first if enabled)
6. Execute Periodic Withdrawal or Margin Loan withdrawal (paying initial debt first if enabled)
7. Recompute net equity, run final bankruptcy check, and update drawdown / annual return metrics

---

## Tech Stack

| Library | Version | Purpose |
|---------|---------|---------|
| [Chart.js](https://www.chartjs.org/) | 4.4.0 | All charts |
| [@sgratzl/chartjs-chart-boxplot](https://github.com/sgratzl/chartjs-chart-boxplot) | 4.4.0 | Box plots |
| [html2canvas](https://html2canvas.hertzen.com/) | 1.4.1 | Report screenshot |
| [jsPDF](https://github.com/parallax/jsPDF) | 2.5.1 | PDF export |

All dependencies loaded from CDN; no npm or build tooling required.

---

## License

© 2026 Peta Hung · All rights reserved.

Co-developed with Claude (Anthropic). For personal educational and academic research use only; commercial use is prohibited.
