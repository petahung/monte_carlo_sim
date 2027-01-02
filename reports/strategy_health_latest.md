# Quarterly Strategy Health Check (NDX)

> **Status:** 🟢 GREEN (Healthy) (previous: `GREEN`)
> **As-Of Market Date:** `2026-12-31` · **Generated (UTC):** `2027-01-02T08:43:52Z`
> **Active 5Y Triggers:** `None`
> **Protocol:** Strictly causal `<= t-1` signals (`R_10=0.06218128`, `KF-Smooth↑ 1.0×`, `Dual-HV`, `δ=15%`, `5/20 bps`, `0.75%` spread) on `data/ndx_leveraged.csv`.

## 1. Three-Pillar SSOT Diagnostic Summary

| Window | Date Range | Fwd-21d QLIKE (`KF` / `Dual`, ↓) | Vol-Regime ΔSharpe (`Low − High`) | `S2b` vs Same-β Static ΔSharpe | `S2b` vs Same-β Static ΔMDD | Ref: `ACF|r|5` / `HV10→RV10 R²` |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **Rolling 5Y** | `2021-12-23 ~ 2026-12-31` (1260d) | `0.2400` / `0.2738` | `+0.428` (`0.57` vs `0.14`) | `+0.077` (`+0.060` @20bp) | `+7.0pp` (`-34.6%` vs `-41.6%`) | `0.19` / `0.29` (SD `10.6pp`) |
| **Rolling 10Y** | `2016-12-21 ~ 2026-12-31` (2520d) | `0.4069` / `0.4421` | `+0.534` (`0.99` vs `0.46`) | `+0.090` (`+0.073` @20bp) | `+9.2pp` (`-36.0%` vs `-45.2%`) | `0.27` / `0.38` (SD `12.5pp`) |
| **Full Sample** | `1986-09-25 ~ 2026-12-31` (10144d) | `0.3006` / `0.3080` | `+0.703` (`0.85` vs `0.15`) | `+0.178` (`+0.163` @20bp) | `+45.7pp` (`-42.5%` vs `-88.2%`) | `0.31` / `0.48` (SD `14.4pp`) |

*(Note: `Dual-HV` = `max(21d, 125d)` is a conservative upper envelope, not an unbiased variance forecast, so its higher QLIKE reflects intentional crash buffer rather than pure forecast error. Metrics exclude TW `0.1%` ETF sell tax and `t-2` execution delay.)*

## 2. Rolling 5Y Strategy Snapshot (`5 bps` / `20 bps`)

| Strategy | CAGR (`5bp` / `20bp`) | Sharpe (`5bp` / `20bp`) | MDD | Avg Beta | Turnover/yr |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **`S2b` Rate-Kelly (`KF-Smooth↑ 1.0×`)** | `12.94%` / `12.45%` | `0.463` / `0.446` | `-34.6%` | `1.21×` | `290%` |
| **Same-Beta Static Control (`β=1.21×`)** | `11.07%` / `11.07%` | `0.386` / `0.386` | `-41.6%` | `1.20×` | `0%` |
| **`S2a` Rate-Kelly (`Dual-HV`)** | `8.19%` / `7.67%` | `0.301` / `0.281` | `-33.4%` | `1.06×` | `320%` |
| **`S3a` Lo Defensive (`20%/1.2×`, `μ`-free)** | `9.64%` / `9.48%` | `0.398` / `0.390` | `-23.8%` | `0.84×` | `98%` |

## 3. Pre-Registered Governance Rules

- **YELLOW (Watch):** Any 1 of the 3 rolling-5Y triggers fires: (1) `KF QLIKE > Full + 0.08`, (2) `Vol-Regime ΔSharpe (Low − High) < 0.0`, or (3) `S2b` trails Same-Beta Static on both Sharpe (`< -0.05`) and MDD (`< -3.0pp`).
- **RED (Review Required):** `>= 2` triggers fire simultaneously for **2 consecutive quarterly runs** (spaced at least `60` calendar days apart to prevent repeated manual `workflow_dispatch` runs from triggering false escalation).
- **Action Discipline:** This check **never auto-modifies live parameters**. A `RED` alert triggers a formal Phase 1–4 review per `STRATEGY_BENCHMARK_SPEC.md` and evaluates defensive fallback to `μ`-free `S3a Lo 20%/1.2×`.
