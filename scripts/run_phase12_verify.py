#!/usr/bin/env python3
"""
run_phase12_verify.py — Phase 1–2 Open Verification Gaps & Full Benchmark Runner
================================================================================
Executes all Phase 1–2 verification items listed in reports/LESSONS_LEARNED.md §3.3
with strict zero look-ahead (day t decisions use strictly t-1 close information):

  1. Volatility Estimator Quality (Avg Vol, Daily Jump, Forward-21d QLIKE)
     - Dual-HV, KF-Smooth↑(10d), KF-Fast(5d), Down-KF-Smooth↑, CF63
     - VXN-Hybrid = max(VXN, Dual-HV)
     - VXN-EMA5-Hybrid = max(EMA_5(VXN), Dual-HV), VXN-EMA10-Hybrid
     - GJR-GARCH(1,1) (causal pre-registered equity parameters, expanding ω)
     - HAR-RV (causal expanding-window OLS on log σ_5d/21d/63d → 21d fwd log RV)
  2. Same-Beta & Conservatism Alignment
     - Volatility safety multiplier matching Avg Effective Beta to Dual-HV control
     - Zero-parameter conservative envelopes: max(KF-Smooth↑, HV125), max(KF-Fast, HV125)
  3. 5 / 10 / 15 / 20 bps One-Way Slippage Stress Test (1986–2026 & 2001–2026)
  4. mu (10% / 12% / 14% / 16%) & Borrow Spread (0.75% / 1.50%) Sensitivity
  5. Full Strategy Matrix + 1,000-path Joint-Row Stationary Block Bootstrap (20Y, L=126)
     + Paired Win-Rates vs Dual-HV control (both 1986–2026 & 2001–2026)
  6. Path-Consistent Execution Audit (300 paired paths: Joint-Row vs Strict In-Path
     recomputed HV_21d/HV_125d/Dual-HV/KF-Smooth↑/KF-Fast)
  7. Five Major Crises Stress Test (1987, 2000–2002, 2008, 2020, 2022)

Outputs:
  - reports/phase12_results.json   (complete structured payload for 3-tab HTML builder)
  - reports/mc_boot_cache.json     (raw MC paths for standalone boxplot compatibility)

Does NOT modify index.html or any production code.
"""

from __future__ import annotations

import argparse
import copy
import json
import math
import multiprocessing as mp
import os
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(SCRIPT_DIR)
REPORTS_DIR = os.path.join(ROOT_DIR, "reports")
sys.path.insert(0, SCRIPT_DIR)

import benchmark_strategies as bs  # noqa: E402
from benchmark_strategies import (  # noqa: E402
    CRISES,
    Dataset,
    KFSpec,
    SQRT_252,
    StratDef,
    TRADING_DAYS_PER_YEAR,
    WARMUP_DAYS,
    _ds,
    _gen_paths,
    _init_worker,
    _pct,
    _run_boot_one,
    beta_to_alloc,
    chi2_log_std_moments,
    compute_downside_kf,
    compute_dynamic_beta,
    compute_kalman_vol,
    eval_crisis,
    load_dataset,
    simulate_historical,
)


# ─────────────────────────────────────────────────────────────────────────────
# 1. Additional Causal Volatility Estimators (Zero Look-Ahead, t-1 lagged)
# ─────────────────────────────────────────────────────────────────────────────

def compute_vxn_hybrids(D: Dataset) -> Tuple[List[float], List[float], List[float]]:
    """
    Causal VXN-Hybrid estimators (all t-1 lagged):
      - vxn_hybrid:       max(VXN_{t-1}, Dual-HV_{t-1}) when VXN available, else Dual-HV_{t-1}
      - vxn_ema5_hybrid:  max(EMA_5(VXN)_{t-1}, Dual-HV_{t-1})
      - vxn_ema10_hybrid: max(EMA_10(VXN)_{t-1}, Dual-HV_{t-1})
    """
    n = D.n
    raw = [0.0] * n
    ema5 = [0.0] * n
    ema10 = [0.0] * n
    a5 = 2.0 / (5.0 + 1.0)
    a10 = 2.0 / (10.0 + 1.0)
    v5: Optional[float] = None
    v10: Optional[float] = None

    for i in range(n):
        dual = D.sigma_dual_lag[i]
        vxn = D.vxn_lag[i]
        if vxn is not None and math.isfinite(vxn) and vxn > 0.02:
            v5 = vxn if v5 is None else (a5 * vxn + (1.0 - a5) * v5)
            v10 = vxn if v10 is None else (a10 * vxn + (1.0 - a10) * v10)
            raw[i] = max(vxn, dual)
            ema5[i] = max(v5, dual)
            ema10[i] = max(v10, dual)
        else:
            raw[i] = dual
            ema5[i] = dual
            ema10[i] = dual
    return raw, ema5, ema10


def compute_gjr_garch_lag(
    returns: List[float],
    alpha: float = 0.04,
    gamma: float = 0.09,
    beta: float = 0.87,
) -> List[float]:
    """
    Causal GJR-GARCH(1,1) volatility forecast (zero look-ahead):
      h_t = omega_t + (alpha + gamma * I[r_{t-1} < 0]) * r_{t-1}^2 + beta * h_{t-1}
    where omega_t = (1 - persistence) * expanding_mean(r^2 up to t-1).
    Output[t] is annualized sqrt(252 * h_t), using strictly returns up to t-1.
    """
    n = len(returns)
    out = [0.20] * n
    pers = alpha + beta + 0.5 * gamma  # 0.955
    one_m_p = max(1e-6, 1.0 - pers)
    h = (0.22 * 0.22) / 252.0
    sum_r2 = 0.0
    cnt = 0

    for t in range(1, n):
        r_prev = returns[t - 1]
        r2 = r_prev * r_prev
        sum_r2 += r2
        cnt += 1
        uncond_var = (sum_r2 / cnt) if cnt >= 60 else ((0.22 * 0.22) / 252.0)
        omega = one_m_p * uncond_var
        asym = gamma if r_prev < 0.0 else 0.0
        h = max(1e-8, omega + (alpha + asym) * r2 + beta * h)
        out[t] = max(0.05, min(1.50, math.sqrt(h * 252.0)))
    return out


def _solve_4x4(A: List[List[float]], b: List[float]) -> Optional[List[float]]:
    """Gaussian elimination with partial pivoting for a 4x4 system."""
    M = [row[:] + [b[i]] for i, row in enumerate(A)]
    for col in range(4):
        piv = max(range(col, 4), key=lambda r: abs(M[r][col]))
        if abs(M[piv][col]) < 1e-12:
            return None
        M[col], M[piv] = M[piv], M[col]
        div = M[col][col]
        for j in range(col, 5):
            M[col][j] /= div
        for r in range(4):
            if r != col:
                f = M[r][col]
                for j in range(col, 5):
                    M[r][j] -= f * M[col][j]
    return [M[i][4] for i in range(4)]


def compute_har_rv_lag(D: Dataset, refit_every: int = 21) -> List[float]:
    """
    Causal HAR-RV (Corsi 2009) using expanding-window Ridge-regularized OLS
    on log(HV_5d), log(HV_21d), log(HV_63d) to predict 21-day forward log RV.
    Strictly causal: at day t, training pairs (s, s+21) only include s+21 <= t-1.
    """
    n = D.n
    hv63_lag = bs._lagged_hv(D.ndx_r, 63, fallback=0.20)
    # Realized 21d vol ending at day u (uses returns[u-20 .. u])
    # Note: D.hv21_lag[u+1] uses returns[u-20 .. u]!
    out = [0.20] * n

    # Sufficient statistics for Ridge OLS: XtX (4x4), Xty (4)
    XtX = [[0.0] * 4 for _ in range(4)]
    Xty = [0.0] * 4
    n_obs = 0
    coef: Optional[List[float]] = None

    for t in range(1, n):
        # Day t can observe realized 21d vol ending at t-1, whose features were at s = t - 21
        s = t - 21
        if s >= 64:
            x = [
                1.0,
                math.log(max(D.hv5_lag[s], 0.04)),
                math.log(max(D.hv21_lag[s], 0.04)),
                math.log(max(hv63_lag[s], 0.04)),
            ]
            # Target y = log(realized 21d vol over returns[s .. s+20]), which equals D.hv21_lag[t]
            y = math.log(max(D.hv21_lag[t], 0.04))
            for a in range(4):
                Xty[a] += x[a] * y
                for b in range(4):
                    XtX[a][b] += x[a] * x[b]
            n_obs += 1
            if n_obs >= 120 and (coef is None or n_obs % refit_every == 0):
                # Mild ridge on slopes (1e-2) for numerical stability
                A = [row[:] for row in XtX]
                for k in range(1, 4):
                    A[k][k] += 0.5
                sol = _solve_4x4(A, Xty)
                if sol is not None:
                    coef = sol

        # Predict day t volatility using strictly t-1 features
        l5 = math.log(max(D.hv5_lag[t], 0.04))
        l21 = math.log(max(D.hv21_lag[t], 0.04))
        l63 = math.log(max(hv63_lag[t], 0.04))
        if coef is not None:
            pred_log = coef[0] + coef[1] * l5 + coef[2] * l21 + coef[3] * l63
            sig = math.exp(max(math.log(0.05), min(math.log(1.50), pred_log)))
        else:
            # Pre-warmup fallback: standard Corsi-style blend
            sig = math.exp(0.25 * l5 + 0.45 * l21 + 0.30 * l63)
        out[t] = max(0.05, min(1.50, sig))
    return out


# ─────────────────────────────────────────────────────────────────────────────
# 2. Volatility Estimator Diagnostics (Avg Vol, Daily Jump, Forward-21d QLIKE)
# ─────────────────────────────────────────────────────────────────────────────

def compute_vol_diagnostics(
    D: Dataset,
    vol_arr: List[float],
    start_idx: int,
) -> Dict[str, float]:
    """
    Computes:
      - avg_vol_pct: average estimated annualized vol (%)
      - daily_jump_bps: mean |sigma_t - sigma_{t-1}| in bps
      - qlike_fwd21: mean Forward-21d QLIKE = r_var/est_var - ln(r_var/est_var) - 1
    """
    n = D.n
    end_idx = n - 21
    arr = vol_arr[start_idx:n]
    avg_vol = (sum(arr) / len(arr)) * 100.0
    dj = (sum(abs(arr[i] - arr[i - 1]) for i in range(1, len(arr))) / max(1, len(arr) - 1)) * 10000.0

    # Forward 21-day realized variance: (252/21) * sum_{k=0}^{20} r_{t+k}^2
    qlike_sum = 0.0
    qlike_cnt = 0
    for t in range(start_idx, end_idx):
        rv_sq = 0.0
        for k in range(21):
            rk = D.ndx_r[t + k]
            rv_sq += rk * rk
        rv_var = max(1e-6, (252.0 / 21.0) * rv_sq)
        est_s = max(0.04, vol_arr[t])
        est_var = est_s * est_s
        ratio = rv_var / est_var
        qlike_sum += ratio - math.log(ratio) - 1.0
        qlike_cnt += 1

    return {
        "avg_vol_pct": round(avg_vol, 2),
        "daily_jump_bps": round(dj, 1),
        "qlike_fwd21": round(qlike_sum / max(1, qlike_cnt), 4),
    }


# ─────────────────────────────────────────────────────────────────────────────
# 3. Same-Beta Matching (Conservatism Alignment)
# ─────────────────────────────────────────────────────────────────────────────

def find_same_beta_multiplier(
    D: Dataset,
    base_vol: List[float],
    sp_template: StratDef,
    target_avg_beta: float,
    start_date: Optional[str] = None,
) -> Tuple[float, List[float]]:
    """
    Binary-searches a constant volatility safety multiplier m in [0.70, 1.60]
    so that simulate_historical(m * base_vol) achieves avg_beta ≈ target_avg_beta.
    """
    lo, hi = 0.70, 1.60
    best_m = 1.0
    for _ in range(22):
        mid = 0.5 * (lo + hi)
        scaled = [v * mid for v in base_vol]
        h = simulate_historical(D, scaled, sp_template, start_date=start_date, record_daily=False)
        best_m = mid
        if h["avg_beta"] > target_avg_beta:
            lo = mid  # higher vol multiplier -> lower beta
        else:
            hi = mid
        if abs(h["avg_beta"] - target_avg_beta) < 0.001:
            break
    return best_m, [v * best_m for v in base_vol]


# ─────────────────────────────────────────────────────────────────────────────
# 4. Strict In-Path Filter Recompute Audit (Path-Consistent Execution Check)
# ─────────────────────────────────────────────────────────────────────────────

_INPATH_GB: Dict[str, Any] = {}


def _init_inpath_worker(payload: Dict[str, Any]) -> None:
    _INPATH_GB.clear()
    _INPATH_GB.update(payload)


def _run_inpath_audit_one(mode: str) -> Tuple[str, Dict[str, Any]]:
    """
    Runs 300 bootstrap paths with STRICT IN-PATH volatility recomputation
    (recomputing HV_21d, HV_125d, Dual-HV, KF-Smooth↑, KF-Fast strictly from
    each synthetic path's own return sequence after a 252-day in-path warmup).
    Compares against Joint-Row execution on the exact same 300 paths (post-warmup).
    """
    ndx_r = _INPATH_GB["ndx_r"]
    r2l = _INPATH_GB["r2l"]
    r3l = _INPATH_GB["r3l"]
    rf_d = _INPATH_GB["rf_d"]
    rf_ann = _INPATH_GB["rf_ann"]
    paths = _INPATH_GB["paths"]  # each path has length 252 + years*252
    vol_map = _INPATH_GB["vol_map"]
    years = _INPATH_GB["years"]

    sims = len(paths)
    warm = 252
    eval_days = years * TRADING_DAYS_PER_YEAR
    tx_rate = 5.0 / 10000.0
    band = 0.15
    mu = 0.16
    kelly_k = 0.50
    spread = 0.0075
    l_max = 1.60

    # Pre-fetch chi2 constants for KF modes
    if mode == "kf_smooth":
        obs_w, phi, q_base, q_mult, asym_up = 10, 0.98, 0.0005, 25.0, True
    elif mode == "kf_fast":
        obs_w, phi, q_base, q_mult, asym_up = 5, 0.98, 0.0040, 10.0, False
    else:
        obs_w, phi, q_base, q_mult, asym_up = 21, 0.98, 0.0005, 25.0, True
    bias_c, r_var = chi2_log_std_moments(obs_w)

    joint_vol = vol_map[mode]

    def run_sim(use_inpath: bool) -> Tuple[List[float], List[float], List[float], List[float]]:
        c_raw, s_raw, m_raw, to_raw = [0.0] * sims, [0.0] * sims, [0.0] * sims, [0.0] * sims
        for s in range(sims):
            seq = paths[s]
            n_seq = len(seq)
            # Recompute path-local returns
            pr = [ndx_r[ri] for ri in seq]

            if use_inpath:
                # Compute strictly causal in-path volatility over pr[0 .. n_seq-1]
                sig_path = [0.20] * n_seq
                if mode == "dual_hv":
                    # Rolling 21d & 125d sample std lagged by 1
                    csum = [0.0] * (n_seq + 1)
                    csum2 = [0.0] * (n_seq + 1)
                    for k in range(n_seq):
                        csum[k + 1] = csum[k] + pr[k]
                        csum2[k + 1] = csum2[k] + pr[k] * pr[k]
                    for t in range(125, n_seq):
                        s21 = csum[t] - csum[t - 21]
                        q21 = csum2[t] - csum2[t - 21]
                        v21 = max(0.0, (q21 - s21 * s21 / 21.0) / 20.0)
                        s125 = csum[t] - csum[t - 125]
                        q125 = csum2[t] - csum2[t - 125]
                        v125 = max(0.0, (q125 - s125 * s125 / 125.0) / 124.0)
                        sig_path[t] = max(math.sqrt(v21) * SQRT_252, math.sqrt(v125) * SQRT_252, 0.04)
                else:
                    # In-path rolling obs_w HV + recursive Log-KF
                    csum = [0.0] * (n_seq + 1)
                    csum2 = [0.0] * (n_seq + 1)
                    for k in range(n_seq):
                        csum[k + 1] = csum[k] + pr[k]
                        csum2[k + 1] = csum2[k] + pr[k] * pr[k]
                    x_hat = math.log(0.22)
                    P = 0.15
                    z_sum = 0.0
                    z_cnt = 0
                    for t in range(1, n_seq):
                        if t >= obs_w:
                            sw = csum[t] - csum[t - obs_w]
                            qw = csum2[t] - csum2[t - obs_w]
                            vw = max(0.0, (qw - sw * sw / obs_w) / (obs_w - 1))
                            hv_obs = max(0.03, math.sqrt(vw) * SQRT_252)
                        else:
                            hv_obs = 0.22
                        z = math.log(hv_obs) - bias_c
                        x_bar = (z_sum / z_cnt) if z_cnt >= 60 else math.log(0.22)
                        x_pred = x_bar + phi * (x_hat - x_bar)
                        P_pred = phi * phi * P + q_base
                        e = z - x_pred
                        S = P_pred + r_var
                        trig = (e > 2.0 * math.sqrt(S)) if asym_up else (abs(e) > 2.0 * math.sqrt(S))
                        if trig:
                            P_pred = phi * phi * P + q_base * q_mult
                            S = P_pred + r_var
                        K = P_pred / S
                        x_hat = x_pred + K * e
                        P = (1.0 - K) * P_pred
                        z_sum += z
                        z_cnt += 1
                        sig_path[t] = max(0.05, min(1.50, math.exp(x_hat + 0.5 * P)))

            v0, v1, v2, v3 = 100.0, 0.0, 0.0, 0.0
            prev_tv = 100.0
            peak = 100.0
            max_dd = 0.0
            s_ex = s_ex2 = to_s = 0.0

            for d in range(eval_days):
                idx = warm + d
                ri = seq[idx]
                sig = sig_path[idx] if use_inpath else joint_vol[ri]
                rf = rf_ann[ri]
                v = sig * sig
                w_c = max(0.0, kelly_k * (mu - rf) / v)
                w_l = max(0.0, kelly_k * (mu - (rf + spread)) / v)
                wt = max(0.0, min(l_max, w_c if w_c <= 1.0 else (w_l if w_l > 1.0 else 1.0)))

                g = v0 + v1 + v2 + v3
                cb = (v0 + 2.0 * v1 + 3.0 * v2) / g if g > 1e-9 else 0.0
                if d == 0 or abs(wt - cb) >= band:
                    t0, t1, t2, t3 = beta_to_alloc(wt)
                    to_abs = 0.5 * (abs(g * t0 - v0) + abs(g * t1 - v1) + abs(g * t2 - v2) + abs(g * t3 - v3))
                    g2 = g if d == 0 else max(0.0, g - to_abs * tx_rate)
                    v0, v1, v2, v3 = g2 * t0, g2 * t1, g2 * t2, g2 * t3
                    if d > 0:
                        to_s += to_abs / max(g, 1e-9)

                v0 = max(0.0, v0 * (1.0 + ndx_r[ri]))
                v1 = max(0.0, v1 * (1.0 + r2l[ri]))
                v2 = max(0.0, v2 * (1.0 + r3l[ri]))
                v3 = max(0.0, v3 * (1.0 + rf_d[ri]))
                tv = max(1e-9, v0 + v1 + v2 + v3)
                rp = tv / prev_tv - 1.0
                ex = rp - rf_d[ri]
                s_ex += ex
                s_ex2 += ex * ex
                prev_tv = tv
                if tv > peak:
                    peak = tv
                else:
                    dd = (peak - tv) / peak
                    if dd > max_dd:
                        max_dd = dd

            c_raw[s] = (math.pow(max(prev_tv / 100.0, 1e-9), 1.0 / years) - 1.0) * 100.0
            m_ex = s_ex / eval_days
            v_ex = max(0.0, (s_ex2 - eval_days * m_ex * m_ex) / max(eval_days - 1, 1))
            s_raw[s] = (m_ex / math.sqrt(v_ex)) * SQRT_252 if v_ex > 1e-18 else 0.0
            m_raw[s] = max_dd * 100.0
            to_raw[s] = (to_s / years) * 100.0
        return c_raw, s_raw, m_raw, to_raw

    jc, js, jm, jto = run_sim(False)
    ic, is_, im, ito = run_sim(True)

    dc = sorted([ic[i] - jc[i] for i in range(sims)])
    ds_ = sorted([is_[i] - js[i] for i in range(sims)])
    dm = sorted([im[i] - jm[i] for i in range(sims)])
    dto = sorted([ito[i] - jto[i] for i in range(sims)])

    return mode, {
        "sims": sims,
        "joint_cagr_p50": round(_pct(sorted(jc), 50), 2),
        "inpath_cagr_p50": round(_pct(sorted(ic), 50), 2),
        "delta_cagr_p50": round(_pct(dc, 50), 2),
        "joint_sharpe_p50": round(_pct(sorted(js), 50), 3),
        "inpath_sharpe_p50": round(_pct(sorted(is_), 50), 3),
        "delta_sharpe_p50": round(_pct(ds_, 50), 3),
        "joint_mdd_p50": round(_pct(sorted(jm), 50), 1),
        "inpath_mdd_p50": round(_pct(sorted(im), 50), 1),
        "delta_mdd_p50": round(_pct(dm, 50), 1),
        "joint_to_p50": round(_pct(sorted(jto), 50), 0),
        "inpath_to_p50": round(_pct(sorted(ito), 50), 0),
        "delta_to_p50": round(_pct(dto, 50), 0),
    }


# ─────────────────────────────────────────────────────────────────────────────
# 5. Main Runner
# ─────────────────────────────────────────────────────────────────────────────

def main() -> None:
    ap = argparse.ArgumentParser(description="Phase 1–2 Verification Suite & Unified Report Data Builder")
    ap.add_argument("--sims", type=int, default=1000, help="Bootstrap simulations (default: 1000)")
    ap.add_argument("--mc-years", type=int, default=20, help="Bootstrap horizon in years (default: 20)")
    ap.add_argument("--block-len", type=int, default=126, help="Expected block length in days (default: 126)")
    ap.add_argument("--inpath-sims", type=int, default=300, help="Strict in-path audit simulations (default: 300)")
    ap.add_argument("--seed", type=int, default=20261218, help="RNG seed")
    ap.add_argument("--workers", type=int, default=max(1, min(8, (os.cpu_count() or 2))))
    args = ap.parse_args()

    t0 = time.time()
    D = load_dataset(rf_source="ndx_csv")
    print(f"[Data] NDX: {D.n:,} rows ({D.dates[0]} ~ {D.dates[-1]}), post-warmup start {D.dates[WARMUP_DAYS]}")
    print(f"[Data] ^VXN={D.vxn_available} ({D.dates[D.vxn_start_idx] if D.vxn_start_idx else 'N/A'}), ^SKEW={D.skew_available} ({D.dates[D.skew_start_idx] if D.skew_start_idx else 'N/A'})")

    # 1) Build all volatility estimators
    kf_smooth, tr_s = compute_kalman_vol(D, KFSpec("kf_smooth", "KF-Smooth↑(10d)", obs_window=10, phi=0.98, q_base=0.0005, q_crisis_mult=25.0, asym_up_only=True))
    kf_fast, tr_f = compute_kalman_vol(D, KFSpec("kf_fast", "KF-Fast(5d)", obs_window=5, phi=0.98, q_base=0.0040, q_crisis_mult=10.0, asym_up_only=False))
    kf_b_raw, _ = compute_kalman_vol(D, KFSpec("kf_b_raw", "KF-B(10d+VXN,VRP=0)", obs_window=10, phi=0.98, q_base=0.0005, q_crisis_mult=25.0, asym_up_only=True, use_vxn=True, vrp_scale=0.0))
    down_kf_smooth, _ = compute_downside_kf(D, kf_smooth, obs_window=10, phi=0.98, q_base=0.0005, q_crisis_mult=25.0, asym_up_only=True)
    down_kf_fast, _ = compute_downside_kf(D, kf_fast, obs_window=10, phi=0.98, q_base=0.0025, q_crisis_mult=10.0, asym_up_only=False)

    vxn_hyb, vxn_ema5_hyb, vxn_ema10_hyb = compute_vxn_hybrids(D)
    gjr_garch = compute_gjr_garch_lag(D.ndx_r)
    har_rv = compute_har_rv_lag(D)

    # Zero-parameter conservative envelopes: max(KF, HV125)
    kf_smooth_env = [max(kf_smooth[i], D.hv125_lag[i]) for i in range(D.n)]
    kf_fast_env = [max(kf_fast[i], D.hv125_lag[i]) for i in range(D.n)]

    # Control baseline: Rate-Kelly Dual-HV (δ=15%) -> get exact target Avg Effective Beta
    ctrl_sp = StratDef("s2a_rk_dual", "S2a", "Rate-Kelly (δ=15%)", "rate_kelly", "dual_hv", "Dual-HV", deadband=0.15, color="#f59e0b")
    ctrl_hist = simulate_historical(D, D.sigma_dual_lag, ctrl_sp, record_daily=False)
    target_beta = ctrl_hist["avg_beta"]
    print(f"[Control] Dual-HV (δ=15%) Avg Effective Beta = {target_beta:.4f}× (CAGR {ctrl_hist['cagr']:.2f}%, Sharpe {ctrl_hist['sharpe']:.3f}, MDD -{ctrl_hist['mdd']:.1f}%)")

    # Same-Beta volatility safety multipliers (conservatism alignment)
    m_kfs, kf_smooth_sb = find_same_beta_multiplier(D, kf_smooth, ctrl_sp, target_beta)
    m_kff, kf_fast_sb = find_same_beta_multiplier(D, kf_fast, ctrl_sp, target_beta)
    m_gjr, gjr_sb = find_same_beta_multiplier(D, gjr_garch, ctrl_sp, target_beta)
    m_har, har_sb = find_same_beta_multiplier(D, har_rv, ctrl_sp, target_beta)
    print(f"[Same-Beta Multipliers] KF-Smooth↑={m_kfs:.3f}×, KF-Fast={m_kff:.3f}×, GJR-GARCH={m_gjr:.3f}×, HAR-RV={m_har:.3f}×")

    vol_map: Dict[str, List[float]] = {
        "dual_hv": D.sigma_dual_lag,
        "ewma60": D.sigma_ewma60_lag,
        "kf_smooth": kf_smooth,
        "kf_fast": kf_fast,
        "kf_smooth_sb": kf_smooth_sb,
        "kf_fast_sb": kf_fast_sb,
        "kf_smooth_env": kf_smooth_env,
        "kf_fast_env": kf_fast_env,
        "kf_b_raw": kf_b_raw,
        "vxn_hybrid": vxn_hyb,
        "vxn_ema5_hybrid": vxn_ema5_hyb,
        "vxn_ema10_hybrid": vxn_ema10_hyb,
        "gjr_garch": gjr_garch,
        "gjr_sb": gjr_sb,
        "har_rv": har_rv,
        "har_sb": har_sb,
        "down_kf_smooth": down_kf_smooth,
        "down_kf_fast": down_kf_fast,
        "down_dual_hv": D.sigma_down_dual_lag,
        "cf63": D.sigma_cf63_lag,
    }

    # 2) Volatility Estimator Quality Table (1986–2026 & 2001–2026)
    diag_items = [
        ("dual_hv", "Dual-HV (max 21d/125d) [對照基準]"),
        ("kf_smooth", "KF-Smooth↑ (10d, φ=.98, Q=5e-4)"),
        ("kf_smooth_env", "KF-Smooth↑ + HV125 包絡線"),
        ("kf_fast", "KF-Fast (5d, φ=.98, Q=4e-3)"),
        ("kf_fast_env", "KF-Fast + HV125 包絡線"),
        ("gjr_garch", "GJR-GARCH(1,1) (非對稱計量基準)"),
        ("har_rv", "HAR-RV (5/21/63d 擴展窗口 OLS)"),
        ("vxn_hybrid", "VXN-Hybrid (max VXN, Dual-HV)"),
        ("vxn_ema5_hybrid", "VXN-EMA5-Hybrid (平滑5d VXN)"),
        ("vxn_ema10_hybrid", "VXN-EMA10-Hybrid (平滑10d VXN)"),
        ("down_kf_smooth", "Down-KF-Smooth↑ (下檔半波動)"),
        ("cf63", "Cornish-Fisher 63d (3/4階矩)"),
    ]
    vol_diag_full = []
    vol_diag_2001 = []
    idx_2001 = D.vxn_start_idx or WARMUP_DAYS
    print("\n=== A. VOLATILITY ESTIMATOR QUALITY (1986–2026 | 2001–2026) ===")
    for k, lbl in diag_items:
        df = compute_vol_diagnostics(D, vol_map[k], WARMUP_DAYS)
        d01 = compute_vol_diagnostics(D, vol_map[k], idx_2001)
        vol_diag_full.append({"key": k, "label": lbl, **df})
        vol_diag_2001.append({"key": k, "label": lbl, **d01})
        print(f"  {lbl:<36} | Full: Vol {df['avg_vol_pct']:5.2f}%, Jmp {df['daily_jump_bps']:4.1f}bp, QLIKE {df['qlike_fwd21']:.4f} | 01-26: Vol {d01['avg_vol_pct']:5.2f}%, QLIKE {d01['qlike_fwd21']:.4f}")

    # 3) Full Strategy Matrix (S0–S6b + Phase 1–2 Contenders)
    specs: List[StratDef] = [
        StratDef("s0_bh",              "S0a",   "Buy & Hold 原型 (1x NDX)",       "bh",            "dual_hv",          "無濾波",                 color="#94a3b8"),
        StratDef("s0b_bh2x",           "S0b",   "Buy & Hold 單日2×槓桿 (2x NDX)", "bh_2x",         "dual_hv",          "無濾波(2×)",              color="#64748b"),
        StratDef("s1a_drift",          "S1a",   "B1.2 Drift (±0.05)",            "drift_b12",     "dual_hv",          "靜態偏移",               color="#fb7185"),
        StratDef("s1b_433",            "S1b",   "433 聰明再平衡 (↑30%/↓2%)",       "smart_433",     "dual_hv",          "年調棘輪",               color="#2dd4bf"),

        # Rate-Kelly Core & Phase 1–2 Verification Variants
        StratDef("s2a_rk_dual",        "S2a",   "Rate-Kelly (δ=15%)",            "rate_kelly",    "dual_hv",          "Dual-HV",                deadband=0.15, color="#f59e0b"),
        StratDef("s2a_rk_dual10",      "S2a*",  "Rate-Kelly (δ=10%)",            "rate_kelly",    "dual_hv",          "Dual-HV(δ10)",           deadband=0.10, color="#d97706"),
        StratDef("s2b_rk_kfs",         "S2b",   "Rate-Kelly (δ=15%)",            "rate_kelly",    "kf_smooth",        "KF-Smooth↑(10d)",        deadband=0.15, color="#22c55e"),
        StratDef("s2b_rk_kfs_sb",      "S2b-β", f"Rate-Kelly 同Beta (×{m_kfs:.2f})", "rate_kelly", "kf_smooth_sb",   "KF-Smooth↑同β",          deadband=0.15, color="#4ade80"),
        StratDef("s2b_rk_kfs_env",     "S2b-E", "Rate-Kelly 包絡線 (δ=15%)",      "rate_kelly",    "kf_smooth_env",    "max(KF-Sm↑,HV125)",      deadband=0.15, color="#16a34a"),
        StratDef("s2b_rk_kff",         "S2b",   "Rate-Kelly (δ=15%)",            "rate_kelly",    "kf_fast",          "KF-Fast(5d)",            deadband=0.15, color="#10b981"),
        StratDef("s2b_rk_kff_sb",      "S2b-β", f"Rate-Kelly 同Beta (×{m_kff:.2f})", "rate_kelly", "kf_fast_sb",     "KF-Fast同β",             deadband=0.15, color="#34d399"),
        StratDef("s2b_rk_kff_env",     "S2b-E", "Rate-Kelly 包絡線 (δ=15%)",      "rate_kelly",    "kf_fast_env",      "max(KF-Fast,HV125)",     deadband=0.15, color="#059669"),
        StratDef("s2m_mm_kf",          "S2m",   "Moreira-Muir 1/σ² (c=0.055)",   "mm",            "kf_smooth",        "KF-Smooth↑(10d)",        deadband=0.15, vol_target=0.055, l_max=1.60, color="#fbbf24"),

        # VXN-Hybrid & Smoothed VXN-Hybrid
        StratDef("s2c_rk_vxn",         "S2c",   "Rate-Kelly VXN-Hybrid (δ=15%)", "rate_kelly",    "vxn_hybrid",       "max(VXN,Dual)",          deadband=0.15, color="#06b6d4"),
        StratDef("s2c_rk_vxn_e5",      "S2c",   "Rate-Kelly VXN-EMA5 (δ=15%)",   "rate_kelly",    "vxn_ema5_hybrid",  "max(VXN-E5,Dual)",       deadband=0.15, color="#22d3ee"),
        StratDef("s2c_rk_vxn_e10",     "S2c",   "Rate-Kelly VXN-EMA10 (δ=15%)",  "rate_kelly",    "vxn_ema10_hybrid", "max(VXN-E10,Dual)",      deadband=0.15, color="#67e8f9"),
        StratDef("s2c_rk_vxn_e5_d20",  "S2c",   "Rate-Kelly VXN-EMA5 (δ=20%)",   "rate_kelly",    "vxn_ema5_hybrid",  "max(VXN-E5,Dual)δ20",    deadband=0.20, color="#0891b2"),

        # Econometric Benchmarks: GJR-GARCH & HAR-RV (Raw & Same-Beta)
        StratDef("s2d_rk_gjr",         "S2d",   "Rate-Kelly GJR-GARCH (δ=15%)",  "rate_kelly",    "gjr_garch",        "GJR-GARCH(1,1)",         deadband=0.15, color="#a855f7"),
        StratDef("s2d_rk_gjr_sb",      "S2d-β", f"Rate-Kelly GJR同Beta(×{m_gjr:.2f})", "rate_kelly", "gjr_sb",       "GJR-GARCH同β",           deadband=0.15, color="#c084fc"),
        StratDef("s2d_rk_har",         "S2d",   "Rate-Kelly HAR-RV (δ=15%)",     "rate_kelly",    "har_rv",           "HAR-RV(5/21/63)",        deadband=0.15, color="#e879f9"),
        StratDef("s2d_rk_har_sb",      "S2d-β", f"Rate-Kelly HAR同Beta(×{m_har:.2f})", "rate_kelly", "har_sb",       "HAR-RV同β",              deadband=0.15, color="#f0abfc"),

        # Higher-moment S6a / S6-CF / S6b
        StratDef("s6a_rk_dkfs",        "S6a",   "Rate-Kelly 下檔半波動 (δ=15%)",  "rate_kelly",    "down_kf_smooth",   "Down-KF-Smooth↑",        deadband=0.15, color="#84cc16"),
        StratDef("s6a_rk_cf",          "S6-CF", "Rate-Kelly 3/4階CF (δ=15%)",     "rate_kelly",    "cf63",             "Cornish-Fisher63",       deadband=0.15, color="#9333ea"),

        # S3 Lo Dual / KF & S4 Rate-Lo & S5 TSMOM
        StratDef("s3a_lo28_dual",      "S3a",   "Lo 同Beta 28%/1.6× (δ=15%)",    "lo",            "dual_hv",          "Dual-HV",                deadband=0.15, vol_target=0.28, l_max=1.60, color="#fb923c"),
        StratDef("s3b_lo28_kfs",       "S3b",   "Lo 同Beta 28%/1.6× (δ=15%)",    "lo",            "kf_smooth",        "KF-Smooth↑(10d)",        deadband=0.15, vol_target=0.28, l_max=1.60, color="#38bdf8"),
        StratDef("s3a_lo20_dual",      "S3a",   "Lo 防禦 20%/1.2× (δ=15%)",      "lo",            "dual_hv",          "Dual-HV",                deadband=0.15, vol_target=0.20, l_max=1.20, color="#818cf8"),
        StratDef("s4_rlo_065_dual",    "S4",    "Rate-Lo SR=0.65 (δ=15%)",       "rate_lo",       "dual_hv",          "Dual-HV",                deadband=0.15, sr_target=0.65, l_max=1.60, color="#ec4899"),
        StratDef("s4_rlo_065_kfs",     "S4",    "Rate-Lo SR=0.65 (δ=15%)",       "rate_lo",       "kf_smooth",        "KF-Smooth↑(10d)",        deadband=0.15, sr_target=0.65, l_max=1.60, color="#f472b6"),
        StratDef("s4_rlo_045_dual",    "S4*",   "Rate-Lo 同Beta SR=0.45",        "rate_lo",       "dual_hv",          "Dual-HV",                deadband=0.15, sr_target=0.45, l_max=1.60, color="#db2777"),
        StratDef("s5b_tsmom_dual",     "S5b",   "AQR 混合動能 21/63/252",        "tsmom_blend",   "dual_hv",          "Dual-HV",                deadband=0.15, vol_target=0.24, l_max=1.60, color="#eab308"),
    ]
    if D.vxn_available:
        specs.append(StratDef("s2b_rk_kfb0", "S2b-B", "Rate-Kelly (δ=15%)", "rate_kelly", "kf_b_raw", "KF-B(VXN,VRP=0)", deadband=0.15, color="#14b8a6"))
    if D.skew_available:
        specs.extend([
            StratDef("s6b_rk_kfs_skew",  "S6b", "Rate-Kelly + SKEW>140護欄", "rate_kelly", "kf_smooth", "KF+SKEW140",   deadband=0.15, skew_thresh=140.0, color="#2dd4bf"),
            StratDef("s6b_rk_dual_skew", "S6b", "Rate-Kelly + SKEW>140護欄", "rate_kelly", "dual_hv",   "Dual+SKEW140", deadband=0.15, skew_thresh=140.0, color="#f97316"),
        ])

    sp_by_k = {s.key: s for s in specs}

    # 4) Historical Backtests (Full & 2001–2026)
    hist_full: Dict[str, Dict[str, Any]] = {}
    hist_2001: Dict[str, Dict[str, Any]] = {}
    for sp in specs:
        hist_full[sp.key] = simulate_historical(D, vol_map[sp.vol_key], sp, record_daily=True)
        hist_2001[sp.key] = simulate_historical(D, vol_map[sp.vol_key], sp, start_date="2001-01-24", record_daily=False)

    # 5) Slippage Stress Test (5 / 10 / 15 / 20 bps one-way)
    slip_keys = [
        "s2a_rk_dual", "s2a_rk_dual10",
        "s2b_rk_kfs", "s2b_rk_kfs_sb", "s2b_rk_kfs_env",
        "s2b_rk_kff", "s2b_rk_kff_sb", "s2b_rk_kff_env",
        "s2c_rk_vxn", "s2c_rk_vxn_e5", "s2c_rk_vxn_e10", "s2c_rk_vxn_e5_d20",
        "s2d_rk_gjr", "s2d_rk_har", "s2m_mm_kf",
    ]
    slippage_rows_full = []
    slippage_rows_2001 = []
    print("\n=== B. SLIPPAGE STRESS TEST (5 / 10 / 15 / 20 bps one-way, 1986–2026) ===")
    for k in slip_keys:
        sp = sp_by_k[k]
        row_f: Dict[str, Any] = {"key": k, "code": sp.code, "label": f"{sp.name} [{sp.vol_label}]"}
        row_01: Dict[str, Any] = {"key": k, "code": sp.code, "label": f"{sp.name} [{sp.vol_label}]"}
        for bps in (5, 10, 15, 20):
            sp_b = copy.copy(sp)
            sp_b.tx_bps = float(bps)
            hf = simulate_historical(D, vol_map[sp.vol_key], sp_b, record_daily=False)
            h01 = simulate_historical(D, vol_map[sp.vol_key], sp_b, start_date="2001-01-24", record_daily=False)
            row_f[f"cagr_{bps}"] = round(hf["cagr"], 2)
            row_f[f"sharpe_{bps}"] = round(hf["sharpe"], 3)
            row_f[f"calmar_{bps}"] = round(hf["calmar"], 3)
            row_f[f"mdd_{bps}"] = round(hf["mdd"], 1)
            row_01[f"cagr_{bps}"] = round(h01["cagr"], 2)
            row_01[f"sharpe_{bps}"] = round(h01["sharpe"], 3)
            row_01[f"mdd_{bps}"] = round(h01["mdd"], 1)
        row_f["to"] = round(hist_full[k]["ann_turnover_pct"], 0)
        row_f["trades"] = round(hist_full[k]["trades_per_yr"], 1)
        row_01["to"] = round(hist_2001[k]["ann_turnover_pct"], 0)
        slippage_rows_full.append(row_f)
        slippage_rows_2001.append(row_01)
        print(f"  {row_f['label']:<44} | TO {row_f['to']:4.0f}% | CAGR 5/10/15/20bp: {row_f['cagr_5']:5.2f}/{row_f['cagr_10']:5.2f}/{row_f['cagr_15']:5.2f}/{row_f['cagr_20']:5.2f}% | Sh 5->20: {row_f['sharpe_5']:.3f}->{row_f['sharpe_20']:.3f}")

    # 6) mu & Borrow Spread Sensitivity
    sens_keys = [
        "s2a_rk_dual", "s2b_rk_kfs", "s2b_rk_kfs_sb", "s2b_rk_kfs_env",
        "s2b_rk_kff", "s2c_rk_vxn_e5", "s2d_rk_gjr", "s2d_rk_har",
    ]
    sens_rows = []
    print("\n=== C. MU (10/12/14/16%) & SPREAD (1.50%) SENSITIVITY (1986–2026) ===")
    for k in sens_keys:
        sp = sp_by_k[k]
        r: Dict[str, Any] = {"key": k, "code": sp.code, "label": f"{sp.name} [{sp.vol_label}]"}
        for mu_v in (0.10, 0.12, 0.14, 0.16):
            sp_m = copy.copy(sp)
            sp_m.mu = mu_v
            hm = simulate_historical(D, vol_map[sp.vol_key], sp_m, record_daily=False)
            tag = int(round(mu_v * 100))
            r[f"mu{tag}_cagr"] = round(hm["cagr"], 2)
            r[f"mu{tag}_sharpe"] = round(hm["sharpe"], 3)
            r[f"mu{tag}_mdd"] = round(hm["mdd"], 1)
            r[f"mu{tag}_beta"] = round(hm["avg_beta"], 2)
        sp_sp = copy.copy(sp)
        sp_sp.borrow_spread = 0.0150
        hsp = simulate_historical(D, vol_map[sp.vol_key], sp_sp, record_daily=False)
        r["sp150_cagr"] = round(hsp["cagr"], 2)
        r["sp150_sharpe"] = round(hsp["sharpe"], 3)
        r["sp150_mdd"] = round(hsp["mdd"], 1)
        sens_rows.append(r)
        print(f"  {r['label']:<44} | μ=10%:{r['mu10_cagr']:5.2f}%/Sh{r['mu10_sharpe']:.3f} | μ=12%:{r['mu12_cagr']:5.2f}%/Sh{r['mu12_sharpe']:.3f} | μ=16%:{r['mu16_cagr']:5.2f}%/Sh{r['mu16_sharpe']:.3f} | sp1.5%:{r['sp150_cagr']:5.2f}%")

    # 7) 1,000-Path Paired Stationary Block Bootstrap (Full 1986–2026 & 2001–2026)
    base_payload = {
        "ndx_r": D.ndx_r, "r2l": D.ndx_2l_r, "r3l": D.ndx_3l_r,
        "rf_d": D.rf_d, "rf_ann": D.rf_ann_lag,
        "mom252": D.mom252_lag, "mom_blend": D.mom_blend_lag,
        "skew10": D.skew10_lag,
        "vol_map": vol_map, "years": args.mc_years,
    }
    print(f"\n[MC] Running {args.sims:,} paired Stationary Block Bootstrap paths ({args.mc_years}Y, L={args.block_len}) for {len(specs)} strategies...")
    paths_full = _gen_paths(D.n, WARMUP_DAYS, args.sims, args.mc_years, args.block_len, args.seed)
    boot_full: Dict[str, Dict[str, Any]] = {}
    with mp.Pool(processes=args.workers, initializer=_init_worker, initargs=({**base_payload, "paths": paths_full},)) as pool:
        for k, res in pool.map(_run_boot_one, specs):
            boot_full[k] = res

    boot_2001: Dict[str, Dict[str, Any]] = {}
    if D.vxn_start_idx is not None:
        paths_01 = _gen_paths(D.n, D.vxn_start_idx, args.sims, args.mc_years, args.block_len, args.seed + 2001)
        with mp.Pool(processes=args.workers, initializer=_init_worker, initargs=({**base_payload, "paths": paths_01},)) as pool:
            for k, res in pool.map(_run_boot_one, specs):
                boot_2001[k] = res

    # 8) Paired Win-Rates vs S2a Dual-HV (δ=15%) across all 1,000 paths
    def compute_paired(boot: Dict[str, Dict[str, Any]], ctrl_key: str) -> List[Dict[str, Any]]:
        b0 = boot[ctrl_key]
        ns = len(b0["c_raw"])
        out = []
        for sp in specs:
            if sp.key == ctrl_key:
                continue
            b1 = boot[sp.key]
            dc = sorted([b1["c_raw"][i] - b0["c_raw"][i] for i in range(ns)])
            ds_ = sorted([b1["s_raw"][i] - b0["s_raw"][i] for i in range(ns)])
            dm = sorted([b1["m_raw"][i] - b0["m_raw"][i] for i in range(ns)])
            out.append({
                "key": sp.key, "code": sp.code, "label": f"{sp.name} [{sp.vol_label}]",
                "win_cagr": round(sum(1 for i in range(ns) if b1["c_raw"][i] > b0["c_raw"][i]) / ns * 100.0, 1),
                "win_sharpe": round(sum(1 for i in range(ns) if b1["s_raw"][i] > b0["s_raw"][i]) / ns * 100.0, 1),
                "win_mdd": round(sum(1 for i in range(ns) if b1["m_raw"][i] < b0["m_raw"][i]) / ns * 100.0, 1),
                "med_dcagr": round(_pct(dc, 50), 2),
                "med_dsharpe": round(_pct(ds_, 50), 3),
                "med_dmdd": round(_pct(dm, 50), 1),
            })
        return out

    paired_full = compute_paired(boot_full, "s2a_rk_dual")
    paired_2001 = compute_paired(boot_2001, "s2a_rk_dual") if boot_2001 else []

    print("\n=== D. MC PAIRED WIN-RATE vs S2a Dual-HV (δ=15%) (1,000 identical paths, 1986–2026) ===")
    for p in paired_full:
        if p["key"] in set(slip_keys) or p["code"] in ("S0a", "S0b", "S6-CF", "S6b"):
            print(f"  {p['label']:<44} | Win CAGR {p['win_cagr']:5.1f}% (Δ{p['med_dcagr']:+5.2f}%) | Win Sh {p['win_sharpe']:5.1f}% (Δ{p['med_dsharpe']:+6.3f}) | Shallower MDD {p['win_mdd']:5.1f}% (Δ{p['med_dmdd']:+5.1f}%)")

    # 9) Strict In-Path Filter Recompute Audit (Path-Consistent Execution Check)
    print(f"\n[Audit] Running Strict In-Path Filter Recompute Check ({args.inpath_sims} paired paths, 252d in-path warmup + {args.mc_years}Y)...")
    # Generate paths of length (252 + mc_years*252) -> years+1
    inpath_paths = _gen_paths(D.n, WARMUP_DAYS, args.inpath_sims, args.mc_years + 1, args.block_len, args.seed + 999)
    inpath_payload = {
        "ndx_r": D.ndx_r, "r2l": D.ndx_2l_r, "r3l": D.ndx_3l_r,
        "rf_d": D.rf_d, "rf_ann": D.rf_ann_lag,
        "paths": inpath_paths, "vol_map": vol_map, "years": args.mc_years,
    }
    inpath_audit: Dict[str, Any] = {}
    with mp.Pool(processes=min(3, args.workers), initializer=_init_inpath_worker, initargs=(inpath_payload,)) as pool:
        for mode, res in pool.map(_run_inpath_audit_one, ["dual_hv", "kf_smooth", "kf_fast"]):
            inpath_audit[mode] = res
            print(f"  {mode:<10} | Joint->InPath: CAGR {res['joint_cagr_p50']:.2f}%->{res['inpath_cagr_p50']:.2f}% (Δ{res['delta_cagr_p50']:+.2f}%) | Sh {res['joint_sharpe_p50']:.3f}->{res['inpath_sharpe_p50']:.3f} (Δ{res['delta_sharpe_p50']:+.3f}) | MDD {res['joint_mdd_p50']:.1f}%->{res['inpath_mdd_p50']:.1f}% | TO {res['joint_to_p50']:.0f}%->{res['inpath_to_p50']:.0f}%")

    # 10) Five Major Crises Stress Test
    crisis_map: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for cid, clbl, sd, ed in CRISES:
        crisis_map[cid] = {sp.key: eval_crisis(hist_full[sp.key], sd, ed) for sp in specs}

    # 11) Downsampled Time Series for Tab 1 & Tab 2 Charts
    dates_eq, eq_ds = _ds(
        hist_full["s0_bh"]["dates"],
        {k: hist_full[k]["eq"] for k in [
            "s0_bh", "s0b_bh2x", "s2a_rk_dual", "s2b_rk_kfs", "s2b_rk_kfs_sb", "s2b_rk_kfs_env",
            "s2b_rk_kff", "s2c_rk_vxn_e5", "s2d_rk_gjr", "s2d_rk_har", "s2m_mm_kf",
            "s3a_lo20_dual", "s4_rlo_065_dual", "s6a_rk_cf",
        ] if k in hist_full},
        max_pts=520,
    )
    _, beta_ds = _ds(
        hist_full["s0_bh"]["dates"],
        {k: hist_full[k]["beta"] for k in [
            "s2a_rk_dual", "s2b_rk_kfs", "s2b_rk_kfs_sb", "s2b_rk_kfs_env",
            "s2b_rk_kff", "s2c_rk_vxn_e5", "s2d_rk_gjr", "s2d_rk_har", "s2m_mm_kf",
        ] if k in hist_full},
        max_pts=520,
    )
    dates_vol, vol_ds = _ds(
        D.dates[WARMUP_DAYS:],
        {
            "dual": [v * 100.0 for v in vol_map["dual_hv"][WARMUP_DAYS:]],
            "kfs": [v * 100.0 for v in vol_map["kf_smooth"][WARMUP_DAYS:]],
            "kfs_env": [v * 100.0 for v in vol_map["kf_smooth_env"][WARMUP_DAYS:]],
            "kff": [v * 100.0 for v in vol_map["kf_fast"][WARMUP_DAYS:]],
            "gjr": [v * 100.0 for v in vol_map["gjr_garch"][WARMUP_DAYS:]],
            "har": [v * 100.0 for v in vol_map["har_rv"][WARMUP_DAYS:]],
            "vxn_e5": [round(v * 100.0, 2) for v in vol_map["vxn_ema5_hybrid"][WARMUP_DAYS:]],
        },
        max_pts=520,
    )

    # 12) Persist unified JSON + boxplot cache
    def strip_daily(h: Dict[str, Any]) -> Dict[str, Any]:
        return {k: (round(v, 4) if isinstance(v, float) else v) for k, v in h.items() if k not in ("dates", "eq", "beta")}

    def strip_boot_summary(b: Dict[str, Any]) -> Dict[str, Any]:
        return {k: (round(v, 4) if isinstance(v, float) else v) for k, v in b.items() if not k.endswith("_raw")}

    meta = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()),
        "start": hist_full["s0_bh"]["start_date"],
        "end": hist_full["s0_bh"]["end_date"],
        "years": round(hist_full["s0_bh"]["years"], 2),
        "sims": args.sims,
        "mc_years": args.mc_years,
        "block_len": args.block_len,
        "target_beta": round(target_beta, 4),
        "same_beta_mult": {
            "kf_smooth": round(m_kfs, 4),
            "kf_fast": round(m_kff, 4),
            "gjr_garch": round(m_gjr, 4),
            "har_rv": round(m_har, 4),
        },
        "kf_triggers_pct": {"kf_smooth": round(tr_s, 2), "kf_fast": round(tr_f, 2)},
    }

    # Build MC cache structure (also embedded into Tab 3 of unified HTML)
    from plot_mc_boxplots import build_cache, save_cache  # noqa: E402
    mc_cache = build_cache(
        specs,
        {"full": boot_full, "2001": boot_2001},
        {"full": "全區間 1986–2026 抽樣池", "2001": "2001–2026 抽樣池（VXN 時代）"},
        meta,
        hist_by_era={"full": hist_full, "2001": hist_2001},
    )
    save_cache(mc_cache, os.path.join(REPORTS_DIR, "mc_boot_cache.json"))

    results = {
        "meta": meta,
        "specs": [
            {"key": s.key, "code": s.code, "name": s.name, "vol_label": s.vol_label, "deadband": s.deadband, "color": s.color}
            for s in specs
        ],
        "vol_diag": {"full": vol_diag_full, "2001": vol_diag_2001},
        "hist_full": {k: strip_daily(v) for k, v in hist_full.items()},
        "hist_2001": {k: strip_daily(v) for k, v in hist_2001.items()},
        "boot_summary_full": {k: strip_boot_summary(v) for k, v in boot_full.items()},
        "boot_summary_2001": {k: strip_boot_summary(v) for k, v in boot_2001.items()},
        "slippage": {"full": slippage_rows_full, "2001": slippage_rows_2001},
        "sensitivity": sens_rows,
        "paired": {"full": paired_full, "2001": paired_2001},
        "inpath_audit": inpath_audit,
        "crises": [{"id": cid, "label": clbl, "start": sd, "end": ed} for cid, clbl, sd, ed in CRISES],
        "crisis_map": crisis_map,
        "series": {"dates_eq": dates_eq, "eq": eq_ds, "beta": beta_ds, "dates_vol": dates_vol, "vol": vol_ds},
        "mc_cache": mc_cache,
    }

    os.makedirs(REPORTS_DIR, exist_ok=True)
    out_json = os.path.join(REPORTS_DIR, "phase12_results.json")
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, separators=(",", ":"))
    print(f"\n[Done] Phase 1–2 results saved to {out_json} ({time.time() - t0:.1f}s)")


if __name__ == "__main__":
    main()
