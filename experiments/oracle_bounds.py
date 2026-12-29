#!/usr/bin/env python3
"""
experiments/oracle_bounds.py — Constrained Oracle Bounds Diagnostic
===================================================================
Implements Oracle_Bounds_Spec.md strictly as an isolated diagnostic ruler
(Diagnostic Oracle — non-tradable, NOT counted as a search trial M, NOT for promotion).

Does NOT modify index.html, gas/BetaMonitor.gs, or reports/LESSONS_LEARNED.md.

Uses the canonical 1x/2x/Cash ETF engine (0.95% 2x ER, 0.75% borrow spread,
L_max=1.60x, exact R_10=0.06218127575867008, BIAS_10=-0.0576032, delta=0.15x)
aligned on the exact same truncated evaluation window [WARMUP_DAYS, n - 20)
so C1, C2, B1, O1, and O2 are strictly apples-to-apples.
"""

from __future__ import annotations

import math
import os
import sys
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(SCRIPT_DIR)
sys.path.insert(0, os.path.join(ROOT_DIR, "scripts"))
sys.path.insert(0, SCRIPT_DIR)

from benchmark_strategies import (  # noqa: E402
    Dataset,
    SQRT_252,
    TRADING_DAYS_PER_YEAR,
    WARMUP_DAYS,
    load_dataset,
)
from phase1_minimal import (  # noqa: E402
    BIAS_10,
    CRISES,
    R_10,
    compute_kf_custom,
    lo_target,
    rk_target,
)

L_MAX = 1.60
MU = 0.16
KELLY_K = 0.50
SPREAD = 0.0075
DEADBAND = 0.15


# ─────────────────────────────────────────────────────────────────────────────
# 1. Forward Realized Volatility Oracles (O1)
# ─────────────────────────────────────────────────────────────────────────────

def compute_fwd_vol(D: Dataset, horizon: int = 21, demean: bool = False) -> List[float]:
    """
    Forward-looking annualized volatility over [t, t + horizon - 1].
    Default (demean=False): zero-mean RMS matching Forward-21d QLIKE convention.
    Last (horizon - 1) indices are padded with the last valid value and excluded
    from the common evaluation window [WARMUP_DAYS, n - 20).
    """
    n = D.n
    sig = [0.22] * n
    last_valid = 0.22
    for t in range(n):
        if t + horizon <= n:
            if not demean:
                sq = 0.0
                for i in range(horizon):
                    r = D.ndx_r[t + i]
                    sq += r * r
                val = math.sqrt((252.0 / horizon) * sq)
            else:
                mu_w = sum(D.ndx_r[t + i] for i in range(horizon)) / horizon
                sq = sum((D.ndx_r[t + i] - mu_w) ** 2 for i in range(horizon))
                val = math.sqrt((252.0 / max(1, horizon - 1)) * sq)
            last_valid = max(0.04, min(2.50, val))
        sig[t] = last_valid
    return sig


def build_rk_targets(
    D: Dataset,
    sig: List[float],
    k: float = KELLY_K,
    mu: float = MU,
    spread: float = SPREAD,
    l_max: float = L_MAX,
) -> List[float]:
    return [
        rk_target(sig[i], D.rf_ann_lag[i], mu=mu, k=k, spread=spread, l_max=l_max)
        for i in range(D.n)
    ]


# ─────────────────────────────────────────────────────────────────────────────
# 2. Canonical 1x/2x/Cash ETF Backtest Engine (with explicit end_idx truncation)
# ─────────────────────────────────────────────────────────────────────────────

def simulate_etf_window(
    D: Dataset,
    raw_targets: List[float],
    start_idx: int,
    end_idx: int,
    cost_bps: float = 5.0,
    control: str = "deadband",  # "deadband" | "monthly" | "exact_state"
    deadband: float = DEADBAND,
    static_beta: Optional[float] = None,
    l_max: float = L_MAX,
    record_series: bool = True,
) -> Dict[str, Any]:
    """
    Canonical 1x/2x/Cash ETF backtest over [start_idx, end_idx).
    Matches phase1_minimal.simulate_etf identically when end_idx == D.n.
    """
    v1, v2, vc = 100.0, 0.0, 0.0
    peak = 100.0
    mdd = 0.0
    trades = 0
    to_sum = 0.0
    sum_ex = 0.0
    sum_ex2 = 0.0
    sum_neg2 = 0.0
    sum_b = 0.0
    eq = [100.0] * D.n if record_series else []
    beta_arr = [0.0] * D.n if record_series else []
    prev_tv = 100.0
    prev_ym = ""
    prev_state: Optional[float] = None

    for i in range(start_idx, end_idx):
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
        elif control == "monthly":
            ym = D.dates[i][:7]
            if ym != prev_ym:
                do_trade = True
                tgt = w_ref
        elif control == "exact_state":
            # Rebalance only when discrete oracle state changes (or monthly drift? No: pure state switch)
            if prev_state is None or abs(w_ref - prev_state) > 1e-9:
                do_trade = True
                tgt = w_ref
        prev_ym = D.dates[i][:7]
        prev_state = w_ref

        if do_trade:
            tgt = max(0.0, min(l_max, tgt))
            t1 = tgt if tgt <= 1.0 else (2.0 - tgt)
            t2 = 0.0 if tgt <= 1.0 else (tgt - 1.0)
            tc = (1.0 - tgt) if tgt <= 1.0 else 0.0
            to_abs = 0.5 * (abs(gross * t1 - v1) + abs(gross * t2 - v2) + abs(gross * tc - vc))
            g2 = gross if i == start_idx else max(0.0, gross - to_abs * (cost_bps / 1e4))
            v1, v2, vc = g2 * t1, g2 * t2, g2 * tc
            if i > start_idx:
                trades += 1
                to_sum += to_abs / gross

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

    days = end_idx - start_idx
    yrs = days / TRADING_DAYS_PER_YEAR
    cagr = math.pow(prev_tv / 100.0, 1.0 / yrs) - 1.0
    m = sum_ex / days
    var_ex = max(1e-12, sum_ex2 / days - m * m)
    ann_vol = math.sqrt(var_ex) * SQRT_252
    sharpe = (m / math.sqrt(var_ex)) * SQRT_252
    down_sd = math.sqrt(max(1e-12, sum_neg2 / days))
    sortino = (m / down_sd) * SQRT_252
    calmar = cagr / abs(mdd) if abs(mdd) > 1e-9 else 0.0

    return {
        "cagr": cagr,
        "ann_vol": ann_vol,
        "sharpe": sharpe,
        "sortino": sortino,
        "mdd": mdd,
        "calmar": calmar,
        "avg_beta": sum_b / days,
        "trades": trades,
        "trades_per_yr": trades / yrs,
        "turnover": to_sum / yrs,
        "eq": eq,
        "beta_arr": beta_arr,
    }


def crisis_mdds_window(D: Dataset, eq: List[float], end_idx: int) -> Dict[str, float]:
    out: Dict[str, float] = {}
    for name, sd, ed in CRISES:
        si = next((i for i in range(end_idx) if D.dates[i] >= sd), None)
        if si is None:
            continue
        ei = si
        for i in range(si, end_idx):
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


def solve_o1_same_beta_k(
    D: Dataset,
    sig_fwd: List[float],
    target_avg_beta: float,
    start_idx: int,
    end_idx: int,
    cost_bps: float = 5.0,
) -> float:
    """Binary search scalar k so O1-SB average effective Beta matches C1."""
    lo, hi = 0.10, 1.20
    for _ in range(30):
        mid = 0.5 * (lo + hi)
        tgts = build_rk_targets(D, sig_fwd, k=mid)
        res = simulate_etf_window(
            D, tgts, start_idx, end_idx, cost_bps=cost_bps, control="deadband", record_series=False
        )
        if res["avg_beta"] < target_avg_beta:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


# ─────────────────────────────────────────────────────────────────────────────
# 3. Penalized Swing DP Oracle (O2)
# ─────────────────────────────────────────────────────────────────────────────

def solve_swing_dp(
    D: Dataset,
    start_idx: int,
    end_idx: int,
    c_trade: float,
    c_extra: float,
    l_max: float = L_MAX,
) -> Tuple[List[float], int, List[str]]:
    """
    2-state DP over [start_idx, end_idx):
      s = 0 -> Cash (w=0.0), daily return = rf_d[i]
      s = 1 -> Levered 1.6x (40% 1x + 60% 2x ETF), daily return = 0.40*r1 + 0.60*r2
    Matches canonical 1x/2x/Cash ETF engine return & financing parity.
    Switching penalty uses c_pen = c_trade + c_extra (applied to |w(1)-w(0)| = L_max).
    Actual performance is replayed later using ONLY real c_trade.
    """
    n_win = end_idx - start_idx
    w1_1x = 2.0 - l_max  # 0.40
    w1_2x = l_max - 1.0  # 0.60
    pen = l_max * (c_trade + c_extra)

    g0 = [0.0] * n_win
    g1 = [0.0] * n_win
    floor_events: List[str] = []

    for k in range(n_win):
        i = start_idx + k
        r0 = D.rf_d[i]
        r1 = w1_1x * D.ndx_r[i] + w1_2x * D.ndx_2l_r[i]
        if 1.0 + r1 <= 1e-6:
            floor_events.append(f"{D.dates[i]} (r1={r1:.4f})")
            r1 = -1.0 + 1e-6
        g0[k] = math.log(1.0 + r0)
        g1[k] = math.log(1.0 + r1)

    # DP forward pass: V[k][s] and backpointer bp[k][s]
    bp0 = [0] * n_win
    bp1 = [1] * n_win
    v0 = g0[0]
    v1 = g1[0]

    for k in range(1, n_win):
        # To s = 0
        stay0 = v0 + g0[k]
        sw10 = v1 + g0[k] - pen
        if stay0 >= sw10:
            nv0 = stay0
            bp0[k] = 0
        else:
            nv0 = sw10
            bp0[k] = 1

        # To s = 1
        stay1 = v1 + g1[k]
        sw01 = v0 + g1[k] - pen
        if stay1 >= sw01:
            nv1 = stay1
            bp1[k] = 1
        else:
            nv1 = sw01
            bp1[k] = 0

        v0, v1 = nv0, nv1

    # Backtrack optimal state sequence
    states = [0] * n_win
    states[-1] = 1 if v1 >= v0 else 0
    for k in range(n_win - 1, 0, -1):
        states[k - 1] = bp1[k] if states[k] == 1 else bp0[k]

    switches = sum(1 for k in range(1, n_win) if states[k] != states[k - 1])
    targets = [0.0] * D.n
    for k in range(n_win):
        targets[start_idx + k] = l_max if states[k] == 1 else 0.0

    return targets, switches, floor_events


def calibrate_o2_turnover(
    D: Dataset,
    start_idx: int,
    end_idx: int,
    target_to: float,
    cost_bps: float = 5.0,
) -> Tuple[float, List[float], Dict[str, Any], int, List[str]]:
    """Binary search c_extra >= 0 so replayed annual turnover matches target_to."""
    c_trade = cost_bps / 1e4
    lo, hi = 0.0, 0.50
    best: Optional[Tuple[float, List[float], Dict[str, Any], int, List[str]]] = None
    best_diff = 1e9

    for _ in range(36):
        mid = 0.5 * (lo + hi)
        tgts, sw, fe = solve_swing_dp(D, start_idx, end_idx, c_trade=c_trade, c_extra=mid)
        res = simulate_etf_window(
            D, tgts, start_idx, end_idx, cost_bps=cost_bps, control="exact_state", record_series=True
        )
        diff = abs(res["turnover"] - target_to)
        if diff < best_diff:
            best_diff = diff
            best = (mid, tgts, res, sw, fe)
        if res["turnover"] > target_to:
            lo = mid
        else:
            hi = mid

    assert best is not None
    return best


# ─────────────────────────────────────────────────────────────────────────────
# 4. Main Diagnostic Runner & Formatted Report
# ─────────────────────────────────────────────────────────────────────────────

def fmt_row(
    name: str,
    res5: Dict[str, Any],
    res20: Dict[str, Any],
    sb_ex_sh5: float,
    cmdd: Dict[str, float],
) -> str:
    return (
        f"| {name:<24} | {res5['cagr']*100:6.2f}% / {res20['cagr']*100:5.2f}% "
        f"| {res5['ann_vol']*100:5.1f}% "
        f"| {res5['sharpe']:.3f} / {res20['sharpe']:.3f} "
        f"| {res5['sortino']:.3f} "
        f"| {res5['mdd']*100:6.1f}% "
        f"| {res5['calmar']:.3f} "
        f"| {res5['avg_beta']:5.2f}x "
        f"| {res5['turnover']*100:5.1f}% ({res5['trades_per_yr']:4.1f}) "
        f"| {sb_ex_sh5:+6.3f} "
        f"| {cmdd.get('1987', 0)*100:5.1f}% "
        f"| {cmdd.get('2000-2002', 0)*100:5.1f}% "
        f"| {cmdd.get('2008', 0)*100:5.1f}% "
        f"| {cmdd.get('2020', 0)*100:5.1f}% "
        f"| {cmdd.get('2022', 0)*100:5.1f}% |"
    )


def main() -> None:
    D = load_dataset()
    start_idx = WARMUP_DAYS
    end_idx = D.n - 20  # Synchronized truncation for 21d forward window [t, t+20]
    days = end_idx - start_idx
    yrs = days / TRADING_DAYS_PER_YEAR

    print("=" * 120)
    print("ORACLE BOUNDS DIAGNOSTIC (Diagnostic Oracle — Non-Tradable / Not Counted in Search Trials M)")
    print(f"Window: {D.dates[start_idx]} ~ {D.dates[end_idx - 1]} ({days} trading days, {yrs:.2f}y; truncated last 20d)")
    print(f"Engine: Canonical 1x/2x/Cash ETF (0.95% 2x ER, s=0.75%, L_max=1.60x, R_10={R_10:.8f}, BIAS_10={BIAS_10:.7f})")
    print("=" * 120)

    # 1. Baselines: C1 (KF-Smooth↑), C2 (Lo Dual-HV 20%/1.2x), S2a (Rate-Kelly Dual-HV)
    kf_sig = compute_kf_custom(D, mode="standard")["sig"]
    c1_tgts = build_rk_targets(D, kf_sig, k=KELLY_K)
    c1_5 = simulate_etf_window(D, c1_tgts, start_idx, end_idx, cost_bps=5.0, control="deadband")
    c1_20 = simulate_etf_window(D, c1_tgts, start_idx, end_idx, cost_bps=20.0, control="deadband")

    s2a_tgts = build_rk_targets(D, D.sigma_dual_lag, k=KELLY_K)
    s2a_5 = simulate_etf_window(D, s2a_tgts, start_idx, end_idx, cost_bps=5.0, control="deadband")
    s2a_20 = simulate_etf_window(D, s2a_tgts, start_idx, end_idx, cost_bps=20.0, control="deadband")

    c2_tgts = [lo_target(D.sigma_dual_lag[i]) for i in range(D.n)]
    c2_5 = simulate_etf_window(D, c2_tgts, start_idx, end_idx, cost_bps=5.0, control="deadband")
    c2_20 = simulate_etf_window(D, c2_tgts, start_idx, end_idx, cost_bps=20.0, control="deadband")

    b1_5 = simulate_etf_window(D, c1_tgts, start_idx, end_idx, cost_bps=5.0, control="monthly", static_beta=c1_5["avg_beta"])
    b1_20 = simulate_etf_window(D, c1_tgts, start_idx, end_idx, cost_bps=20.0, control="monthly", static_beta=c1_5["avg_beta"])

    # Helper for Same-Beta Excess Sharpe vs static monthly portfolio at strategy's own Avg Beta
    def sb_excess_sharpe(res5: Dict[str, Any]) -> float:
        ref = simulate_etf_window(
            D, c1_tgts, start_idx, end_idx, cost_bps=5.0, control="monthly",
            static_beta=res5["avg_beta"], record_series=False
        )
        return res5["sharpe"] - ref["sharpe"]

    # 2. Ceiling A: O1 (Forward-21d RMS, O1-SB, O1-demean, plus O1-fwd5 diagnostic)
    sig_fwd21 = compute_fwd_vol(D, horizon=21, demean=False)
    o1_tgts = build_rk_targets(D, sig_fwd21, k=KELLY_K)
    o1_5 = simulate_etf_window(D, o1_tgts, start_idx, end_idx, cost_bps=5.0, control="deadband")
    o1_20 = simulate_etf_window(D, o1_tgts, start_idx, end_idx, cost_bps=20.0, control="deadband")

    k_o1_sb = solve_o1_same_beta_k(D, sig_fwd21, c1_5["avg_beta"], start_idx, end_idx, cost_bps=5.0)
    o1_sb_tgts = build_rk_targets(D, sig_fwd21, k=k_o1_sb)
    o1_sb_5 = simulate_etf_window(D, o1_sb_tgts, start_idx, end_idx, cost_bps=5.0, control="deadband")
    o1_sb_20 = simulate_etf_window(D, o1_sb_tgts, start_idx, end_idx, cost_bps=20.0, control="deadband")

    sig_fwd21_dm = compute_fwd_vol(D, horizon=21, demean=True)
    o1_dm_tgts = build_rk_targets(D, sig_fwd21_dm, k=KELLY_K)
    o1_dm_5 = simulate_etf_window(D, o1_dm_tgts, start_idx, end_idx, cost_bps=5.0, control="deadband")
    o1_dm_20 = simulate_etf_window(D, o1_dm_tgts, start_idx, end_idx, cost_bps=20.0, control="deadband")

    # 5-day forward vol diagnostic (isolates shorter-horizon vol vs 21-day crash pre-warning)
    sig_fwd5 = compute_fwd_vol(D, horizon=5, demean=False)
    k_o1_5d_sb = solve_o1_same_beta_k(D, sig_fwd5, c1_5["avg_beta"], start_idx, end_idx, cost_bps=5.0)
    o1_5d_sb_tgts = build_rk_targets(D, sig_fwd5, k=k_o1_5d_sb)
    o1_5d_sb_5 = simulate_etf_window(D, o1_5d_sb_tgts, start_idx, end_idx, cost_bps=5.0, control="deadband")
    o1_5d_sb_20 = simulate_etf_window(D, o1_5d_sb_tgts, start_idx, end_idx, cost_bps=20.0, control="deadband")

    # 3. Ceiling B: O2 (Penalized Swing DP Oracle)
    c_ex_to, o2_to_tgts, o2_to_5, sw_to, fe_to = calibrate_o2_turnover(
        D, start_idx, end_idx, target_to=c1_5["turnover"], cost_bps=5.0
    )
    o2_to_20 = simulate_etf_window(D, o2_to_tgts, start_idx, end_idx, cost_bps=20.0, control="exact_state")

    c_ex_cr, o2_cr_tgts, o2_cr_5, sw_cr, fe_cr = calibrate_o2_turnover(
        D, start_idx, end_idx, target_to=0.45, cost_bps=5.0  # <= 50%/yr (~15-18 switches over 40y)
    )
    o2_cr_20 = simulate_etf_window(D, o2_cr_tgts, start_idx, end_idx, cost_bps=20.0, control="exact_state")

    # Print Main Table
    header = (
        "| Strategy                 | CAGR (5bp / 20bp) | AnnVol | Sharpe (5 / 20) | Sortino "
        "|   MDD   | Calmar | Avg β  | TO% (tr/yr)  | SB-ExSh |  1987  | 00-02  |  2008  |  2020  |  2022  |"
    )
    sep = (
        "|:-------------------------|:-----------------:|:------:|:---------------:|:-------:"
        "|:-------:|:------:|:------:|:------------:|:-------:|:------:|:------:|:------:|:------:|:------:|"
    )
    print("\n" + header)
    print(sep)

    rows = [
        ("C1 RK KF-Smooth (1.0x)", c1_5, c1_20),
        ("S2a RK Dual-HV", s2a_5, s2a_20),
        ("C2 Lo Dual 20%/1.2x", c2_5, c2_20),
        (f"B1 Static Monthly ({c1_5['avg_beta']:.2f}x)", b1_5, b1_20),
        ("O1 Fwd21 RMS (k=0.50)", o1_5, o1_20),
        (f"O1-SB Fwd21 (k={k_o1_sb:.3f})", o1_sb_5, o1_sb_20),
        ("O1-Demean Fwd21 (k=0.50)", o1_dm_5, o1_dm_20),
        (f"O1-SB Fwd5  (k={k_o1_5d_sb:.3f})", o1_5d_sb_5, o1_5d_sb_20),
        (f"O2-TO Swing DP ({sw_to} sw)", o2_to_5, o2_to_20),
        (f"O2-Crisis DP ({sw_cr} sw)", o2_cr_5, o2_cr_20),
    ]

    for label, r5, r20 in rows:
        cm = crisis_mdds_window(D, r5["eq"], end_idx)
        ex_sh = sb_excess_sharpe(r5)
        print(fmt_row(label, r5, r20, ex_sh, cm))

    # Attribution Deltas
    print("\n--- Attribution Diagnostics (5 bps / 20 bps) ---")
    print(
        f"Δ_obs (O1-SB - C1, Same-Beta {c1_5['avg_beta']:.2f}x): "
        f"CAGR {(o1_sb_5['cagr']-c1_5['cagr'])*100:+.2f}pp / {(o1_sb_20['cagr']-c1_20['cagr'])*100:+.2f}pp | "
        f"Sharpe {o1_sb_5['sharpe']-c1_5['sharpe']:+.3f} / {o1_sb_20['sharpe']-c1_20['sharpe']:+.3f} | "
        f"MDD {(o1_sb_5['mdd']-c1_5['mdd'])*100:+.1f}pp | "
        f"TO {(o1_sb_5['turnover']-c1_5['turnover'])*100:+.1f}pp"
    )
    print(
        f"Δ_obs (O1-SB-Fwd5 - C1, Same-Beta):   "
        f"CAGR {(o1_5d_sb_5['cagr']-c1_5['cagr'])*100:+.2f}pp / {(o1_5d_sb_20['cagr']-c1_20['cagr'])*100:+.2f}pp | "
        f"Sharpe {o1_5d_sb_5['sharpe']-c1_5['sharpe']:+.3f} / {o1_5d_sb_20['sharpe']-c1_20['sharpe']:+.3f} | "
        f"MDD {(o1_5d_sb_5['mdd']-c1_5['mdd'])*100:+.1f}pp | "
        f"TO {(o1_5d_sb_5['turnover']-c1_5['turnover'])*100:+.1f}pp"
    )
    print(
        f"Δ_dir (O2-Crisis - O1-SB):            "
        f"CAGR {(o2_cr_5['cagr']-o1_sb_5['cagr'])*100:+.2f}pp | "
        f"Sharpe {o2_cr_5['sharpe']-o1_sb_5['sharpe']:+.3f} | "
        f"MDD {(o2_cr_5['mdd']-o1_sb_5['mdd'])*100:+.1f}pp | "
        f"Avg β {o2_cr_5['avg_beta']:.2f}x vs {o1_sb_5['avg_beta']:.2f}x"
    )
    print(
        f"Δ_dir (O2-TO - O1-SB):                "
        f"CAGR {(o2_to_5['cagr']-o1_sb_5['cagr'])*100:+.2f}pp | "
        f"Sharpe {o2_to_5['sharpe']-o1_sb_5['sharpe']:+.3f} | "
        f"MDD {(o2_to_5['mdd']-o1_sb_5['mdd'])*100:+.1f}pp | "
        f"Avg β {o2_to_5['avg_beta']:.2f}x vs {o1_sb_5['avg_beta']:.2f}x"
    )
    print(
        f"Δ_cost (O1-SB 5bp -> 20bp):           "
        f"CAGR {(o1_sb_20['cagr']-o1_sb_5['cagr'])*100:+.2f}pp | "
        f"Sharpe {o1_sb_20['sharpe']-o1_sb_5['sharpe']:+.3f}"
    )
    print(f"O2-TO calibration:     c_extra={c_ex_to*1e4:.1f} bps, switches={sw_to}, TO={o2_to_5['turnover']*100:.1f}% (target {c1_5['turnover']*100:.1f}%)")
    print(f"O2-Crisis calibration: c_extra={c_ex_cr*1e4:.1f} bps, switches={sw_cr}, TO={o2_cr_5['turnover']*100:.1f}% (target <=50.0%)")
    if fe_to or fe_cr:
        print(f"Floor guard triggered in O2: {set(fe_to + fe_cr)}")
    else:
        print("Floor guard triggered in O2: None (0 days with 1 + r1 <= 0)")

    # Print O2-Crisis switch dates for qualitative inspection
    print("\n--- O2-Crisis Regime Switch Dates ---")
    prev_w = o2_cr_tgts[start_idx]
    print(f"  Start {D.dates[start_idx]}: w={prev_w:.2f}x")
    for i in range(start_idx + 1, end_idx):
        if abs(o2_cr_tgts[i] - prev_w) > 1e-9:
            action = "IN  (1.60x)" if o2_cr_tgts[i] > prev_w else "OUT (0.00x)"
            print(f"  {D.dates[i]}: {action}")
            prev_w = o2_cr_tgts[i]


if __name__ == "__main__":
    main()
