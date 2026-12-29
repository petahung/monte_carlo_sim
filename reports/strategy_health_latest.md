# Quarterly Strategy Health Check (NDX)

> **Status:** 🟢 GREEN (Healthy) (previous: `NONE`)
> **As-Of Market Date:** `2026-12-24` · **Generated (UTC):** `2026-12-29T00:03:41Z`
> **Active 5Y Triggers:** `None`
> **Protocol:** Strictly causal `<= t-1` signals (`R_10=0.06218128`, `KF-Smooth↑ 1.0×`, `Dual-HV`, `δ=15%`, `5/20 bps`, `0.75%` spread) on `data/ndx_leveraged.csv`.

## 1. Three-Pillar SSOT Diagnostic Summary

| Window | Date Range | Fwd-21d QLIKE (`KF` / `Dual`, ↓) | Vol-Regime ΔSharpe (`Low − High`) | `S2b` vs Same-β Static ΔSharpe | `S2b` vs Same-β Static ΔMDD | Ref: `ACF|r|5` / `HV10→RV10 R²` |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **Rolling 5Y** | `2021-12-17 ~ 2026-12-24` (1260d) | `0.2394` / `0.2726` | `+0.387` (`0.60` vs `0.21`) | `+0.061` (`+0.044` @20bp) | `+6.7pp` (`-35.1%` vs `-41.8%`) | `0.19` / `0.28` (SD `10.7pp`) |
| **Rolling 10Y** | `2016-12-15 ~ 2026-12-24` (2520d) | `0.4075` / `0.4421` | `+0.487` (`0.99` vs `0.50`) | `+0.085` (`+0.068` @20bp) | `+9.3pp` (`-36.0%` vs `-45.3%`) | `0.27` / `0.35` (SD `12.5pp`) |
| **Full Sample** | `1986-09-25 ~ 2026-12-24` (10140d) | `0.3007` / `0.3079` | `+0.700` (`0.85` vs `0.15`) | `+0.176` (`+0.162` @20bp) | `+45.7pp` (`-42.5%` vs `-88.2%`) | `0.31` / `0.48` (SD `14.4pp`) |

*(Note: `Dual-HV` = `max(21d, 125d)` is a conservative upper envelope, not an unbiased variance forecast, so its higher QLIKE reflects intentional crash buffer rather than pure forecast error. Metrics exclude TW `0.1%` ETF sell tax and `t-2` execution delay.)*

## 2. Rolling 5Y Strategy Snapshot (`5 bps` / `20 bps`)

| Strategy | CAGR (`5bp` / `20bp`) | Sharpe (`5bp` / `20bp`) | MDD | Avg Beta | Turnover/yr |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **`S2b` Rate-Kelly (`KF-Smooth↑ 1.0×`)** | `13.62%` / `13.13%` | `0.487` / `0.470` | `-35.1%` | `1.22×` | `287%` |
| **Same-Beta Static Control (`β=1.22×`)** | `12.34%` / `12.34%` | `0.425` / `0.425` | `-41.8%` | `1.20×` | `0%` |
| **`S2a` Rate-Kelly (`Dual-HV`)** | `9.07%` / `8.54%` | `0.336` / `0.315` | `-33.6%` | `1.06×` | `328%` |
| **`S3a` Lo Defensive (`20%/1.2×`, `μ`-free)** | `10.37%` / `10.21%` | `0.434` / `0.426` | `-23.9%` | `0.84×` | `99%` |

## 3. Pre-Registered Governance Rules

- **YELLOW (Watch):** Any 1 of the 3 rolling-5Y triggers fires: (1) `KF QLIKE > Full + 0.08`, (2) `Vol-Regime ΔSharpe (Low − High) < 0.0`, or (3) `S2b` trails Same-Beta Static on both Sharpe (`< -0.05`) and MDD (`< -3.0pp`).
- **RED (Review Required):** `>= 2` triggers fire simultaneously for **2 consecutive quarterly runs** (spaced at least `60` calendar days apart to prevent repeated manual `workflow_dispatch` runs from triggering false escalation).
- **Action Discipline:** This check **never auto-modifies live parameters**. A `RED` alert triggers a formal Phase 1–4 review per `STRATEGY_BENCHMARK_SPEC.md` and evaluates defensive fallback to `μ`-free `S3a Lo 20%/1.2×`.
