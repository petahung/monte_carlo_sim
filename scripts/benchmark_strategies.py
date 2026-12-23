#!/usr/bin/env python3
"""
benchmark_strategies.py
=======================
Full A/B Benchmark Suite implementing `STRATEGY_BENCHMARK_SPEC.md`
(WITHOUT modifying `index.html` or any existing production files).

Compares:
  - S0:  Buy & Hold NDX (100% 1x)
  - S1:  Traditional Controls (B1.2 Beta Drift ±0.05 & 433 聰明再平衡)
  - S2a: Rate-Kelly (Dual-Window HV)
  - S2b: Rate-Kelly (Adaptive Log-KF: 5d Fast, 10d Smooth↑, Dual-Sensor HV+VXN)
  - S3a: Andrew Lo Dual-Window (28%/1.6x Matched-Beta & 20%/1.2x Defensive)
  - S3b: Andrew Lo Kalman (28%/1.6x & 20%/1.2x)
  - S4:  Dynamic Sharpe Target Rate-Lo (SR_target=0.65 per spec & 0.45 Matched-Beta)
  - S5a: AQR Classic Long-Only TSMOM (252d excess momentum + 60d EWMA vol, σ=24%, L=1.6x)
  - S5b: AQR Multi-Horizon TSMOM (21/63/252d blend + Adaptive Log-KF, σ=24%, L=1.6x)

Strict Zero Look-Ahead Bias:
  - Every signal on trading day t (HV21, HV125, EWMA60, Adaptive Log-KF, VXN, RF,
    and 21/63/252d excess momentum) is computed strictly from close of day t-1.
  - All strategies start cleanly after 252-day warmup so every indicator is valid.
  - Joint-row Stationary Block Bootstrap (1,000+ paths, L=126, 20Y horizon) samples
    returns together with all precomputed t-1 signals to prevent seam distortion.

Outputs:
  - Complete Markdown tables to stdout
  - Standalone Chart.js HTML report: `reports/strategy_comparison.html`

Usage:
    python3 scripts/benchmark_strategies.py
    python3 scripts/benchmark_strategies.py --sims 1000 --block-len 126
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import multiprocessing as mp
import os
import random
import sys
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(SCRIPT_DIR)
DATA_DIR = os.path.join(ROOT_DIR, "data")
REPORTS_DIR = os.path.join(ROOT_DIR, "reports")

TRADING_DAYS_PER_YEAR = 252
SQRT_252 = math.sqrt(TRADING_DAYS_PER_YEAR)
WARMUP_DAYS = 252  # Ensures valid 252d TSMOM, 125d HV, 60d EWMA, and KF on Day 0


# ─────────────────────────────────────────────────────────────────────────────
# 1. Exact Chi-Square Log-Vol Bias & Variance Moments (Pure Stdlib)
# ─────────────────────────────────────────────────────────────────────────────


def _digamma(x: float) -> float:
    res = 0.0
    while x < 8.0:
        res -= 1.0 / x
        x += 1.0
    inv = 1.0 / x
    inv2 = inv * inv
    res += math.log(x) - 0.5 * inv - inv2 * (
        1.0 / 12.0 - inv2 * (1.0 / 120.0 - inv2 * (1.0 / 252.0 - inv2 / 240.0))
    )
    return res


def _trigamma(x: float) -> float:
    res = 0.0
    while x < 8.0:
        res += 1.0 / (x * x)
        x += 1.0
    inv = 1.0 / x
    inv2 = inv * inv
    res += inv + 0.5 * inv2 + inv2 * inv * (
        1.0 / 6.0 - inv2 * (1.0 / 30.0 - inv2 * (1.0 / 42.0 - inv2 / 30.0))
    )
    return res


def chi2_log_std_moments(window: int) -> Tuple[float, float]:
    a = 0.5 * (window - 1)
    return 0.5 * (_digamma(a) - math.log(a)), 0.25 * _trigamma(a)


# ─────────────────────────────────────────────────────────────────────────────
# 2. Data Loading & Strictly Lagged (t-1) Signal Precomputation
# ─────────────────────────────────────────────────────────────────────────────


@dataclass
class Dataset:
    dates: List[str]
    close: List[float]
    ndx_r: List[float]
    ndx_2l_r: List[float]
    ndx_3l_r: List[float]
    rf_d: List[float]
    rf_ann_lag: List[float]
    hv5_lag: List[float]
    hv10_lag: List[float]
    hv21_lag: List[float]
    hv125_lag: List[float]
    down10_lag: List[float]          # sqrt(2) * downside semivol (10d, t-1)
    down21_lag: List[float]          # sqrt(2) * downside semivol (21d, t-1)
    down125_lag: List[float]         # sqrt(2) * downside semivol (125d, t-1)
    sigma_dual_lag: List[float]
    sigma_down_dual_lag: List[float] # max(down21, down125)
    sigma_cf63_lag: List[float]      # Cornish-Fisher 3rd/4th moment tail-equivalent vol (63d, t-1)
    sigma_ewma60_lag: List[float]
    mom252_lag: List[float]          # {0.0, 1.0} strictly t-1
    mom_blend_lag: List[float]       # {0, 1/3, 2/3, 1} strictly t-1
    vxn_lag: List[Optional[float]]
    vxn_available: bool
    vxn_start_idx: Optional[int]
    skew10_lag: List[Optional[float]] # 10d rolling avg CBOE ^SKEW (t-1)
    skew_available: bool
    skew_start_idx: Optional[int]

    @property
    def n(self) -> int:
        return len(self.dates)


def _lagged_hv(returns: List[float], window: int, fallback: float = 0.20) -> List[float]:
    n = len(returns)
    out = [fallback] * n
    for i in range(n):
        if i >= 2:
            w = min(i, window)
            st = i - w
            s = sum(returns[st:i])
            m = s / w
            ss = sum((returns[k] - m) ** 2 for k in range(st, i))
            out[i] = math.sqrt(max(0.0, ss / (w - 1))) * SQRT_252
    return out


def _lagged_downside_vol(returns: List[float], window: int, fallback: float = 0.20) -> List[float]:
    """
    Strictly lagged (t-1) annualized downside semi-volatility scaled by sqrt(2) so its
    unconditional scale equals symmetric volatility under a symmetric zero-mean return distribution:
      sigma_down_eq = sqrt(2 * (1/W) * sum(min(0, r)^2) * 252)
    """
    n = len(returns)
    out = [fallback] * n
    sqrt2 = math.sqrt(2.0)
    for i in range(n):
        if i >= 2:
            w = min(i, window)
            st = i - w
            ss = 0.0
            for k in range(st, i):
                rk = returns[k]
                if rk < 0.0:
                    ss += rk * rk
            out[i] = max(0.03, math.sqrt(ss / w) * SQRT_252 * sqrt2)
    return out


def _lagged_cornish_fisher_vol(returns: List[float], window: int = 63, fallback: float = 0.20) -> List[float]:
    """
    Diagnostic estimator using direct rolling 3rd (skewness) & 4th (excess kurtosis) moments
    via Cornish-Fisher 95% left-tail expansion (z = -1.6448536). Strictly t-1 lagged.
    """
    n = len(returns)
    out = [fallback] * n
    z = -1.6448536269514722
    z2 = z * z
    z3 = z2 * z
    for i in range(n):
        if i < 20:
            out[i] = fallback
            continue
        w = min(i, window)
        st = i - w
        m = sum(returns[st:i]) / w
        m2 = m3 = m4 = 0.0
        for k in range(st, i):
            d = returns[k] - m
            d2 = d * d
            m2 += d2
            m3 += d2 * d
            m4 += d2 * d2
        var_d = m2 / max(1, w - 1)
        sd_d = math.sqrt(max(var_d, 1e-12))
        skew = (m3 / w) / (sd_d ** 3) if sd_d > 1e-9 else 0.0
        kurt = (m4 / w) / (sd_d ** 4) - 3.0 if sd_d > 1e-9 else 0.0
        # Clamp extreme sample higher moments to avoid non-monotonic CF breakdown
        skew = max(-2.5, min(2.5, skew))
        kurt = max(-1.5, min(12.0, kurt))
        z_cf = z + (z2 - 1.0) * skew / 6.0 + (z3 - 3.0 * z) * kurt / 24.0 - (2.0 * z3 - 5.0 * z) * (skew * skew) / 36.0
        ratio = max(0.70, min(2.00, abs(z_cf) / abs(z)))
        out[i] = max(0.04, sd_d * SQRT_252 * ratio)
    return out


def _lagged_ewma_vol(returns: List[float], com: float = 60.0) -> List[float]:
    """
    AQR Moskowitz-Ooi-Pedersen (2012) 60-day center-of-mass EWMA volatility:
      delta = com / (com + 1) = 60/61
      At day i, uses strictly returns[0 .. i-1] (zero look-ahead bias).
    """
    n = len(returns)
    delta = com / (com + 1.0)
    alpha = 1.0 - delta
    out = [0.20] * n
    ewma_mean = 0.0
    ewma_var = (0.20 / SQRT_252) ** 2
    for i in range(n):
        out[i] = max(0.04, math.sqrt(max(ewma_var, 1e-12)) * SQRT_252)
        r = returns[i]
        ewma_mean = delta * ewma_mean + alpha * r
        diff = r - ewma_mean
        ewma_var = delta * ewma_var + alpha * (diff * diff)
    return out


def _lagged_tsmom_signals(returns: List[float], rf_d: List[float]) -> Tuple[List[float], List[float]]:
    """
    Compute strictly lagged (t-1 close) excess-return TSMOM signals:
      - mom252_lag[i] = I(R_{252, i-1} > RF_{252, i-1})
      - mom_blend_lag[i] = (1/3) * sum_{h in {21, 63, 252}} I(R_{h, i-1} > RF_{h, i-1})
    """
    n = len(returns)
    eq_idx = [1.0] * (n + 1)
    rf_idx = [1.0] * (n + 1)
    for i in range(n):
        eq_idx[i + 1] = eq_idx[i] * max(1e-9, 1.0 + returns[i])
        rf_idx[i + 1] = rf_idx[i] * max(1e-9, 1.0 + rf_d[i])

    mom252 = [1.0] * n
    mom_blend = [1.0] * n
    for i in range(n):
        if i >= 252:
            r252 = eq_idx[i] / eq_idx[i - 252] - 1.0
            f252 = rf_idx[i] / rf_idx[i - 252] - 1.0
            s252 = 1.0 if r252 > f252 else 0.0
            mom252[i] = s252

            r63 = eq_idx[i] / eq_idx[i - 63] - 1.0
            f63 = rf_idx[i] / rf_idx[i - 63] - 1.0
            s63 = 1.0 if r63 > f63 else 0.0

            r21 = eq_idx[i] / eq_idx[i - 21] - 1.0
            f21 = rf_idx[i] / rf_idx[i - 21] - 1.0
            s21 = 1.0 if r21 > f21 else 0.0

            mom_blend[i] = (s21 + s63 + s252) / 3.0
    return mom252, mom_blend


def load_dataset(rf_source: str = "ndx_csv") -> Dataset:
    ndx_csv = os.path.join(DATA_DIR, "ndx_leveraged.csv")
    if not os.path.exists(ndx_csv):
        raise FileNotFoundError(f"Missing {ndx_csv}")

    rf_lookup = None
    if rf_source == "irx":
        if SCRIPT_DIR not in sys.path:
            sys.path.insert(0, SCRIPT_DIR)
        from rf_loader import build_rf_lookup

        rf_lookup = build_rf_lookup(DATA_DIR)

    dates: List[str] = []
    close: List[float] = []
    ndx_r: List[float] = []
    ndx_2l_r: List[float] = []
    ndx_3l_r: List[float] = []
    rf_d: List[float] = []
    rf_ann: List[float] = []
    er_d = 0.0095 / TRADING_DAYS_PER_YEAR

    with open(ndx_csv, "r", encoding="utf-8") as f:
        lines = [ln for ln in f if ln.strip() and not ln.strip().startswith("#")]
    for row in csv.DictReader(lines):
        d = row["Date"].strip()
        r_n = float(row["NDX_DailyReturn"]) / 100.0
        cl = float(row["NDX_Close"])
        if rf_lookup is not None:
            rf_pct, src = rf_lookup.lookup_with_source(d)
            if src in ("irx_exact", "irx_prior", "irx_carry"):
                r_ann = rf_pct / 100.0
                r_day = r_ann / TRADING_DAYS_PER_YEAR
                r_2l = 2.0 * r_n - r_day - er_d
                r_3l = 3.0 * r_n - 2.0 * r_day - er_d
            else:
                r_day = float(row["RF_Daily_Pct"]) / 100.0
                r_ann = float(row["RF_Annual_Pct"]) / 100.0
                r_2l = float(row["NDX2L_Adj_DailyReturn"]) / 100.0
                r_3l = float(row["NDX3L_Adj_DailyReturn"]) / 100.0
        else:
            r_day = float(row["RF_Daily_Pct"]) / 100.0
            r_ann = float(row["RF_Annual_Pct"]) / 100.0
            r_2l = float(row["NDX2L_Adj_DailyReturn"]) / 100.0
            r_3l = float(row["NDX3L_Adj_DailyReturn"]) / 100.0
        dates.append(d)
        close.append(cl)
        ndx_r.append(r_n)
        ndx_2l_r.append(r_2l)
        ndx_3l_r.append(r_3l)
        rf_d.append(r_day)
        rf_ann.append(r_ann)

    n = len(dates)
    rf_ann_lag = [rf_ann[i - 1] if i > 0 else rf_ann[0] for i in range(n)]
    hv5_lag = _lagged_hv(ndx_r, 5)
    hv10_lag = _lagged_hv(ndx_r, 10)
    hv21_lag = _lagged_hv(ndx_r, 21)
    hv125_lag = _lagged_hv(ndx_r, 125)
    down10_lag = _lagged_downside_vol(ndx_r, 10)
    down21_lag = _lagged_downside_vol(ndx_r, 21)
    down125_lag = _lagged_downside_vol(ndx_r, 125)
    sigma_dual_lag = [max(hv21_lag[i], hv125_lag[i], 0.04) for i in range(n)]
    sigma_down_dual_lag = [max(down21_lag[i], down125_lag[i], 0.04) for i in range(n)]
    sigma_cf63_lag = _lagged_cornish_fisher_vol(ndx_r, 63)
    sigma_ewma60_lag = _lagged_ewma_vol(ndx_r, com=60.0)
    mom252_lag, mom_blend_lag = _lagged_tsmom_signals(ndx_r, rf_d)

    # Load ^VXN (supports data/vxn_history.csv and data/VXN.csv)
    vxn_map: Dict[str, float] = {}
    for fname in ("vxn_history.csv", "VXN.csv", "volatility_indices.csv"):
        p = os.path.join(DATA_DIR, fname)
        if os.path.exists(p):
            with open(p, "r", encoding="utf-8") as f:
                for row in csv.DictReader(f):
                    d = (row.get("Date") or row.get("DATE") or "").strip()
                    v = (row.get("VXN_Close") or row.get("VXN") or row.get("Close") or "").strip()
                    if d and v:
                        try:
                            val = float(v)
                            if math.isfinite(val) and 1.0 <= val <= 200.0:
                                vxn_map[d] = val / 100.0
                        except ValueError:
                            continue
            if vxn_map:
                break

    vxn_available = len(vxn_map) > 100
    vxn_lag: List[Optional[float]] = [None] * n
    vxn_start_idx: Optional[int] = None
    if vxn_available:
        last_v: Optional[float] = None
        for i, d in enumerate(dates):
            vxn_lag[i] = last_v  # strictly t-1 close
            if last_v is not None and vxn_start_idx is None:
                vxn_start_idx = i
            if d in vxn_map:
                last_v = vxn_map[d]

    # Load CBOE ^SKEW (supports data/skew_history.csv and data/SKEW.csv)
    skew_map: Dict[str, float] = {}
    for fname in ("skew_history.csv", "SKEW.csv"):
        p = os.path.join(DATA_DIR, fname)
        if os.path.exists(p):
            with open(p, "r", encoding="utf-8") as f:
                for row in csv.DictReader(f):
                    d = (row.get("Date") or row.get("DATE") or "").strip()
                    v = (row.get("SKEW_Close") or row.get("SKEW") or row.get("Close") or "").strip()
                    if d and v:
                        try:
                            val = float(v)
                            if math.isfinite(val) and 80.0 <= val <= 250.0:
                                skew_map[d] = val
                        except ValueError:
                            continue
            if skew_map:
                break

    skew_available = len(skew_map) > 100
    skew10_lag: List[Optional[float]] = [None] * n
    skew_start_idx: Optional[int] = None
    if skew_available:
        buf: List[float] = []
        last_s: Optional[float] = None
        for i, d in enumerate(dates):
            if len(buf) >= 10:
                skew10_lag[i] = sum(buf[-10:]) / 10.0  # strictly t-1 close 10d average
                if skew_start_idx is None:
                    skew_start_idx = i
            if d in skew_map:
                last_s = skew_map[d]
            if last_s is not None:
                buf.append(last_s)

    return Dataset(
        dates=dates,
        close=close,
        ndx_r=ndx_r,
        ndx_2l_r=ndx_2l_r,
        ndx_3l_r=ndx_3l_r,
        rf_d=rf_d,
        rf_ann_lag=rf_ann_lag,
        hv5_lag=hv5_lag,
        hv10_lag=hv10_lag,
        hv21_lag=hv21_lag,
        hv125_lag=hv125_lag,
        down10_lag=down10_lag,
        down21_lag=down21_lag,
        down125_lag=down125_lag,
        sigma_dual_lag=sigma_dual_lag,
        sigma_down_dual_lag=sigma_down_dual_lag,
        sigma_cf63_lag=sigma_cf63_lag,
        sigma_ewma60_lag=sigma_ewma60_lag,
        mom252_lag=mom252_lag,
        mom_blend_lag=mom_blend_lag,
        vxn_lag=vxn_lag,
        vxn_available=vxn_available,
        vxn_start_idx=vxn_start_idx,
        skew10_lag=skew10_lag,
        skew_available=skew_available,
        skew_start_idx=skew_start_idx,
    )


# ─────────────────────────────────────────────────────────────────────────────
# 3. Adaptive Log-Kalman Filter (Model A Single-Sensor & Model B HV+VXN Fusion)
# ─────────────────────────────────────────────────────────────────────────────


@dataclass
class KFSpec:
    key: str
    label: str
    obs_window: int = 10
    phi: float = 0.98
    q_base: float = 0.0005
    q_crisis_mult: float = 25.0
    innov_thresh: float = 2.0
    x_bar_fixed: Optional[float] = math.log(0.22)
    asym_up_only: bool = True
    use_vxn: bool = False
    vrp_scale: float = 1.0  # 1.0 = full OOS VRP subtraction (spec), 0.0 = raw VXN
    r_vxn: float = 0.04


def compute_kalman_vol(D: Dataset, cfg: KFSpec) -> Tuple[List[float], float]:
    n = D.n
    hv_obs = D.hv5_lag if cfg.obs_window == 5 else D.hv10_lag
    bias_w, r_hv = chi2_log_std_moments(cfg.obs_window)
    x_hat = cfg.x_bar_fixed if cfg.x_bar_fixed is not None else math.log(0.22)
    p_hat = 0.05
    out = [0.22] * n
    exp_sum, exp_cnt = 0.0, 0
    vrp_sum, vrp_cnt = 0.0, 0
    crisis_days = 0

    for i in range(n):
        if i < max(2, cfg.obs_window):
            out[i] = max(0.04, math.exp(x_hat + 0.5 * p_hat))
            continue

        z_hv = math.log(max(hv_obs[i], 0.02)) - bias_w
        x_bar = cfg.x_bar_fixed if cfg.x_bar_fixed is not None else (
            exp_sum / exp_cnt if exp_cnt >= 60 else math.log(0.22)
        )
        x_pred = x_bar + cfg.phi * (x_hat - x_bar)
        p_base = (cfg.phi * cfg.phi) * p_hat + cfg.q_base

        e_hv = z_hv - x_pred
        sd_hv = math.sqrt(max(p_base + r_hv, 1e-12))
        trig = (e_hv > cfg.innov_thresh * sd_hv) if cfg.asym_up_only else (abs(e_hv) > cfg.innov_thresh * sd_hv)

        z_vxn: Optional[float] = None
        vx = D.vxn_lag[i] if (cfg.use_vxn and D.vxn_available) else None
        if vx is not None and vx > 0.02:
            a_vrp = ((vrp_sum / vrp_cnt) if vrp_cnt >= 30 else 0.12) * cfg.vrp_scale
            z_vxn = math.log(vx) - a_vrp
            e_vx = z_vxn - x_pred
            sd_vx = math.sqrt(max(p_base + cfg.r_vxn, 1e-12))
            v_trig = (e_vx > cfg.innov_thresh * sd_vx) if cfg.asym_up_only else (abs(e_vx) > cfg.innov_thresh * sd_vx)
            trig = trig or v_trig

        q_t = (cfg.q_crisis_mult * cfg.q_base) if trig else cfg.q_base
        if trig and i >= WARMUP_DAYS:
            crisis_days += 1
        p_pred = (cfg.phi * cfg.phi) * p_hat + q_t

        # Sensor 1: Realized HV
        k1 = p_pred / (p_pred + r_hv)
        x_hat = x_pred + k1 * (z_hv - x_pred)
        p_hat = (1.0 - k1) * p_pred

        # Sensor 2 (optional): Implied VXN
        if z_vxn is not None:
            k2 = p_hat / (p_hat + cfg.r_vxn)
            x_hat = x_hat + k2 * (z_vxn - x_hat)
            p_hat = (1.0 - k2) * p_hat
            vrp_sum += math.log(vx) - z_hv
            vrp_cnt += 1

        exp_sum += z_hv
        exp_cnt += 1
        out[i] = max(0.04, min(2.50, math.exp(x_hat + 0.5 * p_hat)))

    trig_pct = (crisis_days / max(1, n - WARMUP_DAYS)) * 100.0
    return out, trig_pct


def compute_downside_kf(
    D: Dataset,
    ref_kf: List[float],
    obs_window: int = 10,
    phi: float = 0.98,
    q_base: float = 0.0005,
    q_crisis_mult: float = 25.0,
    asym_up_only: bool = True,
) -> Tuple[List[float], float]:
    """
    Spec Estimator C (S6a): 1D Adaptive Log-KF on downside semi-volatility (sqrt(2) scaled),
    with strictly causal expanding mean-ratio calibration so unconditional mean matches `ref_kf`
    without ANY look-ahead bias.
    """
    n = D.n
    down_obs = D.down10_lag if obs_window == 10 else D.down21_lag
    # Downside semivariance over W days uses ~W/2 negative returns -> effective df ~ max(2, W/2)
    eff_w = max(4, obs_window // 2 + 1)
    bias_w, r_obs = chi2_log_std_moments(eff_w)
    x_bar = math.log(0.22)
    x_hat = x_bar
    p_hat = 0.05

    raw_out = [0.22] * n
    cal_out = [0.22] * n
    sum_ref = 0.0
    sum_raw = 0.0
    cal_cnt = 0
    crisis_days = 0

    for i in range(n):
        if i < max(2, obs_window):
            raw_out[i] = max(0.04, math.exp(x_hat + 0.5 * p_hat))
            cal_out[i] = raw_out[i]
            continue

        z_d = math.log(max(down_obs[i], 0.03)) - bias_w
        x_pred = x_bar + phi * (x_hat - x_bar)
        p_base = (phi * phi) * p_hat + q_base
        e_d = z_d - x_pred
        sd_d = math.sqrt(max(p_base + r_obs, 1e-12))
        trig = (e_d > 2.0 * sd_d) if asym_up_only else (abs(e_d) > 2.0 * sd_d)

        q_t = (q_crisis_mult * q_base) if trig else q_base
        if trig and i >= WARMUP_DAYS:
            crisis_days += 1
        p_pred = (phi * phi) * p_hat + q_t

        k1 = p_pred / (p_pred + r_obs)
        x_hat = x_pred + k1 * (z_d - x_pred)
        p_hat = (1.0 - k1) * p_pred

        v_raw = max(0.04, min(2.50, math.exp(x_hat + 0.5 * p_hat)))
        raw_out[i] = v_raw

        # Strictly causal expanding ratio calibration (computed using ONLY data <= i-1)
        scale = (sum_ref / sum_raw) if (cal_cnt >= 60 and sum_raw > 1e-6) else 1.0
        scale = max(0.75, min(1.35, scale))
        cal_out[i] = max(0.04, min(2.50, v_raw * scale))

        sum_ref += ref_kf[i]
        sum_raw += v_raw
        cal_cnt += 1

    trig_pct = (crisis_days / max(1, n - WARMUP_DAYS)) * 100.0
    return cal_out, trig_pct


# ─────────────────────────────────────────────────────────────────────────────
# 4. Unified Strategy Engine (S0 through S6b)
# ─────────────────────────────────────────────────────────────────────────────


@dataclass
class StratDef:
    key: str
    code: str           # S0, S1a, S1b, S2a, S2b, S3a, S3b, S4, S5a, S5b, S6a, S6b
    name: str
    kind: str           # "bh" | "drift_b12" | "smart_433" | "rate_kelly" | "lo" | "rate_lo" | "tsmom_classic" | "tsmom_blend"
    vol_key: str        # key into vol_map
    vol_label: str
    deadband: float = 0.15
    mu: float = 0.16
    kelly_k: float = 0.50
    borrow_spread: float = 0.0075
    vol_target: float = 0.28
    sr_target: float = 0.65
    l_max: float = 1.60
    skew_thresh: Optional[float] = None      # S6b: if skew10_lag > thresh -> cap L_max at 1.0x
    skew_low_vol_cap: Optional[float] = None # Optional: only trigger SKEW cap when sigma < cap (e.g. 0.22)
    tx_bps: float = 5.0
    color: str = "#38bdf8"


def beta_to_alloc(w: float) -> Tuple[float, float, float, float]:
    if not math.isfinite(w):
        w = 1.0
    w = max(0.0, min(3.0, w))
    if w <= 1.0:
        return (w, 0.0, 0.0, 1.0 - w)
    if w <= 2.0:
        return (2.0 - w, w - 1.0, 0.0, 0.0)
    return (0.0, 3.0 - w, w - 2.0, 0.0)


def compute_dynamic_beta(
    sp: StratDef,
    sig: float,
    rf_ann: float,
    mom252: float,
    mom_blend: float,
    skew10: Optional[float] = None,
) -> float:
    sig = max(sig if math.isfinite(sig) else 0.20, 0.04)
    rf = rf_ann if math.isfinite(rf_ann) else 0.04
    eff_l_max = sp.l_max
    if sp.skew_thresh is not None and skew10 is not None and skew10 > sp.skew_thresh:
        if sp.skew_low_vol_cap is None or sig < sp.skew_low_vol_cap:
            eff_l_max = min(eff_l_max, 1.0)

    k = sp.kind
    if k == "rate_kelly":
        v = sig * sig
        w_c = max(0.0, sp.kelly_k * (sp.mu - rf) / v)
        w_l = max(0.0, sp.kelly_k * (sp.mu - (rf + sp.borrow_spread)) / v)
        w = w_c if w_c <= 1.0 else (w_l if w_l > 1.0 else 1.0)
        return max(0.0, min(eff_l_max, w))
    if k == "mm":
        return max(0.0, min(eff_l_max, sp.vol_target / (sig * sig)))
    if k == "lo":
        return max(0.0, min(eff_l_max, sp.vol_target / sig))
    if k == "rate_lo":
        denom = sp.sr_target * sig
        w_c = max(0.0, (sp.mu - rf) / denom)
        w_l = max(0.0, (sp.mu - (rf + sp.borrow_spread)) / denom)
        w = w_c if w_c <= 1.0 else (w_l if w_l > 1.0 else 1.0)
        return max(0.0, min(eff_l_max, w))
    if k == "tsmom_classic":
        return mom252 * max(0.0, min(eff_l_max, sp.vol_target / sig))
    if k == "tsmom_blend":
        return mom_blend * max(0.0, min(eff_l_max, sp.vol_target / sig))
    return 1.0


def simulate_historical(
    D: Dataset,
    vol_arr: List[float],
    sp: StratDef,
    start_date: Optional[str] = None,
    record_daily: bool = False,
) -> Dict[str, Any]:
    s_idx = WARMUP_DAYS
    if start_date is not None:
        for i in range(WARMUP_DAYS, D.n):
            if D.dates[i] >= start_date:
                s_idx = i
                break
    length = D.n - s_idx
    yrs = length / TRADING_DAYS_PER_YEAR
    tx_rate = sp.tx_bps / 10000.0
    is_dyn = sp.kind in ("rate_kelly", "mm", "lo", "rate_lo", "tsmom_classic", "tsmom_blend")

    if sp.kind == "drift_b12":
        v0, v1, v2, v3 = 80.0, 20.0, 0.0, 0.0
    elif sp.kind == "smart_433":
        v0, v1, v2, v3 = 40.0, 30.0, 0.0, 30.0
    elif sp.kind == "bh_2x":
        v0, v1, v2, v3 = 0.0, 100.0, 0.0, 0.0
    else:
        v0, v1, v2, v3 = 100.0, 0.0, 0.0, 0.0

    ys1 = v1
    days_since = 0
    prev_tv = 100.0
    peak = 100.0
    max_dd = 0.0
    trade_cnt = 0
    to_sum = 0.0
    sum_r = sum_r2 = sum_ex = sum_ex2 = down_sq = beta_sum = 0.0

    eq_daily = [0.0] * length if record_daily else None
    beta_daily = [0.0] * length if record_daily else None

    for i in range(length):
        ri = s_idx + i
        if is_dyn:
            gross = v0 + v1 + v2 + v3
            w_tgt = compute_dynamic_beta(
                sp, vol_arr[ri], D.rf_ann_lag[ri], D.mom252_lag[ri], D.mom_blend_lag[ri], D.skew10_lag[ri]
            )
            cur_b = (v0 + 2.0 * v1 + 3.0 * v2) / gross if gross > 1e-9 else 0.0
            if i == 0 or abs(w_tgt - cur_b) >= sp.deadband:
                t0, t1, t2, t3 = beta_to_alloc(w_tgt)
                to_abs = 0.5 * (
                    abs(gross * t0 - v0) + abs(gross * t1 - v1) +
                    abs(gross * t2 - v2) + abs(gross * t3 - v3)
                )
                g2 = gross if i == 0 else max(0.0, gross - to_abs * tx_rate)
                v0, v1, v2, v3 = g2 * t0, g2 * t1, g2 * t2, g2 * t3
                if i > 0:
                    trade_cnt += 1
                    to_sum += to_abs / max(gross, 1e-9)

        # Realize day ri returns
        v0 = max(0.0, v0 * (1.0 + D.ndx_r[ri]))
        v1 = max(0.0, v1 * (1.0 + D.ndx_2l_r[ri]))
        v2 = max(0.0, v2 * (1.0 + D.ndx_3l_r[ri]))
        v3 *= (1.0 + D.rf_d[ri])
        days_since += 1

        tv = max(1e-9, v0 + v1 + v2 + v3)
        b = (v0 + 2.0 * v1 + 3.0 * v2) / tv
        beta_sum += b

        # Traditional S1 post-close rebalance rules
        if sp.kind == "drift_b12":
            if days_since >= 5 and abs(b - 1.20) > 0.05:
                nw0, nw1 = tv * 0.80, tv * 0.20
                to_abs = 0.5 * (abs(nw0 - v0) + abs(nw1 - v1))
                g2 = max(0.0, tv - to_abs * tx_rate)
                v0, v1, v2, v3 = g2 * 0.80, g2 * 0.20, 0.0, 0.0
                days_since = 0
                trade_cnt += 1
                to_sum += to_abs / tv
        elif sp.kind == "smart_433":
            if (i + 1) % TRADING_DAYS_PER_YEAR == 0:
                # 433 Smart: 1x untouched; up year -> sell 30% of 2x gain to cash; down year -> buy 2% of NAV from cash into 2x
                if v1 > ys1:
                    move = (v1 - ys1) * 0.30
                    cost = move * tx_rate
                    v1 = max(0.0, v1 - move)
                    v3 = max(0.0, v3 + move - cost)
                else:
                    move = min(tv * 0.02, v3)
                    cost = move * tx_rate
                    v3 = max(0.0, v3 - move)
                    v1 = max(0.0, v1 + move - cost)
                if move > 1e-9:
                    trade_cnt += 1
                    to_sum += move / tv
                ys1 = v1

        tv = max(1e-9, v0 + v1 + v2 + v3)
        r_p = tv / prev_tv - 1.0
        ex = r_p - D.rf_d[ri]
        sum_r += r_p
        sum_r2 += r_p * r_p
        sum_ex += ex
        sum_ex2 += ex * ex
        if ex < 0.0:
            down_sq += ex * ex
        prev_tv = tv
        if tv > peak:
            peak = tv
        else:
            dd = (peak - tv) / peak
            if dd > max_dd:
                max_dd = dd

        if record_daily:
            eq_daily[i] = tv / 100.0
            beta_daily[i] = (v0 + 2.0 * v1 + 3.0 * v2) / tv

    end_mul = prev_tv / 100.0
    cagr = (math.pow(max(end_mul, 1e-9), 1.0 / yrs) - 1.0) * 100.0
    mean_r = sum_r / length
    vol = math.sqrt(max(0.0, (sum_r2 - length * mean_r * mean_r) / max(length - 1, 1)) * 252.0) * 100.0
    mean_ex = sum_ex / length
    var_ex = max(0.0, (sum_ex2 - length * mean_ex * mean_ex) / max(length - 1, 1))
    sharpe = (mean_ex / math.sqrt(var_ex)) * SQRT_252 if var_ex > 1e-18 else 0.0
    down_dev = math.sqrt(down_sq / length) * SQRT_252
    sortino = (mean_ex * 252.0) / down_dev if down_dev > 1e-12 else 0.0
    calmar = (cagr / 100.0) / max_dd if max_dd > 1e-9 else 0.0

    res: Dict[str, Any] = {
        "start_date": D.dates[s_idx],
        "end_date": D.dates[-1],
        "years": yrs,
        "end_mul": end_mul,
        "cagr": cagr,
        "vol": vol,
        "sharpe": sharpe,
        "sortino": sortino,
        "calmar": calmar,
        "mdd": max_dd * 100.0,
        "avg_beta": beta_sum / length,
        "trades_per_yr": trade_cnt / yrs,
        "ann_turnover_pct": (to_sum / yrs) * 100.0,
    }
    if record_daily:
        res["dates"] = D.dates[s_idx:]
        res["eq"] = eq_daily
        res["beta"] = beta_daily
    return res


# ─────────────────────────────────────────────────────────────────────────────
# 5. Joint-Row Stationary Block Bootstrap (Multiprocessing)
# ─────────────────────────────────────────────────────────────────────────────

_GB: Dict[str, Any] = {}


def _init_worker(payload: Dict[str, Any]) -> None:
    global _GB
    _GB = payload


def _gen_paths(n_total: int, min_idx: int, sims: int, years: int, block_len: int, seed: int) -> List[List[int]]:
    rng = random.Random(seed)
    days = years * TRADING_DAYS_PER_YEAR
    p_jump = 1.0 / max(1, block_len)
    span = n_total - min_idx
    paths: List[List[int]] = []
    for _ in range(sims):
        seq = [0] * days
        cur = min_idx
        for d in range(days):
            if d == 0 or rng.random() < p_jump:
                cur = min_idx + int(rng.random() * span)
            else:
                cur += 1
                if cur >= n_total:
                    cur = min_idx
            seq[d] = cur
        paths.append(seq)
    return paths


def _pct(arr: List[float], p: float) -> float:
    return arr[min(len(arr) - 1, max(0, int((p / 100.0) * len(arr))))]


def _run_boot_one(sp: StratDef) -> Tuple[str, Dict[str, Any]]:
    ndx_r = _GB["ndx_r"]
    r2l = _GB["r2l"]
    r3l = _GB["r3l"]
    rf_d = _GB["rf_d"]
    rf_ann = _GB["rf_ann"]
    mom252 = _GB["mom252"]
    mom_blend = _GB["mom_blend"]
    skew10 = _GB["skew10"]
    vol_arr = _GB["vol_map"][sp.vol_key]
    paths = _GB["paths"]
    years = _GB["years"]

    sims = len(paths)
    days = years * TRADING_DAYS_PER_YEAR
    tx_rate = sp.tx_bps / 10000.0
    is_dyn = sp.kind in ("rate_kelly", "mm", "lo", "rate_lo", "tsmom_classic", "tsmom_blend")
    band = sp.deadband

    n_rows = len(ndx_r)
    wt_tbl = [
        compute_dynamic_beta(sp, vol_arr[i], rf_ann[i], mom252[i], mom_blend[i], skew10[i]) if is_dyn else 1.0
        for i in range(n_rows)
    ]

    c_raw = [0.0] * sims
    s_raw = [0.0] * sims
    m_raw = [0.0] * sims
    to_raw = [0.0] * sims

    for s in range(sims):
        seq = paths[s]
        if sp.kind == "drift_b12":
            v0, v1, v2, v3 = 80.0, 20.0, 0.0, 0.0
        elif sp.kind == "smart_433":
            v0, v1, v2, v3 = 40.0, 30.0, 0.0, 30.0
        elif sp.kind == "bh_2x":
            v0, v1, v2, v3 = 0.0, 100.0, 0.0, 0.0
        else:
            v0, v1, v2, v3 = 100.0, 0.0, 0.0, 0.0
        ys1 = v1
        days_since = 0
        prev_tv = 100.0
        peak = 100.0
        max_dd = 0.0
        s_ex = s_ex2 = to_s = 0.0

        for d in range(days):
            ri = seq[d]
            if is_dyn:
                g = v0 + v1 + v2 + v3
                wt = wt_tbl[ri]
                cb = (v0 + 2.0 * v1 + 3.0 * v2) / g if g > 1e-9 else 0.0
                if d == 0 or abs(wt - cb) >= band:
                    if wt <= 1.0:
                        t0, t1, t2, t3 = wt, 0.0, 0.0, 1.0 - wt
                    elif wt <= 2.0:
                        t0, t1, t2, t3 = 2.0 - wt, wt - 1.0, 0.0, 0.0
                    else:
                        t0, t1, t2, t3 = 0.0, 3.0 - wt, wt - 2.0, 0.0
                    to_abs = 0.5 * (abs(g * t0 - v0) + abs(g * t1 - v1) + abs(g * t2 - v2) + abs(g * t3 - v3))
                    g2 = g if d == 0 else max(0.0, g - to_abs * tx_rate)
                    v0, v1, v2, v3 = g2 * t0, g2 * t1, g2 * t2, g2 * t3
                    if d > 0:
                        to_s += to_abs / max(g, 1e-9)

            v0 *= 1.0 + ndx_r[ri]
            if v0 < 0.0:
                v0 = 0.0
            v1 *= 1.0 + r2l[ri]
            if v1 < 0.0:
                v1 = 0.0
            v2 *= 1.0 + r3l[ri]
            if v2 < 0.0:
                v2 = 0.0
            v3 *= 1.0 + rf_d[ri]
            days_since += 1

            tv = v0 + v1 + v2 + v3
            if tv <= 1e-9:
                prev_tv = 1e-9
                max_dd = 1.0
                break
            if sp.kind == "drift_b12":
                cb = (v0 + 2.0 * v1 + 3.0 * v2) / tv
                if days_since >= 5 and abs(cb - 1.20) > 0.05:
                    to_abs = 0.5 * (abs(tv * 0.80 - v0) + abs(tv * 0.20 - v1))
                    g2 = max(0.0, tv - to_abs * tx_rate)
                    v0, v1, v2, v3 = g2 * 0.80, g2 * 0.20, 0.0, 0.0
                    days_since = 0
                    to_s += to_abs / tv
            elif sp.kind == "smart_433" and (d + 1) % TRADING_DAYS_PER_YEAR == 0:
                if v1 > ys1:
                    mv = (v1 - ys1) * 0.30
                    v1 = max(0.0, v1 - mv)
                    v3 = max(0.0, v3 + mv - mv * tx_rate)
                else:
                    mv = min(tv * 0.02, v3)
                    v3 = max(0.0, v3 - mv)
                    v1 = max(0.0, v1 + mv - mv * tx_rate)
                to_s += mv / tv
                ys1 = v1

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
        m_ex = s_ex / days
        v_ex = max(0.0, (s_ex2 - days * m_ex * m_ex) / max(days - 1, 1))
        s_raw[s] = (m_ex / math.sqrt(v_ex)) * SQRT_252 if v_ex > 1e-18 else 0.0
        m_raw[s] = max_dd * 100.0
        to_raw[s] = (to_s / years) * 100.0

    cs, ss, ms, ts = sorted(c_raw), sorted(s_raw), sorted(m_raw), sorted(to_raw)
    return sp.key, {
        "cagr_p5": _pct(cs, 5), "cagr_p25": _pct(cs, 25), "cagr_p50": _pct(cs, 50), "cagr_p75": _pct(cs, 75), "cagr_p95": _pct(cs, 95),
        "sharpe_p5": _pct(ss, 5), "sharpe_p25": _pct(ss, 25), "sharpe_p50": _pct(ss, 50), "sharpe_p75": _pct(ss, 75), "sharpe_p95": _pct(ss, 95),
        "mdd_p5": _pct(ms, 5), "mdd_p25": _pct(ms, 25), "mdd_p50": _pct(ms, 50), "mdd_p75": _pct(ms, 75), "mdd_p95": _pct(ms, 95),
        "to_p50": _pct(ts, 50),
        "c_raw": c_raw, "s_raw": s_raw, "m_raw": m_raw,
    }


# ─────────────────────────────────────────────────────────────────────────────
# 6. Five Major Crises Stress Test (Exact Spec: Days to w_t < 0.60)
# ─────────────────────────────────────────────────────────────────────────────

CRISES = [
    ("1987_crash", "1987 黑色星期一", "1987-08-25", "1987-12-31"),
    ("2000_dotcom", "2000–2002 網路泡沫", "2000-03-27", "2002-10-09"),
    ("2008_gfc", "2008 金融海嘯", "2007-10-31", "2009-03-09"),
    ("2020_covid", "2020 疫情熔斷", "2020-02-19", "2020-06-30"),
    ("2022_hiking", "2022 升息熊市", "2021-11-19", "2022-12-28"),
]


def eval_crisis(hist: Dict[str, Any], sd: str, ed: str) -> Dict[str, Any]:
    dates, eq, beta = hist["dates"], hist["eq"], hist["beta"]
    si = next((i for i, d in enumerate(dates) if d >= sd), None)
    ei = None
    for i, d in enumerate(dates):
        if d <= ed:
            ei = i
    if si is None or ei is None or ei <= si:
        return {}
    base = eq[si - 1] if si > 0 else eq[si]
    peak = base
    max_dd = 0.0
    min_b = 9.9
    days_lt_06: Optional[int] = None
    days_le_10: Optional[int] = None
    for i in range(si, ei + 1):
        v = eq[i]
        if v > peak:
            peak = v
        else:
            dd = (peak - v) / peak
            if dd > max_dd:
                max_dd = dd
        b = beta[i]
        if b < min_b:
            min_b = b
        off = i - si
        if days_le_10 is None and b <= 1.00:
            days_le_10 = off
        if days_lt_06 is None and b < 0.60:
            days_lt_06 = off
    return {
        "ret": (eq[ei] / base - 1.0) * 100.0,
        "mdd": max_dd * 100.0,
        "min_b": min_b,
        "days_le_10": days_le_10,
        "days_lt_06": days_lt_06,
    }


# ─────────────────────────────────────────────────────────────────────────────
# 7. Standalone HTML Report Generator (reports/strategy_comparison.html)
# ─────────────────────────────────────────────────────────────────────────────


def _ds(dates: List[str], series: Dict[str, List[float]], max_pts: int = 520) -> Tuple[List[str], Dict[str, List[float]]]:
    n = len(dates)
    stride = max(1, n // max_pts)
    idxs = list(range(0, n, stride))
    if idxs[-1] != n - 1:
        idxs.append(n - 1)
    return [dates[i] for i in idxs], {
        k: [round(v[i], 4) if v[i] is not None else None for i in idxs]
        for k, v in series.items()
    }


def write_html_report(
    out_path: str,
    D: Dataset,
    vol_map: Dict[str, List[float]],
    specs: List[StratDef],
    hist_full: Dict[str, Dict[str, Any]],
    hist_2001: Dict[str, Dict[str, Any]],
    boot_full: Dict[str, Dict[str, Any]],
    boot_2001: Dict[str, Dict[str, Any]],
    crisis_map: Dict[str, Dict[str, Dict[str, Any]]],
    meta: Dict[str, Any],
) -> None:
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    ref_dates = hist_full["s0_bh"]["dates"]
    headline_keys = [
        "s0_bh", "s1b_433", "s2a_rk_dual", "s2b_rk_kfs", "s2b_rk_kff",
        "s6a_rk_dkfs", "s6a_rk_ddual", "s6a_rk_cf",
        "s3a_lo28_dual", "s3b_lo28_kfs", "s6a_lo28_dkfs",
        "s4_rlo_065_dual", "s6a_rlo065_dkfs",
        "s5a_tsmom_ewma", "s5b_tsmom_kfs",
    ]
    sp_map = {s.key: s for s in specs}
    headline_keys = [k for k in headline_keys if k in hist_full]

    d_eq, eq_ds = _ds(ref_dates, {k: hist_full[k]["eq"] for k in headline_keys}, max_pts=520)
    d_vol, vol_ds = _ds(
        D.dates[WARMUP_DAYS:],
        {
            "dual": [v * 100.0 for v in vol_map["dual_hv"][WARMUP_DAYS:]],
            "kfs": [v * 100.0 for v in vol_map["kf_smooth"][WARMUP_DAYS:]],
            "dkfs": [v * 100.0 for v in vol_map["down_kf_smooth"][WARMUP_DAYS:]],
            "cf63": [v * 100.0 for v in vol_map["cf63"][WARMUP_DAYS:]],
            "vxn": [round(v * 100.0, 2) if v is not None else None for v in D.vxn_lag[WARMUP_DAYS:]],
        },
        max_pts=560,
    )
    beta_keys = ["s1b_433", "s2a_rk_dual", "s2b_rk_kfs", "s6a_rk_dkfs", "s3b_lo28_kfs", "s5b_tsmom_kfs"]
    beta_keys = [k for k in beta_keys if k in hist_full]
    d_beta, beta_ds = _ds(ref_dates, {k: hist_full[k]["beta"] for k in beta_keys}, max_pts=540)

    def make_rows() -> str:
        rows = []
        for s in specs:
            h = hist_full[s.key]
            h01 = hist_2001[s.key]
            bf = boot_full[s.key]
            b01 = boot_2001.get(s.key)
            hi = ' class="hi"' if s.key in ("s2b_rk_kfs", "s2b_rk_kff", "s2a_rk_dual", "s5a_tsmom_ewma", "s5b_tsmom_kfs") else ""
            mc_f = f"{bf['cagr_p5']:.1f} / {bf['cagr_p50']:.1f} / {bf['cagr_p95']:.1f}%"
            mc_s = f"{bf['sharpe_p5']:.2f} / {bf['sharpe_p50']:.2f} / {bf['sharpe_p95']:.2f}"
            mc_m = f"-{bf['mdd_p50']:.1f}% / -{bf['mdd_p95']:.1f}%"
            s01 = f"{h01['cagr']:.2f}% / {h01['sharpe']:.3f} / -{h01['mdd']:.1f}%"
            mc01 = f"{b01['sharpe_p50']:.2f}" if b01 else "—"
            rows.append(
                f"<tr{hi}><td><span class='code'>{s.code}</span> <strong>{s.name}</strong> <span class='dim'>[{s.vol_label}]</span></td>"
                f"<td>{h['cagr']:.2f}%</td><td>{h['vol']:.1f}%</td><td><strong>{h['sharpe']:.3f}</strong></td>"
                f"<td>{h['sortino']:.3f}</td><td>{h['calmar']:.3f}</td><td class='neg'>-{h['mdd']:.1f}%</td>"
                f"<td>{h['avg_beta']:.2f}×</td><td>{h['trades_per_yr']:.1f}</td><td>{h['ann_turnover_pct']:.0f}%</td>"
                f"<td>{s01}</td><td>{mc_f}</td><td><strong>{mc_s}</strong></td><td>{mc_m}</td><td>{mc01}</td></tr>"
            )
        return "\n".join(rows)

    def make_crisis_rows() -> str:
        c_keys = ["s0_bh", "s1b_433", "s2a_rk_dual", "s2b_rk_kfs", "s3a_lo28_dual", "s3b_lo28_kfs", "s4_rlo_065_kfs", "s5a_tsmom_ewma", "s5b_tsmom_kfs"]
        c_keys = [k for k in c_keys if k in hist_full]
        rows = []
        for cid, clbl, sd, ed in CRISES:
            for idx_k, k in enumerate(c_keys):
                c = crisis_map[cid][k]
                sp = sp_map[k]
                d06 = f"{c['days_lt_06']}d" if c["days_lt_06"] is not None else "未達"
                d10 = f"{c['days_le_10']}d" if c["days_le_10"] is not None else "—"
                cell = f"<td rowspan='{len(c_keys)}'><strong>{clbl}</strong><br><span class='dim'>{sd} ~ {ed}</span></td>" if idx_k == 0 else ""
                rows.append(
                    f"<tr>{cell}<td><span class='code'>{sp.code}</span> {sp.name} <span class='dim'>[{sp.vol_label}]</span></td>"
                    f"<td class='{'pos' if c['ret']>=0 else 'neg'}'>{c['ret']:+.1f}%</td>"
                    f"<td class='neg'>-{c['mdd']:.1f}%</td><td>{d10}</td><td><strong>{d06}</strong></td><td>{c['min_b']:.2f}×</td></tr>"
                )
        return "\n".join(rows)

    payload = json.dumps({
        "eqDates": d_eq,
        "eqSeries": [
            {
                "label": f"{sp_map[k].code} {sp_map[k].name} [{sp_map[k].vol_label}]",
                "color": sp_map[k].color,
                "dashed": k in ("s0_bh", "s1b_433", "s2a_rk_dual", "s3a_lo28_dual"),
                "data": eq_ds[k],
            }
            for k in headline_keys
        ],
        "volDates": d_vol,
        "vol": vol_ds,
        "betaDates": d_beta,
        "betaSeries": [
            {"label": f"{sp_map[k].code} {sp_map[k].name}", "color": sp_map[k].color, "data": beta_ds[k]}
            for k in beta_keys
        ],
        "bootBox": [
            {
                "label": f"{sp_map[k].code} {sp_map[k].name}",
                "cagr": [round(boot_full[k]["cagr_p5"], 2), round(boot_full[k]["cagr_p25"], 2), round(boot_full[k]["cagr_p50"], 2), round(boot_full[k]["cagr_p75"], 2), round(boot_full[k]["cagr_p95"], 2)],
                "sharpe": [round(boot_full[k]["sharpe_p5"], 3), round(boot_full[k]["sharpe_p25"], 3), round(boot_full[k]["sharpe_p50"], 3), round(boot_full[k]["sharpe_p75"], 3), round(boot_full[k]["sharpe_p95"], 3)],
                "mdd": [round(boot_full[k]["mdd_p5"], 1), round(boot_full[k]["mdd_p25"], 1), round(boot_full[k]["mdd_p50"], 1), round(boot_full[k]["mdd_p75"], 1), round(boot_full[k]["mdd_p95"], 1)],
            }
            for k in headline_keys
        ],
    }, ensure_ascii=False)

    html = f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>NDX 動態波動率、利率與 AQR TSMOM 策略基準對照報告 (S0–S5b)</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.3/dist/chart.umd.min.js"></script>
<style>
  :root {{ --bg:#0b1120; --panel:#111827; --card:#1e293b; --border:#334155; --text:#e2e8f0; --dim:#94a3b8; --accent:#38bdf8; --green:#22c55e; --red:#fb7185; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; padding:24px; background:var(--bg); color:var(--text); font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Noto Sans TC",sans-serif; line-height:1.5; }}
  .wrap {{ max-width:1500px; margin:0 auto; }}
  h1 {{ font-size:1.6rem; margin:0 0 6px; }}
  h2 {{ font-size:1.15rem; margin:26px 0 10px; color:var(--accent); border-left:3px solid var(--accent); padding-left:10px; }}
  .sub {{ color:var(--dim); font-size:0.88rem; margin-bottom:16px; }}
  .panel {{ background:var(--panel); border:1px solid var(--border); border-radius:12px; padding:16px; margin-bottom:18px; }}
  .box {{ position:relative; height:400px; width:100%; }}
  .box-sm {{ position:relative; height:320px; width:100%; }}
  .grid2 {{ display:grid; grid-template-columns:1fr 1fr; gap:16px; }}
  @media (max-width:1000px) {{ .grid2 {{ grid-template-columns:1fr; }} }}
  table {{ width:100%; border-collapse:collapse; font-size:0.81rem; }}
  th, td {{ padding:7px 8px; border-bottom:1px solid var(--border); text-align:right; white-space:nowrap; }}
  th:first-child, td:first-child {{ text-align:left; white-space:normal; }}
  th {{ background:#0f172a; color:var(--dim); position:sticky; top:0; }}
  tr.hi {{ background:rgba(56,189,248,0.08); }}
  tr:hover {{ background:rgba(148,163,184,0.06); }}
  .tbl {{ overflow-x:auto; }}
  .code {{ display:inline-block; padding:1px 6px; border-radius:4px; background:rgba(56,189,248,0.16); color:#38bdf8; font-weight:700; font-size:0.72rem; margin-right:4px; }}
  .dim {{ color:var(--dim); font-size:0.76rem; }}
  .pos {{ color:var(--green); font-weight:600; }}
  .neg {{ color:var(--red); font-weight:600; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>NDX 動態波動率、利率調倉與 AQR TSMOM 基準驗證報告（S0–S5b）</h1>
  <div class="sub">
    回測區間：{meta['start']} ~ {meta['end']}（{meta['years']:.1f} 年，252 日完整暖機後起算）｜
    VXN 融合區間：2001-01-24 至今（{'已載入 real ^VXN' if meta['vxn'] else '未載入'}）｜
    單邊成本：5 bps ｜ 融資利差：0.75% ｜ Stationary Block Bootstrap：{meta['sims']:,} 次 × {meta['mc_years']} 年 (L={meta['block_len']})
  </div>

  <h2>1. 完整策略矩陣對照表（1986–2026 ＆ 2001–2026 ＋ 配對 Bootstrap）</h2>
  <div class="panel tbl">
    <table>
      <thead>
        <tr>
          <th>策略與波動率核心</th><th>CAGR</th><th>波動率</th><th>Sharpe</th><th>Sortino</th><th>Calmar</th><th>MDD</th>
          <th>均Beta</th><th>調倉/年</th><th>換手率</th><th>2001–26 (CAGR/Shrp/MDD)</th>
          <th>MC CAGR (P5/50/95)</th><th>MC Sharpe (P5/50/95)</th><th>MC MDD (50/95)</th><th>01MC Shrp</th>
        </tr>
      </thead>
      <tbody>{make_rows()}</tbody>
    </table>
  </div>

  <h2>2. 對數累積淨值曲線對比（1986–2026）</h2>
  <div class="panel"><div class="box"><canvas id="cEq"></canvas></div></div>

  <h2>3. 波動率估計平滑度（σ_dual vs σ̂_KF vs EWMA60 vs ^VXN）＆ 有效 Beta 軌跡</h2>
  <div class="grid2">
    <div class="panel"><div class="box-sm"><canvas id="cVol"></canvas></div></div>
    <div class="panel"><div class="box-sm"><canvas id="cBeta"></canvas></div></div>
  </div>

  <h2>4. Stationary Block Bootstrap 分佈對比（CAGR P5–P95 與 IQR 區間）</h2>
  <div class="grid2">
    <div class="panel"><div class="box-sm"><canvas id="cBootCagr"></canvas></div></div>
    <div class="panel"><div class="box-sm"><canvas id="cBootMdd"></canvas></div></div>
  </div>

  <h2>5. 五大歷史危機壓力測試（區間報酬、MDD、降至防禦水位 w_t &lt; 0.6 所需天數）</h2>
  <div class="panel tbl">
    <table>
      <thead>
        <tr><th>危機區間</th><th>策略</th><th>區間報酬</th><th>區間 MDD</th><th>降至 ≤1.0×</th><th>降至 &lt;0.6×</th><th>最低 Beta</th></tr>
      </thead>
      <tbody>{make_crisis_rows()}</tbody>
    </table>
  </div>
</div>

<script>
const P = {payload};
const G = 'rgba(148,163,184,0.12)', T = '#94a3b8';

new Chart(document.getElementById('cEq'), {{
  type: 'line',
  data: {{
    labels: P.eqDates,
    datasets: P.eqSeries.map(s => ({{
      label: s.label, data: s.data, borderColor: s.color,
      borderWidth: s.dashed ? 1.5 : 2.1, borderDash: s.dashed ? [5,3] : [], pointRadius: 0
    }}))
  }},
  options: {{
    responsive:true, maintainAspectRatio:false, interaction:{{mode:'index',intersect:false}},
    scales:{{ x:{{ticks:{{color:T,maxTicksLimit:12}},grid:{{color:G}}}}, y:{{type:'logarithmic',ticks:{{color:T}},grid:{{color:G}}}} }},
    plugins:{{ legend:{{labels:{{color:'#e2e8f0',font:{{size:11}}}}}} }}
  }}
}});

new Chart(document.getElementById('cVol'), {{
  type: 'line',
  data: {{
    labels: P.volDates,
    datasets: [
      {{ label:'Dual-HV (%)', data:P.vol.dual, borderColor:'#f59e0b', borderWidth:1.5, borderDash:[4,3], pointRadius:0 }},
      {{ label:'Adaptive Log-KF (%)', data:P.vol.kfs, borderColor:'#38bdf8', borderWidth:2.0, pointRadius:0 }},
      {{ label:'Downside Semi-Vol KF (%)', data:P.vol.dkfs, borderColor:'#22c55e', borderWidth:2.0, pointRadius:0 }},
      {{ label:'Cornish-Fisher 3/4階 (%)', data:P.vol.cf63, borderColor:'rgba(167,139,250,0.65)', borderWidth:1.2, pointRadius:0 }},
      {{ label:'^VXN 隱含波動 (%)', data:P.vol.vxn, borderColor:'rgba(244,114,182,0.5)', borderWidth:1.1, pointRadius:0 }}
    ]
  }},
  options: {{
    responsive:true, maintainAspectRatio:false,
    scales:{{ x:{{ticks:{{color:T,maxTicksLimit:10}},grid:{{color:G}}}}, y:{{ticks:{{color:T,callback:v=>v+'%'}},grid:{{color:G}}}} }},
    plugins:{{ title:{{display:true,text:'波動率與高階半波動估計器平滑度對比 (%)',color:'#e2e8f0'}}, legend:{{labels:{{color:'#e2e8f0',font:{{size:11}}}}}} }}
  }}
}});

new Chart(document.getElementById('cBeta'), {{
  type: 'line',
  data: {{
    labels: P.betaDates,
    datasets: P.betaSeries.map(s => ({{ label:s.label, data:s.data, borderColor:s.color, borderWidth:1.6, pointRadius:0 }}))
  }},
  options: {{
    responsive:true, maintainAspectRatio:false,
    scales:{{ x:{{ticks:{{color:T,maxTicksLimit:10}},grid:{{color:G}}}}, y:{{min:0,max:1.7,ticks:{{color:T,callback:v=>v.toFixed(1)+'×'}},grid:{{color:G}}}} }},
    plugins:{{ title:{{display:true,text:'歷史動態有效 Beta 曝險軌跡對比',color:'#e2e8f0'}}, legend:{{labels:{{color:'#e2e8f0',font:{{size:11}}}}}} }}
  }}
}});

// Floating range bars (P5–P95 outer, P25–P75 IQR inner, P50 point)
new Chart(document.getElementById('cBootCagr'), {{
  type: 'bar',
  data: {{
    labels: P.bootBox.map(x => x.label),
    datasets: [
      {{ label:'P5–P95 範圍', data:P.bootBox.map(x => [x.cagr[0], x.cagr[4]]), backgroundColor:'rgba(56,189,248,0.28)', borderColor:'#38bdf8', borderWidth:1, borderSkipped:false }},
      {{ label:'P25–P75 (IQR)', data:P.bootBox.map(x => [x.cagr[1], x.cagr[3]]), backgroundColor:'rgba(34,197,94,0.65)', borderColor:'#22c55e', borderWidth:1, borderSkipped:false }}
    ]
  }},
  options: {{
    responsive:true, maintainAspectRatio:false,
    scales:{{ x:{{stacked:true,ticks:{{color:T,font:{{size:10}}}},grid:{{color:G}}}}, y:{{ticks:{{color:T,callback:v=>v+'%'}},grid:{{color:G}}}} }},
    plugins:{{ title:{{display:true,text:'20 年 Bootstrap CAGR 分佈（P5–P95 & IQR）',color:'#e2e8f0'}}, legend:{{labels:{{color:'#e2e8f0',font:{{size:11}}}}}} }}
  }}
}});

new Chart(document.getElementById('cBootMdd'), {{
  type: 'bar',
  data: {{
    labels: P.bootBox.map(x => x.label),
    datasets: [
      {{ label:'MDD P5–P95 範圍', data:P.bootBox.map(x => [x.mdd[0], x.mdd[4]]), backgroundColor:'rgba(251,113,133,0.28)', borderColor:'#fb7185', borderWidth:1, borderSkipped:false }},
      {{ label:'MDD P25–P75 (IQR)', data:P.bootBox.map(x => [x.mdd[1], x.mdd[3]]), backgroundColor:'rgba(245,158,11,0.65)', borderColor:'#f59e0b', borderWidth:1, borderSkipped:false }}
    ]
  }},
  options: {{
    responsive:true, maintainAspectRatio:false,
    scales:{{ x:{{stacked:true,ticks:{{color:T,font:{{size:10}}}},grid:{{color:G}}}}, y:{{ticks:{{color:T,callback:v=>'-'+v+'%'}},grid:{{color:G}}}} }},
    plugins:{{ title:{{display:true,text:'20 年 Bootstrap MDD 分佈（P5–P95 & IQR）',color:'#e2e8f0'}}, legend:{{labels:{{color:'#e2e8f0',font:{{size:11}}}}}} }}
  }}
}});
</script>
</body>
</html>
"""
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html)


# ─────────────────────────────────────────────────────────────────────────────
# 8. Main
# ─────────────────────────────────────────────────────────────────────────────


def main() -> None:
    ap = argparse.ArgumentParser(description="Benchmark S0-S6b NDX dynamic volatility, higher-moment tail risk & AQR TSMOM strategies")
    ap.add_argument("--sims", type=int, default=1000, help="Stationary Block Bootstrap simulations (default: 1000)")
    ap.add_argument("--mc-years", type=int, default=20, help="Bootstrap horizon in years (default: 20)")
    ap.add_argument("--block-len", type=int, default=126, help="Expected block length in days (default: 126)")
    ap.add_argument("--seed", type=int, default=20261214, help="RNG seed")
    ap.add_argument("--rf-source", choices=["ndx_csv", "irx"], default="ndx_csv")
    ap.add_argument("--workers", type=int, default=max(1, min(8, (os.cpu_count() or 2))))
    args = ap.parse_args()

    t0 = time.time()
    D = load_dataset(rf_source=args.rf_source)
    print(f"[Data] NDX: {D.n:,} rows ({D.dates[0]} ~ {D.dates[-1]}), warmup={WARMUP_DAYS}d -> start {D.dates[WARMUP_DAYS]}")
    print(f"[Data] ^VXN loaded:  {D.vxn_available}" + (f" (effective from {D.dates[D.vxn_start_idx]})" if D.vxn_start_idx else ""))
    print(f"[Data] ^SKEW loaded: {D.skew_available}" + (f" (effective from {D.dates[D.skew_start_idx]})" if D.skew_start_idx else " (not yet in data/skew_history.csv)"))

    # Build volatility & higher-moment estimators
    kf_smooth, tr_s = compute_kalman_vol(D, KFSpec("kf_smooth", "KF-Smooth↑(10d)", obs_window=10, phi=0.98, q_base=0.0005, q_crisis_mult=25.0, asym_up_only=True))
    kf_fast, tr_f = compute_kalman_vol(D, KFSpec("kf_fast", "KF-Fast(5d)", obs_window=5, phi=0.98, q_base=0.0040, q_crisis_mult=10.0, asym_up_only=False))
    kf_b_vrp, _ = compute_kalman_vol(D, KFSpec("kf_b_vrp", "KF-B(10d+VXN)", obs_window=10, phi=0.98, q_base=0.0005, q_crisis_mult=25.0, asym_up_only=True, use_vxn=True, vrp_scale=1.0))
    kf_b_raw, _ = compute_kalman_vol(D, KFSpec("kf_b_raw", "KF-B(10d+VXN,VRP=0)", obs_window=10, phi=0.98, q_base=0.0005, q_crisis_mult=25.0, asym_up_only=True, use_vxn=True, vrp_scale=0.0))

    # Estimator C (S6a): Downside Semivariance Adaptive Log-KF (causal mean-ratio aligned to kf_smooth)
    down_kf_smooth, tr_ds = compute_downside_kf(D, kf_smooth, obs_window=10, phi=0.98, q_base=0.0005, q_crisis_mult=25.0, asym_up_only=True)
    down_kf_fast, tr_df = compute_downside_kf(D, kf_fast, obs_window=10, phi=0.98, q_base=0.0025, q_crisis_mult=10.0, asym_up_only=False)

    vol_map = {
        "dual_hv": D.sigma_dual_lag,
        "ewma60": D.sigma_ewma60_lag,
        "kf_smooth": kf_smooth,
        "kf_fast": kf_fast,
        "kf_b_vrp": kf_b_vrp,
        "kf_b_raw": kf_b_raw,
        "down_kf_smooth": down_kf_smooth,
        "down_kf_fast": down_kf_fast,
        "down_dual_hv": D.sigma_down_dual_lag,
        "cf63": D.sigma_cf63_lag,
    }
    print(f"[KF] Crisis Q_t triggers: KF-Smooth↑={tr_s:.2f}%, KF-Fast={tr_f:.2f}%, Down-KF-Smooth↑={tr_ds:.2f}%, Down-KF-Fast={tr_df:.2f}%")
    # Quick diagnostic on unconditional means & daily jitter of higher-moment estimators
    print("\n=== 0. HIGHER-MOMENT ESTIMATOR DIAGNOSTICS (1986–2026) ===")
    for k_d, lbl_d in [
        ("dual_hv", "Dual-Window HV (對稱基準)"),
        ("down_dual_hv", "Dual-Down-HV (max Down21/125, ×√2)"),
        ("kf_smooth", "KF-Smooth↑ (對稱 10d)"),
        ("down_kf_smooth", "Down-KF-Smooth↑ (下檔半波動 10d)"),
        ("down_kf_fast", "Down-KF-Fast (下檔半波動快速版)"),
        ("cf63", "Cornish-Fisher 63d (直接硬算3/4階)"),
    ]:
        arr = vol_map[k_d][WARMUP_DAYS:]
        mv = sum(arr) / len(arr) * 100.0
        dj = sum(abs(arr[i] - arr[i - 1]) for i in range(1, len(arr))) / (len(arr) - 1) * 10000.0
        print(f"  {lbl_d:<36} | MeanVol {mv:5.2f}% | DailyJitter {dj:5.1f} bp")

    # Build full S0–S6b Strategy Matrix
    specs: List[StratDef] = [
        StratDef("s0_bh",           "S0a",  "Buy & Hold 原型 (1x NDX)",       "bh",            "dual_hv",        "無濾波",           color="#94a3b8"),
        StratDef("s0b_bh2x",        "S0b",  "Buy & Hold 單日2×槓桿 (2x NDX)", "bh_2x",         "dual_hv",        "無濾波(2×)",        color="#64748b"),
        StratDef("s1a_drift",       "S1a",  "B1.2 Drift (±0.05)",            "drift_b12",     "dual_hv",        "靜態偏移",         color="#fb7185"),
        StratDef("s1b_433",         "S1b",  "433 聰明再平衡 (↑30%/↓2%)",       "smart_433",     "dual_hv",        "年調棘輪",         color="#2dd4bf"),

        StratDef("s2a_rk_dual",     "S2a",  "Rate-Kelly (δ=15%)",            "rate_kelly",    "dual_hv",        "Dual-HV",          deadband=0.15, color="#f59e0b"),
        StratDef("s2b_rk_kfs",      "S2b",  "Rate-Kelly (δ=15%)",            "rate_kelly",    "kf_smooth",      "KF-Smooth↑(10d)",  deadband=0.15, color="#22c55e"),
        StratDef("s2b_rk_kff",      "S2b",  "Rate-Kelly (δ=15%)",            "rate_kelly",    "kf_fast",        "KF-Fast(5d)",      deadband=0.15, color="#10b981"),

        # S6a: Higher-moment Downside Semivariance & Cornish-Fisher on Rate-Kelly
        StratDef("s6a_rk_dkfs",     "S6a",  "Rate-Kelly 下檔半波動 (δ=15%)",  "rate_kelly",    "down_kf_smooth", "Down-KF-Smooth↑",  deadband=0.15, color="#84cc16"),
        StratDef("s6a_rk_dkff",     "S6a",  "Rate-Kelly 下檔半波動 (δ=15%)",  "rate_kelly",    "down_kf_fast",   "Down-KF-Fast",     deadband=0.15, color="#4ade80"),
        StratDef("s6a_rk_ddual",    "S6a*", "Rate-Kelly 下檔雙窗 (δ=15%)",    "rate_kelly",    "down_dual_hv",   "Dual-Down-HV",     deadband=0.15, color="#facc15"),
        StratDef("s6a_rk_cf",       "S6-CF","Rate-Kelly 3/4階CF (δ=15%)",     "rate_kelly",    "cf63",           "Cornish-Fisher63", deadband=0.15, color="#a855f7"),

        # S3a / S3b / S6a on Andrew Lo
        StratDef("s3a_lo28_dual",   "S3a",  "Lo 同Beta 28%/1.6× (δ=15%)",    "lo",            "dual_hv",        "Dual-HV",          deadband=0.15, vol_target=0.28, l_max=1.60, color="#fb923c"),
        StratDef("s3b_lo28_kfs",    "S3b",  "Lo 同Beta 28%/1.6× (δ=15%)",    "lo",            "kf_smooth",      "KF-Smooth↑(10d)",  deadband=0.15, vol_target=0.28, l_max=1.60, color="#38bdf8"),
        StratDef("s6a_lo28_dkfs",   "S6a",  "Lo 28%/1.6× 下檔半波動 (δ=15%)", "lo",            "down_kf_smooth", "Down-KF-Smooth↑",  deadband=0.15, vol_target=0.28, l_max=1.60, color="#0ea5e9"),
        StratDef("s6a_lo28_ddual",  "S6a*", "Lo 28%/1.6× 下檔雙窗 (δ=15%)",   "lo",            "down_dual_hv",   "Dual-Down-HV",     deadband=0.15, vol_target=0.28, l_max=1.60, color="#0284c7"),
        StratDef("s3a_lo20_dual",   "S3a",  "Lo 防禦 20%/1.2× (δ=15%)",      "lo",            "dual_hv",        "Dual-HV",          deadband=0.15, vol_target=0.20, l_max=1.20, color="#c084fc"),
        StratDef("s6a_lo20_ddual",  "S6a*", "Lo 防禦 20%/1.2× 下檔雙窗",      "lo",            "down_dual_hv",   "Dual-Down-HV",     deadband=0.15, vol_target=0.20, l_max=1.20, color="#818cf8"),

        # S4 & S6a on Rate-Lo
        StratDef("s4_rlo_065_kfs",  "S4",   "Rate-Lo SR=0.65 (δ=15%)",       "rate_lo",       "kf_smooth",      "KF-Smooth↑(10d)",  deadband=0.15, sr_target=0.65, l_max=1.60, color="#f472b6"),
        StratDef("s4_rlo_065_dual", "S4",   "Rate-Lo SR=0.65 (δ=15%)",       "rate_lo",       "dual_hv",        "Dual-HV",          deadband=0.15, sr_target=0.65, l_max=1.60, color="#ec4899"),
        StratDef("s6a_rlo065_dkfs", "S6a",  "Rate-Lo SR=0.65 下檔半波動",     "rate_lo",       "down_kf_smooth", "Down-KF-Smooth↑",  deadband=0.15, sr_target=0.65, l_max=1.60, color="#e879f9"),
        StratDef("s6a_rlo065_ddual","S6a*", "Rate-Lo SR=0.65 下檔雙窗",       "rate_lo",       "down_dual_hv",   "Dual-Down-HV",     deadband=0.15, sr_target=0.65, l_max=1.60, color="#d946ef"),
        StratDef("s4_rlo_045_dual", "S4*",  "Rate-Lo 同Beta SR=0.45",        "rate_lo",       "dual_hv",        "Dual-HV",          deadband=0.15, sr_target=0.45, l_max=1.60, color="#db2777"),
        StratDef("s6a_rlo045_ddual","S6a*", "Rate-Lo 同Beta 下檔雙窗",        "rate_lo",       "down_dual_hv",   "Dual-Down-HV",     deadband=0.15, sr_target=0.45, l_max=1.60, color="#be185d"),

        # S5a / S5b AQR TSMOM
        StratDef("s5a_tsmom_ewma",  "S5a",  "AQR TSMOM 252d (δ=15%)",        "tsmom_classic", "ewma60",         "EWMA 60d",         deadband=0.15, vol_target=0.24, l_max=1.60, color="#eab308"),
        StratDef("s5b_tsmom_kfs",   "S5b",  "AQR 混合動能 21/63/252",        "tsmom_blend",   "kf_smooth",      "KF-Smooth↑(10d)",  deadband=0.15, vol_target=0.24, l_max=1.60, color="#06b6d4"),
        StratDef("s5b_tsmom_dual",  "S5b",  "AQR 混合動能 21/63/252",        "tsmom_blend",   "dual_hv",        "Dual-HV",          deadband=0.15, vol_target=0.24, l_max=1.60, color="#0891b2"),
    ]
    if D.vxn_available:
        specs.extend([
            StratDef("s2b_rk_kfb0", "S2b-B", "Rate-Kelly (δ=15%)", "rate_kelly", "kf_b_raw", "KF-B(VXN,VRP=0)", deadband=0.15, color="#2dd4bf"),
        ])
    if D.skew_available:
        specs.extend([
            StratDef("s6b_rk_kfs_skew",   "S6b", "Rate-Kelly + SKEW>140護欄", "rate_kelly", "kf_smooth", "KF+SKEW140",   deadband=0.15, skew_thresh=140.0, color="#14b8a6"),
            StratDef("s6b_rk_dual_skew",  "S6b", "Rate-Kelly + SKEW>140護欄", "rate_kelly", "dual_hv",   "Dual+SKEW140", deadband=0.15, skew_thresh=140.0, color="#f97316"),
            StratDef("s6b_lo28_kfs_skew", "S6b", "Lo 28% + SKEW>140護欄",     "lo",         "kf_smooth", "KF+SKEW140",   deadband=0.15, vol_target=0.28, l_max=1.60, skew_thresh=140.0, color="#38bdf8"),
            StratDef("s6b_rlo_kfs_skew",  "S6b", "Rate-Lo 0.65 + SKEW>140",   "rate_lo",    "kf_smooth", "KF+SKEW140",   deadband=0.15, sr_target=0.65, l_max=1.60, skew_thresh=140.0, color="#f43f5e"),
        ])

    # 1) Historical backtests (1986-2026 & 2001-2026)
    hist_full: Dict[str, Dict[str, Any]] = {}
    hist_2001: Dict[str, Dict[str, Any]] = {}
    for sp in specs:
        hist_full[sp.key] = simulate_historical(D, vol_map[sp.vol_key], sp, record_daily=True)
        hist_2001[sp.key] = simulate_historical(D, vol_map[sp.vol_key], sp, start_date="2001-01-24", record_daily=False)

    print("\n=== 1. FULL HISTORICAL BENCHMARK (1986-09 ~ 2026-12, post-252d warmup) ===")
    print(f"{'Code':<5} | {'Strategy + Vol Core':<46} | {'CAGR':>7} | {'Vol':>6} | {'Shrp':>6} | {'Sort':>6} | {'Calm':>5} | {'MDD':>6} | {'Beta':>5} | {'Tr/Y':>5} | {'TO%':>5}")
    print("-" * 130)
    for sp in specs:
        h = hist_full[sp.key]
        lbl = f"{sp.name} [{sp.vol_label}]"
        print(f"{sp.code:<5} | {lbl:<46} | {h['cagr']:6.2f}% | {h['vol']:5.1f}% | {h['sharpe']:6.3f} | {h['sortino']:6.3f} | {h['calmar']:5.3f} | {h['mdd']:5.1f}% | {h['avg_beta']:5.2f} | {h['trades_per_yr']:5.1f} | {h['ann_turnover_pct']:4.0f}%")

    if D.skew_available and D.skew_start_idx is not None:
        sd_skew = D.dates[D.skew_start_idx]
        print(f"\n=== 1b. ^SKEW ERA BENCHMARK ({sd_skew} ~ 2026-12) ===")
        print(f"{'Code':<5} | {'Strategy + Vol Core':<46} | {'CAGR':>7} | {'Vol':>6} | {'Shrp':>6} | {'Calm':>5} | {'MDD':>6} | {'Beta':>5} | {'Tr/Y':>5} | {'TO%':>5}")
        print("-" * 120)
        for sp in specs:
            if sp.code in ("S0", "S2a", "S2b", "S3b", "S4", "S6a", "S6b"):
                h90 = simulate_historical(D, vol_map[sp.vol_key], sp, start_date=sd_skew)
                lbl = f"{sp.name} [{sp.vol_label}]"
                print(f"{sp.code:<5} | {lbl:<46} | {h90['cagr']:6.2f}% | {h90['vol']:5.1f}% | {h90['sharpe']:6.3f} | {h90['calmar']:5.3f} | {h90['mdd']:5.1f}% | {h90['avg_beta']:5.2f} | {h90['trades_per_yr']:5.1f} | {h90['ann_turnover_pct']:4.0f}%")

    print("\n=== 2. MODERN PERIOD BENCHMARK (2001-01-24 ~ 2026-12-10, LIVE ^VXN ERA) ===")
    print(f"{'Code':<5} | {'Strategy + Vol Core':<46} | {'CAGR':>7} | {'Vol':>6} | {'Shrp':>6} | {'Sort':>6} | {'Calm':>5} | {'MDD':>6} | {'Beta':>5} | {'Tr/Y':>5} | {'TO%':>5}")
    print("-" * 130)
    for sp in specs:
        h = hist_2001[sp.key]
        lbl = f"{sp.name} [{sp.vol_label}]"
        print(f"{sp.code:<5} | {lbl:<46} | {h['cagr']:6.2f}% | {h['vol']:5.1f}% | {h['sharpe']:6.3f} | {h['sortino']:6.3f} | {h['calmar']:5.3f} | {h['mdd']:5.1f}% | {h['avg_beta']:5.2f} | {h['trades_per_yr']:5.1f} | {h['ann_turnover_pct']:4.0f}%")

    # 2) Paired Stationary Block Bootstrap
    base_payload = {
        "ndx_r": D.ndx_r, "r2l": D.ndx_2l_r, "r3l": D.ndx_3l_r,
        "rf_d": D.rf_d, "rf_ann": D.rf_ann_lag,
        "mom252": D.mom252_lag, "mom_blend": D.mom_blend_lag,
        "skew10": D.skew10_lag,
        "vol_map": vol_map, "years": args.mc_years,
    }
    print(f"\n[MC] Running {args.sims:,} joint-row Stationary Block Bootstrap paths ({args.mc_years}Y, L={args.block_len})...")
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

    # Persist raw MC paths + render CAGR/MDD box-and-whisker plots
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from plot_mc_boxplots import build_cache, save_cache, write_boxplot_html
        cache = build_cache(
            specs, {"full": boot_full, "2001": boot_2001},
            {"full": "全區間 1986–2026 抽樣池", "2001": "2001–2026 抽樣池（VXN 時代）"},
            {"sims": args.sims, "mc_years": args.mc_years, "block_len": args.block_len,
             "start": hist_full["s0_bh"]["start_date"], "end": hist_full["s0_bh"]["end_date"]},
            hist_by_era={"full": hist_full, "2001": hist_2001},
        )
        save_cache(cache, os.path.join(REPORTS_DIR, "mc_boot_cache.json"))
        write_boxplot_html(cache, os.path.join(REPORTS_DIR, "mc_boxplots.html"))
        print(f"[MC] Box plots written to {os.path.join(REPORTS_DIR, 'mc_boxplots.html')}")
    except Exception as e:  # never break the benchmark for plotting
        print(f"[MC] Box plot export failed: {e}")

    print(f"\n=== 3. STATIONARY BLOCK BOOTSTRAP — FULL 1986–2026 ({args.sims:,} sims, {args.mc_years}Y, L={args.block_len}) ===")
    print(f"{'Code':<5} | {'Strategy + Vol Core':<46} | {'CAGR P5/P50/P95':>20} | {'Sharpe P5/P50/P95':>19} | {'MDD P5/P50/P95':>19} | {'TO50':>5}")
    print("-" * 128)
    for sp in specs:
        b = boot_full[sp.key]
        lbl = f"{sp.name} [{sp.vol_label}]"
        print(
            f"{sp.code:<5} | {lbl:<46} | {b['cagr_p5']:5.1f}/{b['cagr_p50']:5.1f}/{b['cagr_p95']:5.1f}% | "
            f"{b['sharpe_p5']:.2f}/{b['sharpe_p50']:.2f}/{b['sharpe_p95']:.2f} | "
            f"{b['mdd_p5']:4.1f}/{b['mdd_p50']:4.1f}/{b['mdd_p95']:4.1f}% | {b['to_p50']:4.0f}%"
        )

    # Paired head-to-head win rates: Downside Semivariance (S6a) vs Symmetric baseline
    print("\n=== 3c. PAIRED WIN RATE: HIGHER-MOMENT DOWNSIDE SEMIVARIANCE vs SYMMETRIC (1,000 identical MC paths) ===")
    for lbl_p, k_sym, k_dn in [
        ("Rate-Kelly: Down-KF vs KF-Smooth↑",     "s2b_rk_kfs",      "s6a_rk_dkfs"),
        ("Rate-Kelly: Dual-Down vs Dual-HV",      "s2a_rk_dual",     "s6a_rk_ddual"),
        ("Rate-Kelly: Cornish-Fisher vs Dual-HV", "s2a_rk_dual",     "s6a_rk_cf"),
        ("Lo 28%: Down-KF vs KF-Smooth↑",         "s3b_lo28_kfs",    "s6a_lo28_dkfs"),
        ("Lo 28%: Dual-Down vs Dual-HV",          "s3a_lo28_dual",   "s6a_lo28_ddual"),
        ("Rate-Lo 0.65: Down-KF vs KF-Smooth↑",   "s4_rlo_065_kfs",  "s6a_rlo065_dkfs"),
        ("Rate-Lo 0.65: Dual-Down vs Dual-HV",    "s4_rlo_065_dual", "s6a_rlo065_ddual"),
        ("Rate-Lo 0.45: Dual-Down vs Dual-HV",    "s4_rlo_045_dual", "s6a_rlo045_ddual"),
    ]:
        b0, b1 = boot_full[k_sym], boot_full[k_dn]
        ns = len(b0["c_raw"])
        wc = sum(1 for i in range(ns) if b1["c_raw"][i] > b0["c_raw"][i]) / ns * 100
        ws = sum(1 for i in range(ns) if b1["s_raw"][i] > b0["s_raw"][i]) / ns * 100
        wm = sum(1 for i in range(ns) if b1["m_raw"][i] < b0["m_raw"][i]) / ns * 100
        print(f"  {lbl_p:<38} | Wins: CAGR {wc:5.1f}%, Sharpe {ws:5.1f}%, Shallower MDD {wm:5.1f}%")

    # 3) Five Major Crises Stress Test (Days to w_t < 0.6)
    crisis_map: Dict[str, Dict[str, Dict[str, Any]]] = {}
    print("\n=== 4. FIVE MAJOR CRISES STRESS TEST (Period Return, MDD, Days to Beta <= 1.0 / < 0.6) ===")
    show_c = [
        "s0_bh", "s2a_rk_dual", "s6a_rk_ddual", "s2b_rk_kfs", "s6a_rk_dkfs", "s6a_rk_cf",
        "s3a_lo28_dual", "s6a_lo28_ddual", "s3b_lo28_kfs", "s6a_lo28_dkfs",
        "s4_rlo_065_dual", "s6a_rlo065_ddual", "s5b_tsmom_dual",
    ]
    sp_by_k = {s.key: s for s in specs}
    for cid, clbl, sd, ed in CRISES:
        crisis_map[cid] = {sp.key: eval_crisis(hist_full[sp.key], sd, ed) for sp in specs}
        print(f"\n--- {clbl} ({sd} ~ {ed}) ---")
        for k in show_c:
            if k not in crisis_map[cid]:
                continue
            c = crisis_map[cid][k]
            sp = sp_by_k[k]
            d10 = f"{c['days_le_10']}d" if c["days_le_10"] is not None else "—"
            d06 = f"{c['days_lt_06']}d" if c["days_lt_06"] is not None else "未達"
            print(f"  {sp.code:<5} {(sp.name + ' [' + sp.vol_label + ']'):<46} | Ret {c['ret']:+6.1f}% | MDD -{c['mdd']:4.1f}% | <=1.0: {d10:>4} | <0.6: {d06:>4} | minB {c['min_b']:.2f}")

    # 4) Write standalone HTML report
    out_html = os.path.join(REPORTS_DIR, "strategy_comparison.html")
    write_html_report(
        out_path=out_html,
        D=D,
        vol_map=vol_map,
        specs=specs,
        hist_full=hist_full,
        hist_2001=hist_2001,
        boot_full=boot_full,
        boot_2001=boot_2001,
        crisis_map=crisis_map,
        meta={
            "start": hist_full["s0_bh"]["start_date"],
            "end": hist_full["s0_bh"]["end_date"],
            "years": hist_full["s0_bh"]["years"],
            "vxn": D.vxn_available,
            "sims": args.sims,
            "mc_years": args.mc_years,
            "block_len": args.block_len,
        },
    )
    print(f"\n[Done] Report written to {out_html} ({time.time() - t0:.1f}s)")


if __name__ == "__main__":
    main()
