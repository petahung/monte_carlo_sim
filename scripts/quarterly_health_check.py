#!/usr/bin/env python3
"""
scripts/quarterly_health_check.py — Quarterly Strategy Assumption Health Check
===============================================================================
Zero-dependency pure-Python diagnostic aligned with STRATEGY_BENCHMARK_SPEC.md
and reports/LESSONS_LEARNED.md §3.2 (Economic Invalidation Conditions).

Monitors three core SSOT pillars on rolling 5Y (1,260d), 10Y (2,520d), and
Full-Sample (post-252d warmup) windows of data/ndx_leveraged.csv using strictly
causal (<= t-1) signals identical to live production (exact R_10=0.06218128,
KF-Smooth↑ 1.0x, Dual-HV max(21d,125d), deadband=15%, 5/20 bps):

  Pillar 1 — Estimator Forecast Quality:
    Forward-21d QLIKE (↓) for KF-Smooth↑ and Dual-HV (immune to R² range restriction).

  Pillar 2 — High-Vol Risk-Adjusted Deterioration (Moreira-Muir Effect):
    Next-day excess return Sharpe in Low/Normal-Vol (sig_kf <= P75) minus
    High-Vol (sig_kf > P75). Positive spread confirms de-leveraging in high vol
    still carries economic edge.

  Pillar 3 — Live Strategy Attribution vs. Same-Beta Static Control:
    Rolling S2b (Rate-Kelly KF-Smooth↑ 1.0x) and S2a (Rate-Kelly Dual-HV) vs.
    Static Same-Beta control (constant target beta = window Avg Beta of S2b,
    same deadband=15% and 5/20 bps cost). Reports ΔSharpe and ΔMDD (pp).

  Reference Clustering Diagnostics (lightweight baseline context):
    ACF |r| lag-5 and non-overlapping HV10 -> future 10d RV OLS R², slope, HV10 SD.

Traffic-Light Governance (pre-registered; never auto-modifies live parameters):
  - YELLOW (Watch): Any of the 3 core 5Y triggers fires:
      (1) 5Y KF QLIKE > full-sample KF QLIKE + 0.08
      (2) 5Y ΔSharpe_VolRegime (Low - High) < 0.0
      (3) 5Y S2b trails Same-Beta Static on BOTH Sharpe (ΔSh < -0.05) AND MDD (ΔMDD < -3.0pp)
  - RED (Review Required): >= 2 of the 3 YELLOW triggers fire simultaneously AND
      persisted in the prior logged quarterly run (2 consecutive quarters).
      Action: open/flag formal Phase 1–4 review & evaluate defensive fallback
      to mu-free S3a Lo 20%/1.2x.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import sys
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(SCRIPT_DIR)
sys.path.insert(0, SCRIPT_DIR)

from benchmark_strategies import SQRT_252, TRADING_DAYS_PER_YEAR, WARMUP_DAYS  # noqa: E402
from run_track_a_batch4 import (  # noqa: E402
    build_targets,
    compute_signals,
    load_leveraged_csv,
    simulate_range,
)

WIN_5Y = 1260
WIN_10Y = 2520

# Pre-registered traffic-light thresholds (5Y rolling window)
QLIKE_DEGRADE_THR = 0.08
VOL_REGIME_SHARPE_THR = 0.0
ATTR_SHARPE_THR = -0.05
ATTR_MDD_PP_THR = -3.0  # S2b MDD - Static MDD < -3.0pp means S2b drawdown is >3pp deeper
RED_MIN_DAYS_GAP = 60   # Minimum calendar days between runs to count as 2 consecutive quarters

CSV_FIELDS = [
    "run_date_utc",
    "as_of_date",
    "status",
    "prev_status",
    "status_changed",
    "triggers_5y",
    "kf_qlike_5y",
    "kf_qlike_full",
    "dual_qlike_5y",
    "vol_regime_dsharpe_5y",
    "vol_low_sharpe_5y",
    "vol_high_sharpe_5y",
    "s2b_sharpe_5y_5bp",
    "s2b_sharpe_5y_20bp",
    "static_sb_sharpe_5y_5bp",
    "s2b_vs_static_dsharpe_5y",
    "s2b_mdd_5y_pct",
    "static_sb_mdd_5y_pct",
    "s2b_vs_static_dmdd_5y_pp",
    "s2b_avg_beta_5y",
    "s2a_sharpe_5y_5bp",
    "s2a_sharpe_5y_20bp",
    "s3a_sharpe_5y_5bp",
    "s3a_sharpe_5y_20bp",
    "acf_abs_r_lag5_5y",
    "hv10_rv10_r2_nonov_5y",
    "hv10_rv10_slope_nonov_5y",
    "hv10_sd_5y_pp",
    "kf_qlike_10y",
    "vol_regime_dsharpe_10y",
    "s2b_vs_static_dsharpe_10y",
    "s2b_vs_static_dmdd_10y_pp",
]


def compute_qlike_window(
    r1: List[float], vol_arr: List[float], start_idx: int, end_idx: int
) -> float:
    """Forward-21d QLIKE = r_var/est_var - ln(r_var/est_var) - 1 (exact repo formula)."""
    qlike_sum = 0.0
    qlike_cnt = 0
    lim = min(end_idx, len(r1)) - 21
    for t in range(start_idx, lim):
        rv_sq = 0.0
        for k in range(21):
            rk = r1[t + k]
            rv_sq += rk * rk
        rv_var = max(1e-6, (252.0 / 21.0) * rv_sq)
        est_s = max(0.04, vol_arr[t])
        est_var = est_s * est_s
        ratio = rv_var / est_var
        qlike_sum += ratio - math.log(ratio) - 1.0
        qlike_cnt += 1
    return qlike_sum / max(1, qlike_cnt)


def compute_vol_regime_sharpe(
    r1: List[float], rf_d: List[float], sig_kf: List[float], start_idx: int, end_idx: int
) -> Dict[str, float]:
    """Partition window by causal sig_kf[t] into Low/Normal (<= P75) vs High (> P75)."""
    sigs = sorted(sig_kf[start_idx:end_idx])
    p75_idx = min(len(sigs) - 1, int(0.75 * len(sigs)))
    p75 = sigs[p75_idx]

    lo_ex: List[float] = []
    hi_ex: List[float] = []
    for t in range(start_idx, end_idx):
        ex = r1[t] - rf_d[t]
        if sig_kf[t] > p75:
            hi_ex.append(ex)
        else:
            lo_ex.append(ex)

    def _stats(xs: List[float]) -> Tuple[float, float, float]:
        n = len(xs)
        if n < 2:
            return 0.0, 0.0, 0.0
        m = sum(xs) / n
        var = sum((x - m) * (x - m) for x in xs) / (n - 1)
        sd = math.sqrt(max(1e-12, var))
        return m * TRADING_DAYS_PER_YEAR, sd * SQRT_252, (m / sd) * SQRT_252

    lo_ret, lo_vol, lo_sh = _stats(lo_ex)
    hi_ret, hi_vol, hi_sh = _stats(hi_ex)
    return {
        "p75_vol_pct": p75 * 100.0,
        "low_n": len(lo_ex),
        "high_n": len(hi_ex),
        "low_ann_ret_pct": lo_ret * 100.0,
        "low_ann_vol_pct": lo_vol * 100.0,
        "low_sharpe": lo_sh,
        "high_ann_ret_pct": hi_ret * 100.0,
        "high_ann_vol_pct": hi_vol * 100.0,
        "high_sharpe": hi_sh,
        "dsharpe_low_minus_high": lo_sh - hi_sh,
    }


def compute_clustering_reference(
    r1: List[float], start_idx: int, end_idx: int
) -> Dict[str, float]:
    """Pure-stdlib ACF |r| lag-5 and non-overlapping HV10 -> future 10d RV OLS."""
    abs_r = [abs(r1[t]) for t in range(start_idx, end_idx)]
    n = len(abs_r)
    m = sum(abs_r) / max(1, n)
    denom = sum((x - m) * (x - m) for x in abs_r)
    if denom > 1e-15 and n > 5:
        num = sum((abs_r[i] - m) * (abs_r[i - 5] - m) for i in range(5, n))
        acf_lag5 = num / denom
    else:
        acf_lag5 = 0.0

    # Non-overlapping 10-day HV10 (t-10..t-1) -> future 10-day RV (t..t+9)
    xs: List[float] = []
    ys: List[float] = []
    t = max(start_idx, 10)
    while t + 10 <= end_idx:
        past = r1[t - 10 : t]
        fut = r1[t : t + 10]
        mp = sum(past) / 10.0
        mf = sum(fut) / 10.0
        hv10 = math.sqrt(max(0.0, sum((v - mp) ** 2 for v in past) / 9.0)) * SQRT_252
        rv10 = math.sqrt(max(0.0, sum((v - mf) ** 2 for v in fut) / 9.0)) * SQRT_252
        xs.append(hv10)
        ys.append(rv10)
        t += 10

    k = len(xs)
    if k < 3:
        return {"acf_abs_r_lag5": acf_lag5, "r2_nonov": 0.0, "slope_nonov": 0.0, "hv10_sd_pp": 0.0, "nonov_n": k}

    mx = sum(xs) / k
    my = sum(ys) / k
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    sxy = sum((xs[i] - mx) * (ys[i] - my) for i in range(k))
    slope = sxy / sxx if sxx > 1e-12 else 0.0
    r2 = (sxy * sxy) / (sxx * syy) if (sxx > 1e-12 and syy > 1e-12) else 0.0
    hv10_sd = math.sqrt(sxx / (k - 1)) * 100.0
    return {
        "acf_abs_r_lag5": acf_lag5,
        "r2_nonov": r2,
        "slope_nonov": slope,
        "hv10_sd_pp": hv10_sd,
        "nonov_n": k,
    }


def evaluate_window(
    D: Dict[str, Any],
    sigs: Dict[str, List[float]],
    targets_map: Dict[str, List[float]],
    start_idx: int,
    end_idx: int,
) -> Dict[str, Any]:
    """Compute all 3 SSOT pillars + reference clustering metrics on [start_idx, end_idx)."""
    r1 = D["r1"]
    rf_d = D["rf_d"]
    n = D["n"]

    kf_qlike = compute_qlike_window(r1, sigs["sig_kf"], start_idx, end_idx)
    dual_qlike = compute_qlike_window(r1, sigs["sig_dual"], start_idx, end_idx)
    vol_reg = compute_vol_regime_sharpe(r1, rf_d, sigs["sig_kf"], start_idx, end_idx)
    clust = compute_clustering_reference(r1, start_idx, end_idx)

    s2b_5 = simulate_range(D, targets_map["s2b_rk_kf"], start_idx, end_idx, cost_bps=5.0, deadband=0.15)
    s2b_20 = simulate_range(D, targets_map["s2b_rk_kf"], start_idx, end_idx, cost_bps=20.0, deadband=0.15)
    s2a_5 = simulate_range(D, targets_map["s2a_rk_dual"], start_idx, end_idx, cost_bps=5.0, deadband=0.15)
    s2a_20 = simulate_range(D, targets_map["s2a_rk_dual"], start_idx, end_idx, cost_bps=20.0, deadband=0.15)
    s3a_5 = simulate_range(D, targets_map["s3a_lo_20_12"], start_idx, end_idx, cost_bps=5.0, deadband=0.15)
    s3a_20 = simulate_range(D, targets_map["s3a_lo_20_12"], start_idx, end_idx, cost_bps=20.0, deadband=0.15)

    # Same-Beta Static Control: constant target = S2b window avg_beta with identical deadband=0.15
    avg_b = s2b_5["avg_beta"]
    static_targets = [avg_b] * n
    static_5 = simulate_range(D, static_targets, start_idx, end_idx, cost_bps=5.0, deadband=0.15)
    static_20 = simulate_range(D, static_targets, start_idx, end_idx, cost_bps=20.0, deadband=0.15)

    return {
        "start_date": D["dates"][start_idx],
        "end_date": D["dates"][end_idx - 1],
        "days": end_idx - start_idx,
        "kf_qlike": kf_qlike,
        "dual_qlike": dual_qlike,
        "vol_regime": vol_reg,
        "clustering": clust,
        "s2b_5bp": s2b_5,
        "s2b_20bp": s2b_20,
        "s2a_5bp": s2a_5,
        "s2a_20bp": s2a_20,
        "s3a_5bp": s3a_5,
        "s3a_20bp": s3a_20,
        "static_sb_5bp": static_5,
        "static_sb_20bp": static_20,
        "dsharpe_5bp": s2b_5["sharpe"] - static_5["sharpe"],
        "dsharpe_20bp": s2b_20["sharpe"] - static_20["sharpe"],
        # MDD is negative (e.g. -0.35); S2b - Static > 0 means S2b is shallower
        "dmdd_5bp_pp": (s2b_5["mdd"] - static_5["mdd"]) * 100.0,
    }


def _days_between(older_iso: str, newer_iso: str) -> Optional[int]:
    try:
        d_old = datetime.strptime(older_iso, "%Y-%m-%d").date()
        d_new = datetime.strptime(newer_iso, "%Y-%m-%d").date()
        return (d_new - d_old).days
    except (TypeError, ValueError):
        return None


def read_previous_log(
    csv_path: str, current_as_of: str
) -> Tuple[List[Dict[str, str]], Optional[Dict[str, str]], Optional[Dict[str, str]]]:
    """Return (all_rows, latest_prior_row, latest_prior_quarter_row >= RED_MIN_DAYS_GAP earlier)."""
    if not os.path.exists(csv_path):
        return [], None, None
    with open(csv_path, "r", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    prev = None
    prev_quarter = None
    for row in reversed(rows):
        d = row.get("as_of_date", "")
        if d == current_as_of:
            continue
        if prev is None:
            prev = row
        gap = _days_between(d, current_as_of)
        if prev_quarter is None and gap is not None and gap >= RED_MIN_DAYS_GAP:
            prev_quarter = row
            break
    return rows, prev, prev_quarter


def classify_status(
    w5: Dict[str, Any], wfull: Dict[str, Any], prev_quarter_row: Optional[Dict[str, str]]
) -> Tuple[str, List[str]]:
    triggers: List[str] = []
    if w5["kf_qlike"] > wfull["kf_qlike"] + QLIKE_DEGRADE_THR:
        triggers.append("P1_QLIKE_DEGRADE")
    if w5["vol_regime"]["dsharpe_low_minus_high"] < VOL_REGIME_SHARPE_THR:
        triggers.append("P2_VOL_REGIME_INVERT")
    if w5["dsharpe_5bp"] < ATTR_SHARPE_THR and w5["dmdd_5bp_pp"] < ATTR_MDD_PP_THR:
        triggers.append("P3_SAME_BETA_LAG")

    if len(triggers) == 0:
        return "GREEN", triggers

    prev_trig_count = 0
    if prev_quarter_row and prev_quarter_row.get("triggers_5y") and prev_quarter_row["triggers_5y"] != "NONE":
        prev_trig_count = len(prev_quarter_row["triggers_5y"].split(";"))

    if len(triggers) >= 2 and prev_trig_count >= 2:
        return "RED", triggers
    return "YELLOW", triggers


def format_markdown(
    as_of_date: str,
    run_date_utc: str,
    status: str,
    prev_status: str,
    triggers: List[str],
    w5: Dict[str, Any],
    w10: Dict[str, Any],
    wfull: Dict[str, Any],
) -> str:
    badge = {"GREEN": "🟢 GREEN (Healthy)", "YELLOW": "🟡 YELLOW (Watch)", "RED": "🔴 RED (Review Required)"}[status]
    trig_str = ", ".join(triggers) if triggers else "None"

    def _row(label: str, w: Dict[str, Any]) -> str:
        vr = w["vol_regime"]
        cl = w["clustering"]
        return (
            f"| **{label}** | `{w['start_date']} ~ {w['end_date']}` ({w['days']}d) "
            f"| `{w['kf_qlike']:.4f}` / `{w['dual_qlike']:.4f}` "
            f"| `{vr['dsharpe_low_minus_high']:+.3f}` (`{vr['low_sharpe']:.2f}` vs `{vr['high_sharpe']:.2f}`) "
            f"| `{w['dsharpe_5bp']:+.3f}` (`{w['dsharpe_20bp']:+.3f}` @20bp) "
            f"| `{w['dmdd_5bp_pp']:+.1f}pp` (`{w['s2b_5bp']['mdd']*100:.1f}%` vs `{w['static_sb_5bp']['mdd']*100:.1f}%`) "
            f"| `{cl['acf_abs_r_lag5']:.2f}` / `{cl['r2_nonov']:.2f}` (SD `{cl['hv10_sd_pp']:.1f}pp`) |"
        )

    lines = [
        "# Quarterly Strategy Health Check (NDX)",
        "",
        f"> **Status:** {badge} (previous: `{prev_status}`)",
        f"> **As-Of Market Date:** `{as_of_date}` · **Generated (UTC):** `{run_date_utc}`",
        f"> **Active 5Y Triggers:** `{trig_str}`",
        "> **Protocol:** Strictly causal `<= t-1` signals (`R_10=0.06218128`, `KF-Smooth↑ 1.0×`, `Dual-HV`, `δ=15%`, `5/20 bps`, `0.75%` spread) on `data/ndx_leveraged.csv`.",
        "",
        "## 1. Three-Pillar SSOT Diagnostic Summary",
        "",
        "| Window | Date Range | Fwd-21d QLIKE (`KF` / `Dual`, ↓) | Vol-Regime ΔSharpe (`Low − High`) | `S2b` vs Same-β Static ΔSharpe | `S2b` vs Same-β Static ΔMDD | Ref: `ACF|r|5` / `HV10→RV10 R²` |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: |",
        _row("Rolling 5Y", w5),
        _row("Rolling 10Y", w10),
        _row("Full Sample", wfull),
        "",
        "*(Note: `Dual-HV` = `max(21d, 125d)` is a conservative upper envelope, not an unbiased variance forecast, so its higher QLIKE reflects intentional crash buffer rather than pure forecast error. Metrics exclude TW `0.1%` ETF sell tax and `t-2` execution delay.)*",
        "",
        "## 2. Rolling 5Y Strategy Snapshot (`5 bps` / `20 bps`)",
        "",
        "| Strategy | CAGR (`5bp` / `20bp`) | Sharpe (`5bp` / `20bp`) | MDD | Avg Beta | Turnover/yr |",
        "| :--- | :---: | :---: | :---: | :---: | :---: |",
        f"| **`S2b` Rate-Kelly (`KF-Smooth↑ 1.0×`)** | `{w5['s2b_5bp']['cagr']*100:.2f}%` / `{w5['s2b_20bp']['cagr']*100:.2f}%` | `{w5['s2b_5bp']['sharpe']:.3f}` / `{w5['s2b_20bp']['sharpe']:.3f}` | `{w5['s2b_5bp']['mdd']*100:.1f}%` | `{w5['s2b_5bp']['avg_beta']:.2f}×` | `{w5['s2b_5bp']['to']*100:.0f}%` |",
        f"| **Same-Beta Static Control (`β={w5['s2b_5bp']['avg_beta']:.2f}×`)** | `{w5['static_sb_5bp']['cagr']*100:.2f}%` / `{w5['static_sb_20bp']['cagr']*100:.2f}%` | `{w5['static_sb_5bp']['sharpe']:.3f}` / `{w5['static_sb_20bp']['sharpe']:.3f}` | `{w5['static_sb_5bp']['mdd']*100:.1f}%` | `{w5['static_sb_5bp']['avg_beta']:.2f}×` | `{w5['static_sb_5bp']['to']*100:.0f}%` |",
        f"| **`S2a` Rate-Kelly (`Dual-HV`)** | `{w5['s2a_5bp']['cagr']*100:.2f}%` / `{w5['s2a_20bp']['cagr']*100:.2f}%` | `{w5['s2a_5bp']['sharpe']:.3f}` / `{w5['s2a_20bp']['sharpe']:.3f}` | `{w5['s2a_5bp']['mdd']*100:.1f}%` | `{w5['s2a_5bp']['avg_beta']:.2f}×` | `{w5['s2a_5bp']['to']*100:.0f}%` |",
        f"| **`S3a` Lo Defensive (`20%/1.2×`, `μ`-free)** | `{w5['s3a_5bp']['cagr']*100:.2f}%` / `{w5['s3a_20bp']['cagr']*100:.2f}%` | `{w5['s3a_5bp']['sharpe']:.3f}` / `{w5['s3a_20bp']['sharpe']:.3f}` | `{w5['s3a_5bp']['mdd']*100:.1f}%` | `{w5['s3a_5bp']['avg_beta']:.2f}×` | `{w5['s3a_5bp']['to']*100:.0f}%` |",
        "",
        "## 3. Pre-Registered Governance Rules",
        "",
        "- **YELLOW (Watch):** Any 1 of the 3 rolling-5Y triggers fires: (1) `KF QLIKE > Full + 0.08`, (2) `Vol-Regime ΔSharpe (Low − High) < 0.0`, or (3) `S2b` trails Same-Beta Static on both Sharpe (`< -0.05`) and MDD (`< -3.0pp`).",
        f"- **RED (Review Required):** `>= 2` triggers fire simultaneously for **2 consecutive quarterly runs** (spaced at least `{RED_MIN_DAYS_GAP}` calendar days apart to prevent repeated manual `workflow_dispatch` runs from triggering false escalation).",
        "- **Action Discipline:** This check **never auto-modifies live parameters**. A `RED` alert triggers a formal Phase 1–4 review per `STRATEGY_BENCHMARK_SPEC.md` and evaluates defensive fallback to `μ`-free `S3a Lo 20%/1.2×`.",
        "",
    ]
    return "\n".join(lines)


def build_health_json(
    as_of_date: str,
    run_date_utc: str,
    status: str,
    prev_status: str,
    status_changed: bool,
    triggers: List[str],
    w5: Dict[str, Any],
    w10: Dict[str, Any],
    wfull: Dict[str, Any],
) -> Dict[str, Any]:
    """Build lightweight, zero-PII JSON snapshot for GAS LINE notifications (SSOT under data/)."""
    return {
        "schema_version": 1,
        "run_date_utc": run_date_utc,
        "as_of_date": as_of_date,
        "status": status,
        "prev_status": prev_status,
        "status_changed": bool(status_changed),
        "triggers_5y": list(triggers),
        "rolling_5y": {
            "start_date": w5["start_date"],
            "end_date": w5["end_date"],
            "days": int(w5["days"]),
            "kf_qlike": round(w5["kf_qlike"], 4),
            "kf_qlike_full": round(wfull["kf_qlike"], 4),
            "dual_qlike": round(w5["dual_qlike"], 4),
            "vol_regime_dsharpe": round(w5["vol_regime"]["dsharpe_low_minus_high"], 4),
            "vol_low_sharpe": round(w5["vol_regime"]["low_sharpe"], 4),
            "vol_high_sharpe": round(w5["vol_regime"]["high_sharpe"], 4),
            "s2b_vs_static_dsharpe_5bp": round(w5["dsharpe_5bp"], 4),
            "s2b_vs_static_dsharpe_20bp": round(w5["dsharpe_20bp"], 4),
            "s2b_mdd_pct": round(w5["s2b_5bp"]["mdd"] * 100.0, 2),
            "static_sb_mdd_pct": round(w5["static_sb_5bp"]["mdd"] * 100.0, 2),
            "s2b_vs_static_dmdd_pp": round(w5["dmdd_5bp_pp"], 2),
            "s2b_avg_beta": round(w5["s2b_5bp"]["avg_beta"], 4),
            "acf_abs_r_lag5": round(w5["clustering"]["acf_abs_r_lag5"], 4),
            "hv10_rv10_r2_nonov": round(w5["clustering"]["r2_nonov"], 4),
            "hv10_rv10_slope_nonov": round(w5["clustering"]["slope_nonov"], 4),
            "hv10_sd_pp": round(w5["clustering"]["hv10_sd_pp"], 2),
        },
        "rolling_10y": {
            "kf_qlike": round(w10["kf_qlike"], 4),
            "vol_regime_dsharpe": round(w10["vol_regime"]["dsharpe_low_minus_high"], 4),
            "s2b_vs_static_dsharpe_5bp": round(w10["dsharpe_5bp"], 4),
            "s2b_vs_static_dmdd_pp": round(w10["dmdd_5bp_pp"], 2),
        },
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Quarterly NDX Strategy Health Check (SSOT 3-Pillar)")
    ap.add_argument("--csv-in", default="data/ndx_leveraged.csv", help="Relative path to NDX leveraged CSV")
    ap.add_argument("--log-csv", default="reports/strategy_health_log.csv", help="Output CSV log path")
    ap.add_argument("--report-md", default="reports/strategy_health_latest.md", help="Output Markdown summary path")
    ap.add_argument("--out-json", default="data/strategy_health_latest.json", help="Output JSON snapshot path for GAS")
    ap.add_argument("--write", action="store_true", help="Write/update log CSV, Markdown report, and data JSON")
    ap.add_argument("--json", action="store_true", help="Print JSON summary to stdout")
    args = ap.parse_args()

    D = load_leveraged_csv(args.csv_in)
    n = D["n"]
    if n <= WARMUP_DAYS + WIN_5Y:
        print(f"ERROR: insufficient rows ({n}) in {args.csv_in}", file=sys.stderr)
        return 1

    sigs = compute_signals(D["r1"], D["rf_a"])
    targets_map = {
        "s2b_rk_kf": build_targets(sigs, "s2b_rk_kf", l_max=1.60, vol_scale=1.0),
        "s2a_rk_dual": build_targets(sigs, "s2a_rk_dual", l_max=1.60, vol_scale=1.0),
        "s3a_lo_20_12": build_targets(sigs, "s3a_lo_20_12", l_max=1.20, vol_scale=1.0),
    }

    wfull = evaluate_window(D, sigs, targets_map, WARMUP_DAYS, n)
    w10 = evaluate_window(D, sigs, targets_map, max(WARMUP_DAYS, n - WIN_10Y), n)
    w5 = evaluate_window(D, sigs, targets_map, max(WARMUP_DAYS, n - WIN_5Y), n)

    as_of_date = D["dates"][-1]
    run_date_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    log_path = os.path.join(ROOT_DIR, args.log_csv)
    md_path = os.path.join(ROOT_DIR, args.report_md)
    json_path = os.path.join(ROOT_DIR, args.out_json)
    existing_rows, prev_row, prev_quarter_row = read_previous_log(log_path, as_of_date)

    status, triggers = classify_status(w5, wfull, prev_quarter_row)
    prev_status = prev_row["status"] if prev_row else "NONE"
    status_changed = (prev_row is not None) and (status != prev_status)

    row_dict = {
        "run_date_utc": run_date_utc,
        "as_of_date": as_of_date,
        "status": status,
        "prev_status": prev_status,
        "status_changed": "true" if status_changed else "false",
        "triggers_5y": ";".join(triggers) if triggers else "NONE",
        "kf_qlike_5y": f"{w5['kf_qlike']:.4f}",
        "kf_qlike_full": f"{wfull['kf_qlike']:.4f}",
        "dual_qlike_5y": f"{w5['dual_qlike']:.4f}",
        "vol_regime_dsharpe_5y": f"{w5['vol_regime']['dsharpe_low_minus_high']:.4f}",
        "vol_low_sharpe_5y": f"{w5['vol_regime']['low_sharpe']:.4f}",
        "vol_high_sharpe_5y": f"{w5['vol_regime']['high_sharpe']:.4f}",
        "s2b_sharpe_5y_5bp": f"{w5['s2b_5bp']['sharpe']:.4f}",
        "s2b_sharpe_5y_20bp": f"{w5['s2b_20bp']['sharpe']:.4f}",
        "static_sb_sharpe_5y_5bp": f"{w5['static_sb_5bp']['sharpe']:.4f}",
        "s2b_vs_static_dsharpe_5y": f"{w5['dsharpe_5bp']:.4f}",
        "s2b_mdd_5y_pct": f"{w5['s2b_5bp']['mdd'] * 100.0:.2f}",
        "static_sb_mdd_5y_pct": f"{w5['static_sb_5bp']['mdd'] * 100.0:.2f}",
        "s2b_vs_static_dmdd_5y_pp": f"{w5['dmdd_5bp_pp']:.2f}",
        "s2b_avg_beta_5y": f"{w5['s2b_5bp']['avg_beta']:.4f}",
        "s2a_sharpe_5y_5bp": f"{w5['s2a_5bp']['sharpe']:.4f}",
        "s2a_sharpe_5y_20bp": f"{w5['s2a_20bp']['sharpe']:.4f}",
        "s3a_sharpe_5y_5bp": f"{w5['s3a_5bp']['sharpe']:.4f}",
        "s3a_sharpe_5y_20bp": f"{w5['s3a_20bp']['sharpe']:.4f}",
        "acf_abs_r_lag5_5y": f"{w5['clustering']['acf_abs_r_lag5']:.4f}",
        "hv10_rv10_r2_nonov_5y": f"{w5['clustering']['r2_nonov']:.4f}",
        "hv10_rv10_slope_nonov_5y": f"{w5['clustering']['slope_nonov']:.4f}",
        "hv10_sd_5y_pp": f"{w5['clustering']['hv10_sd_pp']:.2f}",
        "kf_qlike_10y": f"{w10['kf_qlike']:.4f}",
        "vol_regime_dsharpe_10y": f"{w10['vol_regime']['dsharpe_low_minus_high']:.4f}",
        "s2b_vs_static_dsharpe_10y": f"{w10['dsharpe_5bp']:.4f}",
        "s2b_vs_static_dmdd_10y_pp": f"{w10['dmdd_5bp_pp']:.2f}",
    }

    md_text = format_markdown(as_of_date, run_date_utc, status, prev_status, triggers, w5, w10, wfull)
    health_json = build_health_json(
        as_of_date, run_date_utc, status, prev_status, status_changed, triggers, w5, w10, wfull
    )

    if args.write:
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        os.makedirs(os.path.dirname(json_path), exist_ok=True)
        # Idempotent upsert by as_of_date
        updated_rows = [r for r in existing_rows if r.get("as_of_date") != as_of_date]
        updated_rows.append(row_dict)
        with open(log_path, "w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=CSV_FIELDS, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(updated_rows)
        with open(md_path, "w", encoding="utf-8") as f:
            f.write(md_text)
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(health_json, f, indent=2)
            f.write("\n")

    # Emit GitHub Actions outputs if running in CI
    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as f:
            f.write(f"status={status}\n")
            f.write(f"prev_status={prev_status}\n")
            f.write(f"status_changed={'true' if status_changed else 'false'}\n")
            f.write(f"as_of_date={as_of_date}\n")
            f.write(f"triggers={row_dict['triggers_5y']}\n")
            should_notify = (status in ("YELLOW", "RED")) or status_changed
            f.write(f"should_notify={'true' if should_notify else 'false'}\n")

    if args.json:
        print(json.dumps(health_json, indent=2))
    else:
        print(md_text)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
