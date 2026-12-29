#!/usr/bin/env python3
"""
experiments/spider_web_drift.py — Drift-Adjusted Proportional Spider-Web (O3-Drift)
===================================================================================
Follow-up to experiments/spider_web_appendix.py testing whether incorporating
strictly causal (<= t-1) 1st-moment drift (mu_log) and 2nd-moment volatility (sigma_d)
resolves the cash-pinning trap and left-tail MDD failure of fixed-width δ=5% Spider-Web.

Three strictly causal Drift-Grid variants (L_max = 1.60×, Δβ = 0.15×, trade_thresh = 0.01):

1. O3-DF (Drift-Detrended Anchor, Fixed δ=5%):
   - e_t = ln(P_{t-1} / P_ref) - mu_exp_{t-1} * (t - 1 - t_ref)
   - If e_t <= -ln(1 + δ): w_tgt = min(L_max, w_tgt + Δβ), reset (P_ref, t_ref)
   - If e_t >= +ln(1 + δ): w_tgt = max(L_min, w_tgt - Δβ), reset (P_ref, t_ref)

2. O3-DV (Drift-Detrended Anchor + Vol-Scaled Width δ_t = σ_{21,t-1} * sqrt(h), h=10):
   - Same detrended innovation e_t, compared against dynamic ±δ_t (capped to [1%, 30%]).
   - At typical NDX σ_d ≈ 1.64%, δ_t ≈ 5.2% (directly comparable to δ=5%).

3. O3-Asym (Asymmetric Moment Barriers, h=10, z=1.0):
   - δ_up = mu_exp_{t-1} * h + z * σ_{21,t-1} * sqrt(h)
   - δ_dn = mu_exp_{t-1} * h - z * σ_{21,t-1} * sqrt(h)
   - If ln(P_{t-1} / P_ref) <= δ_dn (clamped < -1%): buy +Δβ, reset P_ref
   - If ln(P_{t-1} / P_ref) >= δ_up (clamped > +1%): sell -Δβ, reset P_ref

Protocol:
- Canonical 1x/2x/Cash ETF engine (0.95% 2x ER via ndx_2l_r, 0.75% spread, L_max=1.60×)
- Exact KF constants: BIAS_10, R_10 = chi2_log_std_moments(10)
- Strictly causal t-1 signals, prices, and expanding log-drift
- Same-Beta matching to S2a Dual-HV (Avgβ ≈ 1.12×) via L_min solver (and w_init=1.00×)
- 5 bps baseline & 20 bps stress, 1,000p Paired MC + 200p Strict In-Path Recompute MC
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
    chi2_log_std_moments,
    load_dataset,
)

from phase1_minimal import (  # noqa: E402
    CRISES,
    PHI,
    P_INIT,
    Q_BASE,
    Q_MULT,
    X_BAR,
    build_raw_targets,
    compute_kf_custom,
    crisis_mdds,
    rk_target,
    simulate_etf,
    solve_same_beta_scale,
)

BIAS_10, R_10 = chi2_log_std_moments(10)
DELTA_FIXED = 0.05
LN_1P_DELTA = math.log(1.0 + DELTA_FIXED)
L_MAX = 1.60
STEP_BETA = 0.15
HORIZON_H = 10
SQRT_H = math.sqrt(HORIZON_H)
Z_SIG = 1.0


# ─────────────────────────────────────────────────────────────────────────────
# 1. Causal Expanding Daily Log-Drift & Daily Vol (<= t-1)
# ─────────────────────────────────────────────────────────────────────────────

def compute_expanding_mu_log_lag(D: Dataset) -> List[float]:
    """mu_lag[i] = mean(ln(1 + r[0:i])) strictly causal (uses <= i-1)."""
    n = D.n
    out = [0.0] * n
    s = 0.0
    for i in range(n):
        if i > 0:
            out[i] = s / i
        r = max(-0.999999, D.ndx_r[i])
        s += math.log(1.0 + r)
    return out


def compute_hv21_daily_lag(D: Dataset) -> List[float]:
    """Daily std (not annualized) from hv21_lag (strictly t-1)."""
    return [max(0.002, v / SQRT_252) for v in D.hv21_lag]


def build_drift_grid_targets(
    prices: List[float],
    mu_log_lag: List[float],
    sig_d_lag: List[float],
    start_idx: int,
    variant: str,  # "df" | "dv" | "asym"
    step_beta: float = STEP_BETA,
    w_init: float = 1.00,
    l_min: float = 0.00,
    l_max: float = L_MAX,
    horizon_h: int = HORIZON_H,
    z_sig: float = Z_SIG,
) -> Tuple[List[float], float]:
    """Returns (targets, pct_days_at_zero_cash)."""
    n = len(prices)
    out = [w_init] * n
    if start_idx >= n:
        return out, 0.0
    t_ref = max(0, start_idx - 1)
    p_ref = max(1e-9, prices[t_ref])
    w_tgt = max(l_min, min(l_max, w_init))
    out[start_idx] = w_tgt
    sqrt_h = math.sqrt(horizon_h)
    zero_days = 0

    for i in range(start_idx + 1, n):
        p_obs = max(1e-9, prices[i - 1])
        log_move = math.log(p_obs / p_ref)
        mu_d = mu_log_lag[i]
        sig_d = sig_d_lag[i]

        if variant == "df":
            dt = (i - 1) - t_ref
            e = log_move - mu_d * dt
            if e <= -LN_1P_DELTA:
                w_tgt = min(l_max, w_tgt + step_beta)
                p_ref, t_ref = p_obs, i - 1
            elif e >= LN_1P_DELTA:
                w_tgt = max(l_min, w_tgt - step_beta)
                p_ref, t_ref = p_obs, i - 1
        elif variant == "dv":
            dt = (i - 1) - t_ref
            e = log_move - mu_d * dt
            band = max(0.01, min(0.30, z_sig * sig_d * sqrt_h))
            if e <= -band:
                w_tgt = min(l_max, w_tgt + step_beta)
                p_ref, t_ref = p_obs, i - 1
            elif e >= band:
                w_tgt = max(l_min, w_tgt - step_beta)
                p_ref, t_ref = p_obs, i - 1
        elif variant == "asym":
            d_up = max(0.01, min(0.35, mu_d * horizon_h + z_sig * sig_d * sqrt_h))
            d_dn = min(-0.01, max(-0.35, mu_d * horizon_h - z_sig * sig_d * sqrt_h))
            if log_move <= d_dn:
                w_tgt = min(l_max, w_tgt + step_beta)
                p_ref, t_ref = p_obs, i - 1
            elif log_move >= d_up:
                w_tgt = max(l_min, w_tgt - step_beta)
                p_ref, t_ref = p_obs, i - 1
        else:
            raise ValueError(f"Unknown variant: {variant}")

        out[i] = w_tgt
        if w_tgt <= 1e-6:
            zero_days += 1

    zero_pct = zero_days / max(1, n - start_idx - 1) * 100.0
    return out, zero_pct


def solve_drift_lmin(
    D: Dataset,
    mu_log_lag: List[float],
    sig_d_lag: List[float],
    variant: str,
    target_avg_beta: float,
    w_init: float = 1.00,
) -> float:
    lo, hi = 0.0, 1.50
    for _ in range(24):
        mid = 0.5 * (lo + hi)
        tgts, _ = build_drift_grid_targets(
            D.close, mu_log_lag, sig_d_lag, WARMUP_DAYS, variant=variant,
            w_init=max(w_init, mid), l_min=mid
        )
        res = simulate_etf(D, tgts, cost_bps=5.0, control="deadband", deadband=0.01)
        if res["avg_beta"] < target_avg_beta:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


# ─────────────────────────────────────────────────────────────────────────────
# 2. Paired Stitched MC Worker (1,000p × 20Y, L=126d) — Causal In-Path Drift/Vol
# ─────────────────────────────────────────────────────────────────────────────

_MC_GB: Dict[str, Any] = {}


def _init_mc(payload: Dict[str, Any]) -> None:
    global _MC_GB
    _MC_GB = payload


def _eval_stitched_worker(spec: Dict[str, Any]) -> Dict[str, Any]:
    D: Dataset = _MC_GB["D"]
    paths: List[List[int]] = _MC_GB["paths"]
    kind = spec["kind"]  # "target_db" | "df" | "dv" | "asym"
    cost_frac = spec["cost_bps"] / 1e4
    db = spec.get("deadband", 0.15)
    tgts: Optional[List[float]] = spec.get("targets")
    w_init = spec.get("w_init", 1.00)
    l_min = spec.get("l_min", 0.00)
    step_beta = spec.get("step_beta", STEP_BETA)

    ndx_r = D.ndx_r
    ndx_2l = D.ndx_2l_r
    rf_d = D.rf_d
    mu_hist = _MC_GB["mu_log_lag"]
    sig_hist = _MC_GB["sig_d_lag"]

    ns = len(paths)
    cagr_arr = [0.0] * ns
    sh_arr = [0.0] * ns
    mdd_arr = [0.0] * ns

    for s, path in enumerate(paths):
        v1, v2, vc = 100.0, 0.0, 0.0
        peak = 100.0
        mdd = 0.0
        prev_tv = 100.0
        sum_ex = 0.0
        sum_ex2 = 0.0
        n_d = len(path)

        log_p = 0.0
        log_p_ref = 0.0
        t_ref = 0
        w_sp = max(l_min, min(L_MAX, w_init))

        for step, idx in enumerate(path):
            gross = v1 + v2 + vc
            cur_b = (v1 + 2.0 * v2) / gross

            if kind == "target_db":
                assert tgts is not None
                w_ref = tgts[idx]
                eff_db = db
            else:
                if step > 0:
                    mu_d = mu_hist[idx]
                    sig_d = sig_hist[idx]
                    log_move = log_p - log_p_ref
                    if kind == "df":
                        dt = step - t_ref
                        e = log_move - mu_d * dt
                        if e <= -LN_1P_DELTA:
                            w_sp = min(L_MAX, w_sp + step_beta)
                            log_p_ref, t_ref = log_p, step
                        elif e >= LN_1P_DELTA:
                            w_sp = max(l_min, w_sp - step_beta)
                            log_p_ref, t_ref = log_p, step
                    elif kind == "dv":
                        dt = step - t_ref
                        e = log_move - mu_d * dt
                        band = max(0.01, min(0.30, Z_SIG * sig_d * SQRT_H))
                        if e <= -band:
                            w_sp = min(L_MAX, w_sp + step_beta)
                            log_p_ref, t_ref = log_p, step
                        elif e >= band:
                            w_sp = max(l_min, w_sp - step_beta)
                            log_p_ref, t_ref = log_p, step
                    elif kind == "asym":
                        d_up = max(0.01, min(0.35, mu_d * HORIZON_H + Z_SIG * sig_d * SQRT_H))
                        d_dn = min(-0.01, max(-0.35, mu_d * HORIZON_H - Z_SIG * sig_d * SQRT_H))
                        if log_move <= d_dn:
                            w_sp = min(L_MAX, w_sp + step_beta)
                            log_p_ref, t_ref = log_p, step
                        elif log_move >= d_up:
                            w_sp = max(l_min, w_sp - step_beta)
                            log_p_ref, t_ref = log_p, step
                w_ref = w_sp
                eff_db = 0.01

            if step == 0 or abs(w_ref - cur_b) >= eff_db:
                tgt = max(0.0, min(L_MAX, w_ref))
                t1 = tgt if tgt <= 1.0 else (2.0 - tgt)
                t2 = 0.0 if tgt <= 1.0 else (tgt - 1.0)
                tc = (1.0 - tgt) if tgt <= 1.0 else 0.0
                to_abs = 0.5 * (abs(gross * t1 - v1) + abs(gross * t2 - v2) + abs(gross * tc - vc))
                g2 = gross if step == 0 else max(0.0, gross - to_abs * cost_frac)
                v1, v2, vc = g2 * t1, g2 * t2, g2 * tc

            r = ndx_r[idx]
            v1 = max(0.0, v1 * (1.0 + r))
            v2 = max(0.0, v2 * (1.0 + ndx_2l[idx]))
            vc *= (1.0 + rf_d[idx])
            tv = max(1e-9, v1 + v2 + vc)
            rp = tv / prev_tv - 1.0
            ex = rp - rf_d[idx]
            sum_ex += ex
            sum_ex2 += ex * ex
            prev_tv = tv
            if tv > peak:
                peak = tv
            dd_eq = tv / peak - 1.0
            if dd_eq < mdd:
                mdd = dd_eq

            log_p += math.log(1.0 + max(-0.999999, r))

        yrs = n_d / TRADING_DAYS_PER_YEAR
        cagr_arr[s] = math.pow(prev_tv / 100.0, 1.0 / yrs) - 1.0
        m = sum_ex / n_d
        sd = math.sqrt(max(1e-12, sum_ex2 / n_d - m * m))
        sh_arr[s] = (m / sd) * SQRT_252
        mdd_arr[s] = mdd

    return {"key": spec["key"], "cost_bps": spec["cost_bps"], "cagr": cagr_arr, "sh": sh_arr, "mdd": mdd_arr}


# ─────────────────────────────────────────────────────────────────────────────
# 3. Strict In-Path Recompute MC Worker (200p × 20Y + 252d warmup)
#    All estimators (KF, Dual-HV, expanding mu_log, rolling HV21) recomputed inside path
# ─────────────────────────────────────────────────────────────────────────────

def _eval_inpath_worker(spec: Dict[str, Any]) -> Dict[str, Any]:
    D: Dataset = _MC_GB["D"]
    paths: List[List[int]] = _MC_GB["paths"]
    kind = spec["kind"]  # "s2a_dual" | "s2b_kf" | "df" | "dv" | "asym"
    cost_frac = spec["cost_bps"] / 1e4
    vol_scale = spec.get("vol_scale", 1.0)
    w_init = spec.get("w_init", 1.00)
    l_min = spec.get("l_min", 0.00)
    step_beta = spec.get("step_beta", STEP_BETA)
    warm = WARMUP_DAYS

    ndx_r = D.ndx_r
    ndx_2l = D.ndx_2l_r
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
        sum_log_r = 0.0
        log_p = 0.0
        log_p_ref = 0.0
        t_ref = warm
        w_sp = max(l_min, min(L_MAX, w_init))

        v1, v2, vc = 100.0, 0.0, 0.0
        peak = 100.0
        mdd = 0.0
        prev_tv = 100.0
        sum_ex = 0.0
        sum_ex2 = 0.0

        for t, idx in enumerate(path):
            if kind == "s2b_kf" and t >= 10:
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
                sig_kf = max(0.04, min(2.50, math.exp(x_hat + 0.5 * P)))

            if t == warm:
                log_p_ref = log_p
                t_ref = warm
                w_sp = max(l_min, min(L_MAX, w_init))

            if t >= warm:
                rf_t = rf_ann[path[t - 1]] if t > 0 else rf_ann[idx]
                if kind == "s2b_kf":
                    w_ref = rk_target(sig_kf * vol_scale, rf_t)
                    eff_db = 0.15
                elif kind == "s2a_dual":
                    m21 = sum21 / 21.0
                    hv21 = math.sqrt(max(0.0, (sumsq21 - 21.0 * m21 * m21) / 20.0)) * SQRT_252
                    m125 = sum125 / 125.0
                    hv125 = math.sqrt(max(0.0, (sumsq125 - 125.0 * m125 * m125) / 124.0)) * SQRT_252
                    sig_d = max(0.04, max(hv21, hv125))
                    w_ref = rk_target(sig_d, rf_t)
                    eff_db = 0.15
                else:
                    if t > warm:
                        mu_d = sum_log_r / t
                        m21 = sum21 / 21.0
                        sig_d = max(0.002, math.sqrt(max(0.0, (sumsq21 - 21.0 * m21 * m21) / 20.0)))
                        log_move = log_p - log_p_ref
                        if kind == "df":
                            dt = t - t_ref
                            e = log_move - mu_d * dt
                            if e <= -LN_1P_DELTA:
                                w_sp = min(L_MAX, w_sp + step_beta)
                                log_p_ref, t_ref = log_p, t
                            elif e >= LN_1P_DELTA:
                                w_sp = max(l_min, w_sp - step_beta)
                                log_p_ref, t_ref = log_p, t
                        elif kind == "dv":
                            dt = t - t_ref
                            e = log_move - mu_d * dt
                            band = max(0.01, min(0.30, Z_SIG * sig_d * SQRT_H))
                            if e <= -band:
                                w_sp = min(L_MAX, w_sp + step_beta)
                                log_p_ref, t_ref = log_p, t
                            elif e >= band:
                                w_sp = max(l_min, w_sp - step_beta)
                                log_p_ref, t_ref = log_p, t
                        elif kind == "asym":
                            d_up = max(0.01, min(0.35, mu_d * HORIZON_H + Z_SIG * sig_d * SQRT_H))
                            d_dn = min(-0.01, max(-0.35, mu_d * HORIZON_H - Z_SIG * sig_d * SQRT_H))
                            if log_move <= d_dn:
                                w_sp = min(L_MAX, w_sp + step_beta)
                                log_p_ref, t_ref = log_p, t
                            elif log_move >= d_up:
                                w_sp = max(l_min, w_sp - step_beta)
                                log_p_ref, t_ref = log_p, t
                    w_ref = w_sp
                    eff_db = 0.01

                gross = v1 + v2 + vc
                cur_b = (v1 + 2.0 * v2) / gross
                if t == warm or abs(w_ref - cur_b) >= eff_db:
                    tgt = max(0.0, min(L_MAX, w_ref))
                    t1 = tgt if tgt <= 1.0 else (2.0 - tgt)
                    t2 = 0.0 if tgt <= 1.0 else (tgt - 1.0)
                    tc = (1.0 - tgt) if tgt <= 1.0 else 0.0
                    to_abs = 0.5 * (abs(gross * t1 - v1) + abs(gross * t2 - v2) + abs(gross * tc - vc))
                    g2 = gross if t == warm else max(0.0, gross - to_abs * cost_frac)
                    v1, v2, vc = g2 * t1, g2 * t2, g2 * tc

                r = ndx_r[idx]
                v1 = max(0.0, v1 * (1.0 + r))
                v2 = max(0.0, v2 * (1.0 + ndx_2l[idx]))
                vc *= (1.0 + rf_d[idx])
                tv = max(1e-9, v1 + v2 + vc)
                rp = tv / prev_tv - 1.0
                ex = rp - rf_d[idx]
                sum_ex += ex
                sum_ex2 += ex * ex
                prev_tv = tv
                if tv > peak:
                    peak = tv
                dd_eq = tv / peak - 1.0
                if dd_eq < mdd:
                    mdd = dd_eq

            rt = ndx_r[idx]
            r_buf[t] = rt
            if kind == "s2b_kf":
                sum10 += rt
                sumsq10 += rt * rt
                if t >= 10:
                    old = r_buf[t - 10]
                    sum10 -= old
                    sumsq10 -= old * old
            if kind in ("s2a_dual", "dv", "asym"):
                sum21 += rt
                sumsq21 += rt * rt
                if t >= 21:
                    old = r_buf[t - 21]
                    sum21 -= old
                    sumsq21 -= old * old
            if kind == "s2a_dual":
                sum125 += rt
                sumsq125 += rt * rt
                if t >= 125:
                    old = r_buf[t - 125]
                    sum125 -= old
                    sumsq125 -= old * old

            lr = math.log(1.0 + max(-0.999999, rt))
            sum_log_r += lr
            log_p += lr

        yrs = eval_days / TRADING_DAYS_PER_YEAR
        cagr_arr[s] = math.pow(prev_tv / 100.0, 1.0 / yrs) - 1.0
        m = sum_ex / eval_days
        sd = math.sqrt(max(1e-12, sum_ex2 / eval_days - m * m))
        sh_arr[s] = (m / sd) * SQRT_252
        mdd_arr[s] = mdd

    return {"key": spec["key"], "cost_bps": spec["cost_bps"], "cagr": cagr_arr, "sh": sh_arr, "mdd": mdd_arr}


def pct(arr: List[float], q: float) -> float:
    s = sorted(arr)
    idx = min(len(s) - 1, max(0, int(round(q * (len(s) - 1)))))
    return s[idx]


def paired_win_rate(cand: Dict[str, Any], ctrl: Dict[str, Any]) -> Tuple[float, float, float]:
    n = len(cand["cagr"])
    wc = sum(1 for i in range(n) if cand["cagr"][i] > ctrl["cagr"][i]) / n
    ws = sum(1 for i in range(n) if cand["sh"][i] > ctrl["sh"][i]) / n
    wm = sum(1 for i in range(n) if cand["mdd"][i] > ctrl["mdd"][i]) / n
    return wc, ws, wm


def main() -> None:
    parser = argparse.ArgumentParser(description="Drift-Adjusted Proportional Spider-Web (O3-Drift)")
    parser.add_argument("--mc-sims", type=int, default=1000)
    parser.add_argument("--in-path-sims", type=int, default=200)
    parser.add_argument("--mc-years", type=int, default=20)
    parser.add_argument("--block-len", type=int, default=126)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--json-out", type=str, default="")
    args = parser.parse_args()

    t0 = time.time()
    D = load_dataset("ndx")
    mu_log_lag = compute_expanding_mu_log_lag(D)
    sig_d_lag = compute_hv21_daily_lag(D)

    print(f"Loaded NDX: {D.dates[WARMUP_DAYS]} ~ {D.dates[-1]} ({D.n - WARMUP_DAYS} eval days)")
    print(f"Causal expanding mu_log at end: {mu_log_lag[-1]*100:.4f}%/d ({mu_log_lag[-1]*252*100:.2f}%/yr)")

    kf_out = compute_kf_custom(D, mode="standard")
    sig_kf = kf_out["sig"]
    tgts_s2a = build_raw_targets(D, D.sigma_dual_lag, kind="rk", vol_scale=1.0)
    tgts_s2b = build_raw_targets(D, sig_kf, kind="rk", vol_scale=1.0)

    res_s2a_5 = simulate_etf(D, tgts_s2a, cost_bps=5.0, control="deadband", deadband=0.15)
    target_beta = res_s2a_5["avg_beta"]
    s2b_scale = solve_same_beta_scale(D, sig_kf, target_beta)
    tgts_s2b_sb = build_raw_targets(D, sig_kf, kind="rk", vol_scale=s2b_scale)

    df_lmin_sb = solve_drift_lmin(D, mu_log_lag, sig_d_lag, "df", target_beta)
    dv_lmin_sb = solve_drift_lmin(D, mu_log_lag, sig_d_lag, "dv", target_beta)
    asym_lmin_sb = solve_drift_lmin(D, mu_log_lag, sig_d_lag, "asym", target_beta)

    print(f"Same-Beta Target (S2a Dual-HV Avgβ) = {target_beta:.4f}×")
    print(f"  S2b-β vol_scale = {s2b_scale:.4f}")
    print(f"  O3-DF-β l_min   = {df_lmin_sb:.4f}× | O3-DV-β l_min = {dv_lmin_sb:.4f}× | O3-Asym-β l_min = {asym_lmin_sb:.4f}×")

    def mk_sp(key: str, label: str, var: str, l_min: float) -> Dict[str, Any]:
        w_init = max(1.00, l_min)
        tgts, zpct = build_drift_grid_targets(
            D.close, mu_log_lag, sig_d_lag, WARMUP_DAYS, variant=var, w_init=w_init, l_min=l_min
        )
        return {
            "key": key, "label": label, "kind": var, "inpath_kind": var,
            "targets": tgts, "deadband": 0.01, "w_init": w_init, "l_min": l_min, "zero_pct": zpct,
        }

    strategies: List[Dict[str, Any]] = [
        {"key": "S0a_1x", "label": "S0a 1× B&H", "kind": "target_db", "targets": [1.0] * D.n, "deadband": 999.0},
        {"key": "S2a", "label": "S2a Dual-HV", "kind": "target_db", "inpath_kind": "s2a_dual", "targets": tgts_s2a, "deadband": 0.15},
        {"key": "S2b_raw", "label": "S2b KF 1.0×", "kind": "target_db", "inpath_kind": "s2b_kf", "targets": tgts_s2b, "deadband": 0.15, "vol_scale": 1.0},
        {"key": "S2b_sb", "label": f"S2b-β KF (×{s2b_scale:.3f})", "kind": "target_db", "inpath_kind": "s2b_kf", "targets": tgts_s2b_sb, "deadband": 0.15, "vol_scale": s2b_scale},
        mk_sp("O3_DF_0", "O3-DF (drift+5%, Lmin=0.0×)", "df", 0.00),
        mk_sp("O3_DF_sb", f"O3-DF-β (Lmin={df_lmin_sb:.2f}×)", "df", df_lmin_sb),
        mk_sp("O3_DV_0", "O3-DV (drift+σ√10, Lmin=0)", "dv", 0.00),
        mk_sp("O3_DV_sb", f"O3-DV-β (Lmin={dv_lmin_sb:.2f}×)", "dv", dv_lmin_sb),
        mk_sp("O3_Asym_0", "O3-Asym (μh±σ√h, Lmin=0)", "asym", 0.00),
        mk_sp("O3_Asym_sb", f"O3-Asym-β (Lmin={asym_lmin_sb:.2f}×)", "asym", asym_lmin_sb),
    ]

    print("\n=== HISTORICAL BACKTEST (NDX 1986-2026, 5 bps / 20 bps) ===")
    hdr = f"{'Strategy':<30} {'CAGR 5/20':>15} {'Sh 5/20':>13} {'Cal 5':>6} {'MDD 5':>7} {'Avgβ':>6} {'Tr/yr':>6} {'TO%':>6} {'0%d':>6}"
    print(hdr)
    print("-" * len(hdr))
    hist_results: Dict[str, Any] = {}
    for st in strategies:
        db = st["deadband"]
        r5 = simulate_etf(D, st["targets"], cost_bps=5.0, control="deadband", deadband=db, record_series=True)
        r20 = simulate_etf(D, st["targets"], cost_bps=20.0, control="deadband", deadband=db, record_series=False)
        cm = crisis_mdds(D, r5["eq"])
        zpct = st.get("zero_pct", 0.0)
        hist_results[st["key"]] = {
            "label": st["label"], "cagr_5": r5["cagr"], "cagr_20": r20["cagr"],
            "sh_5": r5["sharpe"], "sh_20": r20["sharpe"], "cal_5": r5["calmar"],
            "mdd_5": r5["mdd"], "avg_beta": r5["avg_beta"],
            "trades_per_yr": r5["trades_per_yr"], "turnover": r5["turnover"],
            "zero_cash_pct": zpct, "crises": cm,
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
            f"{zpct:5.1f}%"
        )

    print("\n=== CRISIS MDDs (5 bps) ===")
    c_names = [c[0] for c in CRISES]
    chdr = f"{'Strategy':<30} " + " ".join(f"{c:>9}" for c in c_names)
    print(chdr)
    print("-" * len(chdr))
    for st in strategies:
        cm = hist_results[st["key"]]["crises"]
        vals = " ".join(f"{cm[c]*100:8.1f}%" for c in c_names)
        print(f"{st['label']:<30} {vals}")

    # MC
    n_cpu = max(1, min(os.cpu_count() or 2, 8))
    paths_mc = _gen_paths(D.n, WARMUP_DAYS, args.mc_sims, args.mc_years, args.block_len, args.seed)
    specs_mc: List[Dict[str, Any]] = []
    for st in strategies:
        for bps in (5.0, 20.0):
            sp: Dict[str, Any] = {
                "key": st["key"], "kind": st["kind"], "cost_bps": bps,
                "deadband": st["deadband"], "w_init": st.get("w_init", 1.00),
                "l_min": st.get("l_min", 0.00), "step_beta": STEP_BETA,
            }
            if st["kind"] == "target_db":
                sp["targets"] = st["targets"]
            specs_mc.append(sp)

    payload = {"D": D, "paths": paths_mc, "mu_log_lag": mu_log_lag, "sig_d_lag": sig_d_lag}
    with mp.Pool(n_cpu, initializer=_init_mc, initargs=(payload,)) as pool:
        mc_raw = pool.map(_eval_stitched_worker, specs_mc)
    mc_map = {(r["key"], r["cost_bps"]): r for r in mc_raw}

    mc_summary: Dict[str, Any] = {}
    print(f"\n=== PAIRED STITCHED MC ({args.mc_sims} paths × {args.mc_years}Y, L={args.block_len}d) ===")
    for bps in (5.0, 20.0):
        print(f"\n--- Cost: {int(bps)} bps one-way ---")
        ctrl_a = mc_map[("S2a", bps)]
        ctrl_b = mc_map[("S2b_raw", bps)]
        mhdr = f"{'Strategy':<28} {'CAGR P5/50/95':>19} {'Sh50':>6} {'MDD P50/95':>13} {'vs S2a C/S/M':>16} {'vs S2b C/S/M':>16}"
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
                f"{st['label']:<28} "
                f"{c5*100:5.1f}/{c50*100:4.1f}/{c95*100:4.1f}% "
                f"{sh50:6.3f} "
                f"{m50*100:5.1f}/{m95*100:5.1f}% "
                f"{wa[0]*100:4.1f}/{wa[1]*100:4.1f}/{wa[2]*100:4.1f}% "
                f"{wb[0]*100:4.1f}/{wb[1]*100:4.1f}/{wb[2]*100:4.1f}%"
            )

    # Strict In-Path Recompute MC (200p x 20Y + 252d warmup)
    paths_ip = _gen_paths(D.n, WARMUP_DAYS, args.in_path_sims, args.mc_years + 1, args.block_len, args.seed + 999)
    ip_keys = ["S2a", "S2b_raw", "S2b_sb", "O3_DF_0", "O3_DF_sb", "O3_DV_0", "O3_DV_sb", "O3_Asym_0", "O3_Asym_sb"]
    specs_ip: List[Dict[str, Any]] = []
    for st in strategies:
        if st["key"] not in ip_keys:
            continue
        for bps in (5.0, 20.0):
            specs_ip.append({
                "key": st["key"], "kind": st["inpath_kind"], "cost_bps": bps,
                "vol_scale": st.get("vol_scale", 1.0),
                "w_init": st.get("w_init", 1.00), "l_min": st.get("l_min", 0.00), "step_beta": STEP_BETA,
            })

    with mp.Pool(n_cpu, initializer=_init_mc, initargs=({"D": D, "paths": paths_ip},)) as pool:
        ip_raw = pool.map(_eval_inpath_worker, specs_ip)
    ip_map = {(r["key"], r["cost_bps"]): r for r in ip_raw}

    inpath_summary: Dict[str, Any] = {}
    print(f"\n=== STRICT IN-PATH RECOMPUTE MC ({args.in_path_sims} paths × {args.mc_years}Y + {WARMUP_DAYS}d warmup) ===")
    for bps in (5.0, 20.0):
        print(f"\n--- Cost: {int(bps)} bps one-way ---")
        ctrl_a = ip_map[("S2a", bps)]
        ctrl_b = ip_map[("S2b_raw", bps)]
        ihdr = f"{'Strategy':<28} {'CAGR P5/50/95':>19} {'Sh50':>6} {'MDD P50/95':>13} {'vs S2a C/S/M':>16} {'vs S2b C/S/M':>16}"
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
                f"{st['label']:<28} "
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
            json.dump({
                "meta": {
                    "date_start": D.dates[WARMUP_DAYS], "date_end": D.dates[-1],
                    "target_avg_beta": target_beta, "s2b_scale": s2b_scale,
                    "df_lmin_sb": df_lmin_sb, "dv_lmin_sb": dv_lmin_sb, "asym_lmin_sb": asym_lmin_sb,
                },
                "historical": hist_results, "mc_stitched": mc_summary, "mc_inpath": inpath_summary,
            }, f, indent=2)
        print(f"\nSaved JSON summary to {args.json_out}")

    print(f"\nCompleted in {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
