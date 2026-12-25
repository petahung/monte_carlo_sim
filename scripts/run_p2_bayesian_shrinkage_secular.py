#!/usr/bin/env python3
"""
scripts/run_p2_bayesian_shrinkage_secular.py — Causal Bayesian Shrinkage (mu -> rf+6%, T0=10Y) on Batch 4 Secular-Bear & NDX MC
=============================================================================================================================
Tests whether causal Bayesian Shrinkage (LESSONS_LEARNED.md §3.4) rescues S2b/S2a in low-growth secular-bear markets
(Nikkei 225, FTSE 100, SSE Composite, NDX 2000-2012) and -4pp/-8pp detrended NDX vs Fixed 16%, S2m Moreira-Muir, and
mu-free S3a Lo 20%/1.2x at 5/20 bps, plus NDX 1986-2026 Same-Beta & Paired MC (1,000p Stitched + 200p Matched In-Path).
"""

from __future__ import annotations

import argparse
import math
import multiprocessing as mp
import os
import sys
import time
from typing import Any, Dict, List

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPT_DIR)

from run_track_a_batch4 import (  # noqa: E402
    BIAS_10,
    P_INIT,
    PHI,
    Q_BASE,
    Q_MULT,
    R_10,
    SQRT_252,
    TRADING_DAYS_PER_YEAR,
    WARMUP_DAYS,
    X_BAR,
    _gen_paths,
    compute_signals,
    detrend_series,
    load_leveraged_csv,
    simulate_range,
)

T0_DAYS = 10.0 * TRADING_DAYS_PER_YEAR


def compute_bayes_mu(r1: List[float], rf_lag: List[float]) -> List[float]:
    n = len(r1)
    mu_arr = [0.10] * n
    csum = 0.0
    for t in range(n):
        if t >= 1:
            exp_mu = (csum / t) * TRADING_DAYS_PER_YEAR
            prior_mu = (rf_lag[t] if math.isfinite(rf_lag[t]) else 0.04) + 0.06
            w_data = t / (t + T0_DAYS)
            mu_arr[t] = w_data * exp_mu + (1.0 - w_data) * prior_mu
        csum += r1[t]
    return mu_arr


def target_beta_mu(strat: str, sig: float, rf: float, mu: float, l_max: float = 1.60, vol_scale: float = 1.0) -> float:
    s = sig * vol_scale
    v = s * s
    if strat == "bh1":
        return 1.0
    if strat == "s2m_mm_kf":
        return max(0.0, min(l_max, 0.055 / v))
    if strat == "s3a_lo_20_12":
        return max(0.0, min(1.20, 0.20 / max(0.04, s)))
    if strat in ("s2b_rk_kf", "s2a_rk_dual"):
        wc = max(0.0, 0.50 * (mu - rf) / v)
        wl = max(0.0, 0.50 * (mu - rf - 0.0075) / v)
        raw = wc if wc <= 1.0 else (wl if wl > 1.0 else 1.0)
        return max(0.0, min(l_max, raw))
    raise ValueError(strat)


def build_targets_mu(sigs: Dict[str, List[float]], strat: str, mu_arr: List[float], vol_scale: float = 1.0) -> List[float]:
    core = sigs["sig_kf"] if strat in ("s2b_rk_kf", "s2m_mm_kf") else sigs["sig_dual"]
    rf = sigs["rf_lag"]
    return [target_beta_mu(strat, core[i], rf[i], mu_arr[i], vol_scale=vol_scale) for i in range(len(core))]


def solve_same_beta_mu(
    D: Dict[str, Any], sigs: Dict[str, List[float]], strat: str, mu_arr: List[float], target_beta_val: float, start_idx: int, end_idx: int
) -> float:
    lo, hi = 0.60, 1.50
    for _ in range(22):
        mid = 0.5 * (lo + hi)
        tgts = build_targets_mu(sigs, strat, mu_arr, vol_scale=mid)
        res = simulate_range(D, tgts, start_idx, end_idx, cost_bps=5.0)
        if res["avg_beta"] > target_beta_val:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


_GB: Dict[str, Any] = {}


def _init_worker(payload: Dict[str, Any]) -> None:
    global _GB
    _GB = payload


def _mc_stitched_worker(spec: Dict[str, Any]) -> Dict[str, Any]:
    """Note: For Bayes-Shrink, stitched tgts[idx] inherits historical w_data(idx); use In-Path MC as tie-breaker."""
    D = _GB["D"]
    paths = _GB["paths"]
    tgts = spec["targets"]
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
            if step == 0 or abs(tgt - cur_b) >= 0.15:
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
    use_bayes = spec["use_bayes"]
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
        csum_r = 0.0
        v1, v2, vc = 100.0, 0.0, 0.0
        peak, mdd, prev_tv = 100.0, 0.0, 100.0
        sum_ex = sum_ex2 = 0.0
        eval_days = len(path) - warm

        for t, idx in enumerate(path):
            if t >= 21:
                w21 = r_buf[t - 21:t]
                m21 = sum(w21) / 21.0
                hv21 = math.sqrt(sum((u - m21) ** 2 for u in w21) / 20.0) * SQRT_252
            if t >= 125:
                w125 = r_buf[t - 125:t]
                m125 = sum(w125) / 125.0
                hv125 = math.sqrt(sum((u - m125) ** 2 for u in w125) / 124.0) * SQRT_252
            if t >= 10:
                win = r_buf[t - 10:t]
                m10 = sum(win) / 10.0
                hv10 = max(0.02, math.sqrt(sum((u - m10) ** 2 for u in win) / 9.0) * SQRT_252)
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
                rf_safe = rf_t if math.isfinite(rf_t) else 0.04
                if use_bayes:
                    exp_mu = (csum_r / t) * TRADING_DAYS_PER_YEAR
                    prior_mu = rf_safe + 0.06
                    w_data = t / (t + T0_DAYS)
                    mu_t = w_data * exp_mu + (1.0 - w_data) * prior_mu
                else:
                    mu_t = 0.16
                sig_use = sig_kf if strat in ("s2b_rk_kf", "s2m_mm_kf") else sig_dual
                tgt = target_beta_mu(strat, sig_use, rf_safe, mu_t, vol_scale=vol_scale)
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
            rt = r1[idx]
            r_buf[t] = rt
            csum_r += rt

        yrs = eval_days / TRADING_DAYS_PER_YEAR
        cagr_a[s] = math.pow(prev_tv / 100.0, 1.0 / yrs) - 1.0
        m = sum_ex / eval_days
        sd = math.sqrt(max(1e-12, sum_ex2 / eval_days - m * m))
        sh_a[s] = (m / sd) * SQRT_252
        mdd_a[s] = mdd
    return {"key": spec["key"], "cost_bps": spec["cost_bps"], "cagr": cagr_a, "sh": sh_a, "mdd": mdd_a}


def _pct(vals: List[float], q: float) -> float:
    s = sorted(vals)
    pos = q * (len(s) - 1)
    lo = int(math.floor(pos))
    hi = min(len(s) - 1, lo + 1)
    return s[lo] + (pos - lo) * (s[hi] - s[lo])


def _win_str(m: Dict[str, Any], c0: Dict[str, Any], n_p: int) -> str:
    wc = sum(1 for i in range(n_p) if m["cagr"][i] > c0["cagr"][i]) / n_p * 100.0
    ws = sum(1 for i in range(n_p) if m["sh"][i] > c0["sh"][i]) / n_p * 100.0
    wm = sum(1 for i in range(n_p) if m["mdd"][i] > c0["mdd"][i]) / n_p * 100.0
    return f"{wc:4.1f}/{ws:4.1f}/{wm:4.1f}%"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sims", type=int, default=1000)
    parser.add_argument("--in-path-sims", type=int, default=200)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    assert args.in_path_sims <= args.sims
    assert WARMUP_DAYS == 252
    t0 = time.time()

    ndx = load_leveraged_csv("data/ndx_leveraged.csv")
    sb_markets = [
        ("NDX 2000-2012", ndx, "2000-03-24", "2012-12-31"),
        ("Nikkei 225",    load_leveraged_csv("data/n225_leveraged.csv"), None, None),
        ("FTSE 100",      load_leveraged_csv("data/ftse_leveraged.csv"), None, None),
        ("SSE Composite", load_leveraged_csv("data/000001_ss_leveraged.csv"), None, None),
    ]

    print("=== 1. SECULAR-BEAR: FIXED mu=16% vs BAYESIAN SHRINKAGE vs S2m & S3a at 5bp / 20bp ===")
    for mlbl, D, d0, d1 in sb_markets:
        dates = D["dates"]
        s_i = WARMUP_DAYS if d0 is None else max(WARMUP_DAYS, next(i for i, d in enumerate(dates) if d >= d0))
        e_i = D["n"] if d1 is None else (max(i for i, d in enumerate(dates) if d <= d1) + 1)
        sigs = compute_signals(D["r1"], D["rf_a"])
        mu_fixed = [0.16] * D["n"]
        mu_bayes = compute_bayes_mu(D["r1"], sigs["rf_lag"])
        print(f"\n--- {mlbl} ({dates[s_i]} ~ {dates[e_i-1]}, end Bayes mu={mu_bayes[e_i-1]*100:.2f}%) ---")

        arms = [
            ("S2b Fixed 16% (1.0x)",    "s2b_rk_kf",    mu_fixed, False),
            ("S2b Bayes (->rf+6%)",      "s2b_rk_kf",    mu_bayes, False),
            ("S2a Fixed 16% (Dual)",     "s2a_rk_dual",  mu_fixed, False),
            ("S2a Bayes (->rf+6%)",      "s2a_rk_dual",  mu_bayes, False),
            ("S2m Moreira-Muir (c=.055)","s2m_mm_kf",    mu_fixed, False),
            ("S3a Lo 20%/1.2x (mu-free)","s3a_lo_20_12", mu_fixed, False),
            ("1x Buy & Hold",            "bh1",          mu_fixed, True),
        ]
        for albl, sk, mu_arr, is_st in arms:
            tgts = build_targets_mu(sigs, sk, mu_arr)
            r5 = simulate_range(D, tgts, s_i, e_i, cost_bps=5.0, is_static=is_st)
            r20 = simulate_range(D, tgts, s_i, e_i, cost_bps=20.0, is_static=is_st)
            print(
                f"  {albl:<26} | 5bp {r5['cagr']*100:5.2f}% / Sh {r5['sharpe']:5.3f} / MDD {r5['mdd']*100:5.1f}% / UW {r5['uw_yrs']:4.1f}y / Avgβ {r5['avg_beta']:4.2f}x / TO {r5['to']*100:3.0f}% | "
                f"20bp {r20['cagr']*100:5.2f}% / Sh {r20['sharpe']:5.3f}"
            )

    print("\n=== 2. DETRENDED NDX (-4pp / -8pp): FIXED 16% vs BAYESIAN SHRINKAGE vs S2m & S3a ===")
    for shift in (-0.04, -0.08):
        Dd = detrend_series(ndx, shift)
        sigs_d = compute_signals(Dd["r1"], Dd["rf_a"])
        mu_fixed = [0.16] * Dd["n"]
        mu_bayes = compute_bayes_mu(Dd["r1"], sigs_d["rf_lag"])
        print(f"\n--- NDX Detrended {int(shift*100)}pp/yr (end Bayes mu={mu_bayes[-1]*100:.2f}%) ---")
        for albl, sk, mu_arr, is_st in [
            ("S2b Fixed 16% (1.0x)",    "s2b_rk_kf",    mu_fixed, False),
            ("S2b Bayes (->rf+6%)",      "s2b_rk_kf",    mu_bayes, False),
            ("S2a Fixed 16% (Dual)",     "s2a_rk_dual",  mu_fixed, False),
            ("S2a Bayes (->rf+6%)",      "s2a_rk_dual",  mu_bayes, False),
            ("S2m Moreira-Muir (c=.055)","s2m_mm_kf",    mu_fixed, False),
            ("S3a Lo 20%/1.2x (mu-free)","s3a_lo_20_12", mu_fixed, False),
            ("1x Buy & Hold",            "bh1",          mu_fixed, True),
        ]:
            tgts = build_targets_mu(sigs_d, sk, mu_arr)
            r5 = simulate_range(Dd, tgts, WARMUP_DAYS, Dd["n"], cost_bps=5.0, is_static=is_st)
            r20 = simulate_range(Dd, tgts, WARMUP_DAYS, Dd["n"], cost_bps=20.0, is_static=is_st)
            print(
                f"  {albl:<26} | 5bp {r5['cagr']*100:5.2f}% / Sh {r5['sharpe']:5.3f} / MDD {r5['mdd']*100:5.1f}% / Avgβ {r5['avg_beta']:4.2f}x / TO {r5['to']*100:3.0f}% | "
                f"20bp {r20['cagr']*100:5.2f}% / Sh {r20['sharpe']:5.3f}"
            )

    # ── 3. NDX 1986-2026 Historical + Same-Beta + Paired MC + Matched In-Path ──
    print("\n=== 3. NDX 1986-2026: SAME-BETA & PAIRED MC (S2b/S2a BAYES vs FIXED 16%, S2m, S3a) ===")
    sigs_n = compute_signals(ndx["r1"], ndx["rf_a"])
    mu_fixed_n = [0.16] * ndx["n"]
    mu_bayes_n = compute_bayes_mu(ndx["r1"], sigs_n["rf_lag"])

    s2a_fix_5 = simulate_range(ndx, build_targets_mu(sigs_n, "s2a_rk_dual", mu_fixed_n), WARMUP_DAYS, ndx["n"], cost_bps=5.0)
    s2b_fix_5 = simulate_range(ndx, build_targets_mu(sigs_n, "s2b_rk_kf", mu_fixed_n), WARMUP_DAYS, ndx["n"], cost_bps=5.0)
    sc_s2b_sb_s2a = solve_same_beta_mu(ndx, sigs_n, "s2b_rk_kf", mu_bayes_n, s2a_fix_5["avg_beta"], WARMUP_DAYS, ndx["n"])
    sc_s2b_sb_s2b = solve_same_beta_mu(ndx, sigs_n, "s2b_rk_kf", mu_bayes_n, s2b_fix_5["avg_beta"], WARMUP_DAYS, ndx["n"])
    sc_s2a_sb_s2a = solve_same_beta_mu(ndx, sigs_n, "s2a_rk_dual", mu_bayes_n, s2a_fix_5["avg_beta"], WARMUP_DAYS, ndx["n"])
    print(f"  [Same-Beta Scales] S2b-Bayes->S2a({s2a_fix_5['avg_beta']:.3f}x)={sc_s2b_sb_s2a:.4f}, S2b-Bayes->S2b({s2b_fix_5['avg_beta']:.3f}x)={sc_s2b_sb_s2b:.4f}, S2a-Bayes->S2a={sc_s2a_sb_s2a:.4f}")

    mc_specs = [
        ("s2a_fixed",    "S2a Fixed 16% (Dual)",     "s2a_rk_dual",  False, 1.0),
        ("s2b_fixed",    "S2b Fixed 16% (1.0x)",     "s2b_rk_kf",    False, 1.0),
        ("s2b_bayes",    "S2b Bayes (1.0x)",         "s2b_rk_kf",    True,  1.0),
        ("s2b_bayes_sb", "S2b-β Bayes (同S2aβ)",     "s2b_rk_kf",    True,  sc_s2b_sb_s2a),
        ("s2b_bayes_s2b","S2b-β Bayes (同S2bβ)",     "s2b_rk_kf",    True,  sc_s2b_sb_s2b),
        ("s2a_bayes",    "S2a Bayes (1.0x)",         "s2a_rk_dual",  True,  1.0),
        ("s2a_bayes_sb", "S2a-β Bayes (同S2aβ)",     "s2a_rk_dual",  True,  sc_s2a_sb_s2a),
        ("s2m_mm",       "S2m Moreira-Muir (1.0x)",  "s2m_mm_kf",    False, 1.0),
        ("s3a_lo",       "S3a Lo 20%/1.2x (mu-free)","s3a_lo_20_12", False, 1.0),
    ]
    for ak, albl, sk, use_b, sc in mc_specs:
        tgts = build_targets_mu(sigs_n, sk, mu_bayes_n if use_b else mu_fixed_n, vol_scale=sc)
        r5 = simulate_range(ndx, tgts, WARMUP_DAYS, ndx["n"], cost_bps=5.0)
        r20 = simulate_range(ndx, tgts, WARMUP_DAYS, ndx["n"], cost_bps=20.0)
        print(
            f"  {albl:<26} | 5bp {r5['cagr']*100:5.2f}% / Sh {r5['sharpe']:5.3f} / Cal {r5['calmar']:5.3f} / MDD {r5['mdd']*100:5.1f}% / Avgβ {r5['avg_beta']:4.2f}x / TO {r5['to']*100:3.0f}% | "
            f"20bp {r20['cagr']*100:5.2f}% / Sh {r20['sharpe']:5.3f}"
        )

    paths = _gen_paths(ndx["n"], WARMUP_DAYS, args.sims, 20, 126, args.seed)
    warm_prefixes = _gen_paths(ndx["n"], WARMUP_DAYS, args.in_path_sims, 1, 126, args.seed + 10000)
    inpath_paths = [warm_prefixes[s][:WARMUP_DAYS] + paths[s] for s in range(args.in_path_sims)]

    mc_tasks, in_tasks = [], []
    for bps in (5.0, 20.0):
        for ak, _, sk, use_b, sc in mc_specs:
            tgts = build_targets_mu(sigs_n, sk, mu_bayes_n if use_b else mu_fixed_n, vol_scale=sc)
            mc_tasks.append({"key": ak, "targets": tgts, "cost_bps": bps})
            in_tasks.append({"key": ak, "strat": sk, "use_bayes": use_b, "vol_scale": sc, "cost_bps": bps})

    with mp.Pool(min(mp.cpu_count() or 2, len(mc_tasks)), initializer=_init_worker, initargs=({"D": ndx, "paths": paths},)) as pool:
        mc_out = pool.map(_mc_stitched_worker, mc_tasks)
    with mp.Pool(min(mp.cpu_count() or 2, len(in_tasks)), initializer=_init_worker, initargs=({"D": ndx, "paths": inpath_paths},)) as pool:
        in_out = pool.map(_mc_inpath_worker, in_tasks)
    mc_map = {(m["key"], m["cost_bps"]): m for m in mc_out}
    in_map = {(m["key"], m["cost_bps"]): m for m in in_out}

    for mode_lbl, mp_map, n_p in [
        (f"Stitched {args.sims}p [DIAGNOSTIC ONLY: w_data/exp_mu leaks historical idx]", mc_map, args.sims),
        (f"In-Path  {args.in_path_sims}p [AUTHORITATIVE]", in_map, args.in_path_sims),
    ]:
        print(f"\n--- {mode_lbl}: Marginal Quantiles & Same-Core / Same-Beta Paired Win-Rates ---")
        for ak, albl, _, _, _ in mc_specs:
            parts = []
            for bps in (5.0, 20.0):
                m = mp_map[(ak, bps)]
                c5 = _pct(m["cagr"], 0.05) * 100
                c50 = _pct(m["cagr"], 0.50) * 100
                c95 = _pct(m["cagr"], 0.95) * 100
                sh50 = _pct(m["sh"], 0.50)
                m50 = _pct(m["mdd"], 0.50) * 100
                m95 = _pct(m["mdd"], 0.05) * 100
                w_s2a = _win_str(m, mp_map[("s2a_fixed", bps)], n_p)
                w_s2b = _win_str(m, mp_map[("s2b_fixed", bps)], n_p)
                parts.append(f"{int(bps)}bp C[{c5:4.1f}/{c50:4.1f}/{c95:4.1f}%] Sh50 {sh50:.3f} M[{m50:5.1f}/{m95:5.1f}%] | vsS2a {w_s2a} | vsS2b {w_s2b}")
            print(f"  {albl:<26} | " + " || ".join(parts))

    print(f"\n[Done] Bayesian Shrinkage Secular-Bear Verification completed in {time.time() - t0:.2f}s")


if __name__ == "__main__":
    main()
