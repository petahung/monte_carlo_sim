#!/usr/bin/env python3
"""
scripts/run_p2_execution_friction.py — P2 Execution Friction Audit: TW ETF Sell Tax (0.1%) & t-2 Delay
=====================================================================================================
Tests the live execution frictions deferred to P2 in LESSONS_LEARNED.md §3.5 & §5.3:
  1. TW ETF Sell Tax (0.1% = 10 bps on ETF sell notional: max(0, v1-g*t1) + max(0, v2-g*t2)),
     stacked on top of 5 bps / 20 bps one-way brokerage/slippage.
  2. t-2 Execution Delay (1 extra trading day lag beyond t-1 close signal, modeling US close -> TW/next-day execution).
  3. Combined R3 (TW 0.1% sell tax + t-2 delay) across:
     - Full NDX 1986-2026 & 5 Historical Crises (1987, 2000-02, 2008, 2020, 2022)
     - Deadband mitigation sweep (delta in {0.15, 0.20, 0.25})
     - 1,000-path Paired MC + 200-path Matched-Seed Strict In-Path Recompute (S2b-beta vs S2a Dual-HV)
"""

from __future__ import annotations

import argparse
import math
import multiprocessing as mp
import os
import sys
import time
from typing import Any, Dict, List, Tuple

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
    build_targets,
    compute_signals,
    load_leveraged_csv,
    solve_same_beta_scale,
    target_beta,
)


def simulate_range_friction(
    D: Dict[str, Any],
    targets: List[float],
    start_idx: int,
    end_idx: int,
    cost_bps: float = 5.0,
    sell_tax_bps: float = 0.0,
    deadband: float = 0.15,
    lag_extra: int = 0,
    is_static: bool = False,
) -> Dict[str, Any]:
    """Simulate 1x/2x/Cash portfolio with brokerage cost, TW ETF sell tax, and execution lag.

    Note: Notional turnover/sell tax use pre-fee gross (an O(fee^2) approximation at 5-30 bps),
    and sub-window runs (e.g., crisis slices) enter at start_idx with fee=0.0.
    """
    v1, v2, vc = 100.0, 0.0, 0.0
    peak = 100.0
    mdd = 0.0
    to_sum = 0.0
    trades = 0
    sum_ex = sum_ex2 = sum_b = 0.0
    prev_tv = 100.0
    cost_frac = cost_bps / 1e4
    tax_frac = sell_tax_bps / 1e4
    r1, r2, rf_d = D["r1"], D["r2"], D["rf_d"]

    for i in range(start_idx, end_idx):
        gross = v1 + v2 + vc
        cur_b = (v1 + 2.0 * v2) / gross
        tgt = targets[max(0, i - lag_extra)]
        if i == start_idx or (not is_static and abs(tgt - cur_b) >= deadband):
            t1 = tgt if tgt <= 1.0 else (2.0 - tgt)
            t2 = 0.0 if tgt <= 1.0 else (tgt - 1.0)
            tc = (1.0 - tgt) if tgt <= 1.0 else 0.0
            to_abs = 0.5 * (abs(gross * t1 - v1) + abs(gross * t2 - v2) + abs(gross * tc - vc))
            etf_sell = max(0.0, v1 - gross * t1) + max(0.0, v2 - gross * t2)
            fee = 0.0 if i == start_idx else (to_abs * cost_frac + etf_sell * tax_frac)
            g2 = max(0.0, gross - fee)
            v1, v2, vc = g2 * t1, g2 * t2, g2 * tc
            if i > start_idx:
                to_sum += to_abs / gross
                trades += 1

        v1 = max(0.0, v1 * (1.0 + r1[i]))
        v2 = max(0.0, v2 * (1.0 + r2[i]))
        vc *= (1.0 + rf_d[i])
        tv = max(1e-9, v1 + v2 + vc)
        sum_b += (v1 + 2.0 * v2) / tv
        rp = tv / prev_tv - 1.0
        ex = rp - rf_d[i]
        sum_ex += ex
        sum_ex2 += ex * ex
        prev_tv = tv
        if tv > peak:
            peak = tv
        dd = tv / peak - 1.0
        if dd < mdd:
            mdd = dd

    days = end_idx - start_idx
    yrs = days / TRADING_DAYS_PER_YEAR
    cagr = math.pow(prev_tv / 100.0, 1.0 / yrs) - 1.0
    m = sum_ex / days
    sd = math.sqrt(max(1e-12, sum_ex2 / days - m * m))
    return {
        "cagr": cagr,
        "sharpe": (m / sd) * SQRT_252,
        "mdd": mdd,
        "calmar": cagr / abs(mdd) if abs(mdd) > 1e-9 else 0.0,
        "avg_beta": sum_b / days,
        "to": to_sum / yrs,
        "tr_yr": trades / yrs,
    }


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
    tax_frac = spec["sell_tax_bps"] / 1e4
    lag_extra = spec["lag_extra"]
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
            tgt_idx = path[max(0, step - lag_extra)]
            tgt = tgts[tgt_idx]
            if step == 0 or (not is_static and abs(tgt - cur_b) >= 0.15):
                t1 = tgt if tgt <= 1.0 else (2.0 - tgt)
                t2 = 0.0 if tgt <= 1.0 else (tgt - 1.0)
                tc = (1.0 - tgt) if tgt <= 1.0 else 0.0
                to_abs = 0.5 * (abs(gross * t1 - v1) + abs(gross * t2 - v2) + abs(gross * tc - vc))
                etf_sell = max(0.0, v1 - gross * t1) + max(0.0, v2 - gross * t2)
                fee = 0.0 if step == 0 else (to_abs * cost_frac + etf_sell * tax_frac)
                g2 = max(0.0, gross - fee)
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
    return {"key": spec["key"], "regime": spec["regime"], "cost_bps": spec["cost_bps"], "cagr": cagr_a, "sh": sh_a, "mdd": mdd_a}


def _mc_inpath_worker(spec: Dict[str, Any]) -> Dict[str, Any]:
    D = _GB["D"]
    paths = _GB["paths"]
    strat = spec["strat"]
    vol_scale = spec.get("vol_scale", 1.0)
    cost_frac = spec["cost_bps"] / 1e4
    tax_frac = spec["sell_tax_bps"] / 1e4
    lag_extra = spec["lag_extra"]
    warm = WARMUP_DAYS
    r1, r2, rf_d, rf_a = D["r1"], D["r2"], D["rf_d"], D["rf_a"]
    ns = len(paths)
    cagr_a, sh_a, mdd_a = [0.0] * ns, [0.0] * ns, [0.0] * ns

    for s, path in enumerate(paths):
        x_hat, P = X_BAR, P_INIT
        sig_kf = math.exp(x_hat + 0.5 * P)
        hv21 = hv125 = 0.20
        r_buf = [0.0] * len(path)
        tgt_buf = [1.0] * len(path)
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

            if t >= 1:
                rf_t = rf_a[path[t - 1]]
                sig_use = sig_kf if strat in ("s2b_rk_kf", "s2m_mm_kf") else sig_dual
                tgt_buf[t] = target_beta(strat, sig_use, rf_t, vol_scale=vol_scale)

            if t >= warm:
                tgt = tgt_buf[max(0, t - lag_extra)]
                gross = v1 + v2 + vc
                cur_b = (v1 + 2.0 * v2) / gross
                if t == warm or abs(tgt - cur_b) >= 0.15:
                    t1 = tgt if tgt <= 1.0 else (2.0 - tgt)
                    t2 = 0.0 if tgt <= 1.0 else (tgt - 1.0)
                    tc = (1.0 - tgt) if tgt <= 1.0 else 0.0
                    to_abs = 0.5 * (abs(gross * t1 - v1) + abs(gross * t2 - v2) + abs(gross * tc - vc))
                    etf_sell = max(0.0, v1 - gross * t1) + max(0.0, v2 - gross * t2)
                    fee = 0.0 if t == warm else (to_abs * cost_frac + etf_sell * tax_frac)
                    g2 = max(0.0, gross - fee)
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
    return {"key": spec["key"], "regime": spec["regime"], "cost_bps": spec["cost_bps"], "cagr": cagr_a, "sh": sh_a, "mdd": mdd_a}


def _pct(vals: List[float], q: float) -> float:
    s = sorted(vals)
    pos = q * (len(s) - 1)
    lo = int(math.floor(pos))
    hi = min(len(s) - 1, lo + 1)
    return s[lo] + (pos - lo) * (s[hi] - s[lo])


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sims", type=int, default=1000)
    parser.add_argument("--in-path-sims", type=int, default=200)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    assert args.in_path_sims <= args.sims
    t0 = time.time()

    ndx = load_leveraged_csv("data/ndx_leveraged.csv")
    sigs = compute_signals(ndx["r1"], ndx["rf_a"])

    s2a_tgts = build_targets(sigs, "s2a_rk_dual")
    s2a_base = simulate_range_friction(ndx, s2a_tgts, WARMUP_DAYS, ndx["n"], cost_bps=5.0)
    sb_s2b = solve_same_beta_scale(ndx, sigs, "s2b_rk_kf", s2a_base["avg_beta"], WARMUP_DAYS, ndx["n"])
    sb_s2m = solve_same_beta_scale(ndx, sigs, "s2m_mm_kf", s2a_base["avg_beta"], WARMUP_DAYS, ndx["n"])

    arms = [
        ("s2a_rk_dual",  "S2a Rate-Kelly Dual-HV",    1.0,    False),
        ("s2b_rk_kf",    "S2b Rate-Kelly KF (1.0x)",  1.0,    False),
        ("s2b_rk_kf_sb", "S2b-β Rate-Kelly KF 同β",   sb_s2b, False),
        ("s2m_mm_kf",    "S2m Moreira-Muir KF (1.0x)",1.0,    False),
        ("s2m_mm_kf_sb", "S2m-β Moreira-Muir KF 同β", sb_s2m, False),
        ("s4_rate_lo",   "S4 Rate-Lo Dual-HV",        1.0,    False),
        ("s3a_lo_20_12", "S3a Lo 20%/1.2x Dual",      1.0,    False),
        ("bh1",          "1x Buy & Hold",             1.0,    True),
    ]

    regimes = [
        ("R0: t-1 (no tax)",       0.0, 0),
        ("R1: t-1 + TW 0.1% tax", 10.0, 0),
        ("R2: t-2 delay (no tax)", 0.0, 1),
        ("R3: t-2 + TW 0.1% tax", 10.0, 1),
    ]

    # ── 1. Full-Period NDX 1986-2026 under R0..R3 ───────────────────────────
    print("=== 1. P2 EXECUTION FRICTION: NDX 1986-2026 (5bp / 20bp + TW 0.1% Sell Tax & t-2 Delay) ===")
    for rlbl, tax_bps, lag_extra in regimes:
        print(f"\n--- {rlbl} ---")
        for ak, albl, sc, is_st in arms:
            base_sk = "s2b_rk_kf" if ak == "s2b_rk_kf_sb" else ("s2m_mm_kf" if ak == "s2m_mm_kf_sb" else ak)
            tgts = build_targets(sigs, base_sk, vol_scale=sc)
            r5 = simulate_range_friction(ndx, tgts, WARMUP_DAYS, ndx["n"], cost_bps=5.0, sell_tax_bps=tax_bps, lag_extra=lag_extra, is_static=is_st)
            r20 = simulate_range_friction(ndx, tgts, WARMUP_DAYS, ndx["n"], cost_bps=20.0, sell_tax_bps=tax_bps, lag_extra=lag_extra, is_static=is_st)
            print(
                f"  {albl:<26} | 5bp {r5['cagr']*100:5.2f}% / Sh {r5['sharpe']:5.3f} / Cal {r5['calmar']:5.3f} / MDD {r5['mdd']*100:5.1f}% / Avgβ {r5['avg_beta']:4.2f}x / TO {r5['to']*100:3.0f}% ({r5['tr_yr']:4.1f} tr) | "
                f"20bp {r20['cagr']*100:5.2f}% / Sh {r20['sharpe']:5.3f}"
            )

    # ── 2. 5 Historical Crises MDD & CAGR under R0 vs R3 ────────────────────
    print("\n=== 2. 5 HISTORICAL CRISES: R0 (t-1) vs R3 (t-2 + TW 0.1% Tax) at 5bp ===")
    crises = [
        ("1987 Crash", "1987-09-01", "1987-12-31"),
        ("2000-02 DotCom", "2000-03-24", "2002-10-31"),
        ("2008 GFC", "2007-10-31", "2009-03-31"),
        ("2020 COVID", "2020-02-19", "2020-04-30"),
        ("2022 Bear", "2021-11-19", "2022-12-31"),
    ]
    dates = ndx["dates"]
    for clbl, d0, d1 in crises:
        s_i = next(i for i, d in enumerate(dates) if d >= d0)
        e_i = max(i for i, d in enumerate(dates) if d <= d1) + 1
        print(f"\n--- {clbl} ({dates[s_i]} ~ {dates[e_i-1]}) ---")
        for ak, albl, sc, is_st in arms[:3]:
            base_sk = "s2b_rk_kf" if ak == "s2b_rk_kf_sb" else ak
            tgts = build_targets(sigs, base_sk, vol_scale=sc)
            r0 = simulate_range_friction(ndx, tgts, s_i, e_i, cost_bps=5.0, sell_tax_bps=0.0, lag_extra=0, is_static=is_st)
            r3 = simulate_range_friction(ndx, tgts, s_i, e_i, cost_bps=5.0, sell_tax_bps=10.0, lag_extra=1, is_static=is_st)
            print(f"  {albl:<26} | R0 MDD {r0['mdd']*100:5.1f}% (CAGR {r0['cagr']*100:6.1f}%) | R3 MDD {r3['mdd']*100:5.1f}% (CAGR {r3['cagr']*100:6.1f}%)")

    # ── 3. Deadband Mitigation Sweep under R3 ───────────────────────────────
    print("\n=== 3. DEADBAND MITIGATION SWEEP UNDER R3 (t-2 + TW 0.1% Tax, 5bp / 20bp) ===")
    for ak, albl, sc, _ in arms[:3]:
        base_sk = "s2b_rk_kf" if ak == "s2b_rk_kf_sb" else ak
        tgts = build_targets(sigs, base_sk, vol_scale=sc)
        print(f"\n--- {albl} ---")
        for db in (0.15, 0.20, 0.25):
            r5 = simulate_range_friction(ndx, tgts, WARMUP_DAYS, ndx["n"], cost_bps=5.0, sell_tax_bps=10.0, deadband=db, lag_extra=1)
            r20 = simulate_range_friction(ndx, tgts, WARMUP_DAYS, ndx["n"], cost_bps=20.0, sell_tax_bps=10.0, deadband=db, lag_extra=1)
            print(
                f"  delta={db:.2f} | 5bp {r5['cagr']*100:5.2f}% / Sh {r5['sharpe']:5.3f} / MDD {r5['mdd']*100:5.1f}% / TO {r5['to']*100:3.0f}% ({r5['tr_yr']:4.1f} tr) | "
                f"20bp {r20['cagr']*100:5.2f}% / Sh {r20['sharpe']:5.3f}"
            )

    # ── 4. Paired MC & Matched-Seed Strict In-Path under R1, R2, R3 ─────────
    paths = _gen_paths(ndx["n"], WARMUP_DAYS, args.sims, 20, 126, args.seed)
    warm_prefixes = _gen_paths(ndx["n"], WARMUP_DAYS, args.in_path_sims, 1, 126, args.seed + 10000)
    inpath_paths = [warm_prefixes[s][:WARMUP_DAYS] + paths[s] for s in range(args.in_path_sims)]

    mc_arms = arms[:3]  # S2a, S2b (1.0x), S2b-beta
    mc_tasks = []
    in_tasks = []
    for rlbl, tax_bps, lag_extra in regimes[1:]:  # R1, R2, R3
        for bps in (5.0, 20.0):
            for ak, _, sc, is_st in mc_arms:
                base_sk = "s2b_rk_kf" if ak == "s2b_rk_kf_sb" else ak
                mc_tasks.append({
                    "key": ak, "regime": rlbl, "cost_bps": bps,
                    "sell_tax_bps": tax_bps, "lag_extra": lag_extra,
                    "targets": build_targets(sigs, base_sk, vol_scale=sc), "is_static": is_st,
                })
                in_tasks.append({
                    "key": ak, "regime": rlbl, "cost_bps": bps,
                    "sell_tax_bps": tax_bps, "lag_extra": lag_extra,
                    "strat": base_sk, "vol_scale": sc,
                })

    with mp.Pool(min(mp.cpu_count() or 2, len(mc_tasks)), initializer=_init_worker, initargs=({"D": ndx, "paths": paths},)) as pool:
        mc_out = pool.map(_mc_stitched_worker, mc_tasks)
    mc_map = {(m["regime"], m["key"], m["cost_bps"]): m for m in mc_out}

    with mp.Pool(min(mp.cpu_count() or 2, len(in_tasks)), initializer=_init_worker, initargs=({"D": ndx, "paths": inpath_paths},)) as pool:
        in_out = pool.map(_mc_inpath_worker, in_tasks)
    in_map = {(m["regime"], m["key"], m["cost_bps"]): m for m in in_out}

    print(f"\n=== 4. PAIRED MC ({args.sims} paths) & MATCHED IN-PATH ({args.in_path_sims} paths) UNDER R1–R3 ===")
    for rlbl, _, _ in regimes[1:]:
        print(f"\n--- {rlbl} ---")
        for mode_lbl, mp_map, n_p in [(f"Stitched {args.sims}p", mc_map, args.sims), (f"In-Path  {args.in_path_sims}p", in_map, args.in_path_sims)]:
            for ak, albl, _, _ in mc_arms:
                parts = []
                for bps in (5.0, 20.0):
                    c0 = mp_map[(rlbl, "s2a_rk_dual", bps)]
                    m = mp_map[(rlbl, ak, bps)]
                    c50 = _pct(m["cagr"], 0.50) * 100
                    m95 = _pct(m["mdd"], 0.05) * 100
                    if ak == "s2a_rk_dual":
                        c5, c95 = _pct(m["cagr"], 0.05) * 100, _pct(m["cagr"], 0.95) * 100
                        parts.append(f"{int(bps)}bp C[{c5:4.1f}/{c50:4.1f}/{c95:4.1f}%] M95 {m95:5.1f}%")
                    else:
                        wc = sum(1 for i in range(n_p) if m["cagr"][i] > c0["cagr"][i]) / n_p * 100.0
                        ws = sum(1 for i in range(n_p) if m["sh"][i] > c0["sh"][i]) / n_p * 100.0
                        wm = sum(1 for i in range(n_p) if m["mdd"][i] > c0["mdd"][i]) / n_p * 100.0
                        parts.append(f"{int(bps)}bp C/S/M: {wc:4.1f}/{ws:4.1f}/{wm:4.1f}% (C50 {c50:4.1f}% M95 {m95:5.1f}%)")
                print(f"  [{mode_lbl}] {albl:<26} | " + " | ".join(parts))

    print(f"\n[Done] P2 Execution Friction Audit completed in {time.time() - t0:.2f}s")


if __name__ == "__main__":
    main()
