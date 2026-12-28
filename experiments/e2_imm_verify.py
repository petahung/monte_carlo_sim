#!/usr/bin/env python3
"""
experiments/e2_imm_verify.py — E2a (Symmetric) & E2b (Asymmetric) 2-State IMM Verification
===========================================================================================
Isolated experiment runner reusing the canonical 1x/2x/Cash ETF engine from
experiments/phase1_minimal.py (0.95% 2x ER, 0.75% borrow spread, L_max=1.60x,
strict t-1 causal signals, 5 bps baseline & 20 bps stress, 1,000 paired 20Y
Stationary Block Bootstrap paths L=126d + 200-path strict in-path filter recomputation).

Does NOT modify root SSOT, index.html, or gas/BetaMonitor.gs.
"""

from __future__ import annotations

import json
import math
import multiprocessing as mp
import os
import sys
import time
from typing import Any, Dict, List, Tuple

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(SCRIPT_DIR)
sys.path.insert(0, os.path.join(ROOT_DIR, "scripts"))
sys.path.insert(0, SCRIPT_DIR)

from benchmark_strategies import (  # noqa: E402
    Dataset,
    SQRT_252,
    TRADING_DAYS_PER_YEAR,
    WARMUP_DAYS,
    _gen_paths,
    load_dataset,
)
from phase1_minimal import (  # noqa: E402
    BIAS_10,
    CRISES,
    PHI,
    P_INIT,
    Q_BASE,
    Q_MULT,
    R_10,
    X_BAR,
    build_raw_targets,
    compute_kf_custom,
    crisis_mdds,
    forward_21d_qlike,
    rk_target,
    simulate_etf,
    solve_same_beta_scale,
)

LOG_2PI = math.log(2.0 * math.pi)


# ─────────────────────────────────────────────────────────────────────────────
# 1. 2-State IMM Filter (E2a Symmetric / E2b Asymmetric Upward-Only)
# ─────────────────────────────────────────────────────────────────────────────

def _imm_step(
    z: float,
    x0: float,
    x1: float,
    p0: float,
    p1: float,
    mu0: float,
    mu1: float,
    p00: float,
    p11: float,
    q_mult: float,
    asymmetric: bool,
) -> Tuple[float, float, float, float, float, float, float, float]:
    """Single strictly causal 2-State IMM recursion step."""
    p01 = 1.0 - p00
    p10 = 1.0 - p11

    # 1. Interaction / Mixing
    c0 = max(1e-12, p00 * mu0 + p10 * mu1)
    c1 = max(1e-12, p01 * mu0 + p11 * mu1)

    m00 = (p00 * mu0) / c0
    m10 = (p10 * mu1) / c0
    m01 = (p01 * mu0) / c1
    m11 = (p11 * mu1) / c1

    x0_mix = m00 * x0 + m10 * x1
    x1_mix = m01 * x0 + m11 * x1

    p0_mix = m00 * (p0 + (x0 - x0_mix) ** 2) + m10 * (p1 + (x1 - x0_mix) ** 2)
    p1_mix = m01 * (p0 + (x0 - x1_mix) ** 2) + m11 * (p1 + (x1 - x1_mix) ** 2)

    # 2. Mode-Matched Predict & Update
    phi2 = PHI * PHI

    # Mode 0 (Calm / Low-Q)
    xp0 = X_BAR + PHI * (x0_mix - X_BAR)
    pp0 = phi2 * p0_mix + Q_BASE
    e0 = z - xp0
    S0 = pp0 + R_10
    K0 = pp0 / S0
    x0_new = xp0 + K0 * e0
    p0_new = (1.0 - K0) * pp0

    # Mode 1 (Crisis / High-Q)
    xp1 = X_BAR + PHI * (x1_mix - X_BAR)
    # E2b Asymmetric: High-Q only activates on upward vol shocks (e > 0)
    q1_eff = (Q_BASE * q_mult) if (not asymmetric or (z - xp1) > 0.0) else Q_BASE
    pp1 = phi2 * p1_mix + q1_eff
    e1 = z - xp1
    S1 = pp1 + R_10
    K1 = pp1 / S1
    x1_new = xp1 + K1 * e1
    p1_new = (1.0 - K1) * pp1

    # 3. Mode Probability Update (log-space for numerical stability)
    ll0 = -0.5 * (LOG_2PI + math.log(S0) + (e0 * e0) / S0)
    ll1 = -0.5 * (LOG_2PI + math.log(S1) + (e1 * e1) / S1)

    log_w0 = math.log(c0) + ll0
    log_w1 = math.log(c1) + ll1
    m_max = log_w0 if log_w0 > log_w1 else log_w1
    w0 = math.exp(log_w0 - m_max)
    w1 = math.exp(log_w1 - m_max)
    w_sum = w0 + w1
    mu0_new = max(1e-6, min(1.0 - 1e-6, w0 / w_sum))
    mu1_new = 1.0 - mu0_new

    # 4. Estimate Combination (Moment Matching)
    x_comb = mu0_new * x0_new + mu1_new * x1_new
    p_comb = (
        mu0_new * (p0_new + (x0_new - x_comb) ** 2)
        + mu1_new * (p1_new + (x1_new - x_comb) ** 2)
    )
    sig_val = max(0.04, min(2.50, math.exp(x_comb + 0.5 * p_comb)))
    return x0_new, x1_new, p0_new, p1_new, mu0_new, mu1_new, sig_val, mu1_new


def compute_imm(
    D: Dataset,
    p00: float = 0.98,
    p11: float = 0.90,
    q_mult: float = Q_MULT,
    asymmetric: bool = False,
) -> Dict[str, Any]:
    n = D.n
    sig = [0.22] * n
    mu1_arr = [0.0] * n

    x0 = x1 = X_BAR
    p0 = p1 = P_INIT
    mu0, mu1 = 0.95, 0.05
    val = math.exp(X_BAR + 0.5 * P_INIT)

    for i in range(n):
        if i >= 10:
            hv10 = max(0.02, D.hv10_lag[i])
            z = math.log(hv10) - BIAS_10
            x0, x1, p0, p1, mu0, mu1, val, m1 = _imm_step(
                z, x0, x1, p0, p1, mu0, mu1, p00, p11, q_mult, asymmetric
            )
            mu1_arr[i] = m1
        sig[i] = val

    avg_mu1 = sum(mu1_arr[WARMUP_DAYS:]) / max(1, n - WARMUP_DAYS)
    pct_high = sum(1 for m in mu1_arr[WARMUP_DAYS:] if m > 0.5) / max(1, n - WARMUP_DAYS)
    return {"sig": sig, "mu1": mu1_arr, "avg_mu1": avg_mu1, "pct_high": pct_high}


def daily_vol_jump_bps(sig: List[float], start_idx: int = WARMUP_DAYS) -> float:
    diffs = [abs(sig[i] - sig[i - 1]) for i in range(start_idx + 1, len(sig))]
    return (sum(diffs) / max(1, len(diffs))) * 1e4


# ─────────────────────────────────────────────────────────────────────────────
# 2. Paired MC & Strict In-Path Recompute Workers
# ─────────────────────────────────────────────────────────────────────────────

_GB: Dict[str, Any] = {}


def _init_worker(payload: Dict[str, Any]) -> None:
    global _GB
    _GB = payload


def _eval_stitched_mc(spec: Dict[str, Any]) -> Dict[str, Any]:
    D: Dataset = _GB["D"]
    paths: List[List[int]] = _GB["paths"]
    tgts: List[float] = spec["targets"]
    cost_frac = spec["cost_bps"] / 1e4
    ns = len(paths)
    cagr_arr = [0.0] * ns
    sh_arr = [0.0] * ns
    mdd_arr = [0.0] * ns
    ndx_r, ndx_2l, rf_d = D.ndx_r, D.ndx_2l_r, D.rf_d

    for s, path in enumerate(paths):
        v1, v2, vc = 100.0, 0.0, 0.0
        peak = 100.0
        mdd = 0.0
        prev_tv = 100.0
        sum_ex = 0.0
        sum_ex2 = 0.0
        n_d = len(path)

        for step, idx in enumerate(path):
            gross = v1 + v2 + vc
            cur_b = (v1 + 2.0 * v2) / gross
            w_ref = tgts[idx]
            if step == 0 or abs(w_ref - cur_b) >= 0.15:
                tgt = max(0.0, min(1.60, w_ref))
                t1 = tgt if tgt <= 1.0 else (2.0 - tgt)
                t2 = 0.0 if tgt <= 1.0 else (tgt - 1.0)
                tc = (1.0 - tgt) if tgt <= 1.0 else 0.0
                to_abs = 0.5 * (abs(gross * t1 - v1) + abs(gross * t2 - v2) + abs(gross * tc - vc))
                g2 = gross if step == 0 else max(0.0, gross - to_abs * cost_frac)
                v1, v2, vc = g2 * t1, g2 * t2, g2 * tc

            v1 = max(0.0, v1 * (1.0 + ndx_r[idx]))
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
            dd = tv / peak - 1.0
            if dd < mdd:
                mdd = dd

        yrs = n_d / TRADING_DAYS_PER_YEAR
        cagr_arr[s] = math.pow(prev_tv / 100.0, 1.0 / yrs) - 1.0
        m = sum_ex / n_d
        sd = math.sqrt(max(1e-12, sum_ex2 / n_d - m * m))
        sh_arr[s] = (m / sd) * SQRT_252
        mdd_arr[s] = mdd

    return {"key": spec["key"], "cost_bps": spec["cost_bps"], "cagr": cagr_arr, "sh": sh_arr, "mdd": mdd_arr}


def _eval_inpath_mc(spec: Dict[str, Any]) -> Dict[str, Any]:
    D: Dataset = _GB["D"]
    paths: List[List[int]] = _GB["paths"]
    kind = spec["kind"]  # "c1" | "imm"
    p00 = spec.get("p00", 0.98)
    p11 = spec.get("p11", 0.90)
    asymmetric = spec.get("asymmetric", False)
    vol_scale = spec.get("vol_scale", 1.0)
    cost_frac = spec["cost_bps"] / 1e4
    warm = WARMUP_DAYS

    ns = len(paths)
    cagr_arr = [0.0] * ns
    sh_arr = [0.0] * ns
    mdd_arr = [0.0] * ns
    ndx_r, ndx_2l, rf_d, rf_ann = D.ndx_r, D.ndx_2l_r, D.rf_d, D.rf_ann_lag

    for s, path in enumerate(paths):
        x_hat = X_BAR
        P = P_INIT
        x0 = x1 = X_BAR
        p0 = p1 = P_INIT
        mu0, mu1 = 0.95, 0.05
        sig_val = math.exp(X_BAR + 0.5 * P_INIT)
        sum10 = 0.0
        sumsq10 = 0.0
        r_buf = [0.0] * len(path)

        v1, v2, vc = 100.0, 0.0, 0.0
        peak = 100.0
        mdd = 0.0
        prev_tv = 100.0
        sum_ex = 0.0
        sum_ex2 = 0.0
        eval_days = len(path) - warm

        for t, idx in enumerate(path):
            if t >= 10:
                m10 = sum10 / 10.0
                hv10 = max(0.02, math.sqrt(max(0.0, (sumsq10 - 10.0 * m10 * m10) / 9.0)) * SQRT_252)
                z = math.log(hv10) - BIAS_10
                if kind == "c1":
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
                    sig_val = max(0.04, min(2.50, math.exp(x_hat + 0.5 * P)))
                else:
                    x0, x1, p0, p1, mu0, mu1, sig_val, _ = _imm_step(
                        z, x0, x1, p0, p1, mu0, mu1, p00, p11, Q_MULT, asymmetric
                    )

            if t >= warm:
                rf_t = rf_ann[path[t - 1]] if t > 0 else rf_ann[idx]
                w_ref = rk_target(sig_val * vol_scale, rf_t)
                gross = v1 + v2 + vc
                cur_b = (v1 + 2.0 * v2) / gross
                if t == warm or abs(w_ref - cur_b) >= 0.15:
                    tgt = max(0.0, min(1.60, w_ref))
                    t1 = tgt if tgt <= 1.0 else (2.0 - tgt)
                    t2 = 0.0 if tgt <= 1.0 else (tgt - 1.0)
                    tc = (1.0 - tgt) if tgt <= 1.0 else 0.0
                    to_abs = 0.5 * (abs(gross * t1 - v1) + abs(gross * t2 - v2) + abs(gross * tc - vc))
                    g2 = gross if t == warm else max(0.0, gross - to_abs * cost_frac)
                    v1, v2, vc = g2 * t1, g2 * t2, g2 * tc

                v1 = max(0.0, v1 * (1.0 + ndx_r[idx]))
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
                dd = tv / peak - 1.0
                if dd < mdd:
                    mdd = dd

            rt = ndx_r[idx]
            r_buf[t] = rt
            sum10 += rt
            sumsq10 += rt * rt
            if t >= 10:
                old = r_buf[t - 10]
                sum10 -= old
                sumsq10 -= old * old

        yrs = eval_days / TRADING_DAYS_PER_YEAR
        cagr_arr[s] = math.pow(prev_tv / 100.0, 1.0 / yrs) - 1.0
        m = sum_ex / eval_days
        sd = math.sqrt(max(1e-12, sum_ex2 / eval_days - m * m))
        sh_arr[s] = (m / sd) * SQRT_252
        mdd_arr[s] = mdd

    return {"key": spec["key"], "cost_bps": spec["cost_bps"], "cagr": cagr_arr, "sh": sh_arr, "mdd": mdd_arr}


# ─────────────────────────────────────────────────────────────────────────────
# 3. Deterministic Jump-to-High-Vol Stress Test
# ─────────────────────────────────────────────────────────────────────────────

def run_jump_test() -> List[Dict[str, Any]]:
    rf = 0.04
    days_ret = [-0.04, -0.03, -0.02, 0.00, 0.02] + [(-0.02 if d % 2 == 0 else 0.02) for d in range(15)]
    calm_seed = [(0.0075 if i % 2 == 0 else -0.0075) for i in range(10)]

    arms = [
        ("C1 (KF-Smooth↑)",       "c1",  0.98, 0.90, False),
        ("E2a-sym (p11=0.90)",    "imm", 0.98, 0.90, False),
        ("E2b-asym (p11=0.90)",   "imm", 0.98, 0.90, True),
    ]
    out = []
    for name, kind, p00, p11, asym in arms:
        x_hat = math.log(0.12)
        P = 0.05
        x0 = x1 = math.log(0.12)
        p0 = p1 = 0.05
        mu0, mu1 = 0.95, 0.05
        w = 1.60
        eq = 100.0
        peak = 100.0
        mdd = 0.0
        days_le_1 = None
        hist_r = list(calm_seed)
        w_traj = []

        for d_idx, r in enumerate(days_ret):
            win = hist_r[-10:]
            m = sum(win) / 10.0
            hv10 = max(0.02, math.sqrt(sum((u - m) ** 2 for u in win) / 9.0) * SQRT_252)
            z = math.log(hv10) - BIAS_10
            if kind == "c1":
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
                sig = max(0.04, min(2.50, math.exp(x_hat + 0.5 * P)))
            else:
                x0, x1, p0, p1, mu0, mu1, sig, _ = _imm_step(
                    z, x0, x1, p0, p1, mu0, mu1, p00, p11, Q_MULT, asym
                )

            w_ref = rk_target(sig, rf)
            w_prev = w
            if abs(w_ref - w) >= 0.15:
                w = w_ref
            w_traj.append(round(w, 3))
            if days_le_1 is None and w <= 1.0:
                days_le_1 = d_idx + 1

            tx_drag = abs(w - w_prev) * (5.0 / 1e4)
            er_drag = max(0.0, w - 1.0) * (0.0095 / 252.0)
            borrow_drag = max(0.0, w - 1.0) * (rf + 0.0075) / 252.0
            cash_yield = max(0.0, 1.0 - w) * (rf / 252.0)
            eq *= max(0.0, (1.0 - tx_drag) * (1.0 + w * r + cash_yield - borrow_drag - er_drag))
            if eq > peak:
                peak = eq
            dd = eq / peak - 1.0
            if dd < mdd:
                mdd = dd
            hist_r.append(r)

        out.append({
            "name": name,
            "days_to_le_1x": days_le_1,
            "cum_mdd": round(mdd * 100.0, 2),
            "w_d1_5_10_20": [w_traj[0], w_traj[4], w_traj[9], w_traj[19]],
        })
    return out


# ─────────────────────────────────────────────────────────────────────────────
# 4. Main Verification Runner
# ─────────────────────────────────────────────────────────────────────────────

def paired_win(cand: Dict[str, Any], ctrl: Dict[str, Any]) -> Tuple[float, float, float]:
    n = len(cand["cagr"])
    wc = sum(1 for a, b in zip(cand["cagr"], ctrl["cagr"]) if a > b) / n * 100.0
    ws = sum(1 for a, b in zip(cand["sh"], ctrl["sh"]) if a > b) / n * 100.0
    wm = sum(1 for a, b in zip(cand["mdd"], ctrl["mdd"]) if a > b) / n * 100.0
    return wc, ws, wm


def main() -> None:
    t0 = time.time()
    D = load_dataset()
    print(f"Dataset loaded: {D.dates[WARMUP_DAYS]} ~ {D.dates[-1]} ({D.n - WARMUP_DAYS} eval days)")

    # Controls
    c1_kf = compute_kf_custom(D, mode="standard")
    c1_sig = c1_kf["sig"]
    nosurp_sig = compute_kf_custom(D, mode="nosurp")["sig"]

    # P90 threshold for crisis-slippage test (from C1)
    sorted_sig = sorted(c1_sig[WARMUP_DAYS:])
    p90_thresh = sorted_sig[int(0.90 * len(sorted_sig))]

    c1_tgts = build_raw_targets(D, c1_sig, kind="rk", vol_scale=1.0)
    c1_5 = simulate_etf(D, c1_tgts, cost_bps=5.0, record_series=True)
    c1_20 = simulate_etf(D, c1_tgts, cost_bps=20.0)
    c1_cris = simulate_etf(D, c1_tgts, cost_bps=5.0, crisis_cost_bps=20.0, crisis_p90_thresh=p90_thresh, sig_for_crisis=c1_sig)
    c1_cmdd = crisis_mdds(D, c1_5["eq"])
    c1_avg_beta = c1_5["avg_beta"]

    arms_cfg = [
        ("C1",          "c1",   0.98, 0.90, False),
        ("C1-nosurp",   "no",   0.98, 0.90, False),
        ("E2a_p80",     "imm",  0.98, 0.80, False),
        ("E2a_p90",     "imm",  0.98, 0.90, False),
        ("E2a_p95",     "imm",  0.98, 0.95, False),
        ("E2b_p80",     "imm",  0.98, 0.80, True),
        ("E2b_p90",     "imm",  0.98, 0.90, True),
        ("E2b_p95",     "imm",  0.98, 0.95, True),
    ]

    results: Dict[str, Any] = {}
    stitched_specs: List[Dict[str, Any]] = []

    print("\n=== Phase 1 & 2: Historical Backtest, QLIKE, Same-Beta & Gates (1986–2026) ===")
    hdr = (
        f"{'Arm':<11} {'QLIKE':>6} {'Jump':>5} {'μ1%':>5} | "
        f"{'5bpCAGR':>7} {'5bpSh':>6} {'Cal':>5} {'MDD':>7} {'Avgβ':>5} {'TO%':>5} | "
        f"{'20bpSh':>6} {'Cr20C':>6} | {'SB-Sh':>6} {'SB-MDD':>7} | {'CrWin':>5} {'G1-G6'}"
    )
    print(hdr)
    print("-" * len(hdr))

    for key, kind, p00, p11, asym in arms_cfg:
        if kind == "c1":
            sig = c1_sig
            avg_mu1 = 0.0
        elif kind == "no":
            sig = nosurp_sig
            avg_mu1 = 0.0
        else:
            imm = compute_imm(D, p00=p00, p11=p11, q_mult=Q_MULT, asymmetric=asym)
            sig = imm["sig"]
            avg_mu1 = imm["avg_mu1"]

        qlike = forward_21d_qlike(D, sig)
        jump = daily_vol_jump_bps(sig)
        tgts = build_raw_targets(D, sig, kind="rk", vol_scale=1.0)
        r5 = simulate_etf(D, tgts, cost_bps=5.0, record_series=True)
        r20 = simulate_etf(D, tgts, cost_bps=20.0)
        rcr = simulate_etf(D, tgts, cost_bps=5.0, crisis_cost_bps=20.0, crisis_p90_thresh=p90_thresh, sig_for_crisis=c1_sig)
        cmdd = crisis_mdds(D, r5["eq"])

        # Same-Beta matched to C1
        if key == "C1":
            sb_scale = 1.0
            sb5 = r5
            sb20 = r20
            sb_tgts = tgts
        else:
            sb_scale = solve_same_beta_scale(D, sig, c1_avg_beta)
            sb_tgts = build_raw_targets(D, sig, kind="rk", vol_scale=sb_scale)
            sb5 = simulate_etf(D, sb_tgts, cost_bps=5.0)
            sb20 = simulate_etf(D, sb_tgts, cost_bps=20.0)

        # Crisis sub-period count (MDD not deeper than C1 by > 1pp)
        cr_pass = sum(1 for k in c1_cmdd if (cmdd[k] - c1_cmdd[k]) >= -0.01)

        # Gates G1-G5 (G6 checked across plateau)
        g1 = (sb5["sharpe"] >= c1_5["sharpe"] + 0.02) and (r5["calmar"] >= c1_5["calmar"])
        g2 = (r5["mdd"] >= c1_5["mdd"] + 0.02) or (r5["mdd"] >= c1_5["mdd"] and r5["cagr"] >= c1_5["cagr"] + 0.005)
        g3 = (r5["turnover"] <= 2.50) and (r5["turnover"] <= c1_5["turnover"] + 0.20)
        g4 = (r20["sharpe"] > c1_20["sharpe"])
        g5 = (cr_pass >= 3)
        g_str = f"{'P' if g1 else 'F'}{'P' if g2 else 'F'}{'P' if g3 else 'F'}{'P' if g4 else 'F'}{'P' if g5 else 'F'}"

        print(
            f"{key:<11} {qlike:6.4f} {jump:5.1f} {avg_mu1*100:5.1f} | "
            f"{r5['cagr']*100:6.2f}% {r5['sharpe']:6.3f} {r5['calmar']:5.3f} {r5['mdd']*100:6.1f}% {r5['avg_beta']:5.2f} {r5['turnover']*100:5.0f} | "
            f"{r20['sharpe']:6.3f} {rcr['cagr']*100:5.2f}% | {sb5['sharpe']:6.3f} {sb5['mdd']*100:6.1f}% | "
            f"{cr_pass}/5   {g_str}"
        )

        results[key] = {
            "kind": kind, "p00": p00, "p11": p11, "asym": asym,
            "qlike": qlike, "jump_bps": jump, "avg_mu1": avg_mu1,
            "r5": {k: v for k, v in r5.items() if k not in ("eq", "beta_arr")},
            "r20": {k: v for k, v in r20.items() if k not in ("eq", "beta_arr")},
            "rcr": {k: v for k, v in rcr.items() if k not in ("eq", "beta_arr")},
            "sb_scale": sb_scale,
            "sb5": {k: v for k, v in sb5.items() if k not in ("eq", "beta_arr")},
            "sb20": {k: v for k, v in sb20.items() if k not in ("eq", "beta_arr")},
            "crisis_mdd": cmdd,
            "gates": {"G1": g1, "G2": g2, "G3": g3, "G4": g4, "G5": g5},
        }

        for bps in (5.0, 20.0):
            stitched_specs.append({"key": key, "targets": tgts, "cost_bps": bps})
            if key != "C1":
                stitched_specs.append({"key": f"{key}_SB", "targets": sb_tgts, "cost_bps": bps})

    # Crisis MDD detail table
    print("\n=== Crisis Sub-Period MDDs (5 bps) ===")
    chdr = f"{'Arm':<11} " + " ".join(f"{name:>10}" for name, _, _ in CRISES)
    print(chdr)
    for key, _, _, _, _ in arms_cfg:
        cm = results[key]["crisis_mdd"]
        print(f"{key:<11} " + " ".join(f"{cm[name]*100:9.1f}%" for name, _, _ in CRISES))

    # 1,000-path Paired Stitched MC
    paths_1000 = _gen_paths(D.n, WARMUP_DAYS, 1000, 20, 126, 20261223)
    n_cpu = max(1, min(os.cpu_count() or 2, 8))
    with mp.Pool(n_cpu, initializer=_init_worker, initargs=({"D": D, "paths": paths_1000},)) as pool:
        mc_out = pool.map(_eval_stitched_mc, stitched_specs)

    mc_map = {(r["key"], r["cost_bps"]): r for r in mc_out}
    print("\n=== 1,000-Path Paired Stitched MC vs C1 (CAGR / Sharpe / MDD Win-Rate %) ===")
    for key, _, _, _, _ in arms_cfg:
        if key == "C1":
            continue
        w5 = paired_win(mc_map[(key, 5.0)], mc_map[("C1", 5.0)])
        w20 = paired_win(mc_map[(key, 20.0)], mc_map[("C1", 20.0)])
        wsb5 = paired_win(mc_map[(f"{key}_SB", 5.0)], mc_map[("C1", 5.0)])
        wsb20 = paired_win(mc_map[(f"{key}_SB", 20.0)], mc_map[("C1", 20.0)])
        print(
            f"{key:<11} Raw 5bp: {w5[0]:5.1f}/{w5[1]:5.1f}/{w5[2]:5.1f}% | "
            f"20bp: {w20[0]:5.1f}/{w20[1]:5.1f}/{w20[2]:5.1f}% || "
            f"SB 5bp: {wsb5[0]:5.1f}/{wsb5[1]:5.1f}/{wsb5[2]:5.1f}% | "
            f"20bp: {wsb20[0]:5.1f}/{wsb20[1]:5.1f}/{wsb20[2]:5.1f}%"
        )
        results[key]["mc_1000"] = {"raw_5bp": w5, "raw_20bp": w20, "sb_5bp": wsb5, "sb_20bp": wsb20}

    # 200-path Strict In-Path Filter Recomputation (+252d warmup -> 21 years)
    paths_200 = _gen_paths(D.n, WARMUP_DAYS, 200, 21, 126, 20261224)
    inpath_specs = []
    for bps in (5.0, 20.0):
        inpath_specs.append({"key": "C1", "kind": "c1", "cost_bps": bps})
        for key in ("E2a_p90", "E2b_p90"):
            r = results[key]
            inpath_specs.append({
                "key": key, "kind": "imm", "p00": r["p00"], "p11": r["p11"],
                "asymmetric": r["asym"], "vol_scale": 1.0, "cost_bps": bps,
            })
            inpath_specs.append({
                "key": f"{key}_SB", "kind": "imm", "p00": r["p00"], "p11": r["p11"],
                "asymmetric": r["asym"], "vol_scale": r["sb_scale"], "cost_bps": bps,
            })

    with mp.Pool(n_cpu, initializer=_init_worker, initargs=({"D": D, "paths": paths_200},)) as pool:
        ip_out = pool.map(_eval_inpath_mc, inpath_specs)
    ip_map = {(r["key"], r["cost_bps"]): r for r in ip_out}

    print("\n=== 200-Path Strict In-Path Recomputation vs C1 (CAGR / Sharpe / MDD Win-Rate %) ===")
    for key in ("E2a_p90", "E2b_p90"):
        w5 = paired_win(ip_map[(key, 5.0)], ip_map[("C1", 5.0)])
        w20 = paired_win(ip_map[(key, 20.0)], ip_map[("C1", 20.0)])
        wsb5 = paired_win(ip_map[(f"{key}_SB", 5.0)], ip_map[("C1", 5.0)])
        wsb20 = paired_win(ip_map[(f"{key}_SB", 20.0)], ip_map[("C1", 20.0)])
        print(
            f"{key:<11} Raw 5bp: {w5[0]:5.1f}/{w5[1]:5.1f}/{w5[2]:5.1f}% | "
            f"20bp: {w20[0]:5.1f}/{w20[1]:5.1f}/{w20[2]:5.1f}% || "
            f"SB 5bp: {wsb5[0]:5.1f}/{wsb5[1]:5.1f}/{wsb5[2]:5.1f}% | "
            f"20bp: {wsb20[0]:5.1f}/{wsb20[1]:5.1f}/{wsb20[2]:5.1f}%"
        )
        results[key]["mc_200_inpath"] = {"raw_5bp": w5, "raw_20bp": w20, "sb_5bp": wsb5, "sb_20bp": wsb20}

    # Deterministic Jump-to-High-Vol Stress Test
    jt = run_jump_test()
    print("\n=== Deterministic Jump-to-High-Vol Stress Test ===")
    for row in jt:
        print(f"{row['name']:<22} days<=1x: {row['days_to_le_1x']} | cum_MDD: {row['cum_mdd']:6.2f}% | w[d1,5,10,20]: {row['w_d1_5_10_20']}")

    out_path = os.path.join(SCRIPT_DIR, "e2_imm_results.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump({"results": results, "jump_test": jt}, f, indent=2)
    print(f"\nSaved JSON to {out_path} in {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
