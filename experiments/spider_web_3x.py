#!/usr/bin/env python3
"""
experiments/spider_web_3x.py — 3× ETF (NDX3L) Spider-Web Comparison
===================================================================
Isolated comparison evaluating Proportional Spider-Web on synthetic NDX3L
(D.ndx_3l_r + D.rf_d cash) against canonical 1×/2×/Cash S2a Dual-HV and S2b KF 1.0×.

Two test regimes (all strictly causal <= t-1, 5 / 20 bps one-way cost):
1. Same-Cap (L_max = 1.60×, NDX3L + Cash, grid anchored on ^NDX price):
   - S0c: 100% NDX3L B&H (3.0× static reference)
   - S2a_3X: Rate-Kelly Dual-HV executed via NDX3L+Cash (L_max=1.60×, instrument control)
   - O3-3X-LF-β: Fixed δ=5% last-fill Spider-Web, Same-Beta matched to S2a (1.12×)
   - O3-3X-DF-β: Drift-detrended δ=5% Spider-Web, Same-Beta matched to S2a (1.12×)
   - O3-3X-DV-β: Drift-detrended δ_t=σ_{21}√10 Spider-Web, Same-Beta matched to S2a (1.12×)

2. Native 3× ETF Grid (L_max = 3.00×, w_3L ∈ [0%, 100%], grid anchored on NDX3L price):
   - O3-3L-d5: δ=5% on NDX3L price, ±10% ETF weight/step (Δβ=0.30×), w_init=50% (1.5×)
   - O3-3L-d10: δ=10% on NDX3L price, ±10% ETF weight/step, w_init=50% (1.5×)
   - O3-3L-DV: Drift + σ_{3L,21}√10 on NDX3L price, ±10% ETF weight/step, w_init=50%
   - O3-3L-d10-β: δ=10% on NDX3L price, Same-Beta matched to S2a (1.12×) via w_min
"""

from __future__ import annotations

import argparse
import json
import math
import multiprocessing as mp
import os
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(SCRIPT_DIR)
sys.path.insert(0, os.path.join(ROOT_DIR, "scripts"))

from benchmark_strategies import (  # noqa: E402
    Dataset,
    SQRT_252,
    TRADING_DAYS_PER_YEAR,
    WARMUP_DAYS,
    _gen_paths,
    load_dataset,
)

from phase1_minimal import (  # noqa: E402
    CRISES,
    build_raw_targets,
    compute_kf_custom,
    crisis_mdds,
    simulate_etf,
)

from spider_web_drift import (  # noqa: E402
    HORIZON_H,
    LN_1P_DELTA,
    SQRT_H,
    Z_SIG,
    compute_expanding_mu_log_lag,
    compute_hv21_daily_lag,
    paired_win_rate,
    pct,
)


def compute_series_price(rets: List[float]) -> List[float]:
    p = 100.0
    out = [p] * len(rets)
    for i, r in enumerate(rets):
        p = max(1e-9, p * (1.0 + max(-0.999999, r)))
        out[i] = p
    return out


def compute_expanding_mu_log_from_rets(rets: List[float]) -> List[float]:
    n = len(rets)
    out = [0.0] * n
    s = 0.0
    for i, r in enumerate(rets):
        if i > 0:
            out[i] = s / i
        s += math.log(1.0 + max(-0.999999, r))
    return out


def compute_hv21_daily_from_rets(rets: List[float]) -> List[float]:
    n = len(rets)
    out = [0.015] * n
    for i in range(2, n):
        lo = max(0, i - 21)
        w = i - lo
        m = sum(rets[lo:i]) / w
        ss = sum((rets[k] - m) ** 2 for k in range(lo, i))
        out[i] = max(0.002, math.sqrt(max(0.0, ss / (w - 1))))
    return out


def build_grid_targets(
    prices: List[float],
    mu_log_lag: List[float],
    sig_d_lag: List[float],
    start_idx: int,
    mode: str,  # "lf" | "df" | "dv"
    delta: float,
    step_beta: float,
    w_init: float,
    l_min: float,
    l_max: float,
) -> Tuple[List[float], float]:
    n = len(prices)
    out = [w_init] * n
    t_ref = max(0, start_idx - 1)
    p_ref = max(1e-9, prices[t_ref])
    w_tgt = max(l_min, min(l_max, w_init))
    out[start_idx] = w_tgt
    ln_band = math.log(1.0 + delta)
    zero_days = 0
    for i in range(start_idx + 1, n):
        p_obs = max(1e-9, prices[i - 1])
        log_move = math.log(p_obs / p_ref)
        if mode == "lf":
            if log_move <= -ln_band:
                w_tgt = min(l_max, w_tgt + step_beta)
                p_ref, t_ref = p_obs, i - 1
            elif log_move >= ln_band:
                w_tgt = max(l_min, w_tgt - step_beta)
                p_ref, t_ref = p_obs, i - 1
        elif mode == "df":
            e = log_move - mu_log_lag[i] * ((i - 1) - t_ref)
            if e <= -ln_band:
                w_tgt = min(l_max, w_tgt + step_beta)
                p_ref, t_ref = p_obs, i - 1
            elif e >= ln_band:
                w_tgt = max(l_min, w_tgt - step_beta)
                p_ref, t_ref = p_obs, i - 1
        elif mode == "dv":
            e = log_move - mu_log_lag[i] * ((i - 1) - t_ref)
            band = max(0.01, min(0.45, Z_SIG * sig_d_lag[i] * SQRT_H))
            if e <= -band:
                w_tgt = min(l_max, w_tgt + step_beta)
                p_ref, t_ref = p_obs, i - 1
            elif e >= band:
                w_tgt = max(l_min, w_tgt - step_beta)
                p_ref, t_ref = p_obs, i - 1
        out[i] = w_tgt
        if w_tgt <= 1e-6:
            zero_days += 1
    return out, zero_days / max(1, n - start_idx - 1) * 100.0


def simulate_3x_cash(
    D: Dataset,
    raw_targets: List[float],  # target portfolio BETA (w_3L = tgt / 3.0)
    start_idx: int = WARMUP_DAYS,
    cost_bps: float = 5.0,
    deadband: float = 0.01,
    l_max: float = 3.00,
    record_series: bool = False,
) -> Dict[str, Any]:
    n = D.n
    v3, vc = 100.0, 0.0
    peak = 100.0
    mdd = 0.0
    trades = 0
    to_sum = 0.0
    sum_ex = sum_ex2 = sum_b = 0.0
    prev_tv = 100.0
    eq = [100.0] * n if record_series else []
    cost_frac = cost_bps / 1e4

    for i in range(start_idx, n):
        gross = v3 + vc
        cur_b = (3.0 * v3) / gross
        w_ref = max(0.0, min(l_max, raw_targets[i]))
        if i == start_idx or abs(w_ref - cur_b) >= deadband:
            t3 = w_ref / 3.0
            tc = 1.0 - t3
            to_abs = 0.5 * (abs(gross * t3 - v3) + abs(gross * tc - vc))
            g2 = gross if i == start_idx else max(0.0, gross - to_abs * cost_frac)
            v3, vc = g2 * t3, g2 * tc
            if i > start_idx:
                trades += 1
                to_sum += to_abs / gross

        v3 = max(0.0, v3 * (1.0 + D.ndx_3l_r[i]))
        vc *= (1.0 + D.rf_d[i])
        tv = max(1e-9, v3 + vc)
        b = (3.0 * v3) / tv
        sum_b += b
        if record_series:
            eq[i] = tv

        rp = tv / prev_tv - 1.0
        ex = rp - D.rf_d[i]
        sum_ex += ex
        sum_ex2 += ex * ex
        prev_tv = tv
        if tv > peak:
            peak = tv
        dd = tv / peak - 1.0
        if dd < mdd:
            mdd = dd

    days = n - start_idx
    yrs = days / TRADING_DAYS_PER_YEAR
    cagr = math.pow(prev_tv / 100.0, 1.0 / yrs) - 1.0
    m = sum_ex / days
    sd = math.sqrt(max(1e-12, sum_ex2 / days - m * m))
    sharpe = (m / sd) * SQRT_252
    calmar = cagr / abs(mdd) if abs(mdd) > 1e-9 else 0.0
    return {
        "cagr": cagr, "sharpe": sharpe, "calmar": calmar, "mdd": mdd,
        "avg_beta": sum_b / days, "trades_per_yr": trades / yrs,
        "turnover": to_sum / yrs, "eq": eq,
    }


def solve_lmin_3x(
    D: Dataset,
    prices: List[float],
    mu_lag: List[float],
    sig_lag: List[float],
    mode: str,
    delta: float,
    step_beta: float,
    l_max: float,
    target_avg_beta: float,
) -> float:
    lo, hi = 0.0, min(l_max - 0.05, 1.50)
    for _ in range(24):
        mid = 0.5 * (lo + hi)
        tgts, _ = build_grid_targets(
            prices, mu_lag, sig_lag, WARMUP_DAYS, mode, delta, step_beta,
            w_init=max(1.00, mid), l_min=mid, l_max=l_max,
        )
        res = simulate_3x_cash(D, tgts, cost_bps=5.0, deadband=0.01, l_max=l_max)
        if res["avg_beta"] < target_avg_beta:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


_MC_GB: Dict[str, Any] = {}


def _init_mc(payload: Dict[str, Any]) -> None:
    global _MC_GB
    _MC_GB = payload


def _eval_mc(spec: Dict[str, Any]) -> Dict[str, Any]:
    D: Dataset = _MC_GB["D"]
    paths: List[List[int]] = _MC_GB["paths"]
    engine = spec["engine"]  # "12c" | "3c"
    mode = spec["mode"]      # "target_db" | "lf" | "df" | "dv"
    cost_frac = spec["cost_bps"] / 1e4
    db = spec.get("deadband", 0.01)
    tgts: Optional[List[float]] = spec.get("targets")
    l_max = spec.get("l_max", 3.00)
    l_min = spec.get("l_min", 0.00)
    w_init = spec.get("w_init", 1.00)
    delta = spec.get("delta", 0.05)
    ln_band = math.log(1.0 + delta)
    step_beta = spec.get("step_beta", 0.15)
    anchor_3l = spec.get("anchor_3l", False)

    ndx_r = D.ndx_r
    ndx_2l = D.ndx_2l_r
    ndx_3l = D.ndx_3l_r
    rf_d = D.rf_d
    mu_hist = _MC_GB["mu_3l"] if anchor_3l else _MC_GB["mu_1x"]
    sig_hist = _MC_GB["sig_3l"] if anchor_3l else _MC_GB["sig_1x"]

    ns = len(paths)
    cagr_arr = [0.0] * ns
    sh_arr = [0.0] * ns
    mdd_arr = [0.0] * ns

    for s, path in enumerate(paths):
        v1, v2, v3, vc = 100.0, 0.0, 0.0, 0.0
        if engine == "3c":
            v1, v3 = 0.0, 100.0
        peak = 100.0
        mdd = 0.0
        prev_tv = 100.0
        sum_ex = sum_ex2 = 0.0
        n_d = len(path)

        log_p = log_p_ref = 0.0
        t_ref = 0
        w_sp = max(l_min, min(l_max, w_init))

        for step, idx in enumerate(path):
            gross = (v1 + v2 + vc) if engine == "12c" else (v3 + vc)
            cur_b = ((v1 + 2.0 * v2) / gross) if engine == "12c" else ((3.0 * v3) / gross)

            if mode == "target_db":
                assert tgts is not None
                w_ref = max(0.0, min(l_max, tgts[idx]))
            else:
                if step > 0:
                    log_move = log_p - log_p_ref
                    if mode == "lf":
                        if log_move <= -ln_band:
                            w_sp = min(l_max, w_sp + step_beta)
                            log_p_ref, t_ref = log_p, step
                        elif log_move >= ln_band:
                            w_sp = max(l_min, w_sp - step_beta)
                            log_p_ref, t_ref = log_p, step
                    elif mode == "df":
                        e = log_move - mu_hist[idx] * (step - t_ref)
                        if e <= -ln_band:
                            w_sp = min(l_max, w_sp + step_beta)
                            log_p_ref, t_ref = log_p, step
                        elif e >= ln_band:
                            w_sp = max(l_min, w_sp - step_beta)
                            log_p_ref, t_ref = log_p, step
                    elif mode == "dv":
                        e = log_move - mu_hist[idx] * (step - t_ref)
                        band = max(0.01, min(0.45, Z_SIG * sig_hist[idx] * SQRT_H))
                        if e <= -band:
                            w_sp = min(l_max, w_sp + step_beta)
                            log_p_ref, t_ref = log_p, step
                        elif e >= band:
                            w_sp = max(l_min, w_sp - step_beta)
                            log_p_ref, t_ref = log_p, step
                w_ref = w_sp

            if step == 0 or abs(w_ref - cur_b) >= db:
                if engine == "12c":
                    t1 = w_ref if w_ref <= 1.0 else (2.0 - w_ref)
                    t2 = 0.0 if w_ref <= 1.0 else (w_ref - 1.0)
                    tc = (1.0 - w_ref) if w_ref <= 1.0 else 0.0
                    to_abs = 0.5 * (abs(gross * t1 - v1) + abs(gross * t2 - v2) + abs(gross * tc - vc))
                    g2 = gross if step == 0 else max(0.0, gross - to_abs * cost_frac)
                    v1, v2, vc = g2 * t1, g2 * t2, g2 * tc
                else:
                    t3 = w_ref / 3.0
                    tc = 1.0 - t3
                    to_abs = 0.5 * (abs(gross * t3 - v3) + abs(gross * tc - vc))
                    g2 = gross if step == 0 else max(0.0, gross - to_abs * cost_frac)
                    v3, vc = g2 * t3, g2 * tc

            if engine == "12c":
                v1 = max(0.0, v1 * (1.0 + ndx_r[idx]))
                v2 = max(0.0, v2 * (1.0 + ndx_2l[idx]))
                vc *= (1.0 + rf_d[idx])
                tv = max(1e-9, v1 + v2 + vc)
            else:
                v3 = max(0.0, v3 * (1.0 + ndx_3l[idx]))
                vc *= (1.0 + rf_d[idx])
                tv = max(1e-9, v3 + vc)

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

            r_anchor = ndx_3l[idx] if anchor_3l else ndx_r[idx]
            log_p += math.log(1.0 + max(-0.999999, r_anchor))

        yrs = n_d / TRADING_DAYS_PER_YEAR
        cagr_arr[s] = math.pow(prev_tv / 100.0, 1.0 / yrs) - 1.0
        m = sum_ex / n_d
        sd = math.sqrt(max(1e-12, sum_ex2 / n_d - m * m))
        sh_arr[s] = (m / sd) * SQRT_252
        mdd_arr[s] = mdd

    return {"key": spec["key"], "cost_bps": spec["cost_bps"], "cagr": cagr_arr, "sh": sh_arr, "mdd": mdd_arr}


def _eval_inpath_3x_worker(spec: Dict[str, Any]) -> Dict[str, Any]:
    """Strict in-path recompute MC worker (200p × 20Y + 252d warmup).
    Recomputes Dual-HV, KF, expanding log-drift, and rolling 21d vol strictly inside each path.
    """
    from phase1_minimal import PHI, P_INIT, Q_BASE, Q_MULT, X_BAR, rk_target
    from benchmark_strategies import chi2_log_std_moments
    bias_10, r_10 = chi2_log_std_moments(10)

    D: Dataset = _MC_GB["D"]
    paths: List[List[int]] = _MC_GB["paths"]
    engine = spec["engine"]  # "12c" | "3c"
    mode = spec["mode"]      # "s2a" | "s2b" | "lf" | "df" | "dv"
    cost_frac = spec["cost_bps"] / 1e4
    db = spec["deadband"]
    l_max = spec["l_max"]
    l_min = spec.get("l_min", 0.0)
    w_init = spec.get("w_init", 1.0)
    delta = spec.get("delta", 0.0)
    ln_band = math.log(1.0 + delta) if delta > 0 else 0.0
    step_beta = spec.get("step_beta", 0.15)
    anchor_3l = spec.get("anchor_3l", False)
    warm = WARMUP_DAYS

    ndx_r = D.ndx_r
    ndx_2l = D.ndx_2l_r
    ndx_3l = D.ndx_3l_r
    rf_d = D.rf_d
    rf_ann = D.rf_ann_lag

    ns = len(paths)
    cagr_arr = [0.0] * ns
    sh_arr = [0.0] * ns
    mdd_arr = [0.0] * ns

    for s, path in enumerate(paths):
        n_p = len(path)
        eval_days = n_p - warm
        x_hat = X_BAR
        P = P_INIT
        sig_kf = math.exp(x_hat + 0.5 * P)

        r_buf = [0.0] * n_p
        sum10 = sumsq10 = 0.0
        sum21 = sumsq21 = 0.0
        sum125 = sumsq125 = 0.0
        sum_log_anchor = 0.0
        log_p = 0.0
        log_p_ref = 0.0
        t_ref = warm
        w_sp = max(l_min, min(l_max, w_init))

        v1, v2, v3, vc = (100.0, 0.0, 0.0, 0.0) if engine == "12c" else (0.0, 0.0, 100.0, 0.0)
        peak = 100.0
        mdd = 0.0
        prev_tv = 100.0
        sum_ex = sum_ex2 = 0.0

        for t, idx in enumerate(path):
            if mode == "s2b" and t >= 10:
                m10 = sum10 / 10.0
                hv10 = max(0.02, math.sqrt(max(0.0, (sumsq10 - 10.0 * m10 * m10) / 9.0)) * SQRT_252)
                z = math.log(hv10) - bias_10
                x_pred = X_BAR + PHI * (x_hat - X_BAR)
                p_pred = PHI * PHI * P + Q_BASE
                e = z - x_pred
                S = p_pred + r_10
                if e > 2.0 * math.sqrt(S):
                    p_pred = PHI * PHI * P + Q_BASE * Q_MULT
                    S = p_pred + r_10
                K = p_pred / S
                x_hat = x_pred + K * e
                P = (1.0 - K) * p_pred
                sig_kf = max(0.04, min(2.50, math.exp(x_hat + 0.5 * P)))

            if t == warm:
                log_p_ref = log_p
                t_ref = warm
                w_sp = max(l_min, min(l_max, w_init))

            if t >= warm:
                rf_t = rf_ann[idx]
                if mode == "s2b":
                    w_ref = rk_target(sig_kf, rf_t, l_max=l_max)
                elif mode == "s2a":
                    m21 = sum21 / 21.0
                    hv21 = math.sqrt(max(0.0, (sumsq21 - 21.0 * m21 * m21) / 20.0)) * SQRT_252
                    m125 = sum125 / 125.0
                    hv125 = math.sqrt(max(0.0, (sumsq125 - 125.0 * m125 * m125) / 124.0)) * SQRT_252
                    w_ref = rk_target(max(0.04, max(hv21, hv125)), rf_t, l_max=l_max)
                else:
                    if t > warm:
                        log_move = log_p - log_p_ref
                        if mode == "lf":
                            if log_move <= -ln_band:
                                w_sp = min(l_max, w_sp + step_beta)
                                log_p_ref, t_ref = log_p, t
                            elif log_move >= ln_band:
                                w_sp = max(l_min, w_sp - step_beta)
                                log_p_ref, t_ref = log_p, t
                        elif mode == "df":
                            mu_d = sum_log_anchor / t
                            e = log_move - mu_d * (t - t_ref)
                            if e <= -ln_band:
                                w_sp = min(l_max, w_sp + step_beta)
                                log_p_ref, t_ref = log_p, t
                            elif e >= ln_band:
                                w_sp = max(l_min, w_sp - step_beta)
                                log_p_ref, t_ref = log_p, t
                        elif mode == "dv":
                            mu_d = sum_log_anchor / t
                            m21 = sum21 / 21.0
                            sig_d = max(0.002, math.sqrt(max(0.0, (sumsq21 - 21.0 * m21 * m21) / 20.0)))
                            e = log_move - mu_d * (t - t_ref)
                            band = max(0.01, min(0.45, Z_SIG * sig_d * SQRT_H))
                            if e <= -band:
                                w_sp = min(l_max, w_sp + step_beta)
                                log_p_ref, t_ref = log_p, t
                            elif e >= band:
                                w_sp = max(l_min, w_sp - step_beta)
                                log_p_ref, t_ref = log_p, t
                    w_ref = w_sp

                gross = (v1 + v2 + vc) if engine == "12c" else (v3 + vc)
                cur_b = ((v1 + 2.0 * v2) / gross) if engine == "12c" else ((3.0 * v3) / gross)
                if t == warm or abs(w_ref - cur_b) >= db:
                    w_ref = max(0.0, min(l_max, w_ref))
                    if engine == "12c":
                        t1 = w_ref if w_ref <= 1.0 else (2.0 - w_ref)
                        t2 = 0.0 if w_ref <= 1.0 else (w_ref - 1.0)
                        tc = (1.0 - w_ref) if w_ref <= 1.0 else 0.0
                        to_abs = 0.5 * (abs(gross * t1 - v1) + abs(gross * t2 - v2) + abs(gross * tc - vc))
                        g2 = gross if t == warm else max(0.0, gross - to_abs * cost_frac)
                        v1, v2, vc = g2 * t1, g2 * t2, g2 * tc
                    else:
                        t3 = w_ref / 3.0
                        tc = 1.0 - t3
                        to_abs = 0.5 * (abs(gross * t3 - v3) + abs(gross * tc - vc))
                        g2 = gross if t == warm else max(0.0, gross - to_abs * cost_frac)
                        v3, vc = g2 * t3, g2 * tc

                if engine == "12c":
                    v1 = max(0.0, v1 * (1.0 + ndx_r[idx]))
                    v2 = max(0.0, v2 * (1.0 + ndx_2l[idx]))
                    vc *= (1.0 + rf_d[idx])
                    tv = max(1e-9, v1 + v2 + vc)
                else:
                    v3 = max(0.0, v3 * (1.0 + ndx_3l[idx]))
                    vc *= (1.0 + rf_d[idx])
                    tv = max(1e-9, v3 + vc)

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

            rt = ndx_3l[idx] if anchor_3l else ndx_r[idx]
            r_buf[t] = rt
            if mode == "s2b":
                sum10 += rt
                sumsq10 += rt * rt
                if t >= 10:
                    old = r_buf[t - 10]
                    sum10 -= old
                    sumsq10 -= old * old
            if mode in ("s2a", "dv"):
                sum21 += rt
                sumsq21 += rt * rt
                if t >= 21:
                    old = r_buf[t - 21]
                    sum21 -= old
                    sumsq21 -= old * old
            if mode == "s2a":
                sum125 += rt
                sumsq125 += rt * rt
                if t >= 125:
                    old = r_buf[t - 125]
                    sum125 -= old
                    sumsq125 -= old * old
            lr = math.log(1.0 + max(-0.999999, rt))
            sum_log_anchor += lr
            log_p += lr

        yrs = eval_days / TRADING_DAYS_PER_YEAR
        cagr_arr[s] = math.pow(prev_tv / 100.0, 1.0 / yrs) - 1.0
        m = sum_ex / eval_days
        sd = math.sqrt(max(1e-12, sum_ex2 / eval_days - m * m))
        sh_arr[s] = (m / sd) * SQRT_252
        mdd_arr[s] = mdd

    return {"key": spec["key"], "cost_bps": spec["cost_bps"], "cagr": cagr_arr, "sh": sh_arr, "mdd": mdd_arr}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mc-sims", type=int, default=1000)
    parser.add_argument("--in-path-sims", type=int, default=200)
    parser.add_argument("--mc-years", type=int, default=20)
    parser.add_argument("--block-len", type=int, default=126)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--json-out", type=str, default="")
    args = parser.parse_args()

    t0 = time.time()
    D = load_dataset("ndx")
    p_3l = compute_series_price(D.ndx_3l_r)
    mu_1x = compute_expanding_mu_log_lag(D)
    sig_1x = compute_hv21_daily_lag(D)
    mu_3l = compute_expanding_mu_log_from_rets(D.ndx_3l_r)
    sig_3l = compute_hv21_daily_from_rets(D.ndx_3l_r)

    print(f"Loaded NDX + NDX3L: {D.dates[WARMUP_DAYS]} ~ {D.dates[-1]} ({D.n - WARMUP_DAYS} days)")
    print(f"NDX3L expanding mu_log={mu_3l[-1]*252*100:.2f}%/yr | avg daily sig_3l={sum(sig_3l[WARMUP_DAYS:])/(D.n-WARMUP_DAYS)*100:.2f}%")

    kf_out = compute_kf_custom(D, mode="standard")
    tgts_s2a = build_raw_targets(D, D.sigma_dual_lag, kind="rk", vol_scale=1.0)
    tgts_s2b = build_raw_targets(D, kf_out["sig"], kind="rk", vol_scale=1.0)

    r_s2a = simulate_etf(D, tgts_s2a, cost_bps=5.0, control="deadband", deadband=0.15)
    target_beta = r_s2a["avg_beta"]

    # Solve Same-Beta L_min for 3x strategies
    lf_16_lmin = solve_lmin_3x(D, D.close, mu_1x, sig_1x, "lf", 0.05, 0.15, 1.60, target_beta)
    df_16_lmin = solve_lmin_3x(D, D.close, mu_1x, sig_1x, "df", 0.05, 0.15, 1.60, target_beta)
    dv_16_lmin = solve_lmin_3x(D, D.close, mu_1x, sig_1x, "dv", 0.05, 0.15, 1.60, target_beta)
    p3l_d10_lmin = solve_lmin_3x(D, p_3l, mu_3l, sig_3l, "lf", 0.10, 0.30, 3.00, target_beta)

    def mk(key: str, label: str, engine: str, mode: str, targets: List[float], db: float,
           l_max: float, l_min: float = 0.0, w_init: float = 1.0, delta: float = 0.05,
           step_beta: float = 0.15, anchor_3l: bool = False, zpct: float = 0.0,
           ip_mode: str = "") -> Dict[str, Any]:
        return {
            "key": key, "label": label, "engine": engine, "mode": mode, "ip_mode": ip_mode or mode,
            "targets": targets, "deadband": db, "l_max": l_max, "l_min": l_min, "w_init": w_init,
            "delta": delta, "step_beta": step_beta, "anchor_3l": anchor_3l, "zero_pct": zpct,
        }

    t_lf16, z_lf16 = build_grid_targets(D.close, mu_1x, sig_1x, WARMUP_DAYS, "lf", 0.05, 0.15, max(1.0, lf_16_lmin), lf_16_lmin, 1.60)
    t_df16, z_df16 = build_grid_targets(D.close, mu_1x, sig_1x, WARMUP_DAYS, "df", 0.05, 0.15, max(1.0, df_16_lmin), df_16_lmin, 1.60)
    t_dv16, z_dv16 = build_grid_targets(D.close, mu_1x, sig_1x, WARMUP_DAYS, "dv", 0.0, 0.15, max(1.0, dv_16_lmin), dv_16_lmin, 1.60)
    t_3l_d5, z_3l_d5 = build_grid_targets(p_3l, mu_3l, sig_3l, WARMUP_DAYS, "lf", 0.05, 0.30, 1.50, 0.0, 3.00)
    t_3l_d10, z_3l_d10 = build_grid_targets(p_3l, mu_3l, sig_3l, WARMUP_DAYS, "lf", 0.10, 0.30, 1.50, 0.0, 3.00)
    t_3l_dv, z_3l_dv = build_grid_targets(p_3l, mu_3l, sig_3l, WARMUP_DAYS, "dv", 0.0, 0.30, 1.50, 0.0, 3.00)
    t_3l_sb, z_3l_sb = build_grid_targets(p_3l, mu_3l, sig_3l, WARMUP_DAYS, "lf", 0.10, 0.30, max(1.0, p3l_d10_lmin), p3l_d10_lmin, 3.00)

    strategies = [
        mk("S0a", "S0a 1× B&H", "12c", "target_db", [1.0] * D.n, 999.0, 1.60),
        mk("S0c", "S0c 3× NDX3L B&H", "3c", "target_db", [3.0] * D.n, 999.0, 3.00),
        mk("S2a", "S2a Dual-HV (1×/2×)", "12c", "target_db", tgts_s2a, 0.15, 1.60, ip_mode="s2a"),
        mk("S2a_3X", "S2a Dual-HV (3×+Cash)", "3c", "target_db", tgts_s2a, 0.15, 1.60, ip_mode="s2a"),
        mk("S2b", "S2b KF 1.0× (1×/2×)", "12c", "target_db", tgts_s2b, 0.15, 1.60, ip_mode="s2b"),
        mk("O3_3X_LF_sb", f"O3-3X-LF-β (Lmin={lf_16_lmin:.2f}×)", "3c", "lf", t_lf16, 0.01, 1.60, lf_16_lmin, max(1.0, lf_16_lmin), 0.05, 0.15, False, z_lf16),
        mk("O3_3X_LF_db15", f"O3-3X-LF-β (db=.15)", "3c", "lf", t_lf16, 0.15, 1.60, lf_16_lmin, max(1.0, lf_16_lmin), 0.05, 0.15, False, z_lf16),
        mk("O3_3X_DF_sb", f"O3-3X-DF-β (Lmin={df_16_lmin:.2f}×)", "3c", "df", t_df16, 0.01, 1.60, df_16_lmin, max(1.0, df_16_lmin), 0.05, 0.15, False, z_df16),
        mk("O3_3X_DV_sb", f"O3-3X-DV-β (Lmin={dv_16_lmin:.2f}×)", "3c", "dv", t_dv16, 0.01, 1.60, dv_16_lmin, max(1.0, dv_16_lmin), 0.0, 0.15, False, z_dv16),
        mk("O3_3L_d5", "O3-3L (P3L δ=5%, ±10%w)", "3c", "lf", t_3l_d5, 0.01, 3.00, 0.0, 1.50, 0.05, 0.30, True, z_3l_d5),
        mk("O3_3L_d10", "O3-3L (P3L δ=10%, ±10%w)", "3c", "lf", t_3l_d10, 0.01, 3.00, 0.0, 1.50, 0.10, 0.30, True, z_3l_d10),
        mk("O3_3L_DV", "O3-3L-DV (P3L σ√10,±10%w)", "3c", "dv", t_3l_dv, 0.01, 3.00, 0.0, 1.50, 0.0, 0.30, True, z_3l_dv),
        mk("O3_3L_d10_sb", f"O3-3L-β (P3L δ=10%,{p3l_d10_lmin:.2f}×)", "3c", "lf", t_3l_sb, 0.01, 3.00, p3l_d10_lmin, max(1.0, p3l_d10_lmin), 0.10, 0.30, True, z_3l_sb),
    ]

    print("\n=== HISTORICAL BACKTEST (NDX/NDX3L 1986-2026, 5 / 20 bps) ===")
    hdr = f"{'Strategy':<30} {'CAGR 5/20':>15} {'Sh 5/20':>13} {'Cal 5':>6} {'MDD 5':>7} {'Avgβ':>6} {'Tr/yr':>6} {'TO%':>6} {'0%d':>6}"
    print(hdr)
    print("-" * len(hdr))
    hist: Dict[str, Any] = {}
    for st in strategies:
        if st["engine"] == "12c":
            r5 = simulate_etf(D, st["targets"], cost_bps=5.0, control="deadband", deadband=st["deadband"], record_series=True)
            r20 = simulate_etf(D, st["targets"], cost_bps=20.0, control="deadband", deadband=st["deadband"])
        else:
            r5 = simulate_3x_cash(D, st["targets"], cost_bps=5.0, deadband=st["deadband"], l_max=st["l_max"], record_series=True)
            r20 = simulate_3x_cash(D, st["targets"], cost_bps=20.0, deadband=st["deadband"], l_max=st["l_max"])
        cm = crisis_mdds(D, r5["eq"])
        hist[st["key"]] = {
            "label": st["label"], "cagr_5": r5["cagr"], "cagr_20": r20["cagr"],
            "sh_5": r5["sharpe"], "sh_20": r20["sharpe"], "cal_5": r5["calmar"],
            "mdd_5": r5["mdd"], "avg_beta": r5["avg_beta"],
            "trades_per_yr": r5["trades_per_yr"], "turnover": r5["turnover"],
            "zero_pct": st["zero_pct"], "crises": cm,
        }
        print(
            f"{st['label']:<30} "
            f"{r5['cagr']*100:6.2f}%/{r20['cagr']*100:5.2f}% "
            f"{r5['sharpe']:6.3f}/{r20['sharpe']:5.3f} "
            f"{r5['calmar']:6.3f} "
            f"{r5['mdd']*100:6.1f}% "
            f"{r5['avg_beta']:5.2f}× "
            f"{r5['trades_per_yr']:6.1f} "
            f"{r5['turnover']*100:5.0f}% "
            f"{st['zero_pct']:5.1f}%"
        )

    print("\n=== CRISIS MDDs (5 bps) ===")
    c_names = [c[0] for c in CRISES]
    chdr = f"{'Strategy':<30} " + " ".join(f"{c:>9}" for c in c_names)
    print(chdr)
    print("-" * len(chdr))
    for st in strategies:
        cm = hist[st["key"]]["crises"]
        print(f"{st['label']:<30} " + " ".join(f"{cm[c]*100:8.1f}%" for c in c_names))

    # Paired Stitched MC (1,000p x 20Y)
    n_cpu = max(1, min(os.cpu_count() or 2, 8))
    paths = _gen_paths(D.n, WARMUP_DAYS, args.mc_sims, args.mc_years, args.block_len, args.seed)
    specs = []
    for st in strategies:
        for bps in (5.0, 20.0):
            sp = {k: st[k] for k in ("key", "engine", "mode", "deadband", "l_max", "l_min", "w_init", "delta", "step_beta", "anchor_3l")}
            sp["cost_bps"] = bps
            if st["mode"] == "target_db":
                sp["targets"] = st["targets"]
            specs.append(sp)

    payload = {"D": D, "paths": paths, "mu_1x": mu_1x, "sig_1x": sig_1x, "mu_3l": mu_3l, "sig_3l": sig_3l}
    with mp.Pool(n_cpu, initializer=_init_mc, initargs=(payload,)) as pool:
        mc_raw = pool.map(_eval_mc, specs)
    mc_map = {(r["key"], r["cost_bps"]): r for r in mc_raw}

    mc_summary: Dict[str, Any] = {}
    print(f"\n=== PAIRED STITCHED MC ({args.mc_sims} paths × {args.mc_years}Y, L={args.block_len}d) ===")
    for bps in (5.0, 20.0):
        print(f"\n--- Cost: {int(bps)} bps one-way ---")
        ctrl_a = mc_map[("S2a", bps)]
        ctrl_b = mc_map[("S2b", bps)]
        mhdr = f"{'Strategy':<30} {'CAGR P5/50/95':>19} {'Sh50':>6} {'MDD P50/95':>13} {'vs S2a C/S/M':>16} {'vs S2b C/S/M':>16}"
        print(mhdr)
        print("-" * len(mhdr))
        for st in strategies:
            r = mc_map[(st["key"], bps)]
            c5, c50, c95 = pct(r["cagr"], 0.05), pct(r["cagr"], 0.50), pct(r["cagr"], 0.95)
            sh50 = pct(r["sh"], 0.50)
            m50, m95 = pct(r["mdd"], 0.50), pct(r["mdd"], 0.05)
            wa = paired_win_rate(r, ctrl_a)
            wb = paired_win_rate(r, ctrl_b)
            mc_summary[f"{st['key']}_{int(bps)}"] = {
                "c5": c5, "c50": c50, "c95": c95, "sh50": sh50, "m50": m50, "m95": m95,
                "win_s2a": list(wa), "win_s2b": list(wb),
            }
            print(
                f"{st['label']:<30} "
                f"{c5*100:5.1f}/{c50*100:4.1f}/{c95*100:4.1f}% "
                f"{sh50:6.3f} "
                f"{m50*100:5.1f}/{m95*100:5.1f}% "
                f"{wa[0]*100:4.1f}/{wa[1]*100:4.1f}/{wa[2]*100:4.1f}% "
                f"{wb[0]*100:4.1f}/{wb[1]*100:4.1f}/{wb[2]*100:4.1f}%"
            )

    # Strict In-Path Recompute MC (200p x 20Y + 252d warmup)
    paths_ip = _gen_paths(D.n, WARMUP_DAYS, args.in_path_sims, args.mc_years + 1, args.block_len, args.seed + 999)
    ip_keys = ["S2a", "S2a_3X", "S2b", "O3_3X_LF_sb", "O3_3X_LF_db15", "O3_3X_DF_sb", "O3_3X_DV_sb", "O3_3L_d5", "O3_3L_DV", "O3_3L_d10_sb"]
    specs_ip = []
    for st in strategies:
        if st["key"] not in ip_keys:
            continue
        for bps in (5.0, 20.0):
            specs_ip.append({
                "key": st["key"], "engine": st["engine"], "mode": st["ip_mode"],
                "cost_bps": bps, "deadband": st["deadband"], "l_max": st["l_max"],
                "l_min": st["l_min"], "w_init": st["w_init"], "delta": st["delta"],
                "step_beta": st["step_beta"], "anchor_3l": st["anchor_3l"],
            })

    with mp.Pool(n_cpu, initializer=_init_mc, initargs=({"D": D, "paths": paths_ip},)) as pool:
        ip_raw = pool.map(_eval_inpath_3x_worker, specs_ip)
    ip_map = {(r["key"], r["cost_bps"]): r for r in ip_raw}

    inpath_summary: Dict[str, Any] = {}
    print(f"\n=== STRICT IN-PATH RECOMPUTE MC ({args.in_path_sims} paths × {args.mc_years}Y + {WARMUP_DAYS}d warmup) ===")
    for bps in (5.0, 20.0):
        print(f"\n--- Cost: {int(bps)} bps one-way ---")
        ctrl_a = ip_map[("S2a", bps)]
        ctrl_b = ip_map[("S2b", bps)]
        ihdr = f"{'Strategy':<30} {'CAGR P5/50/95':>19} {'Sh50':>6} {'MDD P50/95':>13} {'vs S2a C/S/M':>16} {'vs S2b C/S/M':>16}"
        print(ihdr)
        print("-" * len(ihdr))
        for st in strategies:
            if st["key"] not in ip_keys:
                continue
            r = ip_map[(st["key"], bps)]
            c5, c50, c95 = pct(r["cagr"], 0.05), pct(r["cagr"], 0.50), pct(r["cagr"], 0.95)
            sh50 = pct(r["sh"], 0.50)
            m50, m95 = pct(r["mdd"], 0.50), pct(r["mdd"], 0.05)
            wa = paired_win_rate(r, ctrl_a)
            wb = paired_win_rate(r, ctrl_b)
            inpath_summary[f"{st['key']}_{int(bps)}"] = {
                "c5": c5, "c50": c50, "c95": c95, "sh50": sh50, "m50": m50, "m95": m95,
                "win_s2a": list(wa), "win_s2b": list(wb),
            }
            print(
                f"{st['label']:<30} "
                f"{c5*100:5.1f}/{c50*100:4.1f}/{c95*100:4.1f}% "
                f"{sh50:6.3f} "
                f"{m50*100:5.1f}/{m95*100:5.1f}% "
                f"{wa[0]*100:4.1f}/{wa[1]*100:4.1f}/{wa[2]*100:4.1f}% "
                f"{wb[0]*100:4.1f}/{wb[1]*100:4.1f}/{wb[2]*100:4.1f}%"
            )

    if args.json_out:
        out_dir = os.path.dirname(os.path.abspath(args.json_out))
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)
        with open(args.json_out, "w", encoding="utf-8") as f:
            json.dump({"historical": hist, "mc_stitched": mc_summary, "mc_inpath": inpath_summary}, f, indent=2)
        print(f"\nSaved JSON summary to {args.json_out}")

    print(f"\nCompleted in {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
