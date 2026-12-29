# Proportional Spider-Web (`O3`) Appendix Benchmark Report

> **Status:** Rejected / Appendix Control Only (excluded from P1 championship and live production)
> **Date:** 2026-12-28 (wording refined 2026-12-29)
> **Scripts:** [`experiments/spider_web_appendix.py`](../experiments/spider_web_appendix.py) · [`experiments/spider_web_drift.py`](../experiments/spider_web_drift.py) · [`experiments/spider_web_3x.py`](../experiments/spider_web_3x.py)
> **SSOT Index:** [`reports/LESSONS_LEARNED.md` §4](./LESSONS_LEARNED.md#4-rejected--excluded-strategies-log)

## 1. Protocol & Methodological Caveats

- **Sample & Engine:** `NDX 1986-09-25 ~ 2026-12-28` (`10,141` eval days, `40.24y`), strictly causal `≤ t-1` prices/signals, `5 bps` baseline & `20 bps` stress one-way costs, `0.75%` borrow spread, exact `BIAS_10 = -0.0576032` / `R_10 = 0.06218128`.
- **Execution Vehicles:** Canonical `1×/2×/Cash` (`L_max = 1.60×`) for `O3-LF / O3-DD / O3-Drift`; synthetic `NDX3L+Cash` for `O3-3X` (`L_max = 1.60×`) and `O3-3L` (`L_max = 3.00×`, anchored on `NDX3L` price).
- **Authoritative MC:** `200p × 20Y + 252d` Strict In-Path Recompute MC (stitched `1,000p` MC is diagnostic-only because it indexes historical `mu_log_lag[idx]` / `sig_lag[idx]` across `126d` block boundaries).
- **Scope & Solver Caveats:**
  1. Rejection applies strictly to **pure price-only contrarian grids without drawdown circuit-breakers or trend/vol gates** (gated grids blend in trend/vol control and are outside scope).
  2. Same-Beta matching via `L_min` floor pins `LF-β` to `[1.01×, 1.60×]` and `DF/DV/Asym-β` to `[0.82–0.87×, 1.60×]`, which is not distribution-equivalent to `RK`'s wider `[0.0×, 1.60×]` exposure range. Unadjusted `O3-LF (Lmin=0.0×)` still hits `-76.6%` MDD at `Avgβ 0.20×`, so rejection does not rely on the floor.
  3. `O3-3X-LF-β (db=0.15)` reuses the `db=0.01`-solved `L_min` (`1.0145×`).

## 2. Historical Backtest Summary (`5 / 20 bps`)

| Strategy | CAGR (`5/20bp`) | Sharpe (`5/20bp`) | Calmar | MDD (`5bp`) | Avgβ | Tr/yr | TO% | `0.0×` Days |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `S0a 1× B&H` | `14.07% / 14.07%` | `0.516 / 0.516` | `0.170` | `-82.9%` | `1.00×` | `0.0` | `0%` | `0.0%` |
| `S0c 3× NDX3L B&H` | `12.46% / 12.46%` | `0.505 / 0.505` | `0.125` | `-100.0%` | `3.00×` | `0.0` | `0%` | `0.0%` |
| `S2a Dual-HV (1×/2×)` | `16.79% / 16.42%` | `0.678 / 0.664` | `0.457` | `-36.7%` | `1.12×` | `9.6` | `207%` | `0.0%` |
| `S2a Dual-HV (3×+Cash)` | `16.33% / 16.18%` | `0.655 / 0.649` | `0.415` | `-39.4%` | `1.14×` | `12.1` | `88%` | `0.0%` |
| `S2b KF 1.0× (1×/2×)` | `18.44% / 18.03%` | `0.695 / 0.681` | `0.434` | `-42.5%` | `1.21×` | `12.9` | `231%` | `0.0%` |
| `O3-LF (Lmin=0.0×, δ=5%)` | `5.06% / 4.75%` | `0.192 / 0.175` | `0.066` | `-76.6%` | `0.20×` | `14.9` | `200%` | `52.8%` |
| `O3-LF-β (Lmin=1.01×)` | `13.98% / 13.67%` | `0.467 / 0.458` | `0.152` | `-92.2%` | `1.12×` | `14.5` | `184%` | `0.0%` |
| `O3-DD-β (base=0.95×, Δβ=0.15×, 252d peak)` | `12.51% / 11.92%` | `0.423 / 0.408` | `0.131` | `-95.2%` | `1.12×` | `34.0` | `355%` | `0.0%` |
| `O3-DF-β (drift+5%, Lmin=0.87×)` | `13.83% / 13.48%` | `0.464 / 0.454` | `0.151` | `-91.8%` | `1.12×` | `18.4` | `207%` | `0.0%` |
| `O3-DV-β (drift+σ√10, Lmin=0.82×)` | `13.07% / 12.66%` | `0.442 / 0.431` | `0.140` | `-93.6%` | `1.12×` | `23.3` | `238%` | `0.0%` |
| `O3-Asym-β (μh±σ√h, Lmin=0.85×)` | `12.95% / 12.53%` | `0.438 / 0.427` | `0.139` | `-93.0%` | `1.12×` | `23.1` | `249%` | `0.0%` |
| `O3-3X-LF-β (NDX3L+Cash, db=0.01)` | `13.60% / 13.18%` | `0.456 / 0.445` | `0.147` | `-92.6%` | `1.12×` | `166.8` | `245%` | `0.0%` |
| `O3-3X-LF-β (NDX3L+Cash, db=0.15)` | `13.14% / 12.93%` | `0.445 / 0.439` | `0.141` | `-93.1%` | `1.13×` | `14.3` | `122%` | `0.0%` |
| `O3-3X-DF-β / DV-β (db=0.01)` | `12.86%–13.62%` | `0.436–0.458` | `0.137–0.148` | `-91.8%~-93.6%` | `1.12×` | `166.4–166.9` | `250%–260%` | `0.0%` |
| `O3-3L (P3L δ=5% / 10% / DV)` | `3.22%–5.05%` | `0.209–0.273` | `0.032–0.051` | `-99.2%~-99.4%` | `0.59–0.84×` | `93.2–113.7` | `262%–710%` | `21.5%–35.5%` |
| `O3-3L-β (P3L δ=10%, Lmin=0.61×)` | `8.10% / 7.44%` | `0.336 / 0.323` | `0.081` | `-99.5%` | `1.12×` | `150.1` | `408%` | `0.0%` |

*(Unadjusted drift `Lmin=0.0×` cuts cash-pinning from `52.8%` to `16.7%–21.2%` [`O3-DF` `5.88%/5.52%`, MDD `-86.8%`; `O3-DV` `6.25%/5.83%`, MDD `-87.4%`; `O3-Asym` `6.97%/6.54%`, MDD `-83.7%`].)*

## 3. Paired Monte Carlo Win-Rates vs. `S2a Dual-HV (1×/2×)` (`C / S / M`)

| Variant | `1,000p` Stitched `5bp` | `1,000p` Stitched `20bp` | `200p` In-Path `5bp` | `200p` In-Path `20bp` | `MDD P95` (worst 5%) |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `O3-LF (Lmin=0.0×)` | `0.7 / 5.1 / 43.3%` | `0.8 / 4.9 / 43.5%` | `1.5 / 8.0 / 40.5%` | `1.5 / 6.5 / 40.0%` | `-78.4% ~ -80.1%` |
| `O3-LF-β (Lmin=1.01×)` | `37.8 / 16.8 / 1.1%` | `39.1 / 18.4 / 1.2%` | `36.5 / 18.0 / 1.0%` | `37.0 / 19.5 / 1.0%` | `-92.2% ~ -92.4%` |
| `O3-DD-β (base=0.95×)` | `35.8 / 15.7 / 1.2%` | `34.4 / 15.5 / 1.2%` | `33.5 / 16.5 / 1.0%` | `31.0 / 16.0 / 1.0%` | `-94.4% ~ -94.6%` |
| `O3-DF-β / DV-β / Asym-β` | `34.0–37.2 / 15.7–17.6 / 0.6–1.0%` | `34.2–37.8 / 16.2–19.3 / 0.6–1.0%` | `31.5–36.0 / 16.0–18.5 / 0.5–1.0%` | `31.5–36.5 / 17.5–20.0 / 0.5–1.0%` | `-91.5% ~ -93.6%` |
| `O3-3X-β` (`db=.01` & `LF db=.15`) | `33.2–36.0 / 15.5–16.7 / 0.9–1.1%` | `33.9–36.1 / 16.4–18.0 / 0.9–1.1%` | `31.0–35.5 / 14.5–16.5 / 0.5–1.0%` | `31.0–35.5 / 17.0–18.0 / 0.5–1.0%` | `-91.5% ~ -93.7%` |
| `O3-3L` (`δ=5%, 10%, DV, β`) | `10.5–30.9 / 6.8–12.2 / 0.4–2.5%` | `10.2–30.4 / 6.5–12.6 / 0.4–3.0%` | `16.0–28.0 / 8.5–14.5 / 0.0–1.5%` | `16.0–27.0 / 8.0–15.0 / 0.0–1.5%` | `-99.3% ~ -99.6%` |
