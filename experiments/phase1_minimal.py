#!/usr/bin/env python3
"""
experiments/phase1_minimal.py — Phase 1 Minimal Ablation Suite (E3 -> E5 -> E4b)
================================================================================
Isolated experiment runner per docs/MASTER_PLAN.md §2 (does NOT modify root SSOT,
index.html, or gas/BetaMonitor.gs).

Uses the canonical 1x/2x/Cash ETF engine (0.95% 2x ER, 0.75% borrow spread, L_max=1.60x,
strict t-1 causal signals, 5 bps baseline & 20 bps stress, 1,000 paired 20Y Stationary
Block Bootstrap paths with L=126d).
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

BIAS_10, R_10 = chi2_log_std_moments(10)
X_BAR = math.log(0.22)
PHI = 0.98
Q_BASE = 0.0005
Q_MULT = 25.0
P_INIT = 0.05

CRISES = [
    ("1987",      "1987-10-01", "1987-12-31"),
    ("2000-2002", "2000-03-24", "2002-10-09"),
    ("2008",      "2007-10-31", "2009-03-09"),
    ("2020",      "2020-02-19", "2020-03-23"),
    ("2022",      "2021-11-19", "2022-12-28"),
]


# ─────────────────────────────────────────────────────────────────────────────
# 1. Causal KF Variants (C1, C1-nosurp, E4b CUSUM) & QLIKE
# ─────────────────────────────────────────────────────────────────────────────

def compute_kf_custom(
    D: Dataset,
    mode: str = "standard",  # "standard" | "nosurp" | "cusum"
    cusum_k: float = 0.5,
    cusum_h: float = 3.0,
) -> Dict[str, Any]:
    n = D.n
    sig = [0.22] * n
    x_hat = X_BAR
    P = P_INIT
    val = math.exp(x_hat + 0.5 * P)
    cusum_pos = 0.0
    triggers: List[Tuple[int, str, float]] = []  # (idx, date, sigma_before)

    for i in range(n):
        if i >= 10:
            hv10 = max(0.02, D.hv10_lag[i])
            z = math.log(hv10) - BIAS_10
            x_pred = X_BAR + PHI * (x_hat - X_BAR)
            p_pred = PHI * PHI * P + Q_BASE
            e = z - x_pred
            S = p_pred + R_10

            triggered = False
            if mode == "standard":
                if e > 2.0 * math.sqrt(S):
                    p_pred = PHI * PHI * P + Q_BASE * Q_MULT
                    S = p_pred + R_10
                    triggered = True
            elif mode == "cusum":
                z_norm = e / math.sqrt(S)
                cusum_pos = max(0.0, cusum_pos + z_norm - cusum_k)
                if cusum_pos > cusum_h:
                    p_pred = PHI * PHI * P + Q_BASE * Q_MULT
                    S = p_pred + R_10
                    cusum_pos = 0.0
                    triggered = True

            if triggered and i >= WARMUP_DAYS:
                triggers.append((i, D.dates[i], val))

            K = p_pred / S
            x_hat = x_pred + K * e
            P = (1.0 - K) * p_pred
            val = max(0.04, min(2.50, math.exp(x_hat + 0.5 * P)))
        sig[i] = val

    return {"sig": sig, "triggers": triggers}


def forward_21d_qlike(D: Dataset, sig: List[float], start_idx: int = WARMUP_DAYS) -> float:
    n = D.n
    total = 0.0
    cnt = 0
    for t in range(start_idx, n - 21):
        rv_sq = 0.0
        for k in range(21):
            rk = D.ndx_r[t + k]
            rv_sq += rk * rk
        rv_var = max(1e-6, (252.0 / 21.0) * rv_sq)
        est_var = max(1e-6, sig[t] * sig[t])
        ratio = rv_var / est_var
        total += ratio - math.log(ratio) - 1.0
        cnt += 1
    return total / max(1, cnt)


# ─────────────────────────────────────────────────────────────────────────────
# 2. Target Beta & Control Laws (C1, C2, E3 Slew-Rate, E5 MPC)
# ─────────────────────────────────────────────────────────────────────────────

def rk_target(sigma: float, rf: float, mu: float = 0.16, k: float = 0.50, spread: float = 0.0075, l_max: float = 1.60) -> float:
    v = sigma * sigma
    wc = max(0.0, k * (mu - rf) / v)
    wl = max(0.0, k * (mu - rf - spread) / v)
    raw = wc if wc <= 1.0 else (wl if wl > 1.0 else 1.0)
    return max(0.0, min(l_max, raw))


def lo_target(sigma: float, vol_tgt: float = 0.20, l_max: float = 1.20) -> float:
    return max(0.0, min(l_max, vol_tgt / max(0.04, sigma)))


def build_raw_targets(D: Dataset, sig: List[float], kind: str = "rk", vol_scale: float = 1.0) -> List[float]:
    n = D.n
    out = [1.0] * n
    for i in range(n):
        s_eff = sig[i] * vol_scale
        if kind == "rk":
            out[i] = rk_target(s_eff, D.rf_ann_lag[i])
        elif kind == "lo":
            out[i] = lo_target(s_eff)
    return out


def apply_slew_rate_to_targets(targets: List[float], max_up: Optional[float], start_idx: int = WARMUP_DAYS) -> List[float]:
    if max_up is None:
        return list(targets)
    out = list(targets)
    w_lim = out[start_idx]
    for i in range(start_idx, len(out)):
        raw = out[i]
        if raw < w_lim:
            w_lim = raw  # Instant de-leveraging
        else:
            w_lim = min(raw, w_lim + max_up)
        out[i] = w_lim
    return out


# ─────────────────────────────────────────────────────────────────────────────
# 3. 1x/2x/Cash ETF Backtest Engine (Deadband / MPC / Static Monthly / Crisis 2x Slippage)
# ─────────────────────────────────────────────────────────────────────────────

def simulate_etf(
    D: Dataset,
    raw_targets: List[float],
    start_idx: int = WARMUP_DAYS,
    cost_bps: float = 5.0,
    crisis_cost_bps: Optional[float] = None,
    crisis_p90_thresh: Optional[float] = None,
    sig_for_crisis: Optional[List[float]] = None,
    control: str = "deadband",  # "deadband" | "mpc" | "monthly"
    deadband: float = 0.15,
    mpc_lam_dn: float = 1.0,
    mpc_lam_up: float = 0.5,
    mpc_min_trade: float = 0.02,
    static_beta: Optional[float] = None,
    record_series: bool = False,
) -> Dict[str, Any]:
    n = D.n
    v1, v2, vc = 100.0, 0.0, 0.0
    peak = 100.0
    mdd = 0.0
    trades = 0
    to_sum = 0.0
    sum_ex = 0.0
    sum_ex2 = 0.0
    sum_neg2 = 0.0
    sum_b = 0.0
    track_errs: List[float] = []
    eq = [100.0] * n if record_series else []
    beta_arr = [1.0] * n if record_series else []
    prev_tv = 100.0
    prev_ym = ""

    for i in range(start_idx, n):
        gross = v1 + v2 + vc
        cur_b = (v1 + 2.0 * v2) / gross
        w_ref = static_beta if static_beta is not None else raw_targets[i]

        do_trade = False
        tgt = cur_b
        if i == start_idx:
            do_trade = True
            tgt = w_ref
        elif control == "deadband":
            if abs(w_ref - cur_b) >= deadband:
                do_trade = True
                tgt = w_ref
        elif control == "mpc":
            lam = mpc_lam_dn if w_ref < cur_b else mpc_lam_up
            w_cmd = cur_b + lam * (w_ref - cur_b)
            if abs(w_cmd - cur_b) >= mpc_min_trade:
                do_trade = True
                tgt = w_cmd
        elif control == "monthly":
            ym = D.dates[i][:7]
            if ym != prev_ym:
                do_trade = True
                tgt = w_ref
        prev_ym = D.dates[i][:7]

        if do_trade:
            tgt = max(0.0, min(1.60, tgt))
            t1 = tgt if tgt <= 1.0 else (2.0 - tgt)
            t2 = 0.0 if tgt <= 1.0 else (tgt - 1.0)
            tc = (1.0 - tgt) if tgt <= 1.0 else 0.0
            to_abs = 0.5 * (abs(gross * t1 - v1) + abs(gross * t2 - v2) + abs(gross * tc - vc))
            bps = cost_bps
            if (
                crisis_cost_bps is not None
                and crisis_p90_thresh is not None
                and sig_for_crisis is not None
                and sig_for_crisis[i] > crisis_p90_thresh
            ):
                bps = crisis_cost_bps
            g2 = gross if i == start_idx else max(0.0, gross - to_abs * (bps / 1e4))
            v1, v2, vc = g2 * t1, g2 * t2, g2 * tc
            if i > start_idx:
                trades += 1
                to_sum += to_abs / gross
            post_b = tgt
        else:
            post_b = cur_b

        track_errs.append(abs(post_b - w_ref))

        v1 = max(0.0, v1 * (1.0 + D.ndx_r[i]))
        v2 = max(0.0, v2 * (1.0 + D.ndx_2l_r[i]))
        vc *= (1.0 + D.rf_d[i])

        tv = max(1e-9, v1 + v2 + vc)
        b = (v1 + 2.0 * v2) / tv
        sum_b += b
        if record_series:
            eq[i] = tv
            beta_arr[i] = b

        rp = tv / prev_tv - 1.0
        ex = rp - D.rf_d[i]
        sum_ex += ex
        sum_ex2 += ex * ex
        if ex < 0.0:
            sum_neg2 += ex * ex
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
    var_ex = max(1e-12, sum_ex2 / days - m * m)
    ann_vol = math.sqrt(var_ex) * SQRT_252
    sharpe = (m / math.sqrt(var_ex)) * SQRT_252
    down_sd = math.sqrt(max(1e-12, sum_neg2 / days))
    sortino = (m / down_sd) * SQRT_252
    calmar = cagr / abs(mdd) if abs(mdd) > 1e-9 else 0.0

    te_mean = sum(track_errs) / len(track_errs) if track_errs else 0.0
    te_p90 = 0.0
    if track_errs:
        se = sorted(track_errs)
        te_p90 = se[min(len(se) - 1, int(0.90 * len(se)))]

    return {
        "cagr": cagr,
        "ann_vol": ann_vol,
        "sharpe": sharpe,
        "sortino": sortino,
        "mdd": mdd,
        "calmar": calmar,
        "avg_beta": sum_b / days,
        "trades_per_yr": trades / yrs,
        "turnover": to_sum / yrs,
        "te_mean": te_mean,
        "te_p90": te_p90,
        "eq": eq,
        "beta_arr": beta_arr,
    }


def crisis_mdds(D: Dataset, eq: List[float]) -> Dict[str, float]:
    out: Dict[str, float] = {}
    for name, sd, ed in CRISES:
        si = next((i for i, d in enumerate(D.dates) if d >= sd), None)
        if si is None:
            continue
        ei = si
        for i in range(si, D.n):
            if D.dates[i] <= ed:
                ei = i
            else:
                break
        peak = eq[si]
        mdd = 0.0
        for i in range(si, ei + 1):
            if eq[i] > peak:
                peak = eq[i]
            dd = eq[i] / peak - 1.0
            if dd < mdd:
                mdd = dd
        out[name] = mdd
    return out


# ─────────────────────────────────────────────────────────────────────────────
# 4. Same-Beta Solver (Match Average Effective Beta to C1)
# ─────────────────────────────────────────────────────────────────────────────

def solve_same_beta_scale(
    D: Dataset,
    sig: List[float],
    target_avg_beta: float,
    control: str = "deadband",
    deadband: float = 0.15,
    max_up: Optional[float] = None,
    mpc_lam_dn: float = 1.0,
    mpc_lam_up: float = 0.5,
) -> float:
    lo, hi = 0.60, 1.50
    for _ in range(22):
        mid = 0.5 * (lo + hi)
        tgts = build_raw_targets(D, sig, kind="rk", vol_scale=mid)
        if max_up is not None:
            tgts = apply_slew_rate_to_targets(tgts, max_up)
        res = simulate_etf(
            D, tgts, cost_bps=5.0, control=control, deadband=deadband,
            mpc_lam_dn=mpc_lam_dn, mpc_lam_up=mpc_lam_up,
        )
        if res["avg_beta"] > target_avg_beta:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


# ─────────────────────────────────────────────────────────────────────────────
# 5. Paired Stationary Block Bootstrap Worker (1,000 paths x 20Y, L=126)
# ─────────────────────────────────────────────────────────────────────────────

_MC_GB: Dict[str, Any] = {}


def _init_mc(payload: Dict[str, Any]) -> None:
    global _MC_GB
    _MC_GB = payload


def _eval_mc_worker(spec: Dict[str, Any]) -> Dict[str, Any]:
    D: Dataset = _MC_GB["D"]
    paths: List[List[int]] = _MC_GB["paths"]
    tgts: List[float] = spec["targets"]
    control = spec["control"]
    deadband = spec.get("deadband", 0.15)
    lam_dn = spec.get("lam_dn", 1.0)
    lam_up = spec.get("lam_up", 0.5)
    min_tr = spec.get("min_trade", 0.02)
    max_up = spec.get("max_up", None)
    cost_bps = spec["cost_bps"]

    ns = len(paths)
    cagr_arr = [0.0] * ns
    sh_arr = [0.0] * ns
    mdd_arr = [0.0] * ns
    cost_frac = cost_bps / 1e4
    ndx_r = D.ndx_r
    ndx_2l = D.ndx_2l_r
    rf_d = D.rf_d

    for s, path in enumerate(paths):
        v1, v2, vc = 100.0, 0.0, 0.0
        peak = 100.0
        mdd = 0.0
        prev_tv = 100.0
        sum_ex = 0.0
        sum_ex2 = 0.0
        w_lim = tgts[path[0]]
        n_d = len(path)

        for step, idx in enumerate(path):
            gross = v1 + v2 + vc
            cur_b = (v1 + 2.0 * v2) / gross
            w_ref = tgts[idx]
            if max_up is not None and step > 0:
                w_lim = w_ref if w_ref < w_lim else min(w_ref, w_lim + max_up)
                w_ref = w_lim

            do_trade = False
            tgt = cur_b
            if step == 0:
                do_trade = True
                tgt = w_ref
            elif control == "deadband":
                if abs(w_ref - cur_b) >= deadband:
                    do_trade = True
                    tgt = w_ref
            elif control == "mpc":
                lam = lam_dn if w_ref < cur_b else lam_up
                w_cmd = cur_b + lam * (w_ref - cur_b)
                if abs(w_cmd - cur_b) >= min_tr:
                    do_trade = True
                    tgt = w_cmd

            if do_trade:
                tgt = max(0.0, min(1.60, tgt))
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

    return {"key": spec["key"], "cost_bps": cost_bps, "cagr": cagr_arr, "sh": sh_arr, "mdd": mdd_arr}


# ─────────────────────────────────────────────────────────────────────────────
# 6. Deterministic Jump-to-High-Vol Stress Test
# ─────────────────────────────────────────────────────────────────────────────

def run_jump_to_high_vol_test() -> List[Dict[str, Any]]:
    # Fixed initial state: calm regime sigma_0 = 12%, P_0 = 0.05, w_0 = 1.60x, rf = 4.0%
    rf = 0.04
    days_ret = [-0.04, -0.03, -0.02, 0.00, 0.02] + [(-0.02 if d % 2 == 0 else 0.02) for d in range(15)]
    # Pre-seed 10 calm days (~12% annualized vol: +-0.75%/day)
    calm_seed = [(0.0075 if i % 2 == 0 else -0.0075) for i in range(10)]

    arms = [
        ("C1 (KF-Smooth↑)",       "deadband", None,  1.0,  0.5, False),
        ("E3 (Δw+=0.10)",         "deadband", 0.10,  1.0,  0.5, False),
        ("C1-cusum (k=0.5,h=3)",  "deadband", None,  1.0,  0.5, True),
        ("E5-sym (λ=0.50)",       "mpc",      None,  0.5,  0.5, False),
        ("E5-asym (λ+=0.50)",     "mpc",      None,  1.0,  0.5, False),
    ]

    out = []
    for name, ctrl, max_up, lam_dn, lam_up, use_cusum in arms:
        x_hat = math.log(0.12)
        P = 0.05
        cusum_pos = 0.0
        w = 1.60
        w_lim = 1.60
        eq = 100.0
        peak = 100.0
        mdd = 0.0
        days_below_1 = None
        hist_r = list(calm_seed)
        w_traj = []

        for d_idx, r in enumerate(days_ret):
            # t-1 signal from last 10 returns
            win = hist_r[-10:]
            m = sum(win) / 10.0
            ss = sum((u - m) ** 2 for u in win)
            hv10 = max(0.02, math.sqrt(ss / 9.0) * SQRT_252)
            z = math.log(hv10) - BIAS_10
            x_pred = X_BAR + PHI * (x_hat - X_BAR)
            p_pred = PHI * PHI * P + Q_BASE
            e = z - x_pred
            S = p_pred + R_10
            if use_cusum:
                cusum_pos = max(0.0, cusum_pos + e / math.sqrt(S) - 0.5)
                if cusum_pos > 3.0:
                    p_pred = PHI * PHI * P + Q_BASE * Q_MULT
                    S = p_pred + R_10
                    cusum_pos = 0.0
            else:
                if e > 2.0 * math.sqrt(S):
                    p_pred = PHI * PHI * P + Q_BASE * Q_MULT
                    S = p_pred + R_10
            K = p_pred / S
            x_hat = x_pred + K * e
            P = (1.0 - K) * p_pred
            sig = max(0.04, min(2.50, math.exp(x_hat + 0.5 * P)))

            w_raw = rk_target(sig, rf)
            if max_up is not None:
                w_lim = w_raw if w_raw < w_lim else min(w_raw, w_lim + max_up)
                w_ref = w_lim
            else:
                w_ref = w_raw

            w_prev = w
            if ctrl == "deadband":
                if abs(w_ref - w) >= 0.15:
                    w = w_ref
            else:
                lam = lam_dn if w_ref < w else lam_up
                w_cmd = w + lam * (w_ref - w)
                if abs(w_cmd - w) >= 0.02:
                    w = w_cmd

            w_traj.append(round(w, 3))
            if days_below_1 is None and w <= 1.0:
                days_below_1 = d_idx + 1

            # 1x/2x/Cash ETF daily return matching simulate_etf (0.95% 2x ER, 5 bps one-way tx cost)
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
            "days_to_le_1x": days_below_1,
            "cum_mdd": round(mdd * 100.0, 2),
            "final_w": w_traj[-1],
            "w_day1_5_10_20": [w_traj[0], w_traj[4], w_traj[9], w_traj[19]],
        })
    return out


def _eval_inpath_worker(spec: Dict[str, Any]) -> Dict[str, Any]:
    D: Dataset = _MC_GB["D"]
    paths: List[List[int]] = _MC_GB["paths"]
    mode = spec["mode"]        # "standard" | "nosurp" | "cusum"
    control = spec["control"]  # "deadband" | "mpc"
    cusum_k = spec.get("cusum_k", 0.5)
    cusum_h = spec.get("cusum_h", 3.0)
    max_up = spec.get("max_up", None)
    lam_dn = spec.get("lam_dn", 1.0)
    lam_up = spec.get("lam_up", 0.5)
    cost_frac = spec["cost_bps"] / 1e4
    warm = WARMUP_DAYS

    ns = len(paths)
    cagr_arr = [0.0] * ns
    sh_arr = [0.0] * ns
    mdd_arr = [0.0] * ns
    ndx_r = D.ndx_r
    ndx_2l = D.ndx_2l_r
    rf_d = D.rf_d
    rf_ann = D.rf_ann_lag

    for s, path in enumerate(paths):
        x_hat = X_BAR
        P = P_INIT
        cusum_pos = 0.0
        sig_val = math.exp(x_hat + 0.5 * P)
        sum10 = 0.0
        sumsq10 = 0.0
        r_buf = [0.0] * len(path)

        v1, v2, vc = 100.0, 0.0, 0.0
        peak = 100.0
        mdd = 0.0
        prev_tv = 100.0
        sum_ex = 0.0
        sum_ex2 = 0.0
        w_lim = 1.0
        eval_days = len(path) - warm

        for t, idx in enumerate(path):
            if t >= 10:
                m10 = sum10 / 10.0
                hv10 = max(0.02, math.sqrt(max(0.0, (sumsq10 - 10.0 * m10 * m10) / 9.0)) * SQRT_252)
                z = math.log(hv10) - BIAS_10
                x_pred = X_BAR + PHI * (x_hat - X_BAR)
                p_pred = PHI * PHI * P + Q_BASE
                e = z - x_pred
                S = p_pred + R_10
                if mode == "standard":
                    if e > 2.0 * math.sqrt(S):
                        p_pred = PHI * PHI * P + Q_BASE * Q_MULT
                        S = p_pred + R_10
                elif mode == "cusum":
                    cusum_pos = max(0.0, cusum_pos + e / math.sqrt(S) - cusum_k)
                    if cusum_pos > cusum_h:
                        p_pred = PHI * PHI * P + Q_BASE * Q_MULT
                        S = p_pred + R_10
                        cusum_pos = 0.0
                K = p_pred / S
                x_hat = x_pred + K * e
                P = (1.0 - K) * p_pred
                sig_val = max(0.04, min(2.50, math.exp(x_hat + 0.5 * P)))

            if t >= warm:
                rf_t = rf_ann[path[t - 1]] if t > 0 else rf_ann[idx]
                w_raw = rk_target(sig_val, rf_t)
                if t == warm:
                    w_lim = w_raw
                elif max_up is not None:
                    w_lim = w_raw if w_raw < w_lim else min(w_raw, w_lim + max_up)
                w_ref = w_lim if max_up is not None else w_raw

                gross = v1 + v2 + vc
                cur_b = (v1 + 2.0 * v2) / gross
                do_trade = False
                tgt = cur_b
                if t == warm:
                    do_trade = True
                    tgt = w_ref
                elif control == "deadband":
                    if abs(w_ref - cur_b) >= 0.15:
                        do_trade = True
                        tgt = w_ref
                elif control == "mpc":
                    lam = lam_dn if w_ref < cur_b else lam_up
                    w_cmd = cur_b + lam * (w_ref - cur_b)
                    if abs(w_cmd - cur_b) >= 0.02:
                        do_trade = True
                        tgt = w_cmd

                if do_trade:
                    tgt = max(0.0, min(1.60, tgt))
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


def run_inpath_mc_check(D: Dataset, sims: int, years: int, block_len: int, seed: int) -> Dict[str, Any]:
    paths = _gen_paths(D.n, WARMUP_DAYS, sims, years + 1, block_len, seed)
    specs = [
        {"key": "C1",             "mode": "standard", "control": "deadband"},
        {"key": "E3_0.10",        "mode": "standard", "control": "deadband", "max_up": 0.10},
        {"key": "E5_sym_0.50",    "mode": "standard", "control": "mpc", "lam_dn": 0.50, "lam_up": 0.50},
        {"key": "E5_asym_0.25",   "mode": "standard", "control": "mpc", "lam_dn": 1.00, "lam_up": 0.25},
        {"key": "C1_nosurp",      "mode": "nosurp",   "control": "deadband"},
        {"key": "E4b_k0.5_h5",    "mode": "cusum",    "control": "deadband", "cusum_k": 0.5, "cusum_h": 5.0},
        {"key": "E4b_k1.0_h3",    "mode": "cusum",    "control": "deadband", "cusum_k": 1.0, "cusum_h": 3.0},
    ]
    tasks = []
    for bps in (5.0, 20.0):
        for sp in specs:
            t = dict(sp)
            t["cost_bps"] = bps
            tasks.append(t)

    n_workers = min(mp.cpu_count() or 2, len(tasks))
    with mp.Pool(n_workers, initializer=_init_mc, initargs=({"D": D, "paths": paths},)) as pool:
        out = pool.map(_eval_inpath_worker, tasks)

    by_key = {(r["key"], r["cost_bps"]): r for r in out}
    summary: Dict[str, Any] = {}
    for sp in specs:
        k = sp["key"]
        if k == "C1":
            continue
        summary[k] = {}
        for bps in (5.0, 20.0):
            c1 = by_key[("C1", bps)]
            m = by_key[(k, bps)]
            wc = sum(1 for i in range(sims) if m["cagr"][i] > c1["cagr"][i]) / sims * 100.0
            ws = sum(1 for i in range(sims) if m["sh"][i] > c1["sh"][i]) / sims * 100.0
            wm = sum(1 for i in range(sims) if m["mdd"][i] > c1["mdd"][i]) / sims * 100.0
            summary[k][int(bps)] = {"cagr": round(wc, 1), "sh": round(ws, 1), "mdd": round(wm, 1)}
    return summary


# ─────────────────────────────────────────────────────────────────────────────
# 7. Gate Evaluation & Main Runner
# ─────────────────────────────────────────────────────────────────────────────

def evaluate_gates(
    cand: Dict[str, Any],
    c1: Dict[str, Any],
    is_e5: bool = False,
) -> Tuple[bool, List[str]]:
    fails = []
    # Gate 1: Same-Beta Sharpe >= C1 + 0.02 & Calmar >= C1 (with E5 efficiency exception)
    sh_sb_diff = cand["sb_sharpe_5"] - c1["sharpe_5"]
    cal_ok = cand["calmar_5"] >= c1["calmar_5"]
    e5_eff = (
        is_e5
        and cand["to_5"] <= c1["to_5"] - 0.50
        and cand["sharpe_5"] >= c1["sharpe_5"] - 0.01
        and cand["mdd_5"] >= c1["mdd_5"]
    )
    if not e5_eff and (sh_sb_diff < 0.02 or not cal_ok):
        fails.append("G1(SB-Sh/Cal)")

    # Gate 2: MDD >= C1 + 2pp shallower OR (MDD >= C1 & CAGR >= C1 + 0.5pp)
    mdd_diff = cand["mdd_5"] - c1["mdd_5"]  # less negative is better
    cagr_diff = cand["cagr_5"] - c1["cagr_5"]
    if not e5_eff and not (mdd_diff >= 0.02 or (mdd_diff >= 0.0 and cagr_diff >= 0.005)):
        fails.append("G2(MDD/CAGR)")

    # Gate 3: TO <= 250% & <= C1 + 20pp (or E5 efficiency exception)
    if not e5_eff and (cand["to_5"] > 2.50 or cand["to_5"] > c1["to_5"] + 0.20):
        fails.append("G3(TO)")

    # Gate 4: 20 bps no ranking reversal
    if e5_eff:
        if cand["sharpe_20"] - c1["sharpe_20"] < -0.03:
            fails.append("G4(20bp)")
    else:
        if cand["sb_sharpe_20"] <= c1["sharpe_20"]:
            fails.append("G4(20bp)")

    # Gate 5: Crisis sub-periods: >= 3/5 MDD not deeper than C1 by > 1pp
    ok_crises = sum(
        1 for cname, _, _ in CRISES
        if cand["crises_5"][cname] >= c1["crises_5"][cname] - 0.01
    )
    if ok_crises < 3:
        fails.append(f"G5(Crisis {ok_crises}/5)")

    return (len(fails) == 0, fails)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sims", type=int, default=1000)
    parser.add_argument("--in-path-sims", type=int, default=200)
    parser.add_argument("--mc-years", type=int, default=20)
    parser.add_argument("--block-len", type=int, default=126)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--out-json", type=str, default="")
    args = parser.parse_args()

    t0 = time.time()
    D = load_dataset("ndx_csv")
    print(f"[Data] {D.n:,} rows ({D.dates[0]} ~ {D.dates[-1]}), start {D.dates[WARMUP_DAYS]}")

    # Compute KF cores
    kf_std = compute_kf_custom(D, "standard")
    kf_nosurp = compute_kf_custom(D, "nosurp")
    sig_c1 = kf_std["sig"]
    sig_dual = D.sigma_dual_lag

    # Fixed ex-ante high-vol threshold (sigma > 35%) for Crisis Slippage 2x test
    p90_thresh = 0.35

    # Baseline C1, C2
    t_c1 = build_raw_targets(D, sig_c1, "rk")
    t_c2 = build_raw_targets(D, sig_dual, "lo")

    # Define all arms
    arms: List[Dict[str, Any]] = [
        {"key": "C1", "group": "Base", "label": "C1: Rate-Kelly KF-Smooth↑", "sig": sig_c1, "targets": t_c1, "control": "deadband", "deadband": 0.15, "is_e5": False},
        {"key": "C2", "group": "Base", "label": "C2: Lo Dual-HV 20%/1.2×",    "sig": sig_dual, "targets": t_c2, "control": "deadband", "deadband": 0.15, "is_e5": False},
    ]

    # E3: Slew-Rate (Δw+ in {0.05, 0.10, 0.20})
    for dw in (0.05, 0.10, 0.20):
        arms.append({
            "key": f"E3_{dw:.2f}", "group": "E3", "label": f"E3: Slew Δw+={dw:.2f}",
            "sig": sig_c1, "targets": apply_slew_rate_to_targets(t_c1, dw),
            "control": "deadband", "deadband": 0.15, "max_up": dw, "is_e5": False,
        })

    # E5: MPC (sym & asym)
    for lam in (0.25, 0.50, 0.75):
        arms.append({
            "key": f"E5_sym_{lam:.2f}", "group": "E5", "label": f"E5-sym: λ={lam:.2f}",
            "sig": sig_c1, "targets": t_c1, "control": "mpc", "lam_dn": lam, "lam_up": lam, "is_e5": True,
        })
    for lam in (0.25, 0.50):
        arms.append({
            "key": f"E5_asym_{lam:.2f}", "group": "E5", "label": f"E5-asym: λ-=1.0, λ+={lam:.2f}",
            "sig": sig_c1, "targets": t_c1, "control": "mpc", "lam_dn": 1.0, "lam_up": lam, "is_e5": True,
        })

    # E4b: CUSUM Ablation
    arms.append({
        "key": "C1_nosurp", "group": "E4b", "label": "C1-nosurp (no surprise)",
        "sig": kf_nosurp["sig"], "targets": build_raw_targets(D, kf_nosurp["sig"], "rk"),
        "control": "deadband", "deadband": 0.15, "is_e5": False, "triggers": [],
    })
    for ck in (0.5, 1.0):
        for ch in (3.0, 5.0):
            kf_cu = compute_kf_custom(D, "cusum", cusum_k=ck, cusum_h=ch)
            arms.append({
                "key": f"E4b_k{ck}_h{int(ch)}", "group": "E4b",
                "label": f"C1-cusum (k={ck}, h={int(ch)})",
                "sig": kf_cu["sig"], "targets": build_raw_targets(D, kf_cu["sig"], "rk"),
                "control": "deadband", "deadband": 0.15, "is_e5": False,
                "triggers": kf_cu["triggers"],
            })

    # First compute C1 baseline avg_beta for Same-Beta matching & B1
    c1_5 = simulate_etf(D, t_c1, cost_bps=5.0, control="deadband", deadband=0.15, record_series=True)
    c1_avg_beta = c1_5["avg_beta"]
    b1_5 = simulate_etf(D, t_c1, cost_bps=5.0, control="monthly", static_beta=c1_avg_beta)
    print(f"[Baseline] C1 AvgBeta={c1_avg_beta:.3f}x | B1(Static Monthly {c1_avg_beta:.2f}x) CAGR={b1_5['cagr']*100:.2f}%, Sh={b1_5['sharpe']:.3f}, MDD={b1_5['mdd']*100:.1f}%")

    results: Dict[str, Dict[str, Any]] = {}
    s_med = sorted(sig_c1[WARMUP_DAYS:])[len(sig_c1[WARMUP_DAYS:]) // 2]

    for a in arms:
        kw = {
            "control": a["control"], "deadband": a.get("deadband", 0.15),
            "mpc_lam_dn": a.get("lam_dn", 1.0), "mpc_lam_up": a.get("lam_up", 0.5),
        }
        r5 = simulate_etf(D, a["targets"], cost_bps=5.0, record_series=True, **kw)
        r20 = simulate_etf(D, a["targets"], cost_bps=20.0, **kw)
        r_cr2x = simulate_etf(
            D, a["targets"], cost_bps=5.0, crisis_cost_bps=20.0,
            crisis_p90_thresh=p90_thresh, sig_for_crisis=sig_c1, **kw,
        )

        # Same-Beta matched to C1 avg_beta (skip for C2)
        if a["key"] in ("C1", "C2"):
            sb_sh5, sb_sh20 = r5["sharpe"], r20["sharpe"]
        else:
            sc = solve_same_beta_scale(
                D, a["sig"], c1_avg_beta, control=a["control"], deadband=a.get("deadband", 0.15),
                max_up=a.get("max_up"), mpc_lam_dn=a.get("lam_dn", 1.0), mpc_lam_up=a.get("lam_up", 0.5),
            )
            sb_tgts = build_raw_targets(D, a["sig"], "rk", vol_scale=sc)
            if a.get("max_up") is not None:
                sb_tgts = apply_slew_rate_to_targets(sb_tgts, a["max_up"])
            sb_sh5 = simulate_etf(D, sb_tgts, cost_bps=5.0, **kw)["sharpe"]
            sb_sh20 = simulate_etf(D, sb_tgts, cost_bps=20.0, **kw)["sharpe"]

        qlike = forward_21d_qlike(D, a["sig"]) if a["group"] in ("Base", "E4b") else None
        trigs = a.get("triggers", kf_std["triggers"] if a["key"] == "C1" else [])
        calm_trigs = sum(1 for _, _, sv in trigs if sv < s_med)

        results[a["key"]] = {
            "key": a["key"], "group": a["group"], "label": a["label"], "is_e5": a["is_e5"],
            "cagr_5": r5["cagr"], "vol_5": r5["ann_vol"], "sharpe_5": r5["sharpe"],
            "sortino_5": r5["sortino"], "mdd_5": r5["mdd"], "calmar_5": r5["calmar"],
            "avg_beta_5": r5["avg_beta"], "to_5": r5["turnover"], "tr_yr": r5["trades_per_yr"],
            "excess_sh_b1": r5["sharpe"] - b1_5["sharpe"],
            "sb_sharpe_5": sb_sh5, "sb_sharpe_20": sb_sh20,
            "cagr_20": r20["cagr"], "sharpe_20": r20["sharpe"],
            "cagr_cr2x": r_cr2x["cagr"], "sharpe_cr2x": r_cr2x["sharpe"],
            "te_mean": r5["te_mean"], "te_p90": r5["te_p90"],
            "qlike": qlike,
            "trig_cnt": len(trigs),
            "trig_calm_pct": (calm_trigs / len(trigs) * 100.0) if trigs else 0.0,
            "crises_5": crisis_mdds(D, r5["eq"]),
        }

    # Evaluate Gates 1-5
    c1_res = results["C1"]
    for k, res in results.items():
        if res["group"] == "Base":
            res["gate_ok"], res["gate_fails"] = True, []
        else:
            res["gate_ok"], res["gate_fails"] = evaluate_gates(res, c1_res, is_e5=res["is_e5"])

    # Paired Stationary Block Bootstrap (1,000 paths x 20Y, L=126)
    paths = _gen_paths(D.n, WARMUP_DAYS, args.sims, args.mc_years, args.block_len, args.seed)
    tasks = []
    for bps in (5.0, 20.0):
        for a in arms:
            tasks.append({
                "key": a["key"],
                "targets": build_raw_targets(D, a["sig"], "lo" if a["key"] == "C2" else "rk"),
                "control": a["control"], "deadband": a.get("deadband", 0.15),
                "lam_dn": a.get("lam_dn", 1.0), "lam_up": a.get("lam_up", 0.5),
                "min_trade": 0.02, "max_up": a.get("max_up"), "cost_bps": bps,
            })

    n_workers = min(mp.cpu_count() or 2, len(tasks))
    with mp.Pool(n_workers, initializer=_init_mc, initargs=({"D": D, "paths": paths},)) as pool:
        mc_out = pool.map(_eval_mc_worker, tasks)

    mc_map: Dict[Tuple[str, float], Dict[str, Any]] = {(m["key"], m["cost_bps"]): m for m in mc_out}
    for bps in (5.0, 20.0):
        c1_mc = mc_map[("C1", bps)]
        for a in arms:
            k = a["key"]
            m = mc_map[(k, bps)]
            win_c = sum(1 for i in range(args.sims) if m["cagr"][i] > c1_mc["cagr"][i]) / args.sims * 100.0
            win_s = sum(1 for i in range(args.sims) if m["sh"][i] > c1_mc["sh"][i]) / args.sims * 100.0
            win_m = sum(1 for i in range(args.sims) if m["mdd"][i] > c1_mc["mdd"][i]) / args.sims * 100.0
            results[k][f"mc_win_{int(bps)}"] = {"cagr": round(win_c, 1), "sh": round(win_s, 1), "mdd": round(win_m, 1)}

    # Print formatted tables
    print("\n=== FULL PERIOD 1986-2026 (5 bps & 20 bps, 1x/2x/Cash ETF) ===")
    hdr = f"{'Arm':<26} | {'CAGR':>6} | {'Vol':>5} | {'Sh':>5} | {'SB-Sh':>5} | {'ExSh':>5} | {'Sort':>5} | {'MDD':>6} | {'Cal':>5} | {'Avgβ':>5} | {'TO%':>5} | {'20bpSh':>6} | {'Cr2xSh':>6} | {'Gates'}"
    print(hdr)
    print("-" * len(hdr))
    for a in arms:
        r = results[a["key"]]
        g_str = "PASS" if r["gate_ok"] else "FAIL:" + ",".join(r["gate_fails"])
        print(
            f"{r['label']:<26} | {r['cagr_5']*100:5.2f}% | {r['vol_5']*100:4.1f}% | {r['sharpe_5']:5.3f} | "
            f"{r['sb_sharpe_5']:5.3f} | {r['excess_sh_b1']:+5.3f} | {r['sortino_5']:5.3f} | {r['mdd_5']*100:5.1f}% | "
            f"{r['calmar_5']:5.3f} | {r['avg_beta_5']:4.2f}× | {r['to_5']*100:4.0f}% | {r['sharpe_20']:6.3f} | "
            f"{r['sharpe_cr2x']:6.3f} | {g_str}"
        )

    print("\n=== PAIRED MC WIN-RATES vs C1 (1,000 paths x 20Y, L=126) ===")
    for a in arms:
        if a["key"] == "C1":
            continue
        r = results[a["key"]]
        w5, w20 = r["mc_win_5"], r["mc_win_20"]
        print(f"  {r['label']:<26} | 5bp C/S/M: {w5['cagr']:4.1f}/{w5['sh']:4.1f}/{w5['mdd']:4.1f}% | 20bp C/S/M: {w20['cagr']:4.1f}/{w20['sh']:4.1f}/{w20['mdd']:4.1f}%")

    print("\n=== E5 EFFICIENCY FRONTIER (Turnover vs Tracking Error |w - w_target|) ===")
    for a in arms:
        if a["group"] == "E5" or a["key"] == "C1":
            r = results[a["key"]]
            print(f"  {r['label']:<26} | TO {r['to_5']*100:5.1f}% | TE_mean {r['te_mean']:.3f} | TE_P90 {r['te_p90']:.3f} | CAGR {r['cagr_5']*100:.2f}% | Sh {r['sharpe_5']:.3f}")

    print("\n=== E4b CUSUM ABLATION (QLIKE & Trigger Diagnostics) ===")
    for a in arms:
        if a["group"] == "E4b" or a["key"] in ("C1", "C2"):
            r = results[a["key"]]
            note = " (conservative envelope)" if a["key"] == "C2" else ""
            print(f"  {r['label']:<26} | QLIKE {r['qlike']:.4f} | Triggers {r['trig_cnt']:3d} (Calm<Med: {r['trig_calm_pct']:4.1f}%) | Sh {r['sharpe_5']:.3f} | MDD {r['mdd_5']*100:.1f}%{note}")

    print("\n=== CRISIS SUB-PERIOD MDDs (5 bps) ===")
    for a in arms:
        r = results[a["key"]]
        cs = " | ".join(f"{cn}:{r['crises_5'][cn]*100:5.1f}%" for cn, _, _ in CRISES)
        print(f"  {r['label']:<26} | {cs}")

    jthv = run_jump_to_high_vol_test()
    print("\n=== DETERMINISTIC JUMP-TO-HIGH-VOL STRESS TEST ===")
    for row in jthv:
        print(f"  {row['name']:<22} | Days<=1.0x: {str(row['days_to_le_1x']):>4} | CumMDD: {row['cum_mdd']:6.2f}% | w[1,5,10,20]={row['w_day1_5_10_20']}")

    inpath_res = run_inpath_mc_check(D, args.in_path_sims, args.mc_years, args.block_len, args.seed + 999)
    print(f"\n=== STRICT IN-PATH FILTER RECOMPUTE CHECK ({args.in_path_sims} paths x 20Y + 252d warmup, vs C1) ===")
    for k, vals in inpath_res.items():
        w5, w20 = vals[5], vals[20]
        print(f"  {k:<20} | 5bp C/S/M: {w5['cagr']:4.1f}/{w5['sh']:4.1f}/{w5['mdd']:4.1f}% | 20bp C/S/M: {w20['cagr']:4.1f}/{w20['sh']:4.1f}/{w20['mdd']:4.1f}%")

    if args.out_json:
        with open(args.out_json, "w", encoding="utf-8") as f:
            json.dump({"results": results, "jump_to_high_vol": jthv, "inpath_mc": inpath_res}, f, indent=2)

    print(f"\n[Done] Completed in {time.time() - t0:.2f}s")


if __name__ == "__main__":
    main()
