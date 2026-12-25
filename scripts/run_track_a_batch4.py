#!/usr/bin/env python3
"""
scripts/run_track_a_batch4.py — Track A Batch 4: Secular-Bear, Detrended Pool, L_max Sweep & Top 5 Re-Audit
=============================================================================================================
Executes all deferred Track A Batch 4 items per STRATEGY_BENCHMARK_SPEC.md §3.2(4) & LESSONS_LEARNED.md §3.5:
  1. Secular-bear / lost-decade stress (unadjusted NDX defaults: mu=16%, c=0.055, SR=0.65, sig_tgt=20%):
     - NDX 2000-03-24 ~ 2012-12-31 (with prior 252d warmup)
     - Nikkei 225 (data/n225_leveraged.csv, post-252d warmup)
     - FTSE 100 (data/ftse_leveraged.csv, post-252d warmup)
     - SSE Composite (data/000001_ss_leveraged.csv, post-252d warmup)
     Reports Worst MDD, Max Underwater Duration (years), CAGR, Sharpe, Avg Beta, Turnover,
     and CAGR delta vs 1x B&H & Lo Dual (20%/1.2x) at 5 bps & 20 bps.
  2. -4pp / -8pp detrended NDX pool (1986-2026, 5 bps & 20 bps) with causal filter recomputation.
  3. L_max in {1.2x, 1.4x, 1.6x, 1.8x, 2.0x} plateau sweep on NDX (1986-2026, 5/20 bps).
  4. Formal Same-Beta & MC Top 5 Re-Audit post exact R_10=0.06218128 parity:
     - 1,000 paired 20Y Stationary Block Bootstrap paths (L=126d, 5/20 bps)
     - 200-path strict in-path filter recomputation check (252d warmup)
"""

from __future__ import annotations

import argparse
import math
import multiprocessing as mp
import os
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(SCRIPT_DIR)
sys.path.insert(0, SCRIPT_DIR)

from benchmark_strategies import (  # noqa: E402
    SQRT_252,
    TRADING_DAYS_PER_YEAR,
    WARMUP_DAYS,
    _gen_paths,
    chi2_log_std_moments,
)

BIAS_10, R_10 = chi2_log_std_moments(10)
X_BAR = math.log(0.22)
PHI = 0.98
Q_BASE = 0.0005
Q_MULT = 25.0
P_INIT = 0.05
ER2_DAILY = 0.0095 / 252.0


def load_leveraged_csv(rel_path: str) -> Dict[str, Any]:
    path = os.path.join(ROOT_DIR, rel_path)
    with open(path, "r", encoding="utf-8-sig") as f:
        lines = [ln.strip() for ln in f if ln.strip() and not ln.strip().startswith("#")]
    hdr = [s.strip() for s in lines[0].split(",")]
    i_d = hdr.index("Date")
    i_r1 = hdr.index("NDX_DailyReturn")
    i_r2 = hdr.index("NDX2L_Adj_DailyReturn")
    i_rf_a = hdr.index("RF_Annual_Pct")
    i_rf_d = hdr.index("RF_Daily_Pct")

    n = len(lines) - 1
    dates = [""] * n
    r1 = [0.0] * n
    r2 = [0.0] * n
    rf_a = [0.0] * n
    rf_d = [0.0] * n
    for i in range(n):
        c = lines[i + 1].split(",")
        dates[i] = c[i_d].strip()
        r1[i] = float(c[i_r1]) / 100.0
        r2[i] = float(c[i_r2]) / 100.0
        rf_a[i] = float(c[i_rf_a]) / 100.0
        rf_d[i] = float(c[i_rf_d]) / 100.0
    return {"dates": dates, "r1": r1, "r2": r2, "rf_a": rf_a, "rf_d": rf_d, "n": n}


def detrend_series(D: Dict[str, Any], annual_shift: float) -> Dict[str, Any]:
    """Shift daily 1x returns by annual_shift/252.

    Note: Uses r2 floor -1.0 and rf_a[i]/252.0 directly (without T2's -34%
    simulation floor) as an intentional simplification for detrended stress.
    """
    daily_shift = annual_shift / TRADING_DAYS_PER_YEAR
    n = D["n"]
    r1 = [max(-0.99, D["r1"][i] + daily_shift) for i in range(n)]
    r2 = [max(-1.0, 2.0 * r1[i] - D["rf_a"][i] / 252.0 - ER2_DAILY) for i in range(n)]
    return {"dates": D["dates"], "r1": r1, "r2": r2, "rf_a": D["rf_a"], "rf_d": D["rf_d"], "n": n}


def compute_signals(r1: List[float], rf_a: List[float]) -> Dict[str, List[float]]:
    n = len(r1)
    sig_kf = [0.22] * n
    sig_dual = [0.20] * n
    rf_lag = [rf_a[0]] * n
    x_hat = X_BAR
    P = P_INIT
    val = math.exp(x_hat + 0.5 * P)

    sum10 = sumsq10 = 0.0
    sum21 = sumsq21 = 0.0
    sum125 = sumsq125 = 0.0
    hv21 = hv125 = 0.20

    for i in range(n):
        if i >= 1:
            rf_lag[i] = rf_a[i - 1]
        if i >= 21:
            m21 = sum21 / 21.0
            hv21 = math.sqrt(max(0.0, (sumsq21 - 21.0 * m21 * m21) / 20.0)) * SQRT_252
        if i >= 125:
            m125 = sum125 / 125.0
            hv125 = math.sqrt(max(0.0, (sumsq125 - 125.0 * m125 * m125) / 124.0)) * SQRT_252
        if i >= 10:
            m10 = sum10 / 10.0
            hv10 = max(0.02, math.sqrt(max(0.0, (sumsq10 - 10.0 * m10 * m10) / 9.0)) * SQRT_252)
            z = math.log(hv10) - BIAS_10
            x_pred = X_BAR + PHI * (x_hat - X_BAR)
            p_pred = PHI * PHI * P + Q_BASE
            e = z - x_pred
            S = p_pred + R_10
            if e > 2.0 * math.sqrt(S):
                p_pred = PHI * PHI * P + Q_BASE * Q_MULT
                S = p_pred + R_10
            K = p_pred / S
            x_hat = x_pred + K * e
            P = (1.0 - K) * p_pred
            val = max(0.04, min(2.50, math.exp(x_hat + 0.5 * P)))

        sig_kf[i] = val
        sig_dual[i] = max(hv21, hv125, 0.04)

        rt = r1[i]
        sum10 += rt
        sumsq10 += rt * rt
        if i >= 10:
            o = r1[i - 10]
            sum10 -= o
            sumsq10 -= o * o
        sum21 += rt
        sumsq21 += rt * rt
        if i >= 21:
            o = r1[i - 21]
            sum21 -= o
            sumsq21 -= o * o
        sum125 += rt
        sumsq125 += rt * rt
        if i >= 125:
            o = r1[i - 125]
            sum125 -= o
            sumsq125 -= o * o

    return {"sig_kf": sig_kf, "sig_dual": sig_dual, "rf_lag": rf_lag}


def target_beta(strat: str, sig: float, rf: float, l_max: float = 1.60, vol_scale: float = 1.0) -> float:
    s = sig * vol_scale
    v = s * s
    if strat == "bh1":
        return 1.0
    if strat in ("s2b_rk_kf", "s2a_rk_dual"):
        wc = max(0.0, 0.50 * (0.16 - rf) / v)
        wl = max(0.0, 0.50 * (0.16 - rf - 0.0075) / v)
        raw = wc if wc <= 1.0 else (wl if wl > 1.0 else 1.0)
        return max(0.0, min(l_max, raw))
    if strat == "s2m_mm_kf":
        return max(0.0, min(l_max, 0.055 / v))
    if strat == "s4_rate_lo":
        wc = max(0.0, (0.16 - rf) / (0.65 * s))
        wl = max(0.0, (0.16 - rf - 0.0075) / (0.65 * s))
        raw = wc if wc <= 1.0 else (wl if wl > 1.0 else 1.0)
        return max(0.0, min(l_max, raw))
    if strat == "s3a_lo_20_12":
        return max(0.0, min(1.20, 0.20 / max(0.04, s)))
    raise ValueError(strat)


def build_targets(sigs: Dict[str, List[float]], strat: str, l_max: float = 1.60, vol_scale: float = 1.0) -> List[float]:
    core = sigs["sig_kf"] if strat in ("s2b_rk_kf", "s2m_mm_kf") else sigs["sig_dual"]
    rf = sigs["rf_lag"]
    return [target_beta(strat, core[i], rf[i], l_max=l_max, vol_scale=vol_scale) for i in range(len(core))]


def simulate_range(
    D: Dict[str, Any],
    targets: List[float],
    start_idx: int,
    end_idx: int,
    cost_bps: float = 5.0,
    deadband: float = 0.15,
    is_static: bool = False,
) -> Dict[str, Any]:
    v1, v2, vc = 100.0, 0.0, 0.0
    peak = 100.0
    mdd = 0.0
    uw_cur = 0
    uw_max = 0
    to_sum = 0.0
    sum_ex = 0.0
    sum_ex2 = 0.0
    sum_b = 0.0
    prev_tv = 100.0
    cost_frac = cost_bps / 1e4
    r1, r2, rf_d = D["r1"], D["r2"], D["rf_d"]

    for i in range(start_idx, end_idx):
        gross = v1 + v2 + vc
        cur_b = (v1 + 2.0 * v2) / gross
        tgt = targets[i]
        if i == start_idx or (not is_static and abs(tgt - cur_b) >= deadband):
            t1 = tgt if tgt <= 1.0 else (2.0 - tgt)
            t2 = 0.0 if tgt <= 1.0 else (tgt - 1.0)
            tc = (1.0 - tgt) if tgt <= 1.0 else 0.0
            to_abs = 0.5 * (abs(gross * t1 - v1) + abs(gross * t2 - v2) + abs(gross * tc - vc))
            g2 = gross if i == start_idx else max(0.0, gross - to_abs * cost_frac)
            v1, v2, vc = g2 * t1, g2 * t2, g2 * tc
            if i > start_idx:
                to_sum += to_abs / gross

        v1 = max(0.0, v1 * (1.0 + r1[i]))
        v2 = max(0.0, v2 * (1.0 + r2[i]))
        vc *= (1.0 + rf_d[i])
        tv = max(1e-9, v1 + v2 + vc)
        b = (v1 + 2.0 * v2) / tv
        sum_b += b

        rp = tv / prev_tv - 1.0
        ex = rp - rf_d[i]
        sum_ex += ex
        sum_ex2 += ex * ex
        prev_tv = tv

        if tv >= peak:
            peak = tv
            uw_cur = 0
        else:
            uw_cur += 1
            if uw_cur > uw_max:
                uw_max = uw_cur
            dd = tv / peak - 1.0
            if dd < mdd:
                mdd = dd

    days = end_idx - start_idx
    yrs = days / TRADING_DAYS_PER_YEAR
    cagr = math.pow(prev_tv / 100.0, 1.0 / yrs) - 1.0
    m = sum_ex / days
    sd = math.sqrt(max(1e-12, sum_ex2 / days - m * m))
    sharpe = (m / sd) * SQRT_252
    return {
        "cagr": cagr,
        "sharpe": sharpe,
        "mdd": mdd,
        "calmar": cagr / abs(mdd) if abs(mdd) > 1e-9 else 0.0,
        "uw_yrs": uw_max / TRADING_DAYS_PER_YEAR,
        "avg_beta": sum_b / days,
        "to": to_sum / yrs,
    }


def solve_same_beta_scale(D: Dict[str, Any], sigs: Dict[str, List[float]], strat: str, target_beta_val: float, start_idx: int, end_idx: int) -> float:
    lo, hi = 0.70, 1.40
    for _ in range(22):
        mid = 0.5 * (lo + hi)
        tgts = build_targets(sigs, strat, vol_scale=mid)
        res = simulate_range(D, tgts, start_idx, end_idx, cost_bps=5.0)
        if res["avg_beta"] > target_beta_val:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


# ─────────────────────────────────────────────────────────────────────────────
# Paired MC + In-Path Filter Recompute Workers
# ─────────────────────────────────────────────────────────────────────────────

_GB: Dict[str, Any] = {}


def _init_worker(payload: Dict[str, Any]) -> None:
    global _GB
    _GB = payload


def _mc_stitched_worker(spec: Dict[str, Any]) -> Dict[str, Any]:
    D = _GB["D"]
    paths = _GB["paths"]
    tgts = spec["targets"]
    is_static = spec.get("is_static", False)
    cost_frac = spec["cost_bps"] / 1e4
    r1, r2, rf_d = D["r1"], D["r2"], D["rf_d"]
    ns = len(paths)
    cagr_a, sh_a, mdd_a = [0.0] * ns, [0.0] * ns, [0.0] * ns

    for s, path in enumerate(paths):
        v1, v2, vc = 100.0, 0.0, 0.0
        peak, mdd, prev_tv = 100.0, 0.0, 100.0
        sum_ex = sum_ex2 = 0.0
        for step, idx in enumerate(path):
            gross = v1 + v2 + vc
            cur_b = (v1 + 2.0 * v2) / gross
            tgt = tgts[idx]
            if step == 0 or (not is_static and abs(tgt - cur_b) >= 0.15):
                t1 = tgt if tgt <= 1.0 else (2.0 - tgt)
                t2 = 0.0 if tgt <= 1.0 else (tgt - 1.0)
                tc = (1.0 - tgt) if tgt <= 1.0 else 0.0
                to_abs = 0.5 * (abs(gross * t1 - v1) + abs(gross * t2 - v2) + abs(gross * tc - vc))
                g2 = gross if step == 0 else max(0.0, gross - to_abs * cost_frac)
                v1, v2, vc = g2 * t1, g2 * t2, g2 * tc
            v1 = max(0.0, v1 * (1.0 + r1[idx]))
            v2 = max(0.0, v2 * (1.0 + r2[idx]))
            vc *= (1.0 + rf_d[idx])
            tv = max(1e-9, v1 + v2 + vc)
            rp = tv / prev_tv - 1.0
            ex = rp - rf_d[idx]
            sum_ex += ex
            sum_ex2 += ex * ex
            prev_tv = tv
            if tv > peak:
                peak = tv
            dd = tv / peak - 1.0
            if dd < mdd:
                mdd = dd
        yrs = len(path) / TRADING_DAYS_PER_YEAR
        cagr_a[s] = math.pow(prev_tv / 100.0, 1.0 / yrs) - 1.0
        m = sum_ex / len(path)
        sd = math.sqrt(max(1e-12, sum_ex2 / len(path) - m * m))
        sh_a[s] = (m / sd) * SQRT_252
        mdd_a[s] = mdd
    return {"key": spec["key"], "cost_bps": spec["cost_bps"], "cagr": cagr_a, "sh": sh_a, "mdd": mdd_a}


def _mc_inpath_worker(spec: Dict[str, Any]) -> Dict[str, Any]:
    D = _GB["D"]
    paths = _GB["paths"]
    strat = spec["strat"]
    vol_scale = spec.get("vol_scale", 1.0)
    cost_frac = spec["cost_bps"] / 1e4
    warm = WARMUP_DAYS
    r1, r2, rf_d, rf_a = D["r1"], D["r2"], D["rf_d"], D["rf_a"]
    ns = len(paths)
    cagr_a, sh_a, mdd_a = [0.0] * ns, [0.0] * ns, [0.0] * ns

    for s, path in enumerate(paths):
        x_hat, P = X_BAR, P_INIT
        sig_kf = math.exp(x_hat + 0.5 * P)
        hv21 = hv125 = 0.20
        r_buf = [0.0] * len(path)
        v1, v2, vc = 100.0, 0.0, 0.0
        peak, mdd, prev_tv = 100.0, 0.0, 100.0
        sum_ex = sum_ex2 = 0.0
        eval_days = len(path) - warm

        for t, idx in enumerate(path):
            if t >= 21:
                w21 = r_buf[t - 21:t]
                m21 = sum(w21) / 21.0
                ss21 = sum((u - m21) ** 2 for u in w21)
                hv21 = math.sqrt(ss21 / 20.0) * SQRT_252
            if t >= 125:
                w125 = r_buf[t - 125:t]
                m125 = sum(w125) / 125.0
                ss125 = sum((u - m125) ** 2 for u in w125)
                hv125 = math.sqrt(ss125 / 124.0) * SQRT_252
            if t >= 10:
                win = r_buf[t - 10:t]
                m10 = sum(win) / 10.0
                ss10 = sum((u - m10) ** 2 for u in win)
                hv10 = max(0.02, math.sqrt(ss10 / 9.0) * SQRT_252)
                z = math.log(hv10) - BIAS_10
                x_pred = X_BAR + PHI * (x_hat - X_BAR)
                p_pred = PHI * PHI * P + Q_BASE
                e = z - x_pred
                S = p_pred + R_10
                if e > 2.0 * math.sqrt(S):
                    p_pred = PHI * PHI * P + Q_BASE * Q_MULT
                    S = p_pred + R_10
                K = p_pred / S
                x_hat = x_pred + K * e
                P = (1.0 - K) * p_pred
                sig_kf = max(0.04, min(2.50, math.exp(x_hat + 0.5 * P)))
            sig_dual = max(hv21, hv125, 0.04)

            if t >= warm:
                rf_t = rf_a[path[t - 1]]
                sig_use = sig_kf if strat in ("s2b_rk_kf", "s2m_mm_kf") else sig_dual
                tgt = target_beta(strat, sig_use, rf_t, vol_scale=vol_scale)
                gross = v1 + v2 + vc
                cur_b = (v1 + 2.0 * v2) / gross
                if t == warm or abs(tgt - cur_b) >= 0.15:
                    t1 = tgt if tgt <= 1.0 else (2.0 - tgt)
                    t2 = 0.0 if tgt <= 1.0 else (tgt - 1.0)
                    tc = (1.0 - tgt) if tgt <= 1.0 else 0.0
                    to_abs = 0.5 * (abs(gross * t1 - v1) + abs(gross * t2 - v2) + abs(gross * tc - vc))
                    g2 = gross if t == warm else max(0.0, gross - to_abs * cost_frac)
                    v1, v2, vc = g2 * t1, g2 * t2, g2 * tc
                v1 = max(0.0, v1 * (1.0 + r1[idx]))
                v2 = max(0.0, v2 * (1.0 + r2[idx]))
                vc *= (1.0 + rf_d[idx])
                tv = max(1e-9, v1 + v2 + vc)
                rp = tv / prev_tv - 1.0
                ex = rp - rf_d[idx]
                sum_ex += ex
                sum_ex2 += ex * ex
                prev_tv = tv
                if tv > peak:
                    peak = tv
                dd = tv / peak - 1.0
                if dd < mdd:
                    mdd = dd

            r_buf[t] = r1[idx]

        yrs = eval_days / TRADING_DAYS_PER_YEAR
        cagr_a[s] = math.pow(prev_tv / 100.0, 1.0 / yrs) - 1.0
        m = sum_ex / eval_days
        sd = math.sqrt(max(1e-12, sum_ex2 / eval_days - m * m))
        sh_a[s] = (m / sd) * SQRT_252
        mdd_a[s] = mdd
    return {"key": spec["key"], "cost_bps": spec["cost_bps"], "cagr": cagr_a, "sh": sh_a, "mdd": mdd_a}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sims", type=int, default=1000)
    parser.add_argument("--in-path-sims", type=int, default=200)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    t0 = time.time()

    top5 = [
        ("s2b_rk_kf",    "S2b Rate-Kelly KF (1.0x)", False),
        ("s2a_rk_dual",  "S2a Rate-Kelly Dual-HV",   False),
        ("s2m_mm_kf",    "S2m Moreira-Muir KF",      False),
        ("s4_rate_lo",   "S4 Rate-Lo Dual-HV",       False),
        ("s3a_lo_20_12", "S3a Lo 20%/1.2x Dual",     False),
        ("bh1",          "1x Buy & Hold",            True),
    ]

    # ── 1. Secular-Bear / Lost-Decade Stress ────────────────────────────────
    print("=== 1. SECULAR-BEAR / LOST-DECADE STRESS (Unadjusted NDX Defaults, 5bp / 20bp) ===")
    ndx = load_leveraged_csv("data/ndx_leveraged.csv")
    sb_markets = [
        ("NDX 2000-2012", ndx, "2000-03-24", "2012-12-31"),
        ("Nikkei 225",    load_leveraged_csv("data/n225_leveraged.csv"), None, None),
        ("FTSE 100",      load_leveraged_csv("data/ftse_leveraged.csv"), None, None),
        ("SSE Composite", load_leveraged_csv("data/000001_ss_leveraged.csv"), None, None),
    ]

    for mname, Dm, sd, ed in sb_markets:
        sigs = compute_signals(Dm["r1"], Dm["rf_a"])
        si = next(i for i, d in enumerate(Dm["dates"]) if d >= sd) if sd else WARMUP_DAYS
        ei = next((i for i, d in enumerate(Dm["dates"]) if d > ed), Dm["n"]) if ed else Dm["n"]
        yrs = (ei - si) / TRADING_DAYS_PER_YEAR
        print(f"\n--- {mname} ({Dm['dates'][si]} ~ {Dm['dates'][ei-1]}, {yrs:.1f}y) ---")
        rows_m = {}
        for sk, slbl, is_st in top5:
            tgts = build_targets(sigs, sk)
            r5 = simulate_range(Dm, tgts, si, ei, cost_bps=5.0, is_static=is_st)
            r20 = simulate_range(Dm, tgts, si, ei, cost_bps=20.0, is_static=is_st)
            rows_m[sk] = (r5, r20)
        bh_cagr5 = rows_m["bh1"][0]["cagr"]
        lo_cagr5 = rows_m["s3a_lo_20_12"][0]["cagr"]
        for sk, slbl, _ in top5:
            r5, r20 = rows_m[sk]
            print(
                f"  {slbl:<24} | 5bp CAGR {r5['cagr']*100:5.2f}% (vs1x {(r5['cagr']-bh_cagr5)*100:+5.2f}pp, vsLo {(r5['cagr']-lo_cagr5)*100:+5.2f}pp) | "
                f"Sh {r5['sharpe']:5.3f} | MDD {r5['mdd']*100:5.1f}% | UW {r5['uw_yrs']:4.1f}y | Avgβ {r5['avg_beta']:4.2f}x | TO {r5['to']*100:3.0f}% | 20bp {r20['cagr']*100:5.2f}%/Sh{r20['sharpe']:.3f}"
            )

    # ── 2. -4pp / -8pp Detrended NDX Pool (1986-2026) ───────────────────────
    print("\n=== 2. DETRENDED NDX POOL (-4pp / -8pp Annual Drift, 1986-2026, 5bp / 20bp) ===")
    for shift in (-0.04, -0.08):
        Dd = detrend_series(ndx, shift)
        sigs_d = compute_signals(Dd["r1"], Dd["rf_a"])
        print(f"\n--- NDX Detrended {shift*100:+.0f}pp/yr ---")
        for sk, slbl, is_st in top5:
            tgts = build_targets(sigs_d, sk)
            r5 = simulate_range(Dd, tgts, WARMUP_DAYS, Dd["n"], cost_bps=5.0, is_static=is_st)
            r20 = simulate_range(Dd, tgts, WARMUP_DAYS, Dd["n"], cost_bps=20.0, is_static=is_st)
            print(
                f"  {slbl:<24} | 5bp {r5['cagr']*100:5.2f}% / Sh {r5['sharpe']:5.3f} / MDD {r5['mdd']*100:5.1f}% / UW {r5['uw_yrs']:4.1f}y / Avgβ {r5['avg_beta']:4.2f}x / TO {r5['to']*100:3.0f}% | "
                f"20bp {r20['cagr']*100:5.2f}% / Sh {r20['sharpe']:5.3f}"
            )

    # ── 3. L_max Plateau Sweep ({1.2x, 1.4x, 1.6x, 1.8x, 2.0x}) ─────────────
    print("\n=== 3. L_max PLATEAU SWEEP (NDX 1986-2026, 5bp / 20bp) ===")
    sigs_ndx = compute_signals(ndx["r1"], ndx["rf_a"])
    for sk, slbl, _ in top5[:3]:
        print(f"\n--- {slbl} ---")
        for lmax in (1.20, 1.40, 1.60, 1.80, 2.00):
            tgts = build_targets(sigs_ndx, sk, l_max=lmax)
            r5 = simulate_range(ndx, tgts, WARMUP_DAYS, ndx["n"], cost_bps=5.0)
            r20 = simulate_range(ndx, tgts, WARMUP_DAYS, ndx["n"], cost_bps=20.0)
            print(
                f"  L_max={lmax:.1f}x | 5bp {r5['cagr']*100:5.2f}% / Sh {r5['sharpe']:5.3f} / Cal {r5['calmar']:5.3f} / MDD {r5['mdd']*100:5.1f}% / Avgβ {r5['avg_beta']:4.2f}x / TO {r5['to']*100:3.0f}% | "
                f"20bp {r20['cagr']*100:5.2f}% / Sh {r20['sharpe']:5.3f}"
            )

    # ── 4. Formal Same-Beta & MC Top 5 Re-Audit (Post R_10=0.06218128 Parity) ─
    print("\n=== 4. TOP 5 RE-AUDIT POST R_10=0.06218128 PARITY (NDX 1986-2026) ===")
    s2a_tgts = build_targets(sigs_ndx, "s2a_rk_dual")
    s2a_5 = simulate_range(ndx, s2a_tgts, WARMUP_DAYS, ndx["n"], cost_bps=5.0)
    sb_scale_s2b = solve_same_beta_scale(ndx, sigs_ndx, "s2b_rk_kf", s2a_5["avg_beta"], WARMUP_DAYS, ndx["n"])
    sb_scale_s2m = solve_same_beta_scale(ndx, sigs_ndx, "s2m_mm_kf", s2a_5["avg_beta"], WARMUP_DAYS, ndx["n"])
    print(f"  [Same-Beta Target = S2a Dual-HV Avgβ {s2a_5['avg_beta']:.3f}x] S2b scale={sb_scale_s2b:.4f}, S2m scale={sb_scale_s2m:.4f}")

    audit_arms = [
        ("s2a_rk_dual",  "S2a Rate-Kelly Dual-HV",    1.0,          False),
        ("s2b_rk_kf",    "S2b Rate-Kelly KF (1.0x)",  1.0,          False),
        ("s2b_rk_kf_sb", "S2b-β Rate-Kelly KF 同β",   sb_scale_s2b, False),
        ("s2m_mm_kf",    "S2m Moreira-Muir KF (1.0x)",1.0,          False),
        ("s2m_mm_kf_sb", "S2m-β Moreira-Muir KF 同β", sb_scale_s2m, False),
        ("s4_rate_lo",   "S4 Rate-Lo Dual-HV",        1.0,          False),
        ("s3a_lo_20_12", "S3a Lo 20%/1.2x Dual",      1.0,          False),
    ]

    for ak, albl, sc, is_st in audit_arms:
        base_sk = "s2b_rk_kf" if ak == "s2b_rk_kf_sb" else ("s2m_mm_kf" if ak == "s2m_mm_kf_sb" else ak)
        tgts = build_targets(sigs_ndx, base_sk, vol_scale=sc)
        r5 = simulate_range(ndx, tgts, WARMUP_DAYS, ndx["n"], cost_bps=5.0, is_static=is_st)
        r20 = simulate_range(ndx, tgts, WARMUP_DAYS, ndx["n"], cost_bps=20.0, is_static=is_st)
        print(
            f"  {albl:<26} | 5bp {r5['cagr']*100:5.2f}% / Sh {r5['sharpe']:5.3f} / Cal {r5['calmar']:5.3f} / MDD {r5['mdd']*100:5.1f}% / Avgβ {r5['avg_beta']:4.2f}x / TO {r5['to']*100:3.0f}% | "
            f"20bp {r20['cagr']*100:5.2f}% / Sh {r20['sharpe']:5.3f}"
        )

    # 1,000-path Stitched Paired MC vs S2a Dual-HV
    paths = _gen_paths(ndx["n"], WARMUP_DAYS, args.sims, 20, 126, args.seed)
    tasks = []
    for bps in (5.0, 20.0):
        for ak, _, sc, is_st in audit_arms:
            base_sk = "s2b_rk_kf" if ak == "s2b_rk_kf_sb" else ("s2m_mm_kf" if ak == "s2m_mm_kf_sb" else ak)
            tasks.append({
                "key": ak, "targets": build_targets(sigs_ndx, base_sk, vol_scale=sc),
                "is_static": is_st, "cost_bps": bps,
            })
    with mp.Pool(min(mp.cpu_count() or 2, len(tasks)), initializer=_init_worker, initargs=({"D": ndx, "paths": paths},)) as pool:
        mc_out = pool.map(_mc_stitched_worker, tasks)
    mc_map = {(m["key"], m["cost_bps"]): m for m in mc_out}

    def _pct(vals: List[float], q: float) -> float:
        s = sorted(vals)
        pos = q * (len(s) - 1)
        lo = int(math.floor(pos))
        hi = min(len(s) - 1, lo + 1)
        return s[lo] + (pos - lo) * (s[hi] - s[lo])

    print(f"\n--- Paired MC Win-Rates & Marginal Quantiles vs S2a Dual-HV ({args.sims} paths x 20Y, L=126) ---")
    for ak, albl, _, _ in audit_arms:
        parts = []
        for bps in (5.0, 20.0):
            c0 = mc_map[("s2a_rk_dual", bps)]
            m = mc_map[(ak, bps)]
            c_q = (_pct(m["cagr"], 0.05) * 100, _pct(m["cagr"], 0.50) * 100, _pct(m["cagr"], 0.95) * 100)
            m_q = (_pct(m["mdd"], 0.50) * 100, _pct(m["mdd"], 0.05) * 100)  # P50 & P95 worst (5th pct of negative MDD)
            s_50 = _pct(m["sh"], 0.50)
            if ak == "s2a_rk_dual":
                parts.append(f"{int(bps)}bp C[P5/50/95]: {c_q[0]:4.1f}/{c_q[1]:4.1f}/{c_q[2]:4.1f}% Sh50 {s_50:.3f} MDD[50/95]: {m_q[0]:5.1f}/{m_q[1]:5.1f}%")
            else:
                wc = sum(1 for i in range(args.sims) if m["cagr"][i] > c0["cagr"][i]) / args.sims * 100.0
                ws = sum(1 for i in range(args.sims) if m["sh"][i] > c0["sh"][i]) / args.sims * 100.0
                wm = sum(1 for i in range(args.sims) if m["mdd"][i] > c0["mdd"][i]) / args.sims * 100.0
                parts.append(f"{int(bps)}bp C/S/M: {wc:4.1f}/{ws:4.1f}/{wm:4.1f}% (C50 {c_q[1]:4.1f}% M95 {m_q[1]:5.1f}%)")
        print(f"  {albl:<26} | " + " | ".join(parts))

    # 200-path Strict In-Path Filter Recompute Check (exact same 20Y paths + 252d warmup prefix)
    warm_prefixes = _gen_paths(ndx["n"], WARMUP_DAYS, args.in_path_sims, 1, 126, args.seed + 1)
    inpath_paths = [warm_prefixes[s][:WARMUP_DAYS] + paths[s] for s in range(args.in_path_sims)]
    in_tasks = []
    for bps in (5.0, 20.0):
        for ak, _, sc, _ in audit_arms:
            base_sk = "s2b_rk_kf" if ak == "s2b_rk_kf_sb" else ("s2m_mm_kf" if ak == "s2m_mm_kf_sb" else ak)
            in_tasks.append({"key": ak, "strat": base_sk, "vol_scale": sc, "cost_bps": bps})
    with mp.Pool(min(mp.cpu_count() or 2, len(in_tasks)), initializer=_init_worker, initargs=({"D": ndx, "paths": inpath_paths},)) as pool:
        in_out = pool.map(_mc_inpath_worker, in_tasks)
    in_map = {(m["key"], m["cost_bps"]): m for m in in_out}

    print(f"\n--- Strict In-Path Filter Recompute vs S2a Dual-HV ({args.in_path_sims} matched paths x 20Y + 252d warmup) ---")
    for ak, albl, _, _ in audit_arms:
        parts = []
        for bps in (5.0, 20.0):
            c0 = in_map[("s2a_rk_dual", bps)]
            m = in_map[(ak, bps)]
            c_q = (_pct(m["cagr"], 0.05) * 100, _pct(m["cagr"], 0.50) * 100, _pct(m["cagr"], 0.95) * 100)
            m_q = (_pct(m["mdd"], 0.50) * 100, _pct(m["mdd"], 0.05) * 100)
            s_50 = _pct(m["sh"], 0.50)
            if ak == "s2a_rk_dual":
                parts.append(f"{int(bps)}bp C[P5/50/95]: {c_q[0]:4.1f}/{c_q[1]:4.1f}/{c_q[2]:4.1f}% Sh50 {s_50:.3f} MDD[50/95]: {m_q[0]:5.1f}/{m_q[1]:5.1f}%")
            else:
                wc = sum(1 for i in range(args.in_path_sims) if m["cagr"][i] > c0["cagr"][i]) / args.in_path_sims * 100.0
                ws = sum(1 for i in range(args.in_path_sims) if m["sh"][i] > c0["sh"][i]) / args.in_path_sims * 100.0
                wm = sum(1 for i in range(args.in_path_sims) if m["mdd"][i] > c0["mdd"][i]) / args.in_path_sims * 100.0
                parts.append(f"{int(bps)}bp C/S/M: {wc:4.1f}/{ws:4.1f}/{wm:4.1f}% (C50 {c_q[1]:4.1f}% M95 {m_q[1]:5.1f}%)")
        print(f"  {albl:<26} | " + " | ".join(parts))

    print(f"\n[Done] Track A Batch 4 completed in {time.time() - t0:.2f}s")


if __name__ == "__main__":
    main()
