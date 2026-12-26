#!/usr/bin/env python3
"""
scripts/run_blending_eval.py — Multi-Strategy & Dynamic+Static Blending Validation
===================================================================================
Evaluates weighted strategy blending (matching gas/BetaMonitor.gs `Rules` syntax)
under canonical repo SSOT protocol:
  - NDX 1986-09-25 ~ latest (after 252d warmup), strict t-1 causality
  - Exact chi^2(9) R_10 = 0.06218128, unadjusted 1.0x KF-Smooth↑
  - Canonical 1x/2x/Cash ETF engine (0.95% 2x ER, 0.75% spread, delta=0.15)
  - Dual friction stress: 5 bps & 20 bps one-way cost
  - Same-Beta static matched excess Sharpe control (eliminates leverage confound)
  - 1,000 paired 20Y Stationary Block Bootstrap MC paths (L=126d) vs 100% S2b
  - Recent 5Y (2021-2026), 3Y (2023-12~2026-12) V-reversal & 5-crisis MDD breakdown
"""

from __future__ import annotations

import math
import os
import sys
from typing import Any, Dict, List, Tuple

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPT_DIR)

from benchmark_strategies import SQRT_252, TRADING_DAYS_PER_YEAR, WARMUP_DAYS, _gen_paths
from run_track_a_batch4 import build_targets, compute_signals, load_leveraged_csv, simulate_range


def blend_targets(components: List[Tuple[float, List[float]]]) -> List[float]:
    n = len(components[0][1])
    w_sum = sum(w for w, _ in components)
    return [sum((w / w_sum) * seq[i] for w, seq in components) for i in range(n)]


def sim_mc_path(
    r1: List[float],
    r2: List[float],
    rf_d: List[float],
    tgt: List[float],
    idx: List[int],
    cost_bps: float,
    deadband: float = 0.15,
) -> Tuple[float, float, float]:
    v1, v2, vc = 100.0, 0.0, 0.0
    peak = 100.0
    mdd = 0.0
    sum_ex = 0.0
    sum_ex2 = 0.0
    prev_tv = 100.0
    cost_frac = cost_bps / 1e4
    n = len(idx)

    for k in range(n):
        j = idx[k]
        gross = v1 + v2 + vc
        cur_b = (v1 + 2.0 * v2) / gross
        w = tgt[j]
        if k == 0 or abs(w - cur_b) >= deadband:
            t1 = w if w <= 1.0 else (2.0 - w)
            t2 = 0.0 if w <= 1.0 else (w - 1.0)
            tc = (1.0 - w) if w <= 1.0 else 0.0
            to_abs = 0.5 * (abs(gross * t1 - v1) + abs(gross * t2 - v2) + abs(gross * tc - vc))
            g2 = gross if k == 0 else max(0.0, gross - to_abs * cost_frac)
            v1, v2, vc = g2 * t1, g2 * t2, g2 * tc

        v1 = max(0.0, v1 * (1.0 + r1[j]))
        v2 = max(0.0, v2 * (1.0 + r2[j]))
        vc *= (1.0 + rf_d[j])
        tv = max(1e-9, v1 + v2 + vc)
        rp = tv / prev_tv - 1.0
        ex = rp - rf_d[j]
        sum_ex += ex
        sum_ex2 += ex * ex
        prev_tv = tv
        if tv >= peak:
            peak = tv
        else:
            dd = tv / peak - 1.0
            if dd < mdd:
                mdd = dd

    yrs = n / TRADING_DAYS_PER_YEAR
    cagr = math.pow(prev_tv / 100.0, 1.0 / yrs) - 1.0
    m = sum_ex / n
    sd = math.sqrt(max(1e-12, sum_ex2 / n - m * m))
    sharpe = (m / sd) * SQRT_252
    return cagr, sharpe, mdd


def pct(vals: List[float], q: float) -> float:
    s = sorted(vals)
    pos = q * (len(s) - 1)
    lo = int(math.floor(pos))
    hi = min(len(s) - 1, lo + 1)
    frac = pos - lo
    return s[lo] * (1.0 - frac) + s[hi] * frac


def find_idx(dates: List[str], target_date: str) -> int:
    for i, d in enumerate(dates):
        if d >= target_date:
            return i
    return len(dates) - 1


def _mc_worker(args: Tuple[List[float], List[float], List[float], List[float], List[List[int]], float]) -> List[Tuple[float, float, float]]:
    r1, r2, rf_d, tgt, paths, cost = args
    return [sim_mc_path(r1, r2, rf_d, tgt, p, cost) for p in paths]


def main() -> None:
    import multiprocessing as mp

    D = load_leveraged_csv("data/ndx_leveraged.csv")
    sigs = compute_signals(D["r1"], D["rf_a"])
    n = D["n"]
    start_idx = WARMUP_DAYS
    dates = D["dates"]
    print(f"Dataset: NDX {dates[start_idx]} ~ {dates[-1]} ({n - start_idx} days, {(n - start_idx)/252:.2f}y)", flush=True)

    t_rk = build_targets(sigs, "s2b_rk_kf", l_max=1.60)
    t_mm = build_targets(sigs, "s2m_mm_kf", l_max=1.60)
    t_lo = build_targets(sigs, "s3a_lo_20_12", l_max=1.20)
    t_st12 = [1.20] * n

    strategies: List[Tuple[str, List[float]]] = [
        ("S2b: 100% RK-KF (Control)", t_rk),
        ("S2m: 100% MM-KF", t_mm),
        ("S3a: 100% Lo 20%/1.2x", t_lo),
        ("Static 1.2x (delta=0.15)", t_st12),
        ("Blend 80% RK + 20% St1.2", blend_targets([(0.80, t_rk), (0.20, t_st12)])),
        ("Blend 60% RK + 40% St1.2", blend_targets([(0.60, t_rk), (0.40, t_st12)])),
        ("Blend 50% RK + 50% St1.2", blend_targets([(0.50, t_rk), (0.50, t_st12)])),
        ("Blend 60% RK + 40% Lo", blend_targets([(0.60, t_rk), (0.40, t_lo)])),
        ("Blend 50% RK + 50% MM", blend_targets([(0.50, t_rk), (0.50, t_mm)])),
        ("Blend 50% RK + 30% MM + 20% Lo", blend_targets([(0.50, t_rk), (0.30, t_mm), (0.20, t_lo)])),
    ]

    print("\n=== 1. FULL HISTORY (1986-2026, 5 bps & 20 bps + Same-Beta Static Control) ===", flush=True)
    hdr = f"{'Strategy':<32} | {'CAGR5':>6} {'Sh5':>6} {'SB-dSh':>7} {'MDD':>7} {'Cal5':>6} {'AvgB':>5} {'TO%':>5} | {'CAGR20':>6} {'Sh20':>6}"
    print(hdr)
    print("-" * len(hdr))
    for name, tgt in strategies:
        r5 = simulate_range(D, tgt, start_idx, n, cost_bps=5.0, deadband=0.15)
        r20 = simulate_range(D, tgt, start_idx, n, cost_bps=20.0, deadband=0.15)
        sb_tgt = [r5["avg_beta"]] * n
        sb5 = simulate_range(D, sb_tgt, start_idx, n, cost_bps=5.0, deadband=0.15)
        dsh = r5["sharpe"] - sb5["sharpe"]
        print(
            f"{name:<32} | {r5['cagr']*100:5.2f}% {r5['sharpe']:6.3f} {dsh:+7.3f} "
            f"{r5['mdd']*100:6.1f}% {r5['calmar']:6.3f} {r5['avg_beta']:5.2f} {r5['to']*100:4.0f}% | "
            f"{r20['cagr']*100:5.2f}% {r20['sharpe']:6.3f}",
            flush=True,
        )

    print("\n=== 2. RECENT REGIMES (5Y: 2021-12~2026-12 | 3Y V-Rev: 2023-12~2026-12, 5 bps) & 5 CRISES MDD ===", flush=True)
    i_5y = find_idx(dates, "2021-12-24")
    i_3y = find_idx(dates, "2023-12-24")
    crises = [
        ("1987", "1987-08-01", "1988-03-31"),
        ("2000-02", "2000-03-01", "2002-12-31"),
        ("2008", "2007-10-01", "2009-06-30"),
        ("2020", "2020-02-01", "2020-06-30"),
        ("2022", "2021-11-01", "2023-01-31"),
    ]
    hdr2 = f"{'Strategy':<32} | {'5Y CAGR/MDD':>13} | {'3Y CAGR/MDD':>13} | {'87':>6} {'00-02':>6} {'2008':>6} {'2020':>6} {'2022':>6}"
    print(hdr2)
    print("-" * len(hdr2))
    for name, tgt in strategies:
        s5y = simulate_range(D, tgt, i_5y, n, cost_bps=5.0, deadband=0.15)
        s3y = simulate_range(D, tgt, i_3y, n, cost_bps=5.0, deadband=0.15)
        cmdds = []
        for _, cs, ce in crises:
            ci0 = find_idx(dates, cs)
            ci1 = find_idx(dates, ce) + 1
            cmdds.append(simulate_range(D, tgt, ci0, ci1, cost_bps=5.0, deadband=0.15)["mdd"] * 100)
        print(
            f"{name:<32} | {s5y['cagr']*100:5.1f}%/{s5y['mdd']*100:5.1f}% | "
            f"{s3y['cagr']*100:5.1f}%/{s3y['mdd']*100:5.1f}% | "
            + " ".join(f"{m:5.1f}%" for m in cmdds),
            flush=True,
        )

    print("\n=== 3. PAIRED MONTE CARLO (1,000 x 20Y Stationary Block Bootstrap, L=126d, vs 100% S2b) ===", flush=True)
    paths = _gen_paths(n, start_idx, 1000, 20, 126, 20261225)
    n_workers = min(len(strategies), max(1, os.cpu_count() or 4))

    with mp.Pool(processes=n_workers) as pool:
        for cost in (5.0, 20.0):
            print(f"\n--- Cost = {int(cost)} bps one-way ---", flush=True)
            hdr3 = f"{'Strategy':<32} | {'P5/P50 CAGR':>13} {'P50 Sh':>7} {'MDD P50/P95':>13} | {'Win vs S2b (C/S/M)':>19}"
            print(hdr3)
            print("-" * len(hdr3))
            jobs = [(D["r1"], D["r2"], D["rf_d"], tgt, paths, cost) for _, tgt in strategies]
            all_outs = pool.map(_mc_worker, jobs)
            base_out = all_outs[0]
            for (name, _), out in zip(strategies, all_outs):
                cagrs = [x[0] for x in out]
                shs = [x[1] for x in out]
                mdds = [x[2] for x in out]
                wc = sum(1 for a, b in zip(out, base_out) if a[0] > b[0]) / len(out) * 100
                ws = sum(1 for a, b in zip(out, base_out) if a[1] > b[1]) / len(out) * 100
                wm = sum(1 for a, b in zip(out, base_out) if a[2] > b[2]) / len(out) * 100
                win_str = "       baseline" if name.startswith("S2b:") else f"{wc:5.1f}/{ws:5.1f}/{wm:5.1f}%"
                print(
                    f"{name:<32} | {pct(cagrs, 0.05)*100:5.1f}/{pct(cagrs, 0.50)*100:5.1f}% "
                    f"{pct(shs, 0.50):7.3f} {pct(mdds, 0.50)*100:5.1f}/{pct(mdds, 0.05)*100:5.1f}% | {win_str:>19}",
                    flush=True,
                )


if __name__ == "__main__":
    main()
