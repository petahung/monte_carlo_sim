#!/usr/bin/env python3
"""
run_mu_ab_experiment.py — Causal μ-Estimation A/B Experiment (NDX + Global Markets)
===================================================================================
Empirically tests 6 causal expected-return (μ) estimation methods for Rate-Kelly
(using the frozen KF-Smooth↑ ×1.113 volatility core, k=0.50, s=0.75%, δ=15%,
L_max=1.6×, 5 bps one-way cost), all evaluated on the IDENTICAL post-6Y strictly
out-of-sample window per market (zero look-ahead bias):

  1. fixed_16 : Fixed μ = 16% (NDX default)
  2. first6y  : Static first-6Y (1,512d) arithmetic mean μ
  3. roll5y   : Causal rolling 5Y (1,260d) arithmetic mean μ_{t-1}
  4. roll10y  : Causal rolling 10Y (2,520d, expanding up to 10Y) arithmetic mean μ_{t-1}
  5. expand   : Causal expanding arithmetic mean μ_{t-1} (day 0 .. t-1)
  6. shrink   : Bayesian Normal-Normal shrinkage posterior toward (rf_{t-1} + 6%),
                prior strength T0 = 10 years: w_data = T / (T + T0)

Controls: S0a (1× Buy & Hold) and S3a (μ-free Lo 20%/1.2× Dual-HV).
Output: reports/mu_ab_results.json
"""

from __future__ import annotations

import json
import math
import os
import sys
import time
from typing import Any, Dict, List

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(SCRIPT_DIR)
DATA_DIR = os.path.join(ROOT_DIR, "data")
REPORTS_DIR = os.path.join(ROOT_DIR, "reports")
sys.path.insert(0, SCRIPT_DIR)

import benchmark_strategies as bs  # noqa: E402
from benchmark_strategies import (  # noqa: E402
    Dataset,
    KFSpec,
    SQRT_252,
    StratDef,
    TRADING_DAYS_PER_YEAR,
    beta_to_alloc,
    compute_kalman_vol,
    simulate_historical,
)
from run_cross_market_check import (  # noqa: E402
    FROZEN_KFS_MULT,
    MU_EST_DAYS,
    load_cross_market_dataset,
)

ALL_MARKETS = [
    {"id": "ndx",     "name": "NDX (Nasdaq 100)", "region": "美國科技", "file": "ndx_leveraged.csv"},
    {"id": "sp500tr", "name": "S&P 500 TR",       "region": "美國大盤", "file": "sp500tr_leveraged.csv"},
    {"id": "vt",      "name": "VT 全球股市",       "region": "全球",     "file": "vt_leveraged.csv"},
    {"id": "taiex",   "name": "TAIEX TR",         "region": "台灣",     "file": "ir0001_tw_leveraged.csv"},
    {"id": "tw0050",  "name": "元大台50 TR",       "region": "台灣",     "file": "0050_tw_leveraged.csv"},
    {"id": "n225",    "name": "Nikkei 225",       "region": "日本",     "file": "n225_leveraged.csv"},
    {"id": "hsi",     "name": "Hang Seng",        "region": "中國香港", "file": "hsi_leveraged.csv"},
    {"id": "sse",     "name": "SSE Composite",    "region": "中國A股",  "file": "000001_ss_leveraged.csv"},
    {"id": "gdaxi",   "name": "DAX TR",           "region": "歐洲德國", "file": "gdaxi_leveraged.csv"},
    {"id": "ftse",    "name": "FTSE 100",         "region": "歐洲英國", "file": "ftse_leveraged.csv"},
    {"id": "fchi",    "name": "CAC 40",           "region": "歐洲法國", "file": "fchi_leveraged.csv"},
]


def build_mu_series(D: Dataset) -> Dict[str, List[float]]:
    """Build strictly t-1 causal annualized arithmetic μ_t series for all 6 methods."""
    n = D.n
    r = D.ndx_r
    rf = D.rf_ann_lag

    csum = [0.0] * (n + 1)
    for i in range(n):
        csum[i + 1] = csum[i] + r[i]

    mu_6y_val = (csum[MU_EST_DAYS] / MU_EST_DAYS) * 252.0
    w5 = 5 * 252
    w10 = 10 * 252
    t0_days = 10.0 * 252.0

    fixed_16 = [0.16] * n
    first6y = [mu_6y_val] * n
    roll5y = [0.10] * n
    roll10y = [0.10] * n
    expand = [0.10] * n
    shrink = [0.10] * n

    for t in range(1, n):
        # Strictly uses returns[0 .. t-1] -> csum[t]
        exp_mu = (csum[t] / t) * 252.0
        expand[t] = exp_mu

        l5 = min(t, w5)
        roll5y[t] = ((csum[t] - csum[t - l5]) / l5) * 252.0

        l10 = min(t, w10)
        roll10y[t] = ((csum[t] - csum[t - l10]) / l10) * 252.0

        prior_mu = (rf[t] if math.isfinite(rf[t]) else 0.04) + 0.06
        w_data = t / (t + t0_days)
        shrink[t] = w_data * exp_mu + (1.0 - w_data) * prior_mu

    return {
        "fixed_16": fixed_16,
        "first6y": first6y,
        "roll5y": roll5y,
        "roll10y": roll10y,
        "expand": expand,
        "shrink": shrink,
    }


def simulate_rate_kelly_timevarying_mu(
    D: Dataset,
    vol_arr: List[float],
    mu_arr: List[float],
    start_idx: int,
    kelly_k: float = 0.50,
    borrow_spread: float = 0.0075,
    l_max: float = 1.60,
    deadband: float = 0.15,
    tx_bps: float = 5.0,
) -> Dict[str, float]:
    """Strictly causal Rate-Kelly simulation with time-varying μ_{t-1}."""
    length = D.n - start_idx
    yrs = length / TRADING_DAYS_PER_YEAR
    tx_rate = tx_bps / 10000.0

    v0, v1, v2, v3 = 100.0, 0.0, 0.0, 0.0
    prev_tv = 100.0
    peak = 100.0
    max_dd = 0.0
    trade_cnt = 0
    to_sum = 0.0
    sum_ex = sum_ex2 = beta_sum = 0.0

    for i in range(length):
        ri = start_idx + i
        sig = max(vol_arr[ri] if math.isfinite(vol_arr[ri]) else 0.20, 0.04)
        rf = D.rf_ann_lag[ri] if math.isfinite(D.rf_ann_lag[ri]) else 0.04
        mu = mu_arr[ri]
        v = sig * sig
        w_c = max(0.0, kelly_k * (mu - rf) / v)
        w_l = max(0.0, kelly_k * (mu - (rf + borrow_spread)) / v)
        w_tgt = max(0.0, min(l_max, w_c if w_c <= 1.0 else (w_l if w_l > 1.0 else 1.0)))

        gross = v0 + v1 + v2 + v3
        cur_b = (v0 + 2.0 * v1 + 3.0 * v2) / gross if gross > 1e-9 else 0.0
        if i == 0 or abs(w_tgt - cur_b) >= deadband:
            t0, t1, t2, t3 = beta_to_alloc(w_tgt)
            to_abs = 0.5 * (abs(gross * t0 - v0) + abs(gross * t1 - v1) + abs(gross * t2 - v2) + abs(gross * t3 - v3))
            g2 = gross if i == 0 else max(0.0, gross - to_abs * tx_rate)
            v0, v1, v2, v3 = g2 * t0, g2 * t1, g2 * t2, g2 * t3
            if i > 0:
                trade_cnt += 1
                to_sum += to_abs / max(gross, 1e-9)

        v0 = max(0.0, v0 * (1.0 + D.ndx_r[ri]))
        v1 = max(0.0, v1 * (1.0 + D.ndx_2l_r[ri]))
        v2 = max(0.0, v2 * (1.0 + D.ndx_3l_r[ri]))
        v3 = max(0.0, v3 * (1.0 + D.rf_d[ri]))
        tv = max(1e-9, v0 + v1 + v2 + v3)

        rp = tv / prev_tv - 1.0
        ex = rp - D.rf_d[ri]
        sum_ex += ex
        sum_ex2 += ex * ex
        beta_sum += (v0 + 2.0 * v1 + 3.0 * v2) / tv
        prev_tv = tv
        if tv > peak:
            peak = tv
        else:
            dd = (peak - tv) / peak
            if dd > max_dd:
                max_dd = dd

    end_mul = prev_tv / 100.0
    cagr = (math.pow(max(end_mul, 1e-9), 1.0 / yrs) - 1.0) * 100.0
    m_ex = sum_ex / length
    v_ex = max(0.0, (sum_ex2 - length * m_ex * m_ex) / max(length - 1, 1))
    sharpe = (m_ex / math.sqrt(v_ex)) * SQRT_252 if v_ex > 1e-18 else 0.0
    calmar = (cagr / 100.0) / max_dd if max_dd > 1e-9 else 0.0

    return {
        "end_mul": round(end_mul, 2),
        "cagr": round(cagr, 2),
        "sharpe": round(sharpe, 3),
        "calmar": round(calmar, 3),
        "mdd": round(max_dd * 100.0, 1),
        "avg_beta": round(beta_sum / length, 2),
        "trades_per_yr": round(trade_cnt / yrs, 1),
        "to_pct": round((to_sum / yrs) * 100.0, 0),
    }


def main() -> None:
    t0 = time.time()
    methods = [
        ("fixed_16", "固定 μ=16%"),
        ("first6y",  "前6年靜態 μ"),
        ("roll5y",   "滾動 5Y μ_t"),
        ("roll10y",  "滾動 10Y μ_t"),
        ("expand",   "擴展窗口 μ_t"),
        ("shrink",   "貝葉斯收縮 (→rf+6%)"),
    ]
    rows = []
    print("=== μ-ESTIMATION A/B EXPERIMENT (KF-Smooth↑×1.113, Rate-Kelly δ=15%, Strictly OOS post-6Y) ===")
    for m in ALL_MARKETS:
        path = os.path.join(DATA_DIR, m["file"])
        if not os.path.exists(path):
            print(f"  [SKIP] {m['name']} ({m['file']}) missing")
            continue
        D = bs.load_dataset() if m["id"] == "ndx" else load_cross_market_dataset(path)
        if D.n <= MU_EST_DAYS + 252:
            continue

        kf_smooth, _ = compute_kalman_vol(D, KFSpec("kf_smooth", "KF-Smooth↑(10d)", obs_window=10, phi=0.98, q_base=0.0005, q_crisis_mult=25.0, asym_up_only=True))
        vol_kfs_sb = [v * FROZEN_KFS_MULT for v in kf_smooth]
        mu_map = build_mu_series(D)
        oos_start = D.dates[MU_EST_DAYS]

        bh = simulate_historical(D, D.sigma_dual_lag, StratDef("bh", "S0a", "1x B&H", "bh", "dual_hv", "無濾波"), start_date=oos_start)
        lo20 = simulate_historical(D, D.sigma_dual_lag, StratDef("lo20", "S3a", "Lo 20%", "lo", "dual_hv", "Dual-HV", deadband=0.15, vol_target=0.20, l_max=1.20), start_date=oos_start)

        res_m: Dict[str, Any] = {
            "bh": {"cagr": round(bh["cagr"], 2), "sharpe": round(bh["sharpe"], 3), "mdd": round(bh["mdd"], 1), "calmar": round(bh["calmar"], 3), "avg_beta": 1.0, "to_pct": 0.0},
            "lo20": {"cagr": round(lo20["cagr"], 2), "sharpe": round(lo20["sharpe"], 3), "mdd": round(lo20["mdd"], 1), "calmar": round(lo20["calmar"], 3), "avg_beta": round(lo20["avg_beta"], 2), "to_pct": round(lo20["ann_turnover_pct"], 0)},
        }
        for mk, _ in methods:
            res_m[mk] = simulate_rate_kelly_timevarying_mu(D, vol_kfs_sb, mu_map[mk], MU_EST_DAYS)

        rows.append({
            **m,
            "oos_start": oos_start,
            "oos_end": D.dates[-1],
            "oos_years": round((D.n - MU_EST_DAYS) / 252.0, 1),
            "mu_6y_pct": round(mu_map["first6y"][MU_EST_DAYS] * 100.0, 2),
            "res": res_m,
        })
        print(
            f"  {m['name']:<16} ({(D.n-MU_EST_DAYS)/252:4.1f}y) | "
            f"1x:{res_m['bh']['sharpe']:.2f}/-{res_m['bh']['mdd']:4.0f}% | "
            f"Fix16:{res_m['fixed_16']['sharpe']:.2f}/-{res_m['fixed_16']['mdd']:4.0f}% | "
            f"6Y:{res_m['first6y']['sharpe']:.2f}/-{res_m['first6y']['mdd']:4.0f}% | "
            f"R5Y:{res_m['roll5y']['sharpe']:.2f}/-{res_m['roll5y']['mdd']:4.0f}% | "
            f"R10Y:{res_m['roll10y']['sharpe']:.2f}/-{res_m['roll10y']['mdd']:4.0f}% | "
            f"Exp:{res_m['expand']['sharpe']:.2f}/-{res_m['expand']['mdd']:4.0f}% | "
            f"Shrk:{res_m['shrink']['sharpe']:.2f}/-{res_m['shrink']['mdd']:4.0f}%"
        )

    # Compute cross-market average Sharpe / MDD / Calmar / Beta / Turnover (single-path 5 bps diagnostic screen)
    summary = {}
    for mk in ["bh", "lo20"] + [k for k, _ in methods]:
        summary[mk] = {
            "avg_cagr": round(sum(x["res"][mk]["cagr"] for x in rows) / len(rows), 2),
            "avg_sharpe": round(sum(x["res"][mk]["sharpe"] for x in rows) / len(rows), 3),
            "avg_mdd": round(sum(x["res"][mk]["mdd"] for x in rows) / len(rows), 1),
            "avg_calmar": round(sum(x["res"][mk]["calmar"] for x in rows) / len(rows), 3),
            "avg_beta": round(sum(x["res"][mk]["avg_beta"] for x in rows) / len(rows), 2),
            "avg_to_pct": round(sum(x["res"][mk]["to_pct"] for x in rows) / len(rows), 0),
        }
    print("\n--- CROSS-MARKET EQUAL-WEIGHTED AVERAGE (Single-Path 5 bps Diagnostic Screen) ---")
    for mk, s in summary.items():
        print(f"  {mk:<10} | Avg CAGR {s['avg_cagr']:5.2f}% | Avg Sh {s['avg_sharpe']:.3f} | Avg Cal {s['avg_calmar']:.3f} | Avg MDD -{s['avg_mdd']:4.1f}% | Avg β {s['avg_beta']:.2f}× | Avg TO {s['avg_to_pct']:4.0f}%")

    os.makedirs(REPORTS_DIR, exist_ok=True)
    out = os.path.join(REPORTS_DIR, "mu_ab_results.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"methods": methods, "markets": rows, "summary": summary}, f, ensure_ascii=False, separators=(",", ":"))
    print(f"[Done] Saved {out} ({time.time()-t0:.1f}s)")


if __name__ == "__main__":
    main()
