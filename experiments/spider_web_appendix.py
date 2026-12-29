#!/usr/bin/env python3
"""
experiments/spider_web_appendix.py — Proportional Spider-Web (O3, δ=5%) Appendix Experiment
=========================================================================================
Isolated appendix control experiment per reports/LESSONS_LEARNED.md §4 (line 146) and
STRATEGY_BENCHMARK_SPEC.md (does NOT modify index.html or gas/BetaMonitor.gs).

Evaluates two transparent, strictly causal (t-1) geometric price-grid Spider-Web variants
against canonical S0a (1x B&H), S2a (Rate-Kelly Dual-HV), S2b (KF-Smooth↑ 1.0x), and
S2b-β (KF-Smooth↑ Same-Beta matched to S2a):

1. O3-LF (Last-Fill Geometric Spider-Web, δ=5%):
   - Anchor P_ref resets to trigger close P_{t-1} on each step.
   - If P_{t-1} <= P_ref * (1 - δ): w_tgt = min(L_max, w_tgt + Δβ), P_ref = P_{t-1}.
   - If P_{t-1} >= P_ref * (1 + δ): w_tgt = max(L_min, w_tgt - Δβ), P_ref = P_{t-1}.
   - Tests both L_min=0.0× (exposes secular-bull cash-pinning trap) and L_min=0.5×,
     plus a Same-Beta matched floor L_min (solved to match S2a Avgβ).

2. O3-DD (Rolling-Peak Proportional Spider-Web, δ=5%, 252d high anchor):
   - Avoids permanent cash-pinning in multi-decade uptrends.
   - dd_{t-1} = P_{t-1} / max(P_{t-252..t-1}) - 1
   - steps = floor(max(0, -dd_{t-1}) / δ)
   - w_tgt = clip(w_base + step_beta * steps, 0.0, L_max)
   - Evaluated both unadjusted (w_base=1.00×) and Same-Beta matched to S2a (w_base solved),
     with Δβ ∈ {0.10, 0.15, 0.20}.

Protocol:
- Canonical 1x/2x/Cash ETF engine (0.95% 2x ER via ndx_2l_r, 0.75% borrow spread, L_max=1.60×)
- Exact KF constants: BIAS_10, R_10 = chi2_log_std_moments(10)
- Strictly causal t-1 signals & prices
- Transaction costs: 5 bps baseline & 20 bps stress
- Paired Stationary Block Bootstrap MC: 1,000 paths × 20Y (L=126d)
- Strict In-Path Recompute MC: 200 paths × 20Y (+252d warmup, L=126d)
  (All filters AND Spider-Web price anchors/peaks are recomputed strictly inside each path.)
"""

from __future__ import annotations

import argparse
import json
import math
import multiprocessing as mp
import os
import sys
import time
from collections import deque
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
DELTA_PRICE = 0.05
L_MAX = 1.60
PEAK_WIN = 252


# ─────────────────────────────────────────────────────────────────────────────
# 1. Spider-Web Target Generators (Strictly Causal, t-1)
# ─────────────────────────────────────────────────────────────────────────────

def build_spider_lf_targets(
    prices: List[float],
    start_idx: int,
    delta: float = DELTA_PRICE,
    step_beta: float = 0.15,
    w_init: float = 1.00,
    l_min: float = 0.00,
    l_max: float = L_MAX,
) -> List[float]:
    """
    Last-fill geometric Spider-Web (strictly causal: day t uses prices[t-1]).
    Uses single-step update with anchor reset to trigger price P_{t-1}.
    """
    n = len(prices)
    out = [w_init] * n
    if start_idx >= n:
        return out
    p_ref = prices[max(0, start_idx - 1)]
    w_tgt = max(l_min, min(l_max, w_init))
    out[start_idx] = w_tgt
    up_mult = 1.0 + delta
    dn_mult = 1.0 - delta
    for i in range(start_idx + 1, n):
        p_obs = prices[i - 1]
        if p_obs <= p_ref * dn_mult:
            w_tgt = min(l_max, w_tgt + step_beta)
            p_ref = p_obs
        elif p_obs >= p_ref * up_mult:
            w_tgt = max(l_min, w_tgt - step_beta)
            p_ref = p_obs
        out[i] = w_tgt
    return out


def build_spider_dd_targets(
    prices: List[float],
    start_idx: int,
    delta: float = DELTA_PRICE,
    step_beta: float = 0.15,
    w_base: float = 1.00,
    l_min: float = 0.00,
    l_max: float = L_MAX,
    peak_win: int = PEAK_WIN,
) -> List[float]:
    """
    Rolling-peak proportional Spider-Web (strictly causal: day t uses prices[<= t-1]).
    Every δ=5% drawdown below rolling peak adds step_beta to target exposure.
    """
    n = len(prices)
    out = [w_base] * n
    for i in range(start_idx, n):
        p_obs = prices[max(0, i - 1)]
        lo = max(0, i - peak_win)
        pk = max(prices[lo:i]) if i > lo else p_obs
        dd = (p_obs / pk - 1.0) if pk > 0 else 0.0
        steps = math.floor(max(0.0, -dd) / delta)
        out[i] = max(l_min, min(l_max, w_base + step_beta * steps))
    return out


def simulate_spider_etf(
    D: Dataset,
    raw_targets: List[float],
    start_idx: int = WARMUP_DAYS,
    cost_bps: float = 5.0,
    trade_thresh: float = 0.01,
    record_series: bool = False,
) -> Dict[str, Any]:
    """
    Canonical 1x/2x/Cash ETF simulator that executes whenever target Beta changes
    by >= trade_thresh (no extra 0.15x deadband suppressing the 5% grid).
    """
    return simulate_etf(
        D,
        raw_targets,
        start_idx=start_idx,
        cost_bps=cost_bps,
        control="deadband",
        deadband=trade_thresh,
        record_series=record_series,
    )


def solve_dd_w_base(
    D: Dataset,
    target_avg_beta: float,
    step_beta: float = 0.15,
    delta: float = DELTA_PRICE,
    peak_win: int = PEAK_WIN,
) -> float:
    lo, hi = 0.0, 1.50
    for _ in range(24):
        mid = 0.5 * (lo + hi)
        tgts = build_spider_dd_targets(
            D.close, WARMUP_DAYS, delta=delta, step_beta=step_beta, w_base=mid, peak_win=peak_win
        )
        res = simulate_spider_etf(D, tgts, cost_bps=5.0)
        if res["avg_beta"] < target_avg_beta:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def solve_lf_l_min(
    D: Dataset,
    target_avg_beta: float,
    step_beta: float = 0.15,
    delta: float = DELTA_PRICE,
    w_init: float = 1.00,
) -> float:
    lo, hi = 0.0, 1.55
    for _ in range(24):
        mid = 0.5 * (lo + hi)
        tgts = build_spider_lf_targets(
            D.close, WARMUP_DAYS, delta=delta, step_beta=step_beta, w_init=max(w_init, mid), l_min=mid
        )
        res = simulate_spider_etf(D, tgts, cost_bps=5.0)
        if res["avg_beta"] < target_avg_beta:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


# ─────────────────────────────────────────────────────────────────────────────
# 2. Paired Stitched MC Worker (1,000 paths × 20Y, L=126d)
# ─────────────────────────────────────────────────────────────────────────────

_MC_GB: Dict[str, Any] = {}


def _init_mc(payload: Dict[str, Any]) -> None:
    global _MC_GB
    _MC_GB = payload


def _eval_stitched_worker(spec: Dict[str, Any]) -> Dict[str, Any]:
    D: Dataset = _MC_GB["D"]
    paths: List[List[int]] = _MC_GB["paths"]
    kind = spec["kind"]  # "target_db" | "spider_lf" | "spider_dd"
    cost_frac = spec["cost_bps"] / 1e4
    db = spec.get("deadband", 0.15)
    tgts: Optional[List[float]] = spec.get("targets")

    delta = spec.get("delta", DELTA_PRICE)
    step_beta = spec.get("step_beta", 0.15)
    w_init = spec.get("w_init", 1.00)
    l_min = spec.get("l_min", 0.00)
    peak_win = spec.get("peak_win", PEAK_WIN)
    trade_thresh = spec.get("trade_thresh", 0.01)

    up_mult = 1.0 + delta
    dn_mult = 1.0 - delta
    ndx_r = D.ndx_r
    ndx_2l = D.ndx_2l_r
    rf_d = D.rf_d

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

        # Synthetic path price for Spider-Web strategies (strictly causal)
        p_cur = 100.0
        p_ref = 100.0
        w_sp = max(l_min, min(L_MAX, w_init))
        pk_dq: deque = deque([(-1, 100.0)]) if kind == "spider_dd" else deque()

        for step, idx in enumerate(path):
            gross = v1 + v2 + vc
            cur_b = (v1 + 2.0 * v2) / gross

            if kind == "target_db":
                assert tgts is not None
                w_ref = tgts[idx]
                eff_db = db
            elif kind == "spider_lf":
                if step > 0:
                    if p_cur <= p_ref * dn_mult:
                        w_sp = min(L_MAX, w_sp + step_beta)
                        p_ref = p_cur
                    elif p_cur >= p_ref * up_mult:
                        w_sp = max(l_min, w_sp - step_beta)
                        p_ref = p_cur
                w_ref = w_sp
                eff_db = trade_thresh
            elif kind == "spider_dd":
                if step == 0:
                    w_ref = max(l_min, min(L_MAX, w_init))
                else:
                    cutoff = step - peak_win
                    while pk_dq and pk_dq[0][0] < cutoff:
                        pk_dq.popleft()
                    pk = pk_dq[0][1] if pk_dq else p_cur
                    dd = (p_cur / pk - 1.0) if pk > 0 else 0.0
                    steps = math.floor(max(0.0, -dd) / delta)
                    w_ref = max(l_min, min(L_MAX, w_init + step_beta * steps))
                eff_db = trade_thresh
            else:
                raise ValueError(f"Unknown kind: {kind}")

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

            # Advance synthetic price AFTER trading (strictly causal)
            p_cur = max(1e-9, p_cur * (1.0 + r))
            if kind == "spider_dd":
                while pk_dq and pk_dq[-1][1] <= p_cur:
                    pk_dq.pop()
                pk_dq.append((step, p_cur))

        yrs = n_d / TRADING_DAYS_PER_YEAR
        cagr_arr[s] = math.pow(prev_tv / 100.0, 1.0 / yrs) - 1.0
        m = sum_ex / n_d
        sd = math.sqrt(max(1e-12, sum_ex2 / n_d - m * m))
        sh_arr[s] = (m / sd) * SQRT_252
        mdd_arr[s] = mdd

    return {"key": spec["key"], "cost_bps": spec["cost_bps"], "cagr": cagr_arr, "sh": sh_arr, "mdd": mdd_arr}


# ─────────────────────────────────────────────────────────────────────────────
# 3. Strict In-Path Recompute MC Worker (200 paths × 20Y + 252d warmup)
# ─────────────────────────────────────────────────────────────────────────────

def _eval_inpath_worker(spec: Dict[str, Any]) -> Dict[str, Any]:
    D: Dataset = _MC_GB["D"]
    paths: List[List[int]] = _MC_GB["paths"]
    kind = spec["kind"]  # "s2a_dual" | "s2b_kf" | "spider_lf" | "spider_dd" | "bh_1x"
    cost_frac = spec["cost_bps"] / 1e4
    vol_scale = spec.get("vol_scale", 1.0)
    delta = spec.get("delta", DELTA_PRICE)
    step_beta = spec.get("step_beta", 0.15)
    w_init = spec.get("w_init", 1.00)
    l_min = spec.get("l_min", 0.00)
    peak_win = spec.get("peak_win", PEAK_WIN)
    trade_thresh = spec.get("trade_thresh", 0.01)
    warm = WARMUP_DAYS

    up_mult = 1.0 + delta
    dn_mult = 1.0 - delta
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

        # KF state
        x_hat = X_BAR
        P = P_INIT
        sig_kf = math.exp(x_hat + 0.5 * P)

        # Rolling return buffers for Dual-HV & KF
        r_buf = [0.0] * n_p
        sum10 = sumsq10 = 0.0
        sum21 = sumsq21 = 0.0
        sum125 = sumsq125 = 0.0

        # Synthetic path price for Spider-Web
        p_cur = 100.0
        p_ref = 100.0
        w_sp = max(l_min, min(L_MAX, w_init))
        pk_dq: deque = deque()

        v1, v2, vc = 100.0, 0.0, 0.0
        peak = 100.0
        mdd = 0.0
        prev_tv = 100.0
        sum_ex = 0.0
        sum_ex2 = 0.0

        for t, idx in enumerate(path):
            # Update causal vol estimators using strictly t-1 returns (in r_buf)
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
                p_ref = p_cur
                w_sp = max(l_min, min(L_MAX, w_init))

            if t >= warm:
                rf_t = rf_ann[idx]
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
                elif kind == "bh_1x":
                    w_ref = 1.0
                    eff_db = 999.0
                elif kind == "spider_lf":
                    if t > warm:
                        if p_cur <= p_ref * dn_mult:
                            w_sp = min(L_MAX, w_sp + step_beta)
                            p_ref = p_cur
                        elif p_cur >= p_ref * up_mult:
                            w_sp = max(l_min, w_sp - step_beta)
                            p_ref = p_cur
                    w_ref = w_sp
                    eff_db = trade_thresh
                elif kind == "spider_dd":
                    cutoff = t - peak_win
                    while pk_dq and pk_dq[0][0] < cutoff:
                        pk_dq.popleft()
                    pk = pk_dq[0][1] if pk_dq else p_cur
                    dd = (p_cur / pk - 1.0) if pk > 0 else 0.0
                    steps = math.floor(max(0.0, -dd) / delta)
                    w_ref = max(l_min, min(L_MAX, w_init + step_beta * steps))
                    eff_db = trade_thresh
                else:
                    raise ValueError(f"Unknown in-path kind: {kind}")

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

            # Advance return & price buffers strictly after day t trading
            rt = ndx_r[idx]
            r_buf[t] = rt
            if kind == "s2b_kf":
                sum10 += rt
                sumsq10 += rt * rt
                if t >= 10:
                    old = r_buf[t - 10]
                    sum10 -= old
                    sumsq10 -= old * old

            if kind == "s2a_dual":
                sum21 += rt
                sumsq21 += rt * rt
                if t >= 21:
                    old = r_buf[t - 21]
                    sum21 -= old
                    sumsq21 -= old * old

                sum125 += rt
                sumsq125 += rt * rt
                if t >= 125:
                    old = r_buf[t - 125]
                    sum125 -= old
                    sumsq125 -= old * old

            p_cur = max(1e-9, p_cur * (1.0 + rt))
            if kind == "spider_dd":
                while pk_dq and pk_dq[-1][1] <= p_cur:
                    pk_dq.pop()
                pk_dq.append((t, p_cur))

        yrs = eval_days / TRADING_DAYS_PER_YEAR
        cagr_arr[s] = math.pow(prev_tv / 100.0, 1.0 / yrs) - 1.0
        m = sum_ex / eval_days
        sd = math.sqrt(max(1e-12, sum_ex2 / eval_days - m * m))
        sh_arr[s] = (m / sd) * SQRT_252
        mdd_arr[s] = mdd

    return {"key": spec["key"], "cost_bps": spec["cost_bps"], "cagr": cagr_arr, "sh": sh_arr, "mdd": mdd_arr}


# ─────────────────────────────────────────────────────────────────────────────
# 4. Formatting & Paired Statistics
# ─────────────────────────────────────────────────────────────────────────────

def pct(arr: List[float], q: float) -> float:
    s = sorted(arr)
    idx = min(len(s) - 1, max(0, int(round(q * (len(s) - 1)))))
    return s[idx]


def paired_win_rate(cand: Dict[str, Any], ctrl: Dict[str, Any]) -> Tuple[float, float, float]:
    n = len(cand["cagr"])
    wc = sum(1 for i in range(n) if cand["cagr"][i] > ctrl["cagr"][i]) / n
    ws = sum(1 for i in range(n) if cand["sh"][i] > ctrl["sh"][i]) / n
    wm = sum(1 for i in range(n) if cand["mdd"][i] > ctrl["mdd"][i]) / n  # shallower (less negative)
    return wc, ws, wm


def main() -> None:
    parser = argparse.ArgumentParser(description="Proportional Spider-Web (O3, δ=5%) Appendix Experiment")
    parser.add_argument("--mc-sims", type=int, default=1000)
    parser.add_argument("--in-path-sims", type=int, default=200)
    parser.add_argument("--mc-years", type=int, default=20)
    parser.add_argument("--block-len", type=int, default=126)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--skip-mc", action="store_true")
    parser.add_argument("--json-out", type=str, default="")
    args = parser.parse_args()

    t0 = time.time()
    D = load_dataset("ndx")
    print(f"Loaded NDX: {D.dates[WARMUP_DAYS]} ~ {D.dates[-1]} ({D.n - WARMUP_DAYS} eval days, {(D.n - WARMUP_DAYS)/TRADING_DAYS_PER_YEAR:.2f}y)")
    print(f"KF constants: BIAS_10={BIAS_10:.7f}, R_10={R_10:.8f} (exact chi2(9))")

    # Controls
    kf_out = compute_kf_custom(D, mode="standard")
    sig_kf = kf_out["sig"]
    tgts_s2a = build_raw_targets(D, D.sigma_dual_lag, kind="rk", vol_scale=1.0)
    tgts_s2b = build_raw_targets(D, sig_kf, kind="rk", vol_scale=1.0)

    res_s2a_5 = simulate_etf(D, tgts_s2a, cost_bps=5.0, control="deadband", deadband=0.15, record_series=True)
    target_beta = res_s2a_5["avg_beta"]
    s2b_scale = solve_same_beta_scale(D, sig_kf, target_beta)
    tgts_s2b_sb = build_raw_targets(D, sig_kf, kind="rk", vol_scale=s2b_scale)

    # Solve Same-Beta parameters for Spider-Web variants
    lf_lmin_sb = solve_lf_l_min(D, target_beta, step_beta=0.15, delta=DELTA_PRICE, w_init=1.00)
    dd_wbase_sb = solve_dd_w_base(D, target_beta, step_beta=0.15, delta=DELTA_PRICE, peak_win=PEAK_WIN)
    dd_wbase_sb10 = solve_dd_w_base(D, target_beta, step_beta=0.10, delta=DELTA_PRICE, peak_win=PEAK_WIN)
    dd_wbase_sb20 = solve_dd_w_base(D, target_beta, step_beta=0.20, delta=DELTA_PRICE, peak_win=PEAK_WIN)

    print(f"Same-Beta Target (S2a Dual-HV Avgβ) = {target_beta:.4f}×")
    print(f"  S2b-β vol_scale = {s2b_scale:.4f}")
    print(f"  O3-LF-β l_min   = {lf_lmin_sb:.4f}× (δ=5%, Δβ=0.15×, w_init=1.00×)")
    print(f"  O3-DD-β w_base  = {dd_wbase_sb:.4f}× (δ=5%, Δβ=0.15×, 252d peak)")
    print(f"  O3-DD10-β w_base= {dd_wbase_sb10:.4f}× | O3-DD20-β w_base= {dd_wbase_sb20:.4f}×")

    strategies: List[Dict[str, Any]] = [
        {"key": "S0a_1x", "label": "S0a 1× B&H", "kind": "target_db", "inpath_kind": "bh_1x", "targets": [1.0] * D.n, "deadband": 999.0},
        {"key": "S2a", "label": "S2a Dual-HV", "kind": "target_db", "inpath_kind": "s2a_dual", "targets": tgts_s2a, "deadband": 0.15},
        {"key": "S2b_raw", "label": "S2b KF 1.0×", "kind": "target_db", "inpath_kind": "s2b_kf", "targets": tgts_s2b, "deadband": 0.15, "vol_scale": 1.0},
        {"key": "S2b_sb", "label": f"S2b-β KF (×{s2b_scale:.3f})", "kind": "target_db", "inpath_kind": "s2b_kf", "targets": tgts_s2b_sb, "deadband": 0.15, "vol_scale": s2b_scale},
        # Last-fill geometric Spider-Web (δ=5%)
        {"key": "O3_LF_0", "label": "O3-LF (Lmin=0.0×, raw)", "kind": "spider_lf", "inpath_kind": "spider_lf",
         "targets": build_spider_lf_targets(D.close, WARMUP_DAYS, DELTA_PRICE, 0.15, 1.00, 0.00), "step_beta": 0.15, "w_init": 1.00, "l_min": 0.00},
        {"key": "O3_LF_05", "label": "O3-LF (Lmin=0.5×, raw)", "kind": "spider_lf", "inpath_kind": "spider_lf",
         "targets": build_spider_lf_targets(D.close, WARMUP_DAYS, DELTA_PRICE, 0.15, 1.00, 0.50), "step_beta": 0.15, "w_init": 1.00, "l_min": 0.50},
        {"key": "O3_LF_sb", "label": f"O3-LF-β (Lmin={lf_lmin_sb:.2f}×)", "kind": "spider_lf", "inpath_kind": "spider_lf",
         "targets": build_spider_lf_targets(D.close, WARMUP_DAYS, DELTA_PRICE, 0.15, max(1.00, lf_lmin_sb), lf_lmin_sb), "step_beta": 0.15, "w_init": max(1.00, lf_lmin_sb), "l_min": lf_lmin_sb},
        # Rolling 252d-peak proportional Spider-Web (δ=5%)
        {"key": "O3_DD_raw", "label": "O3-DD (base=1.00×, Δβ=.15)", "kind": "spider_dd", "inpath_kind": "spider_dd",
         "targets": build_spider_dd_targets(D.close, WARMUP_DAYS, DELTA_PRICE, 0.15, 1.00, 0.00), "step_beta": 0.15, "w_init": 1.00, "l_min": 0.00},
        {"key": "O3_DD_sb", "label": f"O3-DD-β (base={dd_wbase_sb:.2f}×, Δβ=.15)", "kind": "spider_dd", "inpath_kind": "spider_dd",
         "targets": build_spider_dd_targets(D.close, WARMUP_DAYS, DELTA_PRICE, 0.15, dd_wbase_sb, 0.00), "step_beta": 0.15, "w_init": dd_wbase_sb, "l_min": 0.00},
        {"key": "O3_DD10_sb", "label": f"O3-DD-β (base={dd_wbase_sb10:.2f}×, Δβ=.10)", "kind": "spider_dd", "inpath_kind": "spider_dd",
         "targets": build_spider_dd_targets(D.close, WARMUP_DAYS, DELTA_PRICE, 0.10, dd_wbase_sb10, 0.00), "step_beta": 0.10, "w_init": dd_wbase_sb10, "l_min": 0.00},
        {"key": "O3_DD20_sb", "label": f"O3-DD-β (base={dd_wbase_sb20:.2f}×, Δβ=.20)", "kind": "spider_dd", "inpath_kind": "spider_dd",
         "targets": build_spider_dd_targets(D.close, WARMUP_DAYS, DELTA_PRICE, 0.20, dd_wbase_sb20, 0.00), "step_beta": 0.20, "w_init": dd_wbase_sb20, "l_min": 0.00},
    ]

    print("\n=== HISTORICAL BACKTEST (NDX 1986-2026, 5 bps / 20 bps) ===")
    hdr = f"{'Strategy':<30} {'CAGR 5/20':>15} {'Sh 5/20':>13} {'Cal 5':>6} {'MDD 5':>7} {'Avgβ':>6} {'Tr/yr':>6} {'TO%':>6}"
    print(hdr)
    print("-" * len(hdr))
    hist_results: Dict[str, Any] = {}
    for st in strategies:
        db = st.get("deadband", 0.01)
        r5 = simulate_etf(D, st["targets"], cost_bps=5.0, control="deadband", deadband=db, record_series=True)
        r20 = simulate_etf(D, st["targets"], cost_bps=20.0, control="deadband", deadband=db, record_series=False)
        cm = crisis_mdds(D, r5["eq"])
        hist_results[st["key"]] = {
            "label": st["label"],
            "cagr_5": r5["cagr"], "cagr_20": r20["cagr"],
            "sh_5": r5["sharpe"], "sh_20": r20["sharpe"],
            "cal_5": r5["calmar"], "mdd_5": r5["mdd"], "mdd_20": r20["mdd"],
            "avg_beta": r5["avg_beta"], "trades_per_yr": r5["trades_per_yr"], "turnover": r5["turnover"],
            "crises": cm,
        }
        print(
            f"{st['label']:<30} "
            f"{r5['cagr']*100:6.2f}%/{r20['cagr']*100:5.2f}% "
            f"{r5['sharpe']:6.3f}/{r20['sharpe']:5.3f} "
            f"{r5['calmar']:6.3f} "
            f"{r5['mdd']*100:6.1f}% "
            f"{r5['avg_beta']:5.2f}× "
            f"{r5['trades_per_yr']:6.1f} "
            f"{r5['turnover']*100:5.0f}%"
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

    # Pinning diagnostic for O3-LF-0
    lf0_tgts = strategies[4]["targets"][WARMUP_DAYS:]
    zero_pct = sum(1 for x in lf0_tgts if x <= 1e-6) / len(lf0_tgts) * 100.0
    print(f"\n[Diagnostic] O3-LF (Lmin=0.0×) spends {zero_pct:.1f}% of all trading days pinned at 0.0× cash.")

    mc_summary: Dict[str, Any] = {}
    inpath_summary: Dict[str, Any] = {}

    if not args.skip_mc:
        n_cpu = max(1, min(os.cpu_count() or 2, 8))
        # 1) Stitched Paired MC (1,000 paths x 20Y, L=126d)
        paths_mc = _gen_paths(D.n, WARMUP_DAYS, args.mc_sims, args.mc_years, args.block_len, args.seed)
        specs_mc: List[Dict[str, Any]] = []
        for st in strategies:
            for bps in (5.0, 20.0):
                sp: Dict[str, Any] = {
                    "key": st["key"],
                    "kind": st["kind"],
                    "cost_bps": bps,
                    "deadband": st.get("deadband", 0.15),
                    "delta": DELTA_PRICE,
                    "step_beta": st.get("step_beta", 0.15),
                    "w_init": st.get("w_init", 1.00),
                    "l_min": st.get("l_min", 0.00),
                    "peak_win": PEAK_WIN,
                    "trade_thresh": 0.01,
                }
                if st["kind"] == "target_db":
                    sp["targets"] = st["targets"]
                specs_mc.append(sp)

        with mp.Pool(n_cpu, initializer=_init_mc, initargs=({"D": D, "paths": paths_mc},)) as pool:
            mc_raw = pool.map(_eval_stitched_worker, specs_mc)
        mc_map: Dict[Tuple[str, float], Dict[str, Any]] = {(r["key"], r["cost_bps"]): r for r in mc_raw}

        print(f"\n=== PAIRED STITCHED MC ({args.mc_sims} paths × {args.mc_years}Y, L={args.block_len}d) ===")
        for bps in (5.0, 20.0):
            print(f"\n--- Cost: {int(bps)} bps one-way ---")
            ctrl_s2a = mc_map[("S2a", bps)]
            ctrl_s2b = mc_map[("S2b_raw", bps)]
            mhdr = f"{'Strategy':<28} {'CAGR P5/50/95':>19} {'Sh50':>6} {'MDD P50/95':>13} {'vs S2a C/S/M':>16} {'vs S2b C/S/M':>16}"
            print(mhdr)
            print("-" * len(mhdr))
            for st in strategies:
                r = mc_map[(st["key"], bps)]
                c5, c50, c95 = pct(r["cagr"], 0.05), pct(r["cagr"], 0.50), pct(r["cagr"], 0.95)
                sh50 = pct(r["sh"], 0.50)
                m50, m95 = pct(r["mdd"], 0.50), pct(r["mdd"], 0.05)  # worst-5% severity
                w_a = paired_win_rate(r, ctrl_s2a)
                w_b = paired_win_rate(r, ctrl_s2b)
                mc_summary[f"{st['key']}_{int(bps)}"] = {
                    "c5": c5, "c50": c50, "c95": c95, "sh50": sh50, "m50": m50, "m95": m95,
                    "win_s2a": list(w_a), "win_s2b": list(w_b),
                }
                print(
                    f"{st['label']:<28} "
                    f"{c5*100:5.1f}/{c50*100:4.1f}/{c95*100:4.1f}% "
                    f"{sh50:6.3f} "
                    f"{m50*100:5.1f}/{m95*100:5.1f}% "
                    f"{w_a[0]*100:4.1f}/{w_a[1]*100:4.1f}/{w_a[2]*100:4.1f}% "
                    f"{w_b[0]*100:4.1f}/{w_b[1]*100:4.1f}/{w_b[2]*100:4.1f}%"
                )

        # 2) Strict In-Path Recompute MC (200 paths x 20Y + 252d warmup)
        paths_ip = _gen_paths(D.n, WARMUP_DAYS, args.in_path_sims, args.mc_years + 1, args.block_len, args.seed + 999)
        ip_keys = ["S2a", "S2b_raw", "S2b_sb", "O3_LF_0", "O3_LF_sb", "O3_DD_raw", "O3_DD_sb"]
        specs_ip: List[Dict[str, Any]] = []
        for st in strategies:
            if st["key"] not in ip_keys:
                continue
            for bps in (5.0, 20.0):
                specs_ip.append({
                    "key": st["key"],
                    "kind": st["inpath_kind"],
                    "cost_bps": bps,
                    "vol_scale": st.get("vol_scale", 1.0),
                    "delta": DELTA_PRICE,
                    "step_beta": st.get("step_beta", 0.15),
                    "w_init": st.get("w_init", 1.00),
                    "l_min": st.get("l_min", 0.00),
                    "peak_win": PEAK_WIN,
                    "trade_thresh": 0.01,
                })

        with mp.Pool(n_cpu, initializer=_init_mc, initargs=({"D": D, "paths": paths_ip},)) as pool:
            ip_raw = pool.map(_eval_inpath_worker, specs_ip)
        ip_map: Dict[Tuple[str, float], Dict[str, Any]] = {(r["key"], r["cost_bps"]): r for r in ip_raw}

        print(f"\n=== STRICT IN-PATH RECOMPUTE MC ({args.in_path_sims} paths × {args.mc_years}Y + {WARMUP_DAYS}d warmup) ===")
        for bps in (5.0, 20.0):
            print(f"\n--- Cost: {int(bps)} bps one-way ---")
            ctrl_s2a = ip_map[("S2a", bps)]
            ctrl_s2b = ip_map[("S2b_raw", bps)]
            ihdr = f"{'Strategy':<28} {'CAGR P5/50/95':>19} {'Sh50':>6} {'MDD P50/95':>13} {'vs S2a C/S/M':>16} {'vs S2b C/S/M':>16}"
            print(ihdr)
            print("-" * len(ihdr))
            for st in strategies:
                if st["key"] not in ip_keys:
                    continue
                r = ip_map[(st["key"], bps)]
                c5, c50, c95 = pct(r["cagr"], 0.05), pct(r["cagr"], 0.50), pct(r["cagr"], 0.95)
                sh50 = pct(r["sh"], 0.50)
                m50, m95 = pct(r["mdd"], 0.50), pct(r["mdd"], 0.05)  # worst-5% severity
                w_a = paired_win_rate(r, ctrl_s2a)
                w_b = paired_win_rate(r, ctrl_s2b)
                inpath_summary[f"{st['key']}_{int(bps)}"] = {
                    "c5": c5, "c50": c50, "c95": c95, "sh50": sh50, "m50": m50, "m95": m95,
                    "win_s2a": list(w_a), "win_s2b": list(w_b),
                }
                print(
                    f"{st['label']:<28} "
                    f"{c5*100:5.1f}/{c50*100:4.1f}/{c95*100:4.1f}% "
                    f"{sh50:6.3f} "
                    f"{m50*100:5.1f}/{m95*100:5.1f}% "
                    f"{w_a[0]*100:4.1f}/{w_a[1]*100:4.1f}/{w_a[2]*100:4.1f}% "
                    f"{w_b[0]*100:4.1f}/{w_b[1]*100:4.1f}/{w_b[2]*100:4.1f}%"
                )

    if args.json_out:
        out_payload = {
            "meta": {
                "date_start": D.dates[WARMUP_DAYS],
                "date_end": D.dates[-1],
                "bias_10": BIAS_10,
                "r_10": R_10,
                "target_avg_beta": target_beta,
                "s2b_scale": s2b_scale,
                "lf_lmin_sb": lf_lmin_sb,
                "dd_wbase_sb": dd_wbase_sb,
                "lf0_cash_pin_pct": zero_pct,
                "mc_sims": args.mc_sims,
                "in_path_sims": args.in_path_sims,
            },
            "historical": hist_results,
            "mc_stitched": mc_summary,
            "mc_inpath": inpath_summary,
        }
        out_dir = os.path.dirname(os.path.abspath(args.json_out))
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)
        with open(args.json_out, "w", encoding="utf-8") as f:
            json.dump(out_payload, f, indent=2)
        print(f"\nSaved JSON summary to {args.json_out}")

    print(f"\nCompleted in {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
