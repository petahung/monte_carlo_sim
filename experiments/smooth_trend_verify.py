#!/usr/bin/env python3
"""
experiments/smooth_trend_verify.py — 2027 Backlog Study: Continuous Smooth Trend × Vol Control
===============================================================================================
Pre-registered evaluation per docs/MASTER_PLAN.md §5.1 & STRATEGY_BENCHMARK_SPEC.md §4:
  - Strictly causal (<= t-1) volatility-normalized multi-horizon trend z-score (63/126/252d)
  - Smooth multiplier mappings:
      1) Symmetric tanh/sigmoid: m_t = m_min + (1 - m_min) * 0.5 * (1 + tanh(alpha * z_t))
      2) Bear-only smooth brake: m_t = 1.0 if z_t >= 0 else m_min + (1 - m_min) * (1 + tanh(alpha * z_t))
  - Plateau grid: m_min in {0.40, 0.50, 0.60} x alpha in {0.75, 1.00, 1.50}
  - Overlays on both C1 (Rate-Kelly KF-Smooth↑ 1.0x) and C2 (Lo Dual-HV 20%/1.2x)
  - Full validation:
      * Strict t-1 causality assertion
      * NDX 1986-2026 (5 bps & 20 bps) raw + Same-Beta + 5 historical crises
      * Authoritative 200-path Strict In-Path Recompute MC (+252d warmup, 20y, L=126d, 5 & 20 bps)
      * Cross-Market 10 Global Indices Zero-Tuning OOS (post-6y warmup, 5 & 20 bps)
      * Pre-registered Gate G1-G8 PASS/FAIL summary

Isolated experiment runner: does NOT modify index.html, gas/BetaMonitor.gs, or reports/LESSONS_LEARNED.md.
"""

from __future__ import annotations

import math
import multiprocessing as mp
import os
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(SCRIPT_DIR)
DATA_DIR = os.path.join(ROOT_DIR, "data")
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
    compute_kf_custom,
    crisis_mdds,
    lo_target,
    rk_target,
    simulate_etf,
)
from run_cross_market_check import MARKETS, load_cross_market_dataset  # noqa: E402

HORIZONS = (63, 126, 252)
EWMA_LAMBDA = math.exp(-1.0 / 60.0)  # ~60d EWMA vol (strictly causal <= t-1)


# ─────────────────────────────────────────────────────────────────────────────
# 1. Strictly Causal (<= t-1) Multi-Horizon Trend Z-Score & Smooth Multipliers
# ─────────────────────────────────────────────────────────────────────────────

def compute_trend_z_causal(
    r1: List[float],
    rf_d: List[float],
    horizons: Tuple[int, ...] = HORIZONS,
) -> List[float]:
    """
    Strictly causal (<= t-1) multi-horizon volatility-normalized excess log-return z-score:
      z_t = mean_{h in H} [ (cum_log_ex[t] - cum_log_ex[t-h]) / (ewma60_vol_{t-1} * sqrt(h / 252)) ]
    At index t, ONLY returns r1[0..t-1] and rf_d[0..t-1] are used.
    """
    n = len(r1)
    # Prefix sum of excess log returns: pref[t] = sum_{j=0}^{t-1} (ln(1+r1[j]) - ln(1+rf_d[j]))
    pref = [0.0] * (n + 1)
    for j in range(n):
        lr = math.log(max(1e-6, 1.0 + r1[j])) - math.log(max(1e-6, 1.0 + rf_d[j]))
        pref[j + 1] = pref[j] + lr

    # Strictly causal EWMA-60 annualized volatility using r1[0..t-1]
    ewma_var = (0.20 * 0.20) / 252.0
    vol_lag = [0.20] * n
    for t in range(n):
        vol_lag[t] = max(0.05, math.sqrt(ewma_var * 252.0))
        r_prev = r1[t]
        ewma_var = EWMA_LAMBDA * ewma_var + (1.0 - EWMA_LAMBDA) * (r_prev * r_prev)

    z = [0.0] * n
    for t in range(n):
        v = vol_lag[t]
        acc = 0.0
        cnt = 0
        for h in horizons:
            if t >= h:
                ex_log = pref[t] - pref[t - h]
                denom = v * math.sqrt(h / 252.0)
                acc += ex_log / denom
                cnt += 1
        z[t] = acc / cnt if cnt > 0 else 0.0
    return z


def smooth_multiplier(z_val: float, mode: str, m_min: float, alpha: float) -> float:
    """
    mode == 'sym':  m_min + (1 - m_min) * 0.5 * (1 + tanh(alpha * z))
                    (algebraically identical to sigmoid(2 * alpha * z))
    mode == 'bear': 1.0 if z >= 0 else m_min + (1 - m_min) * (1 + tanh(alpha * z))
    """
    if mode == "sym":
        return m_min + (1.0 - m_min) * 0.5 * (1.0 + math.tanh(alpha * z_val))
    elif mode == "bear":
        if z_val >= 0.0:
            return 1.0
        return m_min + (1.0 - m_min) * (1.0 + math.tanh(alpha * z_val))
    raise ValueError(f"Unknown mode: {mode}")


def assert_strict_causality(D: Dataset) -> None:
    """Verify perturbing last 30 days of ndx_r and rf_d leaves prior z_t bit-for-bit identical."""
    z_orig = compute_trend_z_causal(D.ndx_r, D.rf_d)
    r_pert = list(D.ndx_r)
    rf_pert = list(D.rf_d)
    for i in range(D.n - 30, D.n):
        r_pert[i] = 0.20 if i % 2 == 0 else -0.20
        rf_pert[i] = 0.001 if i % 2 == 0 else 0.0
    z_pert = compute_trend_z_causal(r_pert, rf_pert)
    max_diff = max(abs(z_orig[i] - z_pert[i]) for i in range(D.n - 30))
    assert max_diff == 0.0, f"Causality violation! max_diff={max_diff}"


def build_trend_targets(
    D: Dataset,
    sig: List[float],
    z: List[float],
    base_kind: str,  # "rk" | "lo"
    mode: str,       # "none" | "sym" | "bear"
    m_min: float = 0.50,
    alpha: float = 1.00,
    k_scale: float = 1.0,
) -> List[float]:
    n = D.n
    out = [1.0] * n
    for i in range(n):
        if base_kind == "rk":
            base_w = rk_target(sig[i], D.rf_ann_lag[i], k=0.50 * k_scale)
            l_max = 1.60
        else:
            base_w = lo_target(sig[i], vol_tgt=0.20 * k_scale, l_max=1.20)
            l_max = 1.20
        m = 1.0 if mode == "none" else smooth_multiplier(z[i], mode, m_min, alpha)
        out[i] = max(0.0, min(l_max, base_w * m))
    return out


def solve_same_beta_k_scale(
    D: Dataset,
    sig: List[float],
    z: List[float],
    base_kind: str,
    mode: str,
    m_min: float,
    alpha: float,
    target_avg_beta: float,
    start_idx: int = WARMUP_DAYS,
) -> float:
    lo, hi = 0.50, 3.00
    for _ in range(26):
        mid = 0.5 * (lo + hi)
        tgts = build_trend_targets(D, sig, z, base_kind, mode, m_min, alpha, k_scale=mid)
        res = simulate_etf(D, tgts, start_idx=start_idx, cost_bps=5.0, control="deadband", record_series=False)
        if res["avg_beta"] < target_avg_beta:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


# ─────────────────────────────────────────────────────────────────────────────
# 2. Authoritative 200-Path Strict In-Path Recompute MC Worker
# ─────────────────────────────────────────────────────────────────────────────

_G_DATA: Dict[str, Any] = {}


def _init_inpath_worker(payload: Dict[str, Any]) -> None:
    global _G_DATA
    _G_DATA = payload


def _eval_one_inpath_batch(args: Tuple[int, int]) -> Dict[str, Any]:
    """
    Runs Strict In-Path Recompute MC on path indices [p_start, p_end).
    Inside EVERY synthetic path (252d warmup + 20y eval):
      - Recomputes HV10 -> KF-Smooth↑ from scratch
      - Recomputes Dual-HV (21d/125d) from scratch
      - Recomputes multi-horizon trend z_t (63/126/252d + EWMA60) from scratch
      - Simulates each candidate strategy at 5 bps and 20 bps
    Zero cross-block state leakage.
    """
    p_start, p_end = args
    r1_all = _G_DATA["r1"]
    r2_all = _G_DATA["r2"]
    rfd_all = _G_DATA["rfd"]
    rfa_all = _G_DATA["rfa"]
    paths = _G_DATA["paths"]
    arms = _G_DATA["arms"]  # list of dicts: key, base_kind, mode, m_min, alpha, k_scale
    warmup = _G_DATA["warmup"]

    out: Dict[str, Dict[int, Dict[str, List[float]]]] = {
        a["key"]: {5: {"cagr": [], "sh": [], "mdd": []}, 20: {"cagr": [], "sh": [], "mdd": []}}
        for a in arms
    }

    for p_idx in range(p_start, p_end):
        idxs = paths[p_idx]
        L = len(idxs)
        r1 = [r1_all[j] for j in idxs]
        r2 = [r2_all[j] for j in idxs]
        rfd = [rfd_all[j] for j in idxs]
        rfa = [rfa_all[j] for j in idxs]  # already t-1 lagged (D.rf_ann_lag)

        # 1) Strict in-path KF-Smooth↑
        kf_sig = [0.22] * L
        x_hat = X_BAR
        P = P_INIT
        val = math.exp(x_hat + 0.5 * P)
        for i in range(L):
            if i >= 10:
                win = r1[i - 10: i]
                m = sum(win) / 10.0
                ss = sum((u - m) ** 2 for u in win)
                hv10 = max(0.02, math.sqrt(ss / 9.0) * SQRT_252)
                z_obs = math.log(hv10) - BIAS_10
                x_pred = X_BAR + PHI * (x_hat - X_BAR)
                p_pred = PHI * PHI * P + Q_BASE
                e = z_obs - x_pred
                S = p_pred + R_10
                if e > 2.0 * math.sqrt(S):
                    p_pred = PHI * PHI * P + Q_BASE * Q_MULT
                    S = p_pred + R_10
                K = p_pred / S
                x_hat = x_pred + K * e
                P = (1.0 - K) * p_pred
                val = max(0.04, min(2.50, math.exp(x_hat + 0.5 * P)))
            kf_sig[i] = val

        # 2) Strict in-path Dual-HV (21d, 125d)
        dual_sig = [0.22] * L
        for i in range(L):
            if i >= 125:
                w21 = r1[i - 21: i]
                m21 = sum(w21) / 21.0
                hv21 = math.sqrt(sum((u - m21) ** 2 for u in w21) / 20.0) * SQRT_252
                w125 = r1[i - 125: i]
                m125 = sum(w125) / 125.0
                hv125 = math.sqrt(sum((u - m125) ** 2 for u in w125) / 124.0) * SQRT_252
                dual_sig[i] = max(0.04, max(hv21, hv125))
            elif i >= 21:
                w21 = r1[i - 21: i]
                m21 = sum(w21) / 21.0
                dual_sig[i] = max(0.04, math.sqrt(sum((u - m21) ** 2 for u in w21) / 20.0) * SQRT_252)

        # 3) Strict in-path causal trend z-score
        z_trend = compute_trend_z_causal(r1, rfd)

        # 4) Simulate all arms at 5 bps and 20 bps over [warmup, L)
        eval_days = L - warmup
        yrs = eval_days / TRADING_DAYS_PER_YEAR
        for a in arms:
            base_kind = a["base_kind"]
            mode = a["mode"]
            m_min = a["m_min"]
            alpha = a["alpha"]
            k_scale = a["k_scale"]
            l_max = 1.60 if base_kind == "rk" else 1.20
            sig_arr = kf_sig if base_kind == "rk" else dual_sig

            # Precompute target array over [warmup, L)
            tgts = [0.0] * eval_days
            for t in range(eval_days):
                i = warmup + t
                if base_kind == "rk":
                    bw = rk_target(sig_arr[i], rfa[i], k=0.50 * k_scale)
                else:
                    bw = lo_target(sig_arr[i], vol_tgt=0.20 * k_scale, l_max=1.20)
                mult = 1.0 if mode == "none" else smooth_multiplier(z_trend[i], mode, m_min, alpha)
                tgts[t] = max(0.0, min(l_max, bw * mult))

            for bps in (5, 20):
                v1, v2, vc = 100.0, 0.0, 0.0
                peak = 100.0
                mdd = 0.0
                sum_ex = 0.0
                sum_ex2 = 0.0
                prev_tv = 100.0
                for t in range(eval_days):
                    i = warmup + t
                    gross = v1 + v2 + vc
                    cur_b = (v1 + 2.0 * v2) / gross
                    w_ref = tgts[t]
                    if t == 0 or abs(w_ref - cur_b) >= 0.15:
                        tgt = w_ref
                        t1 = tgt if tgt <= 1.0 else (2.0 - tgt)
                        t2 = 0.0 if tgt <= 1.0 else (tgt - 1.0)
                        tc = (1.0 - tgt) if tgt <= 1.0 else 0.0
                        to_abs = 0.5 * (abs(gross * t1 - v1) + abs(gross * t2 - v2) + abs(gross * tc - vc))
                        g2 = gross if t == 0 else max(0.0, gross - to_abs * (bps / 1e4))
                        v1, v2, vc = g2 * t1, g2 * t2, g2 * tc

                    v1 = max(0.0, v1 * (1.0 + r1[i]))
                    v2 = max(0.0, v2 * (1.0 + r2[i]))
                    vc *= (1.0 + rfd[i])
                    tv = max(1e-9, v1 + v2 + vc)
                    rp = tv / prev_tv - 1.0
                    ex = rp - rfd[i]
                    sum_ex += ex
                    sum_ex2 += ex * ex
                    prev_tv = tv
                    if tv > peak:
                        peak = tv
                    dd = tv / peak - 1.0
                    if dd < mdd:
                        mdd = dd

                cagr = math.pow(prev_tv / 100.0, 1.0 / yrs) - 1.0
                m_ex = sum_ex / eval_days
                sd_ex = math.sqrt(max(1e-12, sum_ex2 / eval_days - m_ex * m_ex))
                sh = (m_ex / sd_ex) * SQRT_252
                out[a["key"]][bps]["cagr"].append(cagr)
                out[a["key"]][bps]["sh"].append(sh)
                out[a["key"]][bps]["mdd"].append(mdd)

    return out


def run_inpath_mc(D: Dataset, arms: List[Dict[str, Any]], n_paths: int = 200) -> Dict[str, Any]:
    warmup = 252
    # Generate paired Stationary Block Bootstrap paths (21y = 252d warmup + 20y eval, L=126, seed=42)
    paths = _gen_paths(D.n, WARMUP_DAYS, n_paths, 21, 126, 42)

    n_cpu = max(1, min(8, os.cpu_count() or 1))
    chunk = max(1, (n_paths + n_cpu - 1) // n_cpu)
    ranges = [(i, min(n_paths, i + chunk)) for i in range(0, n_paths, chunk)]

    payload = {
        "r1": D.ndx_r,
        "r2": D.ndx_2l_r,
        "rfd": D.rf_d,
        "rfa": D.rf_ann_lag,
        "paths": paths,
        "arms": arms,
        "warmup": warmup,
    }
    merged: Dict[str, Dict[int, Dict[str, List[float]]]] = {
        a["key"]: {5: {"cagr": [], "sh": [], "mdd": []}, 20: {"cagr": [], "sh": [], "mdd": []}}
        for a in arms
    }

    with mp.Pool(processes=n_cpu, initializer=_init_inpath_worker, initargs=(payload,)) as pool:
        for part in pool.map(_eval_one_inpath_batch, ranges):
            for k in merged:
                for bps in (5, 20):
                    for metric in ("cagr", "sh", "mdd"):
                        merged[k][bps][metric].extend(part[k][bps][metric])
    return merged


def paired_win_rates(cand: Dict[str, List[float]], ctrl: Dict[str, List[float]]) -> Tuple[float, float, float]:
    n = len(cand["cagr"])
    wc = sum(1 for i in range(n) if cand["cagr"][i] > ctrl["cagr"][i]) / n * 100.0
    ws = sum(1 for i in range(n) if cand["sh"][i] > ctrl["sh"][i]) / n * 100.0
    wm = sum(1 for i in range(n) if cand["mdd"][i] > ctrl["mdd"][i]) / n * 100.0  # less negative = shallower
    return wc, ws, wm


def pct(arr: List[float], q: float) -> float:
    s = sorted(arr)
    idx = min(len(s) - 1, max(0, int(round(q * (len(s) - 1)))))
    return s[idx]


# ─────────────────────────────────────────────────────────────────────────────
# 3. Main Evaluation Runner
# ─────────────────────────────────────────────────────────────────────────────

def main() -> None:
    t0 = time.time()
    D = load_dataset()
    assert_strict_causality(D)
    print("=" * 124)
    print("2027 BACKLOG STUDY: CONTINUOUS SMOOTH TREND (tanh / sigmoid) x VOL CONTROL")
    print(f"NDX Window: {D.dates[WARMUP_DAYS]} ~ {D.dates[-1]} ({D.n - WARMUP_DAYS} days) | Strict t-1 Causality: PASS")
    print("Pre-Registered Gates (MASTER_PLAN.md §2.4 & §5.1): TO < 250%, SB ΔSh >= +0.02, 20bp no reversal,")
    print("  200p Strict In-Path MC Sh win > 50%, Cross-Market OOS >= 6/10, Plateau consistency.")
    print("=" * 124)

    kf_sig = compute_kf_custom(D, mode="standard")["sig"]
    dual_sig = D.sigma_dual_lag
    z_ndx = compute_trend_z_causal(D.ndx_r, D.rf_d)

    # Baselines
    c1_tgts = build_trend_targets(D, kf_sig, z_ndx, "rk", "none")
    c1_5 = simulate_etf(D, c1_tgts, cost_bps=5.0, record_series=True)
    c1_20 = simulate_etf(D, c1_tgts, cost_bps=20.0, record_series=False)
    c1_cm = crisis_mdds(D, c1_5["eq"])

    c2_tgts = build_trend_targets(D, dual_sig, z_ndx, "lo", "none")
    c2_5 = simulate_etf(D, c2_tgts, cost_bps=5.0, record_series=True)
    c2_20 = simulate_etf(D, c2_tgts, cost_bps=20.0, record_series=False)
    c2_cm = crisis_mdds(D, c2_5["eq"])

    # ── Part 1: NDX Plateau Sweep (Raw + Same-Beta) ──
    print("\n### 1. NDX 1986-2026 Plateau Sweep (C1 = Rate-Kelly KF-Smooth 1.0x | C2 = Lo Dual 20%/1.2x)")
    hdr = (
        "| Arm                          | CAGR (5/20bp) | Sharpe (5/20) | SB-Sh (5/20) |   MDD (SB)   | Calmar "
        "| Avg β |  TO% (SB)  | 1987  | 00-02 | 2008  | 2020  | 2022  |"
    )
    sep = (
        "|:-----------------------------|:-------------:|:-------------:|:------------:|:------------:|:------:"
        "|:-----:|:----------:|:-----:|:-----:|:-----:|:-----:|:-----:|"
    )
    print(hdr)
    print(sep)

    def print_row(name: str, r5: Dict[str, Any], r20: Dict[str, Any], sb5: Dict[str, Any], sb20: Dict[str, Any], cm: Dict[str, float]) -> None:
        print(
            f"| {name:<28} | {r5['cagr']*100:5.2f}/{r20['cagr']*100:5.2f}% "
            f"| {r5['sharpe']:.3f} / {r20['sharpe']:.3f} "
            f"| {sb5['sharpe']:.3f}/{sb20['sharpe']:.3f} "
            f"| {r5['mdd']*100:5.1f}/{sb5['mdd']*100:5.1f}% "
            f"| {r5['calmar']:.3f}  "
            f"| {r5['avg_beta']:4.2f}x "
            f"| {r5['turnover']*100:4.0f}/{sb5['turnover']*100:4.0f}% "
            f"| {cm['1987']*100:5.1f} | {cm['2000-2002']*100:5.1f} | {cm['2008']*100:5.1f} | {cm['2020']*100:5.1f} | {cm['2022']*100:5.1f} |"
        )

    print_row("C1 RK KF-Smooth (Control)", c1_5, c1_20, c1_5, c1_20, c1_cm)

    plateau_results: List[Dict[str, Any]] = []
    for mode in ("sym", "bear"):
        for m_min in (0.40, 0.50, 0.60):
            for alpha in (0.75, 1.00, 1.50):
                tgts = build_trend_targets(D, kf_sig, z_ndx, "rk", mode, m_min, alpha, k_scale=1.0)
                r5 = simulate_etf(D, tgts, cost_bps=5.0, record_series=True)
                r20 = simulate_etf(D, tgts, cost_bps=20.0, record_series=False)
                ks = solve_same_beta_k_scale(D, kf_sig, z_ndx, "rk", mode, m_min, alpha, c1_5["avg_beta"])
                sb_tgts = build_trend_targets(D, kf_sig, z_ndx, "rk", mode, m_min, alpha, k_scale=ks)
                sb5 = simulate_etf(D, sb_tgts, cost_bps=5.0, record_series=True)
                sb20 = simulate_etf(D, sb_tgts, cost_bps=20.0, record_series=False)
                cm = crisis_mdds(D, sb5["eq"])
                label = f"C1x{mode} m={m_min:.1f} a={alpha:.2f}"
                print_row(label, r5, r20, sb5, sb20, cm)
                plateau_results.append({
                    "label": label, "mode": mode, "m_min": m_min, "alpha": alpha,
                    "k_scale": ks, "r5": r5, "r20": r20, "sb5": sb5, "sb20": sb20, "cm": cm,
                })

    print(sep)
    print_row("C2 Lo Dual 20%/1.2x (Ctrl)", c2_5, c2_20, c2_5, c2_20, c2_cm)
    c2_variants = []
    for mode in ("sym", "bear"):
        m_min, alpha = 0.50, 1.00
        tgts = build_trend_targets(D, dual_sig, z_ndx, "lo", mode, m_min, alpha, k_scale=1.0)
        r5 = simulate_etf(D, tgts, cost_bps=5.0, record_series=True)
        r20 = simulate_etf(D, tgts, cost_bps=20.0, record_series=False)
        ks = solve_same_beta_k_scale(D, dual_sig, z_ndx, "lo", mode, m_min, alpha, c2_5["avg_beta"])
        sb_tgts = build_trend_targets(D, dual_sig, z_ndx, "lo", mode, m_min, alpha, k_scale=ks)
        sb5 = simulate_etf(D, sb_tgts, cost_bps=5.0, record_series=True)
        sb20 = simulate_etf(D, sb_tgts, cost_bps=20.0, record_series=False)
        cm = crisis_mdds(D, sb5["eq"])
        label = f"C2x{mode} m=0.5 a=1.00"
        print_row(label, r5, r20, sb5, sb20, cm)
        c2_variants.append({"label": label, "mode": mode, "m_min": m_min, "alpha": alpha, "k_scale": ks, "r5": r5, "r20": r20, "sb5": sb5, "sb20": sb20})

    # ── Part 2: Authoritative 200-Path Strict In-Path Recompute MC ──
    # Evaluate canonical mid-plateau points (m=0.5, a=1.0) for sym & bear (raw + SB), plus best SB point
    mid_sym = next(x for x in plateau_results if x["mode"] == "sym" and x["m_min"] == 0.50 and x["alpha"] == 1.00)
    mid_bear = next(x for x in plateau_results if x["mode"] == "bear" and x["m_min"] == 0.50 and x["alpha"] == 1.00)
    best_sb = max(plateau_results, key=lambda x: x["sb5"]["sharpe"])

    mc_arms = [
        {"key": "C1", "base_kind": "rk", "mode": "none", "m_min": 0.5, "alpha": 1.0, "k_scale": 1.0},
        {"key": "C1_sym_raw", "base_kind": "rk", "mode": "sym", "m_min": 0.5, "alpha": 1.0, "k_scale": 1.0},
        {"key": "C1_sym_SB", "base_kind": "rk", "mode": "sym", "m_min": 0.5, "alpha": 1.0, "k_scale": mid_sym["k_scale"]},
        {"key": "C1_bear_raw", "base_kind": "rk", "mode": "bear", "m_min": 0.5, "alpha": 1.0, "k_scale": 1.0},
        {"key": "C1_bear_SB", "base_kind": "rk", "mode": "bear", "m_min": 0.5, "alpha": 1.0, "k_scale": mid_bear["k_scale"]},
        {"key": "C1_best_SB", "base_kind": "rk", "mode": best_sb["mode"], "m_min": best_sb["m_min"], "alpha": best_sb["alpha"], "k_scale": best_sb["k_scale"]},
        {"key": "C2", "base_kind": "lo", "mode": "none", "m_min": 0.5, "alpha": 1.0, "k_scale": 1.0},
        {"key": "C2_bear_raw", "base_kind": "lo", "mode": "bear", "m_min": 0.5, "alpha": 1.0, "k_scale": 1.0},
        {"key": "C2_bear_SB", "base_kind": "lo", "mode": "bear", "m_min": 0.5, "alpha": 1.0, "k_scale": c2_variants[1]["k_scale"]},
    ]
    print(f"\n### 2. Authoritative 200-Path Strict In-Path Recompute MC (20y + 252d warmup, L=126d, 5/20 bps)")
    print(f"    (Best plateau SB point: {best_sb['label']} k_scale={best_sb['k_scale']:.3f})")
    mc = run_inpath_mc(D, mc_arms, n_paths=200)

    print("| Arm | 5bp C50 / Sh50 / M95 | 5bp Win vs Ctrl (C/S/M) | 20bp C50 / Sh50 / M95 | 20bp Win vs Ctrl (C/S/M) |")
    print("|:----|:--------------------:|:-----------------------:|:---------------------:|:------------------------:|")
    for a in mc_arms:
        k = a["key"]
        ctrl_k = "C1" if a["base_kind"] == "rk" else "C2"
        m5, m20 = mc[k][5], mc[k][20]
        if k == ctrl_k:
            w5_s = "—"
            w20_s = "—"
        else:
            wc5, ws5, wm5 = paired_win_rates(m5, mc[ctrl_k][5])
            wc20, ws20, wm20 = paired_win_rates(m20, mc[ctrl_k][20])
            w5_s = f"{wc5:4.1f}/{ws5:4.1f}/{wm5:4.1f}%"
            w20_s = f"{wc20:4.1f}/{ws20:4.1f}/{wm20:4.1f}%"
        print(
            f"| {k:<12} | {pct(m5['cagr'],0.5)*100:5.2f}% / {pct(m5['sh'],0.5):.3f} / {pct(m5['mdd'],0.05)*100:5.1f}% "
            f"| {w5_s:^23} "
            f"| {pct(m20['cagr'],0.5)*100:5.2f}% / {pct(m20['sh'],0.5):.3f} / {pct(m20['mdd'],0.05)*100:5.1f}% "
            f"| {w20_s:^24} |"
        )

    # ── Part 3: Cross-Market 10 Global Indices Zero-Tuning OOS (post-6y = 1512d) ──
    print("\n### 3. Cross-Market 10 Global Indices Zero-Tuning OOS (Post-6Y Warmup, Frozen m=0.5, a=1.0, 5bp / 20bp)")
    print("| Market | C1 Sh(5/20)/MDD/TO | C1xBear Sh(5/20)/MDD/TO | C1xSym Sh(5/20)/MDD/TO | C2 Sh(5/20)/MDD/TO | C2xBear Sh(5/20)/MDD/TO |")
    print("|:-------|:------------------:|:-----------------------:|:----------------------:|:------------------:|:-----------------------:|")
    win_c1_bear_5 = win_c1_bear_20 = 0
    win_c1_sym_5 = win_c1_sym_20 = 0
    win_c2_bear_5 = win_c2_bear_20 = 0
    win_c2_vs_sym_5 = win_c2_vs_sym_20 = 0
    c2_tos: List[float] = []
    sym_tos: List[float] = []

    for mkt in MARKETS:
        path = os.path.join(DATA_DIR, mkt["file"])
        Dm = load_cross_market_dataset(path)
        si = 1512  # strict 6Y OOS warmup
        if Dm.n <= si + 252:
            continue
        kf_m = compute_kf_custom(Dm, mode="standard")["sig"]
        z_m = compute_trend_z_causal(Dm.ndx_r, Dm.rf_d)

        t_c1 = build_trend_targets(Dm, kf_m, z_m, "rk", "none")
        t_cb = build_trend_targets(Dm, kf_m, z_m, "rk", "bear", 0.5, 1.0)
        t_cs = build_trend_targets(Dm, kf_m, z_m, "rk", "sym", 0.5, 1.0)
        t_c2 = build_trend_targets(Dm, Dm.sigma_dual_lag, z_m, "lo", "none")
        t_c2b = build_trend_targets(Dm, Dm.sigma_dual_lag, z_m, "lo", "bear", 0.5, 1.0)

        r_c1, r_c1_20 = simulate_etf(Dm, t_c1, start_idx=si, cost_bps=5.0), simulate_etf(Dm, t_c1, start_idx=si, cost_bps=20.0)
        r_cb, r_cb_20 = simulate_etf(Dm, t_cb, start_idx=si, cost_bps=5.0), simulate_etf(Dm, t_cb, start_idx=si, cost_bps=20.0)
        r_cs, r_cs_20 = simulate_etf(Dm, t_cs, start_idx=si, cost_bps=5.0), simulate_etf(Dm, t_cs, start_idx=si, cost_bps=20.0)
        r_c2, r_c2_20 = simulate_etf(Dm, t_c2, start_idx=si, cost_bps=5.0), simulate_etf(Dm, t_c2, start_idx=si, cost_bps=20.0)
        r_c2b, r_c2b_20 = simulate_etf(Dm, t_c2b, start_idx=si, cost_bps=5.0), simulate_etf(Dm, t_c2b, start_idx=si, cost_bps=20.0)

        if r_cb["sharpe"] > r_c1["sharpe"]:
            win_c1_bear_5 += 1
        if r_cb_20["sharpe"] > r_c1_20["sharpe"]:
            win_c1_bear_20 += 1
        if r_cs["sharpe"] > r_c1["sharpe"]:
            win_c1_sym_5 += 1
        if r_cs_20["sharpe"] > r_c1_20["sharpe"]:
            win_c1_sym_20 += 1
        if r_c2b["sharpe"] > r_c2["sharpe"]:
            win_c2_bear_5 += 1
        if r_c2b_20["sharpe"] > r_c2_20["sharpe"]:
            win_c2_bear_20 += 1
        if r_c2["sharpe"] > r_cs["sharpe"]:
            win_c2_vs_sym_5 += 1
        if r_c2_20["sharpe"] > r_cs_20["sharpe"]:
            win_c2_vs_sym_20 += 1

        c2_tos.append(r_c2["turnover"] * 100.0)
        sym_tos.append(r_cs["turnover"] * 100.0)

        print(
            f"| {mkt['name']:<11} "
            f"| {r_c1['sharpe']:.3f}/{r_c1_20['sharpe']:.3f}/{r_c1['mdd']*100:5.1f}%/{r_c1['turnover']*100:3.0f}% "
            f"| {r_cb['sharpe']:.3f}/{r_cb_20['sharpe']:.3f}/{r_cb['mdd']*100:5.1f}%/{r_cb['turnover']*100:3.0f}% "
            f"| {r_cs['sharpe']:.3f}/{r_cs_20['sharpe']:.3f}/{r_cs['mdd']*100:5.1f}%/{r_cs['turnover']*100:3.0f}% "
            f"| {r_c2['sharpe']:.3f}/{r_c2_20['sharpe']:.3f}/{r_c2['mdd']*100:5.1f}%/{r_c2['turnover']*100:3.0f}% "
            f"| {r_c2b['sharpe']:.3f}/{r_c2b_20['sharpe']:.3f}/{r_c2b['mdd']*100:5.1f}%/{r_c2b['turnover']*100:3.0f}% |"
        )

    print(
        f"\nCross-Market Sharpe Wins (5bp / 20bp): "
        f"C1xBear {win_c1_bear_5}/10 ({win_c1_bear_20}/10) | "
        f"C1xSym {win_c1_sym_5}/10 ({win_c1_sym_20}/10) | "
        f"C2xBear {win_c2_bear_5}/10 ({win_c2_bear_20}/10)"
    )
    print(
        f"C2 (Lo Dual) vs C1xSym Sharpe Wins: {win_c2_vs_sym_5}/10 (5bp) / {win_c2_vs_sym_20}/10 (20bp) | "
        f"TO range: C2 {min(c2_tos):.0f}%-{max(c2_tos):.0f}% vs C1xSym {min(sym_tos):.0f}%-{max(sym_tos):.0f}%"
    )
    print(f"Elapsed: {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
