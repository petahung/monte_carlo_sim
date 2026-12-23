#!/usr/bin/env python3
"""
benchmark_kalman_vol.py
=======================
Offline A/B Benchmark: Kalman Filter Volatility Estimator vs Dual-Window HV
for NDX Dynamic Volatility & Interest-Rate Rebalancing Strategies.

Strictly aligned with `index.html` (WITHOUT modifying `index.html`):
  - Exact strategy formulas for:
      1. Rate-Kelly (1/σ², μ=16%, k=0.50, spread=0.75%, L_max=1.6×)
      2. Lo Dual 同 Beta 版 (1/σ, σ_tgt=28%, L_max=1.6×)
      3. Lo Dual 防禦版 (1/σ, σ_tgt=20%, L_max=1.2×)
      + Bonus Option C: Rate-Lo 一次方動態夏普目標 (1/σ, μ=16%, c=2.33, spread=0.75%, L_max=1.6×)
  - Exact `betaToAlloc`, No-Trade Band (δ=15% & δ=10%), 5 bps one-way tx cost,
    125-day warmup start, and strictly lagged t-1 signals (zero look-ahead bias).
  - Dual-Track Validation:
      1. Full Historical Backtest (1986–2026 & 2001–2026)
      2. Paired Stationary Block Bootstrap (Politis & Romano 1994, L=126, 20Y, >=1,000 paths)
      3. Micro-Analysis of 5 Major Crises (1987, 2000–2002, 2008, 2020, 2022)
  - Exports standalone Chart.js HTML report to `reports/kalman_vs_dual_hv.html`.

Usage:
    python3 scripts/benchmark_kalman_vol.py
    python3 scripts/benchmark_kalman_vol.py --sims 1000 --block-len 126
    python3 scripts/benchmark_kalman_vol.py --fetch-vxn   # local machine with internet for Model B
    python3 scripts/benchmark_kalman_vol.py --rf-source irx
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import math
import multiprocessing as mp
import os
import random
import ssl
import sys
import time
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(SCRIPT_DIR)
DATA_DIR = os.path.join(ROOT_DIR, "data")
REPORTS_DIR = os.path.join(ROOT_DIR, "reports")

TRADING_DAYS_PER_YEAR = 252
SQRT_252 = math.sqrt(TRADING_DAYS_PER_YEAR)
EULER_GAMMA = 0.5772156649015329


# ─────────────────────────────────────────────────────────────────────────────
# 1. Exact Mathematical Helpers (Chi-Square Log-Vol Bias & Variance)
# ─────────────────────────────────────────────────────────────────────────────


def _digamma(x: float) -> float:
    """Digamma function ψ(x) accurate to >1e-12 for x > 0 (pure stdlib)."""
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
    """Trigamma function ψ_1(x) accurate to >1e-12 for x > 0 (pure stdlib)."""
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
    """
    For sample std s of W i.i.d. Normal draws (df = W - 1):
      E[ln(s)] = ln(sigma) + bias
      Var(ln(s)) = var
    Returns (bias, var). Pure analytical constants — zero look-ahead bias.
    """
    a = 0.5 * (window - 1)
    bias = 0.5 * (_digamma(a) - math.log(a))
    var = 0.25 * _trigamma(a)
    return bias, var


# ─────────────────────────────────────────────────────────────────────────────
# 2. Data Loading (Strictly Matching index.html + Optional ^VXN Cache)
# ─────────────────────────────────────────────────────────────────────────────


@dataclass
class MarketData:
    dates: List[str]
    close: List[float]
    ndx_r: List[float]
    ndx_2l_r: List[float]
    ndx_3l_r: List[float]
    rf_d: List[float]
    rf_ann: List[float]
    rf_ann_lag: List[float]
    hv5_lag: List[float]
    hv10_lag: List[float]
    hv21_lag: List[float]
    hv125_lag: List[float]
    sigma_dual_lag: List[float]
    vxn_lag: List[Optional[float]]
    vxn_available: bool
    rf_source: str

    @property
    def n(self) -> int:
        return len(self.dates)


def _fetch_vxn_to_csv(out_csv: str, start: str = "2001-01-01") -> bool:
    """Download ^VXN daily close via yfinance or CBOE CDN and save to CSV."""
    series: Dict[str, float] = {}
    try:
        import yfinance as yf  # type: ignore

        raw = yf.download("^VXN", start=start, auto_adjust=False, progress=False, multi_level_index=False)
        if raw is not None and not raw.empty and "Close" in raw.columns:
            for idx_dt, val in raw["Close"].dropna().items():
                series[idx_dt.strftime("%Y-%m-%d")] = float(val)
    except Exception:
        pass

    if not series:
        url = "https://cdn.cboe.com/api/global/us_indices/daily_prices/VXN_History.csv"
        try:
            ctx = ssl.create_default_context()
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=8, context=ctx) as resp:
                text = resp.read().decode("utf-8", errors="ignore")
            for row in csv.DictReader(text.splitlines()):
                d_raw = (row.get("DATE") or row.get("Date") or "").strip()
                c_raw = (row.get("CLOSE") or row.get("Close") or "").strip()
                if not d_raw or not c_raw:
                    continue
                try:
                    d_obj = (
                        dt.datetime.strptime(d_raw, "%m/%d/%Y")
                        if "/" in d_raw
                        else dt.datetime.strptime(d_raw[:10], "%Y-%m-%d")
                    )
                    series[d_obj.strftime("%Y-%m-%d")] = float(c_raw)
                except ValueError:
                    continue
        except Exception:
            pass

    if not series:
        return False

    os.makedirs(os.path.dirname(out_csv), exist_ok=True)
    with open(out_csv, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["Date", "VXN"])
        for d in sorted(series.keys()):
            w.writerow([d, f"{series[d]:.4f}"])
    return True


def _load_vxn_cache(vol_csv: str) -> Dict[str, float]:
    out: Dict[str, float] = {}
    if not os.path.exists(vol_csv):
        return out
    with open(vol_csv, "r", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            d = (row.get("Date") or "").strip()
            v = (row.get("VXN_Close") or row.get("VXN") or "").strip()
            if d and v:
                try:
                    val = float(v)
                    if math.isfinite(val) and val > 0:
                        out[d] = val / 100.0  # convert % to decimal annual vol
                except ValueError:
                    continue
    return out


def _compute_lagged_hv(returns: List[float], window: int, fallback: float = 0.20) -> List[float]:
    """
    Exact match to index.html lines 2794-2833:
    At day i, hv_lag[i] uses strictly returns[i-window .. i-1] (close of day i-1).
    """
    n = len(returns)
    out = [fallback] * n
    for i in range(n):
        if i >= 2:
            w = min(i, window)
            start = i - w
            s = 0.0
            for k in range(start, i):
                s += returns[k]
            m = s / w
            ss = 0.0
            for k in range(start, i):
                diff = returns[k] - m
                ss += diff * diff
            out[i] = math.sqrt(max(0.0, ss / (w - 1))) * SQRT_252
        else:
            out[i] = fallback
    return out


def load_ndx_data(rf_source: str = "ndx_csv", fetch_vxn: bool = False) -> MarketData:
    ndx_csv = os.path.join(DATA_DIR, "ndx_leveraged.csv")
    if not os.path.exists(ndx_csv):
        raise FileNotFoundError(f"Missing {ndx_csv}")

    dates: List[str] = []
    close: List[float] = []
    ndx_r: List[float] = []
    ndx_2l_r: List[float] = []
    ndx_3l_r: List[float] = []
    rf_d: List[float] = []
    rf_ann: List[float] = []

    rf_lookup = None
    if rf_source == "irx":
        if SCRIPT_DIR not in sys.path:
            sys.path.insert(0, SCRIPT_DIR)
        from rf_loader import build_rf_lookup

        rf_lookup = build_rf_lookup(DATA_DIR)

    er2_d = 0.0095 / TRADING_DAYS_PER_YEAR
    er3_d = 0.0095 / TRADING_DAYS_PER_YEAR

    with open(ndx_csv, "r", encoding="utf-8") as f:
        lines = [ln for ln in f if ln.strip() and not ln.strip().startswith("#")]
    reader = csv.DictReader(lines)
    for row in reader:
        d = row["Date"].strip()
        r_n = float(row["NDX_DailyReturn"]) / 100.0
        cl = float(row["NDX_Close"])
        if rf_lookup is not None:
            rf_pct, src = rf_lookup.lookup_with_source(d)
            if src in ("irx_exact", "irx_prior", "irx_carry"):
                r_ann = rf_pct / 100.0
                r_day = r_ann / TRADING_DAYS_PER_YEAR
                r_2l = 2.0 * r_n - r_day - er2_d
                r_3l = 3.0 * r_n - 2.0 * r_day - er3_d
            else:
                r_day = float(row["RF_Daily_Pct"]) / 100.0
                r_ann = float(row["RF_Annual_Pct"]) / 100.0
                r_2l = float(row["NDX2L_Adj_DailyReturn"]) / 100.0
                r_3l = float(row["NDX3L_Adj_DailyReturn"]) / 100.0
        else:
            # Exact index.html behavior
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
    hv5_lag = _compute_lagged_hv(ndx_r, 5)
    hv10_lag = _compute_lagged_hv(ndx_r, 10)
    hv21_lag = _compute_lagged_hv(ndx_r, 21)
    hv125_lag = _compute_lagged_hv(ndx_r, 125)
    sigma_dual_lag = [max(hv21_lag[i], hv125_lag[i], 0.04) for i in range(n)]

    # Model B: ^VXN daily history (primary: data/vxn_history.csv, fallback: data/volatility_indices.csv)
    vxn_csv = os.path.join(DATA_DIR, "vxn_history.csv")
    legacy_vol_csv = os.path.join(DATA_DIR, "volatility_indices.csv")
    if fetch_vxn:
        if SCRIPT_DIR not in sys.path:
            sys.path.insert(0, SCRIPT_DIR)
        from update_vxn_data import update_vxn_history

        update_vxn_history(rebuild=False)
    vxn_map = _load_vxn_cache(vxn_csv)
    if not vxn_map:
        vxn_map = _load_vxn_cache(legacy_vol_csv)
    vxn_available = len(vxn_map) > 100
    vxn_lag: List[Optional[float]] = [None] * n
    if vxn_available:
        last_v: Optional[float] = None
        for i, d in enumerate(dates):
            vxn_lag[i] = last_v  # strictly t-1 close
            if d in vxn_map:
                last_v = vxn_map[d]

    return MarketData(
        dates=dates,
        close=close,
        ndx_r=ndx_r,
        ndx_2l_r=ndx_2l_r,
        ndx_3l_r=ndx_3l_r,
        rf_d=rf_d,
        rf_ann=rf_ann,
        rf_ann_lag=rf_ann_lag,
        hv5_lag=hv5_lag,
        hv10_lag=hv10_lag,
        hv21_lag=hv21_lag,
        hv125_lag=hv125_lag,
        sigma_dual_lag=sigma_dual_lag,
        vxn_lag=vxn_lag,
        vxn_available=vxn_available,
        rf_source=rf_source,
    )


# ─────────────────────────────────────────────────────────────────────────────
# 3. Kalman Filter Volatility Estimators (Strictly Causal / Zero Look-Ahead)
# ─────────────────────────────────────────────────────────────────────────────


@dataclass
class KFConfig:
    key: str
    label: str
    obs_window: int = 10            # 5 or 10 trading days realized HV observation
    phi: float = 0.98               # AR(1) mean-reversion persistence
    q_base: float = 0.0025          # Calm-regime process noise variance
    q_crisis_mult: float = 10.0     # Innovation-triggered Q multiplier
    innov_thresh: float = 2.0       # |e_t| > innov_thresh * sqrt(S_t)
    r_obs: Optional[float] = None   # None -> analytical chi-square log-std variance
    x_bar_fixed: Optional[float] = math.log(0.22)  # None -> strictly expanding OOS mean
    asymmetric_up_only: bool = False  # True -> amplify Q only on upward vol shocks (e_t > thresh*sqrt(S_t))
    use_vxn_fusion: bool = False    # Model B: 2D observation [ln(HV_W), ln(VXN) - alpha_VRP]
    r_vxn: float = 0.04             # Observation noise variance for VXN sensor


@dataclass
class KFOutput:
    sigma_lag: List[float]          # sigma_KF[i] known at close of day i-1, used on day i
    x_hat_lag: List[float]          # posterior mean x_{i-1|i-1}
    p_hat_lag: List[float]          # posterior variance P_{i-1|i-1}
    kalman_gain_lag: List[float]    # K_{i-1}
    crisis_flag_lag: List[bool]     # True if innovation triggered Q_crisis at i-1
    crisis_trigger_pct: float       # % of days where Q_crisis fired


def run_kalman_vol_estimator(data: MarketData, cfg: KFConfig) -> KFOutput:
    """
    Strictly causal recursive Adaptive Log-Kalman Filter.

    Indexing guarantee (ZERO look-ahead bias):
      - `hv_obs_lag[i]` is computed strictly from returns[i-W .. i-1] (close of day i-1).
      - At loop step `i`, we assimilate observation z_{i-1} (known at close of day i-1)
        to obtain posterior (x_{i-1|i-1}, P_{i-1|i-1}), and store:
            sigma_lag[i] = exp(x_{i-1|i-1} + 0.5 * P_{i-1|i-1})
      - Trading decision on day `i` uses `sigma_lag[i]` BEFORE day `i`'s return occurs.
    """
    n = data.n
    hv_obs = data.hv5_lag if cfg.obs_window == 5 else data.hv10_lag
    bias_w, r_theory = chi2_log_std_moments(cfg.obs_window)
    r_hv = cfg.r_obs if cfg.r_obs is not None else r_theory

    x_init = cfg.x_bar_fixed if cfg.x_bar_fixed is not None else math.log(0.22)
    x_hat = x_init
    p_hat = 0.05  # initial state uncertainty

    sigma_lag = [0.22] * n
    x_hat_lag = [x_init] * n
    p_hat_lag = [p_hat] * n
    kg_lag = [0.0] * n
    crisis_flag = [False] * n

    # Strictly causal expanding mean for x_bar (if x_bar_fixed is None)
    exp_sum = 0.0
    exp_cnt = 0

    # Strictly causal expanding VRP bias alpha_VRP = E[ln(VXN) - ln(HV_obs_unbiased)]
    vrp_sum = 0.0
    vrp_cnt = 0
    crisis_days = 0

    for i in range(n):
        # Day i=0..1 have no meaningful realized vol yet -> keep prior
        if i < max(2, cfg.obs_window):
            sig_out = max(0.04, math.exp(x_hat + 0.5 * p_hat))
            sigma_lag[i] = sig_out
            x_hat_lag[i] = x_hat
            p_hat_lag[i] = p_hat
            continue

        # Strictly t-1 observation (known at close of day i-1)
        raw_hv = max(hv_obs[i], 0.02)
        z_hv = math.log(raw_hv) - bias_w

        # Strictly causal long-run mean x_bar (computed BEFORE using z_hv if expanding)
        if cfg.x_bar_fixed is not None:
            x_bar = cfg.x_bar_fixed
        else:
            x_bar = (exp_sum / exp_cnt) if exp_cnt >= 60 else math.log(0.22)

        # 1. Predict step with calm-regime Q_base
        x_pred = x_bar + cfg.phi * (x_hat - x_bar)
        p_base = (cfg.phi * cfg.phi) * p_hat + cfg.q_base

        # 2. Innovation check on realized-vol sensor
        e_hv = z_hv - x_pred
        s_base = p_base + r_hv
        sd_base = math.sqrt(max(s_base, 1e-12))

        if cfg.asymmetric_up_only:
            triggered = e_hv > cfg.innov_thresh * sd_base
        else:
            triggered = abs(e_hv) > cfg.innov_thresh * sd_base

        # Also check VXN surprise if Model B is active and VXN is available at t-1
        vxn_val = data.vxn_lag[i] if (cfg.use_vxn_fusion and data.vxn_available) else None
        z_vxn: Optional[float] = None
        if vxn_val is not None and vxn_val > 0.02:
            alpha_vrp = (vrp_sum / vrp_cnt) if vrp_cnt >= 30 else 0.12
            z_vxn = math.log(vxn_val) - alpha_vrp
            e_vxn = z_vxn - x_pred
            s_vxn_base = p_base + cfg.r_vxn
            sd_vxn = math.sqrt(max(s_vxn_base, 1e-12))
            vxn_trig = (
                (e_vxn > cfg.innov_thresh * sd_vxn)
                if cfg.asymmetric_up_only
                else (abs(e_vxn) > cfg.innov_thresh * sd_vxn)
            )
            triggered = triggered or vxn_trig

        # 3. Adaptive Q_t
        q_t = (cfg.q_crisis_mult * cfg.q_base) if triggered else cfg.q_base
        p_pred = (cfg.phi * cfg.phi) * p_hat + q_t

        if triggered:
            crisis_days += 1
            crisis_flag[i] = True

        # 4. Update step (sequential scalar updates == exact 2D update for diagonal R)
        # Sensor 1: Realized HV
        s1 = p_pred + r_hv
        k1 = p_pred / s1
        x_hat = x_pred + k1 * (z_hv - x_pred)
        p_hat = (1.0 - k1) * p_pred
        k_eff = k1

        # Sensor 2 (Model B): Implied Vol (^VXN - alpha_VRP)
        if z_vxn is not None:
            s2 = p_hat + cfg.r_vxn
            k2 = p_hat / s2
            x_hat = x_hat + k2 * (z_vxn - x_hat)
            p_hat = (1.0 - k2) * p_hat
            k_eff = 1.0 - (1.0 - k1) * (1.0 - k2)
            # Update causal VRP tracker AFTER assimilation
            vrp_sum += math.log(vxn_val) - z_hv
            vrp_cnt += 1

        # Update causal expanding mean AFTER assimilation
        exp_sum += z_hv
        exp_cnt += 1

        # 5. Log-normal bias-corrected annualized volatility output
        sig_out = max(0.04, min(2.50, math.exp(x_hat + 0.5 * p_hat)))
        sigma_lag[i] = sig_out
        x_hat_lag[i] = x_hat
        p_hat_lag[i] = p_hat
        kg_lag[i] = k_eff

    return KFOutput(
        sigma_lag=sigma_lag,
        x_hat_lag=x_hat_lag,
        p_hat_lag=p_hat_lag,
        kalman_gain_lag=kg_lag,
        crisis_flag_lag=crisis_flag,
        crisis_trigger_pct=(crisis_days / max(1, n - 125)) * 100.0,
    )


# ─────────────────────────────────────────────────────────────────────────────
# 4. Strategy Engine (Bit-for-Bit Aligned with index.html)
# ─────────────────────────────────────────────────────────────────────────────


@dataclass
class StratSpec:
    key: str
    name: str
    family: str          # "rate_kelly" | "lo_28_16" | "lo_20_12" | "rate_lo" | "bh"
    vol_key: str         # "dual_hv" or KFConfig.key
    vol_label: str
    deadband: float = 0.15
    mu: float = 0.16
    kelly_k: float = 0.50
    borrow_spread: float = 0.0075
    vol_target: float = 0.28
    sharpe_mult: float = 0.28 / 0.12
    l_max: float = 1.60
    tx_cost_bps: float = 5.0
    color: str = "#38bdf8"


def beta_to_alloc(w: float) -> Tuple[float, float, float, float]:
    """Exact match to index.html betaToAlloc."""
    if not math.isfinite(w):
        w = 1.0
    w = max(0.0, min(3.0, w))
    if w <= 1.0:
        return (w, 0.0, 0.0, 1.0 - w)
    if w <= 2.0:
        return (2.0 - w, w - 1.0, 0.0, 0.0)
    return (0.0, 3.0 - w, w - 2.0, 0.0)


def compute_target_beta(spec: StratSpec, sigma_lag: float, rf_ann_lag: float) -> float:
    """Exact match to index.html computeDynamicTargetBeta (+ Option C Rate-Lo)."""
    sig = max(sigma_lag if math.isfinite(sigma_lag) else 0.20, 0.04)
    rf = rf_ann_lag if math.isfinite(rf_ann_lag) else 0.04

    if spec.family == "bh":
        return 1.0
    if spec.family == "rate_kelly":
        v = sig * sig
        w_cash = max(0.0, spec.kelly_k * (spec.mu - rf) / v)
        w_lev = max(0.0, spec.kelly_k * (spec.mu - (rf + spec.borrow_spread)) / v)
        w = w_cash if w_cash <= 1.0 else (w_lev if w_lev > 1.0 else 1.0)
        return max(0.0, min(spec.l_max, w))
    if spec.family in ("lo_28_16", "lo_20_12"):
        w = spec.vol_target / sig
        return max(0.0, min(spec.l_max, w))
    if spec.family == "rate_lo":
        w_cash = max(0.0, spec.sharpe_mult * (spec.mu - rf) / sig)
        w_lev = max(0.0, spec.sharpe_mult * (spec.mu - (rf + spec.borrow_spread)) / sig)
        w = w_cash if w_cash <= 1.0 else (w_lev if w_lev > 1.0 else 1.0)
        return max(0.0, min(spec.l_max, w))
    raise ValueError(f"Unknown family: {spec.family}")


def run_historical_backtest(
    data: MarketData,
    sigma_series: List[float],
    spec: StratSpec,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    record_daily: bool = False,
) -> Dict[str, Any]:
    """
    Exact match to index.html `runFullHistoricalBacktest` + `applyDynamicRebal`.
    Post-125d warmup by default.
    """
    start_idx = 125 if data.n > 250 else 0
    end_idx = data.n
    if start_date is not None:
        for i in range(start_idx, data.n):
            if data.dates[i] >= start_date:
                start_idx = i
                break
    if end_date is not None:
        for i in range(start_idx, data.n):
            if data.dates[i] > end_date:
                end_idx = i
                break

    length = end_idx - start_idx
    yrs = length / TRADING_DAYS_PER_YEAR
    tx_rate = spec.tx_cost_bps / 10000.0
    is_dyn = spec.family != "bh"

    v0, v1, v2, v3 = 100.0, 0.0, 0.0, 0.0
    prev_tv = 100.0
    peak = 100.0
    max_dd = 0.0
    trade_count = 0
    turnover_sum = 0.0

    sum_r = 0.0
    sum_r2 = 0.0
    sum_ex = 0.0
    sum_ex2 = 0.0
    down_sq = 0.0
    beta_sum = 0.0

    eq_daily: Optional[List[float]] = [0.0] * length if record_daily else None
    beta_daily: Optional[List[float]] = [0.0] * length if record_daily else None
    wtgt_daily: Optional[List[float]] = [0.0] * length if record_daily else None

    for i in range(length):
        ri = start_idx + i
        w_tgt = 1.0
        if is_dyn:
            gross = v0 + v1 + v2 + v3
            w_tgt = compute_target_beta(spec, sigma_series[ri], data.rf_ann_lag[ri])
            cur_b = (v0 + 2.0 * v1 + 3.0 * v2) / gross if gross > 1e-9 else 0.0
            if i == 0 or abs(w_tgt - cur_b) >= spec.deadband:
                t0, t1, t2, t3 = beta_to_alloc(w_tgt)
                to_abs = 0.5 * (
                    abs(gross * t0 - v0)
                    + abs(gross * t1 - v1)
                    + abs(gross * t2 - v2)
                    + abs(gross * t3 - v3)
                )
                tx_cost = 0.0 if i == 0 else to_abs * tx_rate
                g2 = max(0.0, gross - tx_cost)
                v0, v1, v2, v3 = g2 * t0, g2 * t1, g2 * t2, g2 * t3
                if i > 0:
                    trade_count += 1
                    turnover_sum += to_abs / max(gross, 1e-9)

        # Apply day ri returns
        v0 = max(0.0, v0 * (1.0 + data.ndx_r[ri]))
        v1 = max(0.0, v1 * (1.0 + data.ndx_2l_r[ri]))
        v2 = max(0.0, v2 * (1.0 + data.ndx_3l_r[ri]))
        v3 = v3 * (1.0 + data.rf_d[ri])

        tv = max(1e-9, v0 + v1 + v2 + v3)
        b = (v0 + 2.0 * v1 + 3.0 * v2) / tv
        beta_sum += b

        r_p = tv / prev_tv - 1.0
        ex = r_p - data.rf_d[ri]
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
            beta_daily[i] = b
            wtgt_daily[i] = w_tgt

    end_mul = prev_tv / 100.0
    cagr = (math.pow(max(end_mul, 1e-9), 1.0 / yrs) - 1.0) * 100.0 if yrs > 0 else 0.0
    mean_r = sum_r / length
    var_r = max(0.0, (sum_r2 - length * mean_r * mean_r) / max(length - 1, 1))
    ann_vol = math.sqrt(var_r * TRADING_DAYS_PER_YEAR) * 100.0
    mean_ex = sum_ex / length
    var_ex = max(0.0, (sum_ex2 - length * mean_ex * mean_ex) / max(length - 1, 1))
    sharpe = (mean_ex / math.sqrt(var_ex)) * SQRT_252 if var_ex > 1e-18 else 0.0
    down_dev = math.sqrt(down_sq / length) * SQRT_252
    sortino = (mean_ex * TRADING_DAYS_PER_YEAR) / down_dev if down_dev > 1e-12 else 0.0
    calmar = (cagr / 100.0) / max_dd if max_dd > 1e-9 else 0.0

    out: Dict[str, Any] = {
        "start_date": data.dates[start_idx],
        "end_date": data.dates[end_idx - 1],
        "days": length,
        "years": yrs,
        "end_mul": end_mul,
        "total_ret_pct": (end_mul - 1.0) * 100.0,
        "cagr": cagr,
        "vol": ann_vol,
        "sharpe": sharpe,
        "sortino": sortino,
        "calmar": calmar,
        "mdd": max_dd * 100.0,
        "avg_beta": beta_sum / length,
        "trades_per_yr": trade_count / yrs if yrs > 0 else 0.0,
        "ann_turnover_pct": (turnover_sum / yrs) * 100.0 if yrs > 0 else 0.0,
        "total_trades": trade_count,
    }
    if record_daily:
        out["dates"] = data.dates[start_idx:end_idx]
        out["eq"] = eq_daily
        out["beta"] = beta_daily
        out["wtgt"] = wtgt_daily
    return out


# ─────────────────────────────────────────────────────────────────────────────
# 5. Paired Stationary Block Bootstrap (Multiprocessing)
# ─────────────────────────────────────────────────────────────────────────────

_G_BOOT: Dict[str, Any] = {}


def _init_boot_worker(payload: Dict[str, Any]) -> None:
    global _G_BOOT
    _G_BOOT = payload


def _generate_bootstrap_paths(
    n_total: int,
    min_idx: int,
    num_sims: int,
    years: int,
    block_len: int,
    seed: int,
) -> List[List[int]]:
    """Pre-generate shared Stationary Block Bootstrap index sequences (Politis & Romano 1994)."""
    rng = random.Random(seed)
    days = years * TRADING_DAYS_PER_YEAR
    p_jump = 1.0 / max(1, block_len)
    span = n_total - min_idx
    paths: List[List[int]] = []
    for _ in range(num_sims):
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


def _pct_sorted(arr: List[float], p: float) -> float:
    if not arr:
        return 0.0
    idx = min(len(arr) - 1, max(0, int((p / 100.0) * len(arr))))
    return arr[idx]


def _run_boot_strategy(args: Tuple[StratSpec, str]) -> Tuple[str, Dict[str, Any]]:
    spec, vol_key = args
    ndx_r = _G_BOOT["ndx_r"]
    ndx_2l_r = _G_BOOT["ndx_2l_r"]
    ndx_3l_r = _G_BOOT["ndx_3l_r"]
    rf_d = _G_BOOT["rf_d"]
    rf_ann_lag = _G_BOOT["rf_ann_lag"]
    sigma_series = _G_BOOT["vol_map"][vol_key]
    paths = _G_BOOT["paths"]
    years = _G_BOOT["years"]

    num_sims = len(paths)
    days = years * TRADING_DAYS_PER_YEAR
    tx_rate = spec.tx_cost_bps / 10000.0
    is_dyn = spec.family != "bh"
    band = spec.deadband

    # Precompute target beta per historical row -> 4x speedup with exact math!
    n_rows = len(ndx_r)
    if is_dyn:
        wtgt_table = [compute_target_beta(spec, sigma_series[i], rf_ann_lag[i]) for i in range(n_rows)]
    else:
        wtgt_table = [1.0] * n_rows

    cagr_raw = [0.0] * num_sims
    mdd_raw = [0.0] * num_sims
    sharpe_raw = [0.0] * num_sims
    trades_raw = [0.0] * num_sims
    turnover_raw = [0.0] * num_sims

    for s in range(num_sims):
        seq = paths[s]
        v0, v1, v2, v3 = 100.0, 0.0, 0.0, 0.0
        prev_tv = 100.0
        peak = 100.0
        max_dd = 0.0
        sum_ex = 0.0
        sum_ex2 = 0.0
        trade_cnt = 0
        to_sum = 0.0

        for d in range(days):
            ri = seq[d]
            if is_dyn:
                gross = v0 + v1 + v2 + v3
                w_tgt = wtgt_table[ri]
                cur_b = (v0 + 2.0 * v1 + 3.0 * v2) / gross if gross > 1e-9 else 0.0
                if d == 0 or abs(w_tgt - cur_b) >= band:
                    if w_tgt <= 1.0:
                        t0, t1, t2, t3 = w_tgt, 0.0, 0.0, 1.0 - w_tgt
                    elif w_tgt <= 2.0:
                        t0, t1, t2, t3 = 2.0 - w_tgt, w_tgt - 1.0, 0.0, 0.0
                    else:
                        t0, t1, t2, t3 = 0.0, 3.0 - w_tgt, w_tgt - 2.0, 0.0
                    to_abs = 0.5 * (
                        abs(gross * t0 - v0)
                        + abs(gross * t1 - v1)
                        + abs(gross * t2 - v2)
                        + abs(gross * t3 - v3)
                    )
                    g2 = gross if d == 0 else max(0.0, gross - to_abs * tx_rate)
                    v0, v1, v2, v3 = g2 * t0, g2 * t1, g2 * t2, g2 * t3
                    if d > 0:
                        trade_cnt += 1
                        to_sum += to_abs / max(gross, 1e-9)

            v0 *= 1.0 + ndx_r[ri]
            if v0 < 0.0:
                v0 = 0.0
            v1 *= 1.0 + ndx_2l_r[ri]
            if v1 < 0.0:
                v1 = 0.0
            v2 *= 1.0 + ndx_3l_r[ri]
            if v2 < 0.0:
                v2 = 0.0
            v3 *= 1.0 + rf_d[ri]

            tv = v0 + v1 + v2 + v3
            if tv <= 1e-9:
                prev_tv = 1e-9
                max_dd = 1.0
                break
            r_p = tv / prev_tv - 1.0
            ex = r_p - rf_d[ri]
            sum_ex += ex
            sum_ex2 += ex * ex
            prev_tv = tv
            if tv > peak:
                peak = tv
            else:
                dd = (peak - tv) / peak
                if dd > max_dd:
                    max_dd = dd

        cagr = (math.pow(max(prev_tv / 100.0, 1e-9), 1.0 / years) - 1.0) * 100.0
        mean_ex = sum_ex / days
        var_ex = max(0.0, (sum_ex2 - days * mean_ex * mean_ex) / max(days - 1, 1))
        shrp = (mean_ex / math.sqrt(var_ex)) * SQRT_252 if var_ex > 1e-18 else 0.0

        cagr_raw[s] = cagr
        mdd_raw[s] = max_dd * 100.0
        sharpe_raw[s] = shrp
        trades_raw[s] = trade_cnt / years
        turnover_raw[s] = (to_sum / years) * 100.0

    c_s = sorted(cagr_raw)
    m_s = sorted(mdd_raw)
    sh_s = sorted(sharpe_raw)
    tr_s = sorted(trades_raw)
    to_s = sorted(turnover_raw)

    return spec.key, {
        "cagr_p5": _pct_sorted(c_s, 5),
        "cagr_p50": _pct_sorted(c_s, 50),
        "cagr_p95": _pct_sorted(c_s, 95),
        "sharpe_p5": _pct_sorted(sh_s, 5),
        "sharpe_p50": _pct_sorted(sh_s, 50),
        "sharpe_p95": _pct_sorted(sh_s, 95),
        "mdd_p5": _pct_sorted(m_s, 5),
        "mdd_p50": _pct_sorted(m_s, 50),
        "mdd_p95": _pct_sorted(m_s, 95),
        "trades_p50": _pct_sorted(tr_s, 50),
        "turnover_p50": _pct_sorted(to_s, 50),
        "cagr_raw": cagr_raw,
        "sharpe_raw": sharpe_raw,
        "mdd_raw": mdd_raw,
    }


# ─────────────────────────────────────────────────────────────────────────────
# 6. Crisis Micro-Analysis (5 Major Crises + Position Reaction Speed)
# ─────────────────────────────────────────────────────────────────────────────

CRISES = [
    ("1987_crash", "1987 黑色星期一", "1987-08-25", "1987-12-31"),
    ("2000_dotcom", "2000–2002 網路泡沫", "2000-03-27", "2002-10-09"),
    ("2008_gfc", "2008 金融海嘯", "2007-10-31", "2009-03-09"),
    ("2020_covid", "2020 疫情熔斷", "2020-02-19", "2020-06-30"),
    ("2022_hiking", "2022 升息熊市", "2021-11-19", "2022-12-28"),
]


def analyze_crisis_window(
    full_hist: Dict[str, Any],
    start_d: str,
    end_d: str,
    def_thresh_1: float = 1.00,
    def_thresh_2: float = 0.75,
) -> Dict[str, Any]:
    """
    Extract period return, period MDD, starting Beta, min Beta, and reaction speed
    (trading days from crisis start date until held effective Beta drops <= thresh)
    from the CONTINUOUS full-history simulation (no artificial fresh-start bias!).
    """
    dates = full_hist["dates"]
    eq = full_hist["eq"]
    beta = full_hist["beta"]

    s_i = None
    e_i = None
    for i, d in enumerate(dates):
        if s_i is None and d >= start_d:
            s_i = i
        if d <= end_d:
            e_i = i
    if s_i is None or e_i is None or e_i <= s_i:
        return {}

    base_eq = eq[s_i - 1] if s_i > 0 else eq[s_i]
    peak = base_eq
    max_dd = 0.0
    min_beta = 9.9
    start_beta = beta[s_i]
    days_to_le1: Optional[int] = None
    days_to_def: Optional[int] = None
    beta_sum = 0.0

    for i in range(s_i, e_i + 1):
        v = eq[i]
        if v > peak:
            peak = v
        else:
            dd = (peak - v) / peak
            if dd > max_dd:
                max_dd = dd
        b = beta[i]
        beta_sum += b
        if b < min_beta:
            min_beta = b
        offset = i - s_i
        if days_to_le1 is None and b <= def_thresh_1:
            days_to_le1 = offset
        if days_to_def is None and b <= def_thresh_2:
            days_to_def = offset

    period_ret = (eq[e_i] / base_eq - 1.0) * 100.0
    return {
        "start_date": dates[s_i],
        "end_date": dates[e_i],
        "period_ret_pct": period_ret,
        "period_mdd_pct": max_dd * 100.0,
        "start_beta": start_beta,
        "min_beta": min_beta,
        "avg_beta": beta_sum / (e_i - s_i + 1),
        "days_to_le100": days_to_le1,
        "days_to_le75": days_to_def,
    }


def compute_vol_diagnostics(
    dates: List[str],
    ndx_r: List[float],
    vol_series: List[float],
    start_idx: int = 125,
) -> Dict[str, float]:
    """Evaluate volatility estimator smoothness, calibration, and forward 21d RV forecast accuracy."""
    n = len(ndx_r)
    abs_d_sum = 0.0
    vol_sum = 0.0
    cnt = 0
    # Forward 21-day realized vol (strictly for post-hoc evaluation of estimator quality)
    qlike_sum = 0.0
    mse_log_sum = 0.0
    eval_cnt = 0

    for i in range(start_idx, n):
        v = vol_series[i]
        vol_sum += v
        if i > start_idx:
            abs_d_sum += abs(v - vol_series[i - 1])
        cnt += 1

        if i + 21 <= n:
            # realized variance over next 21 trading days [i .. i+20]
            s = 0.0
            for k in range(i, i + 21):
                s += ndx_r[k]
            m = s / 21.0
            ss = 0.0
            for k in range(i, i + 21):
                diff = ndx_r[k] - m
                ss += diff * diff
            rv21 = math.sqrt(max(1e-10, ss / 20.0)) * SQRT_252
            rv2 = rv21 * rv21
            fv2 = v * v
            qlike_sum += (rv2 / fv2) - math.log(rv2 / fv2) - 1.0
            dlog = math.log(v) - math.log(rv21)
            mse_log_sum += dlog * dlog
            eval_cnt += 1

    return {
        "mean_vol_pct": (vol_sum / max(1, cnt)) * 100.0,
        "avg_daily_abs_chg_bps": (abs_d_sum / max(1, cnt - 1)) * 10000.0,
        "qlike_fwd21": qlike_sum / max(1, eval_cnt),
        "rmse_log_fwd21": math.sqrt(mse_log_sum / max(1, eval_cnt)),
    }


# ─────────────────────────────────────────────────────────────────────────────
# 7. Standalone Chart.js HTML Report Generator
# ─────────────────────────────────────────────────────────────────────────────


def _downsample(dates: List[str], arrays: Dict[str, List[float]], max_pts: int = 550) -> Tuple[List[str], Dict[str, List[float]]]:
    n = len(dates)
    if n <= max_pts:
        return dates, arrays
    stride = max(1, n // max_pts)
    idxs = list(range(0, n, stride))
    if idxs[-1] != n - 1:
        idxs.append(n - 1)
    d_out = [dates[i] for i in idxs]
    a_out = {k: [round(v[i], 4) for i in idxs] for k, v in arrays.items()}
    return d_out, a_out


def generate_html_report(
    out_path: str,
    data: MarketData,
    kf_outputs: Dict[str, KFOutput],
    vol_diag: Dict[str, Dict[str, float]],
    specs: List[StratSpec],
    hist_full: Dict[str, Dict[str, Any]],
    hist_2001: Dict[str, Dict[str, Any]],
    boot_res: Dict[str, Dict[str, Any]],
    crisis_table: Dict[str, Dict[str, Dict[str, Any]]],
    best_kf_key: str,
    meta: Dict[str, Any],
) -> None:
    os.makedirs(os.path.dirname(out_path), exist_ok=True)

    # Prepare downsampled full-history curves for Chart.js
    ref_dates = hist_full["rk_dual_15"]["dates"]
    eq_keys = [
        "rk_dual_15",
        f"rk_{best_kf_key}_15",
        f"rk_{best_kf_key}_10",
        "rk_kf_w5_p98_15",
        "lo28_dual_15",
        f"lo28_{best_kf_key}_15",
        "lo20_dual_15",
        f"lo20_{best_kf_key}_15",
        "rlo_dual_15",
        f"rlo_{best_kf_key}_15",
        "bh_100",
    ]
    eq_keys = [k for k in eq_keys if k in hist_full]
    spec_by_key = {s.key: s for s in specs}

    d_full, eq_ds = _downsample(ref_dates, {k: hist_full[k]["eq"] for k in eq_keys}, max_pts=520)

    # Volatility smoothness & Beta trajectory (2006–2026 zoom for clarity + full range option)
    start_idx = 125
    vol_dates_all = data.dates[start_idx:]
    d_vol, vol_ds = _downsample(
        vol_dates_all,
        {
            "dual_hv": [v * 100.0 for v in data.sigma_dual_lag[start_idx:]],
            "kf_best": [v * 100.0 for v in kf_outputs[best_kf_key].sigma_lag[start_idx:]],
            "kf_phi96": [v * 100.0 for v in kf_outputs["kf_w10_p96"].sigma_lag[start_idx:]],
            "hv21": [v * 100.0 for v in data.hv21_lag[start_idx:]],
        },
        max_pts=600,
    )

    d_beta, beta_ds = _downsample(
        ref_dates,
        {
            "rk_dual": hist_full["rk_dual_15"]["beta"],
            "rk_kf": hist_full[f"rk_{best_kf_key}_15"]["beta"],
            "lo28_dual": hist_full["lo28_dual_15"]["beta"],
            "lo28_kf": hist_full[f"lo28_{best_kf_key}_15"]["beta"],
        },
        max_pts=560,
    )

        # High-resolution daily zoom on 2020 COVID crash, 2008 GFC, 2022 hiking bear
    has_kfb = "kf_b_smooth" in kf_outputs and "rk_kf_b_smooth_15" in hist_full

    def slice_window_daily(sd: str, ed: str) -> Dict[str, Any]:
        idxs = [i for i, d in enumerate(ref_dates) if sd <= d <= ed]
        if not idxs:
            return {}
        b_rk_d = hist_full["rk_dual_15"]["eq"][idxs[0]]
        b_rk_k = hist_full[f"rk_{best_kf_key}_15"]["eq"][idxs[0]]
        b_bh = hist_full["bh_100"]["eq"][idxs[0]]
        out_z: Dict[str, Any] = {
            "dates": [ref_dates[i] for i in idxs],
            "vol_dual": [round(data.sigma_dual_lag[start_idx + i] * 100.0, 2) for i in idxs],
            "vol_kf": [round(kf_outputs[best_kf_key].sigma_lag[start_idx + i] * 100.0, 2) for i in idxs],
            "beta_rk_dual": [round(hist_full["rk_dual_15"]["beta"][i], 3) for i in idxs],
            "beta_rk_kf": [round(hist_full[f"rk_{best_kf_key}_15"]["beta"][i], 3) for i in idxs],
            "eq_rk_dual": [round((hist_full["rk_dual_15"]["eq"][i] / b_rk_d - 1) * 100, 2) for i in idxs],
            "eq_rk_kf": [round((hist_full[f"rk_{best_kf_key}_15"]["eq"][i] / b_rk_k - 1) * 100, 2) for i in idxs],
            "eq_bh": [round((hist_full["bh_100"]["eq"][i] / b_bh - 1) * 100, 2) for i in idxs],
        }
        if has_kfb:
            out_z["vol_kfb"] = [round(kf_outputs["kf_b_smooth"].sigma_lag[start_idx + i] * 100.0, 2) for i in idxs]
            out_z["vol_vxn"] = [
                round(data.vxn_lag[start_idx + i] * 100.0, 2) if data.vxn_lag[start_idx + i] is not None else None
                for i in idxs
            ]
            out_z["beta_rk_kfb"] = [round(hist_full["rk_kf_b_smooth_15"]["beta"][i], 3) for i in idxs]
        return out_z

    zoom_2020 = slice_window_daily("2020-01-15", "2020-09-30")
    zoom_2008 = slice_window_daily("2007-10-01", "2009-06-30")
    zoom_2022 = slice_window_daily("2021-11-01", "2023-03-31")

    # Build HTML tables
    def build_main_rows() -> str:
        rows = []
        for s in specs:
            h = hist_full[s.key]
            h01 = hist_2001[s.key]
            b = boot_res.get(s.key)
            tag_cls = "tag-kf" if s.vol_key != "dual_hv" else ("tag-bh" if s.family == "bh" else "tag-dual")
            is_hi = s.key in ("rk_dual_15", f"rk_{best_kf_key}_15", f"rlo_{best_kf_key}_15")
            tr_cls = ' class="hi-row"' if is_hi else ""
            mc_cagr = f"{b['cagr_p5']:.1f}% / {b['cagr_p50']:.1f}% / {b['cagr_p95']:.1f}%" if b else "—"
            mc_shrp = f"{b['sharpe_p50']:.3f}" if b else "—"
            mc_mdd = f"-{b['mdd_p50']:.1f}% / -{b['mdd_p95']:.1f}%" if b else "—"
            rows.append(
                f"<tr{tr_cls}>"
                f"<td><span class='tag {tag_cls}'>{s.vol_label}</span> <strong>{s.name}</strong></td>"
                f"<td>{h['cagr']:.2f}%</td>"
                f"<td>{h['vol']:.1f}%</td>"
                f"<td><strong>{h['sharpe']:.3f}</strong></td>"
                f"<td>{h['sortino']:.3f}</td>"
                f"<td>{h['calmar']:.3f}</td>"
                f"<td class='neg'>-{h['mdd']:.1f}%</td>"
                f"<td>{h['avg_beta']:.2f}×</td>"
                f"<td>{h['trades_per_yr']:.1f}</td>"
                f"<td>{h['ann_turnover_pct']:.0f}%</td>"
                f"<td>{h01['cagr']:.2f}% / {h01['sharpe']:.3f} / -{h01['mdd']:.1f}%</td>"
                f"<td>{mc_cagr}</td>"
                f"<td>{mc_shrp}</td>"
                f"<td>{mc_mdd}</td>"
                f"</tr>"
            )
        return "\n".join(rows)

    def build_crisis_rows() -> str:
        pair_list = [
            ("Rate-Kelly (δ=15%)", "rk_dual_15", f"rk_{best_kf_key}_15"),
            ("Lo Dual 28%/1.6× (δ=15%)", "lo28_dual_15", f"lo28_{best_kf_key}_15"),
            ("Lo Dual 20%/1.2× (δ=15%)", "lo20_dual_15", f"lo20_{best_kf_key}_15"),
            ("Rate-Lo 一次方 (δ=15%)", "rlo_dual_15", f"rlo_{best_kf_key}_15"),
        ]
        rows = []
        for cid, clbl, _, _ in CRISES:
            bh_c = crisis_table[cid]["bh_100"]
            for idx_p, (plbl, k_dual, k_kf) in enumerate(pair_list):
                cd = crisis_table[cid][k_dual]
                ck = crisis_table[cid][k_kf]
                d_ret = ck["period_ret_pct"] - cd["period_ret_pct"]
                d_mdd = cd["period_mdd_pct"] - ck["period_mdd_pct"]  # positive = KF shallower
                r_cls = "pos" if d_ret >= 0 else "neg"
                m_cls = "pos" if d_mdd >= 0 else "neg"
                d1_d = f"{cd['days_to_le100']}d" if cd["days_to_le100"] is not None else "—"
                d2_d = f"{cd['days_to_le75']}d" if cd["days_to_le75"] is not None else "—"
                d1_k = f"{ck['days_to_le100']}d" if ck["days_to_le100"] is not None else "—"
                d2_k = f"{ck['days_to_le75']}d" if ck["days_to_le75"] is not None else "—"
                crisis_cell = (
                    f"<td rowspan='{len(pair_list)}'><strong>{clbl}</strong><br>"
                    f"<span class='dim'>NDX: {bh_c['period_ret_pct']:+.1f}% / MDD -{bh_c['period_mdd_pct']:.1f}%</span></td>"
                    if idx_p == 0
                    else ""
                )
                rows.append(
                    f"<tr>{crisis_cell}"
                    f"<td>{plbl}</td>"
                    f"<td>{cd['period_ret_pct']:+.1f}%</td>"
                    f"<td>{ck['period_ret_pct']:+.1f}% (<span class='{r_cls}'>{d_ret:+.1f}%</span>)</td>"
                    f"<td>-{cd['period_mdd_pct']:.1f}%</td>"
                    f"<td>-{ck['period_mdd_pct']:.1f}% (<span class='{m_cls}'>{d_mdd:+.1f}%</span>)</td>"
                    f"<td>{d1_d} / {d2_d}</td>"
                    f"<td>{d1_k} / {d2_k}</td>"
                    f"<td>{cd['min_beta']:.2f}× → {ck['min_beta']:.2f}×</td>"
                    f"</tr>"
                )
        return "\n".join(rows)

    def build_vol_diag_rows() -> str:
        rows = []
        for k, d in vol_diag.items():
            trig = f"{kf_outputs[k].crisis_trigger_pct:.2f}%" if k in kf_outputs else "—"
            rows.append(
                f"<tr><td><strong>{d['label']}</strong></td>"
                f"<td>{d['mean_vol_pct']:.2f}%</td>"
                f"<td>{d['avg_daily_abs_chg_bps']:.1f} bps</td>"
                f"<td>{d['qlike_fwd21']:.4f}</td>"
                f"<td>{d['rmse_log_fwd21']:.4f}</td>"
                f"<td>{trig}</td></tr>"
            )
        return "\n".join(rows)

    chart_payload = json.dumps(
        {
            "eqDates": d_full,
            "eqSeries": [
                {
                    "key": k,
                    "label": f"{spec_by_key[k].name} [{spec_by_key[k].vol_label}]",
                    "color": spec_by_key[k].color,
                    "dashed": spec_by_key[k].vol_key == "dual_hv" or spec_by_key[k].family == "bh",
                    "data": eq_ds[k],
                }
                for k in eq_keys
            ],
            "volDates": d_vol,
            "vol": vol_ds,
            "betaDates": d_beta,
            "beta": beta_ds,
            "zoom2020": zoom_2020,
            "zoom2008": zoom_2008,
            "zoom2022": zoom_2022,
            "bestKfLabel": vol_diag[best_kf_key]["label"],
            "bootBars": [
                {
                    "label": f"{s.name} ({s.vol_label})",
                    "volKey": s.vol_key,
                    "cagrP5": round(boot_res[s.key]["cagr_p5"], 2),
                    "cagrP50": round(boot_res[s.key]["cagr_p50"], 2),
                    "sharpeP50": round(boot_res[s.key]["sharpe_p50"], 3),
                    "mddP50": round(boot_res[s.key]["mdd_p50"], 1),
                    "trades": round(boot_res[s.key]["trades_p50"], 1),
                    "turnover": round(boot_res[s.key]["turnover_p50"], 0),
                }
                for s in specs
                if s.key in boot_res and s.key in eq_keys
            ],
        },
        ensure_ascii=False,
    )

    rk_d = hist_full["rk_dual_15"]
    rk_k = hist_full[f"rk_{best_kf_key}_15"]
    to_diff_pct = (rk_k["ann_turnover_pct"] / max(rk_d["ann_turnover_pct"], 1e-9) - 1.0) * 100.0
    tr_diff_pct = (rk_k["trades_per_yr"] / max(rk_d["trades_per_yr"], 1e-9) - 1.0) * 100.0

    html = f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Kalman Filter vs Dual-Window HV 離線回測對比報告</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.3/dist/chart.umd.min.js"></script>
<style>
  :root {{
    --bg: #0b1120; --panel: #111827; --card: #1e293b; --border: #334155;
    --text: #e2e8f0; --dim: #94a3b8; --accent: #38bdf8;
    --green: #22c55e; --red: #fb7185; --amber: #f59e0b; --purple: #a78bfa;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; padding: 24px; background: var(--bg); color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans TC", sans-serif;
    line-height: 1.55;
  }}
  .wrap {{ max-width: 1440px; margin: 0 auto; }}
  h1 {{ font-size: 1.65rem; margin: 0 0 6px; }}
  h2 {{ font-size: 1.18rem; margin: 28px 0 12px; color: var(--accent); border-left: 3px solid var(--accent); padding-left: 10px; }}
  .sub {{ color: var(--dim); font-size: 0.9rem; margin-bottom: 18px; }}
  .kpi-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr)); gap: 12px; margin-bottom: 20px; }}
  .kpi {{ background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 14px 16px; }}
  .kpi-title {{ font-size: 0.78rem; color: var(--dim); text-transform: uppercase; letter-spacing: 0.04em; }}
  .kpi-val {{ font-size: 1.35rem; font-weight: 700; margin-top: 4px; }}
  .kpi-sub {{ font-size: 0.8rem; color: var(--dim); margin-top: 4px; }}
  .panel {{ background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 18px; margin-bottom: 20px; }}
  .chart-box {{ position: relative; height: 390px; width: 100%; }}
  .chart-box-sm {{ position: relative; height: 310px; width: 100%; }}
  .grid-2 {{ display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }}
  @media (max-width: 980px) {{ .grid-2 {{ grid-template-columns: 1fr; }} }}
  table {{ width: 100%; border-collapse: collapse; font-size: 0.83rem; }}
  th, td {{ padding: 8px 9px; border-bottom: 1px solid var(--border); text-align: right; white-space: nowrap; }}
  th:first-child, td:first-child {{ text-align: left; white-space: normal; }}
  th {{ background: #0f172a; color: var(--dim); font-weight: 600; position: sticky; top: 0; }}
  tr.hi-row {{ background: rgba(56, 189, 248, 0.08); }}
  tr:hover {{ background: rgba(148, 163, 184, 0.07); }}
  .tbl-wrap {{ overflow-x: auto; }}
  .tag {{ display: inline-block; padding: 1px 6px; border-radius: 4px; font-size: 0.72rem; font-weight: 600; margin-right: 4px; }}
  .tag-dual {{ background: rgba(245,158,11,0.18); color: #fbbf24; border: 1px solid rgba(245,158,11,0.4); }}
  .tag-kf {{ background: rgba(56,189,248,0.18); color: #38bdf8; border: 1px solid rgba(56,189,248,0.4); }}
  .tag-bh {{ background: rgba(148,163,184,0.18); color: #cbd5e1; border: 1px solid rgba(148,163,184,0.4); }}
  .pos {{ color: var(--green); font-weight: 600; }}
  .neg {{ color: var(--red); font-weight: 600; }}
  .dim {{ color: var(--dim); font-size: 0.78rem; }}
  .tabs {{ display: flex; gap: 8px; margin-bottom: 12px; flex-wrap: wrap; }}
  .tab-btn {{
    background: var(--card); color: var(--text); border: 1px solid var(--border);
    padding: 6px 14px; border-radius: 6px; cursor: pointer; font-size: 0.84rem;
  }}
  .tab-btn.act {{ background: var(--accent); color: #0b1120; font-weight: 700; border-color: var(--accent); }}
  .note {{ background: rgba(56,189,248,0.08); border: 1px solid rgba(56,189,248,0.28); border-radius: 8px; padding: 12px 14px; font-size: 0.86rem; margin-bottom: 18px; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>Kalman Filter 波動率估計 vs Dual-Window HV — 離線 A/B 對照報告</h1>
  <div class="sub">
    標的：NDX ({meta['start_date']} ~ {meta['end_date']}，{meta['years']:.1f} 年，跳過前 125 日暖機) ｜
    無風險利率來源：{meta['rf_source']} ｜ 單邊交易成本：5 bps ｜ 融資利差：0.75% ｜
    MC：Stationary Block Bootstrap ({meta['sims']:,} 次，{meta['mc_years']} 年，L={meta['block_len']}) ｜
    VXN 融合模式：{'已啟用 (2001+)' if meta['vxn_available'] else '離線未快取 ^VXN（可於本地加 --fetch-vxn 啟用 Model B）'}
  </div>

  <div class="kpi-grid">
    <div class="kpi">
      <div class="kpi-title">Rate-Kelly：Dual-HV vs Adaptive Log-KF</div>
      <div class="kpi-val">{rk_d['sharpe']:.3f} → {rk_k['sharpe']:.3f} <span class="dim">Sharpe</span></div>
      <div class="kpi-sub">CAGR {rk_d['cagr']:.2f}% → {rk_k['cagr']:.2f}% ｜ MDD -{rk_d['mdd']:.1f}% → -{rk_k['mdd']:.1f}%</div>
    </div>
    <div class="kpi">
      <div class="kpi-title">Rate-Kelly 換手率與調倉頻率變化</div>
      <div class="kpi-val"><span class="{'pos' if to_diff_pct < 0 else 'neg'}">{to_diff_pct:+.1f}%</span> <span class="dim">年換手率</span></div>
      <div class="kpi-sub">調倉 {rk_d['trades_per_yr']:.1f} → {rk_k['trades_per_yr']:.1f} 次/年 ({tr_diff_pct:+.1f}%) ｜ 換手 {rk_d['ann_turnover_pct']:.0f}% → {rk_k['ann_turnover_pct']:.0f}%</div>
    </div>
    <div class="kpi">
      <div class="kpi-title">波動率估計器預測精度 (Forward 21d QLIKE)</div>
      <div class="kpi-val">{vol_diag['dual_hv']['qlike_fwd21']:.4f} → {vol_diag[best_kf_key]['qlike_fwd21']:.4f}</div>
      <div class="kpi-sub">越低越準（Dual-HV vs {vol_diag[best_kf_key]['label']}）</div>
    </div>
    <div class="kpi">
      <div class="kpi-title">波動率平滑度 (日均變動幅度)</div>
      <div class="kpi-val">{vol_diag['dual_hv']['avg_daily_abs_chg_bps']:.1f} → {vol_diag[best_kf_key]['avg_daily_abs_chg_bps']:.1f} <span class="dim">bps/日</span></div>
      <div class="kpi-sub">危機加速觸發比例：{kf_outputs[best_kf_key].crisis_trigger_pct:.2f}% 交易日</div>
    </div>
  </div>

  <div class="note">
    <strong>嚴格零前視偏誤確認：</strong>所有策略在第 <em>t</em> 交易日開盤／調倉時，僅使用截至 <em>t−1</em> 日收盤的實現波動率觀測值 <code>z<sub>t-1</sub></code>（附精確卡方對數偏差校正）所遞迴輸出的 <code>σ̂<sub>KF, t-1</sub> = exp(x̂<sub>t-1|t-1</sub> + 0.5·P<sub>t-1|t-1</sub>)</code> 與 <code>r<sub>f, t-1</sub></code>。
  </div>

  <h2>1. 波動率估計器診斷（平滑度與前瞻 21 日實現波動預測力）</h2>
  <div class="panel tbl-wrap">
    <table>
      <thead>
        <tr><th>估計器</th><th>全期平均波動率</th><th>日均跳動 (bps)</th><th>Fwd-21d QLIKE (↓佳)</th><th>Fwd-21d Log-RMSE (↓佳)</th><th>Q_crisis 觸發率</th></tr>
      </thead>
      <tbody>{build_vol_diag_rows()}</tbody>
    </table>
  </div>

  <h2>2. 完整歷史回測（1986–2026 &amp; 2001–2026）＋ Stationary Block Bootstrap 對照表</h2>
  <div class="panel tbl-wrap">
    <table>
      <thead>
        <tr>
          <th>策略與波動率核心</th><th>CAGR</th><th>年化波動</th><th>Sharpe</th><th>Sortino</th><th>Calmar</th>
          <th>MDD</th><th>均 Beta</th><th>調倉/年</th><th>年換手率</th>
          <th>2001–2026 (CAGR/Shrp/MDD)</th>
          <th>MC CAGR (P5/P50/P95)</th><th>MC Sharpe</th><th>MC MDD (P50/P95)</th>
        </tr>
      </thead>
      <tbody>{build_main_rows()}</tbody>
    </table>
  </div>

  <h2>3. 累積淨值曲線對比（1986–2026，對數座標）</h2>
  <div class="panel">
    <div class="chart-box"><canvas id="cEq"></canvas></div>
  </div>

  <h2>4. 波動率估計曲線平滑度對比（σ_dual vs σ̂_KF）與動態有效 Beta 軌跡</h2>
  <div class="grid-2">
    <div class="panel">
      <div style="font-weight:600;margin-bottom:8px">年化波動率估計曲線（%，全區間對比）</div>
      <div class="chart-box-sm"><canvas id="cVol"></canvas></div>
    </div>
    <div class="panel">
      <div style="font-weight:600;margin-bottom:8px">Rate-Kelly 動態有效 Beta 變動軌跡（Dual-HV vs Adaptive Log-KF）</div>
      <div class="chart-box-sm"><canvas id="cBeta"></canvas></div>
    </div>
  </div>

  <h2>5. 五大歷史危機微觀檢視（區間報酬、MDD 與倉位降倉反應速度）</h2>
  <div class="panel">
    <div class="tabs">
      <button class="tab-btn act" onclick="showZoom('2020', this)">2020 疫情熔斷逐日檢視</button>
      <button class="tab-btn" onclick="showZoom('2008', this)">2008 金融海嘯逐日檢視</button>
      <button class="tab-btn" onclick="showZoom('2022', this)">2022 升息熊市逐日檢視</button>
    </div>
    <div class="grid-2" style="margin-bottom:16px">
      <div class="chart-box-sm"><canvas id="cZoomVol"></canvas></div>
      <div class="chart-box-sm"><canvas id="cZoomBeta"></canvas></div>
    </div>
    <div class="tbl-wrap">
      <table>
        <thead>
          <tr>
            <th>危機區間</th><th>策略</th>
            <th>Dual-HV 報酬</th><th>KF 版報酬 (差)</th>
            <th>Dual-HV MDD</th><th>KF 版 MDD (改善)</th>
            <th>Dual 降至 ≤1.0× / ≤0.75×</th><th>KF 降至 ≤1.0× / ≤0.75×</th>
            <th>最低 Beta (Dual → KF)</th>
          </tr>
        </thead>
        <tbody>{build_crisis_rows()}</tbody>
      </table>
    </div>
  </div>

  <h2>6. 蒙地卡羅關鍵指標與換手成本對比（20 年期配對模擬）</h2>
  <div class="panel">
    <div class="chart-box-sm"><canvas id="cBoot"></canvas></div>
  </div>
</div>

<script>
const P = {chart_payload};
const GRID = 'rgba(148,163,184,0.12)';
const TICK = '#94a3b8';

new Chart(document.getElementById('cEq'), {{
  type: 'line',
  data: {{
    labels: P.eqDates,
    datasets: P.eqSeries.map(s => ({{
      label: s.label,
      data: s.data,
      borderColor: s.color,
      borderWidth: s.dashed ? 1.5 : 2.2,
      borderDash: s.dashed ? [5, 3] : [],
      pointRadius: 0,
      tension: 0.05
    }}))
  }},
  options: {{
    responsive: true, maintainAspectRatio: false,
    interaction: {{ mode: 'index', intersect: false }},
    scales: {{
      x: {{ ticks: {{ color: TICK, maxTicksLimit: 12 }}, grid: {{ color: GRID }} }},
      y: {{ type: 'logarithmic', ticks: {{ color: TICK }}, grid: {{ color: GRID }}, title: {{ display: true, text: '成長倍數 (Log)', color: TICK }} }}
    }},
    plugins: {{ legend: {{ labels: {{ color: '#e2e8f0', boxWidth: 18, font: {{ size: 11 }} }} }} }}
  }}
}});

new Chart(document.getElementById('cVol'), {{
  type: 'line',
  data: {{
    labels: P.volDates,
    datasets: [
      {{ label: 'Dual-Window HV (max 21d/125d)', data: P.vol.dual_hv, borderColor: '#f59e0b', borderWidth: 1.5, borderDash: [4,3], pointRadius: 0 }},
      {{ label: P.bestKfLabel, data: P.vol.kf_best, borderColor: '#38bdf8', borderWidth: 2.0, pointRadius: 0 }},
      {{ label: 'HV 21d (原始短期)', data: P.vol.hv21, borderColor: 'rgba(148,163,184,0.35)', borderWidth: 1.0, pointRadius: 0 }}
    ]
  }},
  options: {{
    responsive: true, maintainAspectRatio: false,
    interaction: {{ mode: 'index', intersect: false }},
    scales: {{
      x: {{ ticks: {{ color: TICK, maxTicksLimit: 10 }}, grid: {{ color: GRID }} }},
      y: {{ ticks: {{ color: TICK, callback: v => v + '%' }}, grid: {{ color: GRID }} }}
    }},
    plugins: {{ legend: {{ labels: {{ color: '#e2e8f0', font: {{ size: 11 }} }} }} }}
  }}
}});

new Chart(document.getElementById('cBeta'), {{
  type: 'line',
  data: {{
    labels: P.betaDates,
    datasets: [
      {{ label: 'Rate-Kelly (Dual-HV)', data: P.beta.rk_dual, borderColor: '#f59e0b', borderWidth: 1.4, borderDash: [4,3], pointRadius: 0 }},
      {{ label: 'Rate-Kelly (' + P.bestKfLabel + ')', data: P.beta.rk_kf, borderColor: '#22c55e', borderWidth: 1.8, pointRadius: 0 }}
    ]
  }},
  options: {{
    responsive: true, maintainAspectRatio: false,
    interaction: {{ mode: 'index', intersect: false }},
    scales: {{
      x: {{ ticks: {{ color: TICK, maxTicksLimit: 10 }}, grid: {{ color: GRID }} }},
      y: {{ min: 0, max: 1.7, ticks: {{ color: TICK, callback: v => v.toFixed(1) + '×' }}, grid: {{ color: GRID }} }}
    }},
    plugins: {{ legend: {{ labels: {{ color: '#e2e8f0', font: {{ size: 11 }} }} }} }}
  }}
}});

let chZoomVol = null, chZoomBeta = null;
function showZoom(tag, btn) {{
  document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('act'));
  if (btn) btn.classList.add('act');
  const z = tag === '2020' ? P.zoom2020 : (tag === '2008' ? P.zoom2008 : P.zoom2022);
  if (chZoomVol) chZoomVol.destroy();
  if (chZoomBeta) chZoomBeta.destroy();
  const volDs = [
    {{ label: 'Dual-HV (%)', data: z.vol_dual, borderColor: '#f59e0b', borderWidth: 1.8, borderDash: [4,3], pointRadius: 0 }},
    {{ label: 'Model A: Log-KF (%)', data: z.vol_kf, borderColor: '#38bdf8', borderWidth: 2.0, pointRadius: 0 }}
  ];
  if (z.vol_kfb) {{
    volDs.push({{ label: 'Model B: KF-B (HV+VXN) (%)', data: z.vol_kfb, borderColor: '#14b8a6', borderWidth: 2.2, pointRadius: 0 }});
    volDs.push({{ label: '^VXN 隱含波動 (%)', data: z.vol_vxn, borderColor: 'rgba(244,114,182,0.55)', borderWidth: 1.2, borderDash: [2,2], pointRadius: 0 }});
  }}
  chZoomVol = new Chart(document.getElementById('cZoomVol'), {{
    type: 'line',
    data: {{ labels: z.dates, datasets: volDs }},
    options: {{
      responsive: true, maintainAspectRatio: false,
      scales: {{ x: {{ ticks: {{ color: TICK, maxTicksLimit: 8 }}, grid: {{ color: GRID }} }}, y: {{ ticks: {{ color: TICK, callback: v => v + '%' }}, grid: {{ color: GRID }} }} }},
      plugins: {{ title: {{ display: true, text: tag + ' 危機期波動率估計逐日對比 (%)', color: '#e2e8f0' }}, legend: {{ labels: {{ color: '#e2e8f0', font: {{ size: 11 }} }} }} }}
    }}
  }});
  const betaDs = [
    {{ label: 'Rate-Kelly Beta (Dual-HV)', data: z.beta_rk_dual, borderColor: '#f59e0b', borderWidth: 1.8, borderDash: [4,3], pointRadius: 0, yAxisID: 'y' }},
    {{ label: 'Rate-Kelly Beta (Model A)', data: z.beta_rk_kf, borderColor: '#22c55e', borderWidth: 2.0, pointRadius: 0, yAxisID: 'y' }}
  ];
  if (z.beta_rk_kfb) {{
    betaDs.push({{ label: 'Rate-Kelly Beta (Model B HV+VXN)', data: z.beta_rk_kfb, borderColor: '#14b8a6', borderWidth: 2.3, pointRadius: 0, yAxisID: 'y' }});
  }}
  betaDs.push({{ label: 'NDX 累積報酬 (%)', data: z.eq_bh, borderColor: 'rgba(148,163,184,0.45)', borderWidth: 1.3, pointRadius: 0, yAxisID: 'y2' }});
  chZoomBeta = new Chart(document.getElementById('cZoomBeta'), {{
    type: 'line',
    data: {{ labels: z.dates, datasets: betaDs }},
    options: {{
      responsive: true, maintainAspectRatio: false,
      scales: {{
        x: {{ ticks: {{ color: TICK, maxTicksLimit: 8 }}, grid: {{ color: GRID }} }},
        y: {{ min: 0, max: 1.7, ticks: {{ color: TICK, callback: v => v.toFixed(1) + '×' }}, grid: {{ color: GRID }} }},
        y2: {{ position: 'right', ticks: {{ color: '#94a3b8', callback: v => v + '%' }}, grid: {{ display: false }} }}
      }},
      plugins: {{ title: {{ display: true, text: tag + ' 危機期 Rate-Kelly 有效 Beta 反應速度', color: '#e2e8f0' }}, legend: {{ labels: {{ color: '#e2e8f0', font: {{ size: 11 }} }} }} }}
    }}
  }});
}}
showZoom('2020', document.querySelector('.tab-btn'));

new Chart(document.getElementById('cBoot'), {{
  type: 'bar',
  data: {{
    labels: P.bootBars.map(x => x.label),
    datasets: [
      {{ label: 'MC CAGR P5 (%)', data: P.bootBars.map(x => x.cagrP5), backgroundColor: 'rgba(56,189,248,0.75)' }},
      {{ label: 'MC CAGR P50 (%)', data: P.bootBars.map(x => x.cagrP50), backgroundColor: 'rgba(34,197,94,0.75)' }},
      {{ label: 'MC MDD P50 (%)', data: P.bootBars.map(x => x.mddP50), backgroundColor: 'rgba(251,113,133,0.7)' }}
    ]
  }},
  options: {{
    responsive: true, maintainAspectRatio: false,
    scales: {{ x: {{ ticks: {{ color: TICK, font: {{ size: 10 }} }}, grid: {{ color: GRID }} }}, y: {{ ticks: {{ color: TICK, callback: v => v + '%' }}, grid: {{ color: GRID }} }} }},
    plugins: {{ legend: {{ labels: {{ color: '#e2e8f0', font: {{ size: 11 }} }} }} }}
  }}
}});
</script>
</body>
</html>
"""
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html)


# ─────────────────────────────────────────────────────────────────────────────
# 8. Main Orchestrator
# ─────────────────────────────────────────────────────────────────────────────


def main() -> None:
    ap = argparse.ArgumentParser(description="Benchmark Adaptive Log-Kalman Filter vs Dual-Window HV")
    ap.add_argument("--sims", type=int, default=1200, help="Stationary Block Bootstrap simulations (default: 1200)")
    ap.add_argument("--mc-years", type=int, default=20, help="Bootstrap horizon in years (default: 20)")
    ap.add_argument("--block-len", type=int, default=126, help="Expected Stationary Block length in days (default: 126)")
    ap.add_argument("--seed", type=int, default=20261213, help="RNG seed for paired bootstrap paths")
    ap.add_argument("--rf-source", choices=["ndx_csv", "irx"], default="ndx_csv", help="RF source: ndx_csv (exact index.html) or irx")
    ap.add_argument("--fetch-vxn", action="store_true", help="Attempt to fetch ^VXN for Model B")
    ap.add_argument("--workers", type=int, default=max(1, min(8, (os.cpu_count() or 2))), help="Parallel worker processes")
    args = ap.parse_args()

    t0 = time.time()
    data = load_ndx_data(rf_source=args.rf_source, fetch_vxn=args.fetch_vxn)
    print(f"[Data] Loaded NDX: {data.n:,} rows ({data.dates[0]} ~ {data.dates[-1]}), rf_source={data.rf_source}")
    print(f"[Data] ^VXN cache available (Model B): {data.vxn_available}")

    # ── Define Kalman Filter Variants (Model A grid + optional Model B) ──────
    kf_configs: List[KFConfig] = [
        KFConfig(
            key="kf_smooth_asym",
            label="KF-Smooth↑ (10d, φ=.98, Q=5e-4)",
            obs_window=10, phi=0.98, q_base=0.0005, q_crisis_mult=25.0,
            x_bar_fixed=math.log(0.22), asymmetric_up_only=True,
        ),
        KFConfig(
            key="kf_smooth_sym",
            label="KF-Smooth (10d, φ=.985, Q=5e-4)",
            obs_window=10, phi=0.985, q_base=0.0005, q_crisis_mult=20.0,
            x_bar_fixed=math.log(0.22), asymmetric_up_only=False,
        ),
        KFConfig(
            key="kf_w10_p98",
            label="KF-A1 (10d, φ=.98, Q=2.5e-3)",
            obs_window=10, phi=0.98, q_base=0.0025, q_crisis_mult=10.0,
            x_bar_fixed=math.log(0.22), asymmetric_up_only=False,
        ),
        KFConfig(
            key="kf_w10_p96",
            label="KF-A2 (10d, φ=.96, Q=2.5e-3)",
            obs_window=10, phi=0.96, q_base=0.0025, q_crisis_mult=10.0,
            x_bar_fixed=math.log(0.22), asymmetric_up_only=False,
        ),
        KFConfig(
            key="kf_w5_p98",
            label="KF-Fast (5d, φ=.98, Q=4e-3)",
            obs_window=5, phi=0.98, q_base=0.0040, q_crisis_mult=10.0,
            x_bar_fixed=math.log(0.22), asymmetric_up_only=False,
        ),
        KFConfig(
            key="kf_w10_p98_exp",
            label="KF-A4 (10d, φ=.98, 擴展均值)",
            obs_window=10, phi=0.98, q_base=0.0025, q_crisis_mult=10.0,
            x_bar_fixed=None, asymmetric_up_only=False,
        ),
    ]
    if data.vxn_available:
        kf_configs.extend([
            KFConfig(
                key="kf_b_smooth",
                label="KF-B1 Smooth↑ (10d+VXN)",
                obs_window=10, phi=0.98, q_base=0.0005, q_crisis_mult=25.0,
                x_bar_fixed=math.log(0.22), asymmetric_up_only=True,
                use_vxn_fusion=True, r_vxn=0.04,
            ),
            KFConfig(
                key="kf_b_fast",
                label="KF-B2 Fast (5d+VXN)",
                obs_window=5, phi=0.98, q_base=0.0040, q_crisis_mult=10.0,
                x_bar_fixed=math.log(0.22), asymmetric_up_only=False,
                use_vxn_fusion=True, r_vxn=0.04,
            ),
        ])

    vol_map: Dict[str, List[float]] = {"dual_hv": data.sigma_dual_lag}
    kf_outputs: Dict[str, KFOutput] = {}
    vol_diag: Dict[str, Dict[str, float]] = {}

    d_dual = compute_vol_diagnostics(data.dates, data.ndx_r, data.sigma_dual_lag)
    d_dual["label"] = "Dual-Window HV (max 21d/125d)"
    vol_diag["dual_hv"] = d_dual

    if data.vxn_available:
        # Screenshot Strategy 4: VXN-Hybrid = max(VXN_{t-1}, sigma_dual_{t-1})
        vxn_hybrid_series = [
            max(data.vxn_lag[i], data.sigma_dual_lag[i]) if data.vxn_lag[i] is not None else data.sigma_dual_lag[i]
            for i in range(data.n)
        ]
        vol_map["vxn_hybrid"] = vxn_hybrid_series
        d_vh = compute_vol_diagnostics(data.dates, data.ndx_r, vxn_hybrid_series)
        d_vh["label"] = "VXN-Hybrid max(VXN, σ_dual)"
        vol_diag["vxn_hybrid"] = d_vh

    for kc in kf_configs:
        out = run_kalman_vol_estimator(data, kc)
        kf_outputs[kc.key] = out
        vol_map[kc.key] = out.sigma_lag
        diag = compute_vol_diagnostics(data.dates, data.ndx_r, out.sigma_lag)
        diag["label"] = kc.label
        vol_diag[kc.key] = diag

    print("\n=== 0. VOLATILITY ESTIMATOR DIAGNOSTICS (1986–2026) ===")
    print(f"{'Estimator':<36} | {'MeanVol':>7} | {'DailyChg':>9} | {'Fwd21 QLIKE':>11} | {'LogRMSE':>8} | {'Q_crisis%':>9}")
    print("-" * 94)
    for k, d in vol_diag.items():
        trig = f"{kf_outputs[k].crisis_trigger_pct:8.2f}%" if k in kf_outputs else "        —"
        print(
            f"{d['label']:<36} | {d['mean_vol_pct']:6.2f}% | {d['avg_daily_abs_chg_bps']:6.1f} bp | "
            f"{d['qlike_fwd21']:11.4f} | {d['rmse_log_fwd21']:8.4f} | {trig}"
        )

    if data.vxn_available:
        idx_2001 = next((i for i, d in enumerate(data.dates) if d >= "2001-02-01"), 125)
        print("\n=== 0b. VOLATILITY ESTIMATOR DIAGNOSTICS (2001–2026, LIVE ^VXN PERIOD) ===")
        print(f"{'Estimator':<36} | {'MeanVol':>7} | {'DailyChg':>9} | {'Fwd21 QLIKE':>11} | {'LogRMSE':>8}")
        print("-" * 82)
        for k in ["dual_hv", "vxn_hybrid", "kf_smooth_asym", "kf_w5_p98", "kf_b_smooth", "kf_b_fast"]:
            if k not in vol_map:
                continue
            d01 = compute_vol_diagnostics(data.dates, data.ndx_r, vol_map[k], start_idx=idx_2001)
            print(
                f"{vol_diag[k]['label']:<36} | {d01['mean_vol_pct']:6.2f}% | {d01['avg_daily_abs_chg_bps']:6.1f} bp | "
                f"{d01['qlike_fwd21']:11.4f} | {d01['rmse_log_fwd21']:8.4f}"
            )

    # ── First evaluate all KF configs on Rate-Kelly (δ=15%) to inspect Model A variants ──
    print("\n=== 1. MODEL A PARAMETER ABLATION ON RATE-KELLY (δ=15%, 1986–2026) ===")
    print(f"{'Estimator':<36} | {'CAGR':>7} | {'Vol':>6} | {'Sharpe':>6} | {'Sort':>6} | {'MDD':>6} | {'Calm':>5} | {'Beta':>5} | {'Tr/Yr':>5} | {'AnnTO':>6}")
    print("-" * 114)
    for vkey in ["dual_hv"] + ([k for k in ["vxn_hybrid"] if k in vol_map]) + [c.key for c in kf_configs]:
        sp = StratSpec(
            key=f"abl_{vkey}", name="Rate-Kelly", family="rate_kelly",
            vol_key=vkey, vol_label=vol_diag[vkey]["label"], deadband=0.15,
        )
        h = run_historical_backtest(data, vol_map[vkey], sp)
        print(
            f"{vol_diag[vkey]['label']:<36} | {h['cagr']:6.2f}% | {h['vol']:5.1f}% | {h['sharpe']:6.3f} | "
            f"{h['sortino']:6.3f} | {h['mdd']:5.1f}% | {h['calmar']:5.3f} | {h['avg_beta']:5.2f} | "
            f"{h['trades_per_yr']:5.1f} | {h['ann_turnover_pct']:5.0f}%"
        )

    # Primary headline KF: Smooth Asymmetric Log-KF (lowest QLIKE, -38% vol jitter, -23% turnover, higher Sharpe)
    best_kf_key = "kf_smooth_asym"
    best_kf_lbl = vol_diag[best_kf_key]["label"]
    print(f"\n[Select] Primary headline KF (Smooth/Low-Turnover): {best_kf_key} ({best_kf_lbl})")
    print(f"[Select] Secondary Fast KF (Max-Sharpe):            kf_w5_p98 ({vol_diag['kf_w5_p98']['label']})")

    # ── Build Full A/B Strategy Matrix ───────────────────────────────────────
    specs: List[StratSpec] = [
        # 1) Rate-Kelly
        StratSpec("rk_dual_15", "Rate-Kelly (δ=15%)", "rate_kelly", "dual_hv", "Dual-HV", deadband=0.15, color="#f59e0b"),
        StratSpec("rk_dual_10", "Rate-Kelly (δ=10%)", "rate_kelly", "dual_hv", "Dual-HV", deadband=0.10, color="#d97706"),
        StratSpec(f"rk_{best_kf_key}_15", "Rate-Kelly (δ=15%)", "rate_kelly", best_kf_key, best_kf_lbl, deadband=0.15, color="#22c55e"),
        StratSpec(f"rk_{best_kf_key}_10", "Rate-Kelly (δ=10%)", "rate_kelly", best_kf_key, best_kf_lbl, deadband=0.10, color="#10b981"),
        StratSpec("rk_kf_smooth_sym_15", "Rate-Kelly (δ=15%)", "rate_kelly", "kf_smooth_sym", "KF-Smooth(對稱)", deadband=0.15, color="#4ade80"),
        StratSpec("rk_kf_w5_p98_15", "Rate-Kelly (δ=15%)", "rate_kelly", "kf_w5_p98", "KF-Fast(5d,φ=.98)", deadband=0.15, color="#06b6d4"),
        StratSpec("rk_kf_w10_p96_15", "Rate-Kelly (δ=15%)", "rate_kelly", "kf_w10_p96", "KF-A2(10d,φ=.96)", deadband=0.15, color="#6ee7b7"),

        # 2) Lo Dual 同 Beta (28% / 1.6x)
        StratSpec("lo28_dual_15", "Lo 28%/1.6× (δ=15%)", "lo_28_16", "dual_hv", "Dual-HV", deadband=0.15, vol_target=0.28, l_max=1.60, color="#fb923c"),
        StratSpec(f"lo28_{best_kf_key}_15", "Lo 28%/1.6× (δ=15%)", "lo_28_16", best_kf_key, best_kf_lbl, deadband=0.15, vol_target=0.28, l_max=1.60, color="#38bdf8"),
        StratSpec(f"lo28_{best_kf_key}_10", "Lo 28%/1.6× (δ=10%)", "lo_28_16", best_kf_key, best_kf_lbl, deadband=0.10, vol_target=0.28, l_max=1.60, color="#0ea5e9"),

        # 3) Lo Dual 防禦 (20% / 1.2x)
        StratSpec("lo20_dual_15", "Lo 防禦 20%/1.2× (δ=15%)", "lo_20_12", "dual_hv", "Dual-HV", deadband=0.15, vol_target=0.20, l_max=1.20, color="#c084fc"),
        StratSpec(f"lo20_{best_kf_key}_15", "Lo 防禦 20%/1.2× (δ=15%)", "lo_20_12", best_kf_key, best_kf_lbl, deadband=0.15, vol_target=0.20, l_max=1.20, color="#818cf8"),
        StratSpec(f"lo20_{best_kf_key}_10", "Lo 防禦 20%/1.2× (δ=10%)", "lo_20_12", best_kf_key, best_kf_lbl, deadband=0.10, vol_target=0.20, l_max=1.20, color="#6366f1"),

        # 4) Bonus Option C: Rate-Lo 一次方動態夏普目標 (c=2.33, L1.6)
        StratSpec("rlo_dual_15", "Rate-Lo 一次方 (δ=15%)", "rate_lo", "dual_hv", "Dual-HV", deadband=0.15, sharpe_mult=0.28/0.12, l_max=1.60, color="#f472b6"),
        StratSpec(f"rlo_{best_kf_key}_15", "Rate-Lo 一次方 (δ=15%)", "rate_lo", best_kf_key, best_kf_lbl, deadband=0.15, sharpe_mult=0.28/0.12, l_max=1.60, color="#e879f9"),

        # Benchmark
        StratSpec("bh_100", "100% NDX (Buy & Hold)", "bh", "dual_hv", "基準", deadband=0.15, color="#94a3b8"),
    ]
    # Deduplicate
    seen_keys = set()
    dedup_specs: List[StratSpec] = []
    for sp in specs:
        if sp.key not in seen_keys:
            seen_keys.add(sp.key)
            dedup_specs.append(sp)
    specs = dedup_specs

    if data.vxn_available:
        specs.extend([
            StratSpec("rk_kf_b_smooth_15",   "Rate-Kelly (δ=15%)",     "rate_kelly", "kf_b_smooth", "KF-B1(10d+VXN)", deadband=0.15, color="#14b8a6"),
            StratSpec("rk_kf_b_fast_15",     "Rate-Kelly (δ=15%)",     "rate_kelly", "kf_b_fast",   "KF-B2(5d+VXN)",  deadband=0.15, color="#06b6d4"),
            StratSpec("rk_vxn_hybrid_15",    "Rate-Kelly (δ=15%)",     "rate_kelly", "vxn_hybrid",  "VXN-Hybrid",     deadband=0.15, color="#ec4899"),
            StratSpec("lo28_kf_b_smooth_15", "Lo 28%/1.6× (δ=15%)",    "lo_28_16",   "kf_b_smooth", "KF-B1(10d+VXN)", deadband=0.15, vol_target=0.28, l_max=1.60, color="#2dd4bf"),
            StratSpec("lo28_vxn_hybrid_15",  "Lo 28%/1.6× (δ=15%)",    "lo_28_16",   "vxn_hybrid",  "VXN-Hybrid",     deadband=0.15, vol_target=0.28, l_max=1.60, color="#f43f5e"),
            StratSpec("lo20_kf_b_smooth_15", "Lo 防禦 20%/1.2× (δ=15%)", "lo_20_12",  "kf_b_smooth", "KF-B1(10d+VXN)", deadband=0.15, vol_target=0.20, l_max=1.20, color="#5eead4"),
            StratSpec("rlo_kf_b_smooth_15",  "Rate-Lo 一次方 (δ=15%)",  "rate_lo",    "kf_b_smooth", "KF-B1(10d+VXN)", deadband=0.15, sharpe_mult=0.28/0.12, l_max=1.60, color="#a855f7"),
            StratSpec("rlo_vxn_hybrid_15",   "Rate-Lo 一次方 (δ=15%)",  "rate_lo",    "vxn_hybrid",  "VXN-Hybrid",     deadband=0.15, sharpe_mult=0.28/0.12, l_max=1.60, color="#fb7185"),
        ])

    # ── Historical Runs (Full 1986–2026 & Modern 2001–2026) ──────────────────
    hist_full: Dict[str, Dict[str, Any]] = {}
    hist_2001: Dict[str, Dict[str, Any]] = {}
    for sp in specs:
        hist_full[sp.key] = run_historical_backtest(data, vol_map[sp.vol_key], sp, record_daily=True)
        hist_2001[sp.key] = run_historical_backtest(data, vol_map[sp.vol_key], sp, start_date="2001-01-01", record_daily=False)

    print("\n=== 2. FULL HISTORICAL A/B BENCHMARK (1986–2026) ===")
    print(
        f"{'Strategy + Vol Core':<46} | {'CAGR':>7} | {'Vol':>6} | {'Shrp':>6} | {'Sort':>6} | {'Calm':>5} | "
        f"{'MDD':>6} | {'Beta':>5} | {'Tr/Yr':>5} | {'AnnTO':>6}"
    )
    print("-" * 124)
    for sp in specs:
        h = hist_full[sp.key]
        lbl = f"{sp.name} [{sp.vol_label}]"
        print(
            f"{lbl:<46} | {h['cagr']:6.2f}% | {h['vol']:5.1f}% | {h['sharpe']:6.3f} | {h['sortino']:6.3f} | "
            f"{h['calmar']:5.3f} | {h['mdd']:5.1f}% | {h['avg_beta']:5.2f} | {h['trades_per_yr']:5.1f} | {h['ann_turnover_pct']:5.0f}%"
        )

    print("\n=== 3. MODERN PERIOD A/B BENCHMARK (2001–2026) ===")
    print(
        f"{'Strategy + Vol Core':<46} | {'CAGR':>7} | {'Vol':>6} | {'Shrp':>6} | {'Sort':>6} | {'Calm':>5} | "
        f"{'MDD':>6} | {'Beta':>5} | {'Tr/Yr':>5} | {'AnnTO':>6}"
    )
    print("-" * 124)
    for sp in specs:
        h = hist_2001[sp.key]
        lbl = f"{sp.name} [{sp.vol_label}]"
        print(
            f"{lbl:<46} | {h['cagr']:6.2f}% | {h['vol']:5.1f}% | {h['sharpe']:6.3f} | {h['sortino']:6.3f} | "
            f"{h['calmar']:5.3f} | {h['mdd']:5.1f}% | {h['avg_beta']:5.2f} | {h['trades_per_yr']:5.1f} | {h['ann_turnover_pct']:5.0f}%"
        )

    # ── Paired Stationary Block Bootstrap ────────────────────────────────────
    print(f"\n[MC] Generating {args.sims:,} shared Stationary Block Bootstrap paths ({args.mc_years}Y, L={args.block_len})...")
    paths = _generate_bootstrap_paths(data.n, 125, args.sims, args.mc_years, args.block_len, args.seed)
    payload = {
        "ndx_r": data.ndx_r,
        "ndx_2l_r": data.ndx_2l_r,
        "ndx_3l_r": data.ndx_3l_r,
        "rf_d": data.rf_d,
        "rf_ann_lag": data.rf_ann_lag,
        "vol_map": vol_map,
        "paths": paths,
        "years": args.mc_years,
    }
    tasks = [(sp, sp.vol_key) for sp in specs]
    boot_res: Dict[str, Dict[str, Any]] = {}
    if args.workers > 1:
        with mp.Pool(processes=args.workers, initializer=_init_boot_worker, initargs=(payload,)) as pool:
            for k, res in pool.map(_run_boot_strategy, tasks):
                boot_res[k] = res
    else:
        _init_boot_worker(payload)
        for t in tasks:
            k, res = _run_boot_strategy(t)
            boot_res[k] = res

    print(f"\n=== 4. PAIRED STATIONARY BLOCK BOOTSTRAP ({args.sims:,} sims, {args.mc_years}Y, L={args.block_len}) ===")
    print(
        f"{'Strategy + Vol Core':<46} | {'CAGR P5/P50/P95':>20} | {'Sharpe P5/P50/P95':>19} | "
        f"{'MDD P5/P50/P95':>19} | {'Tr50':>5} | {'TO50':>5}"
    )
    print("-" * 126)
    for sp in specs:
        b = boot_res[sp.key]
        lbl = f"{sp.name} [{sp.vol_label}]"
        c_str = f"{b['cagr_p5']:5.1f}/{b['cagr_p50']:5.1f}/{b['cagr_p95']:5.1f}%"
        s_str = f"{b['sharpe_p5']:.2f}/{b['sharpe_p50']:.2f}/{b['sharpe_p95']:.2f}"
        m_str = f"{b['mdd_p5']:4.1f}/{b['mdd_p50']:4.1f}/{b['mdd_p95']:4.1f}%"
        print(f"{lbl:<46} | {c_str:>20} | {s_str:>19} | {m_str:>19} | {b['trades_p50']:5.1f} | {b['turnover_p50']:4.0f}%")

    # Paired win-rate of KF vs Dual-HV per strategy family
    print("\n=== 5. PAIRED HEAD-TO-HEAD WIN RATE (Adaptive Log-KF vs Dual-HV on identical MC paths) ===")
    for fam_lbl, k_dual, k_kf in [
        ("Rate-Kelly (δ=15%)", "rk_dual_15", f"rk_{best_kf_key}_15"),
        ("Rate-Kelly (δ=10%)", "rk_dual_10", f"rk_{best_kf_key}_10"),
        ("Lo 28%/1.6× (δ=15%)", "lo28_dual_15", f"lo28_{best_kf_key}_15"),
        ("Lo 20%/1.2× (δ=15%)", "lo20_dual_15", f"lo20_{best_kf_key}_15"),
        ("Rate-Lo 一次方 (δ=15%)", "rlo_dual_15", f"rlo_{best_kf_key}_15"),
    ]:
        bd, bk = boot_res[k_dual], boot_res[k_kf]
        n_s = len(bd["cagr_raw"])
        wc = sum(1 for i in range(n_s) if bk["cagr_raw"][i] > bd["cagr_raw"][i]) / n_s * 100
        ws = sum(1 for i in range(n_s) if bk["sharpe_raw"][i] > bd["sharpe_raw"][i]) / n_s * 100
        wm = sum(1 for i in range(n_s) if bk["mdd_raw"][i] < bd["mdd_raw"][i]) / n_s * 100
        print(f"  {fam_lbl:<24} | KF wins: CAGR {wc:5.1f}%, Sharpe {ws:5.1f}%, Shallower MDD {wm:5.1f}%")

    # ── Crisis Micro-Analysis ────────────────────────────────────────────────
    crisis_table: Dict[str, Dict[str, Dict[str, Any]]] = {}
    print("\n=== 6. FIVE MAJOR CRISES MICRO-ANALYSIS (Period Return, MDD, Reaction Days to Beta<=1.0 / <=0.75) ===")
    for cid, clbl, sd, ed in CRISES:
        crisis_table[cid] = {}
        for sp in specs:
            crisis_table[cid][sp.key] = analyze_crisis_window(hist_full[sp.key], sd, ed)
        bh_c = crisis_table[cid]["bh_100"]
        print(f"\n--- {clbl} ({sd} ~ {ed}) | NDX B&H: Ret {bh_c['period_ret_pct']:+.1f}%, MDD -{bh_c['period_mdd_pct']:.1f}% ---")
        for pair_lbl, kd, kk in [
            ("Rate-Kelly (δ=15%)", "rk_dual_15", f"rk_{best_kf_key}_15"),
            ("Lo 28%/1.6× (δ=15%)", "lo28_dual_15", f"lo28_{best_kf_key}_15"),
            ("Lo 20%/1.2× (δ=15%)", "lo20_dual_15", f"lo20_{best_kf_key}_15"),
            ("Rate-Lo 一次方 (δ=15%)", "rlo_dual_15", f"rlo_{best_kf_key}_15"),
        ]:
            cd, ck = crisis_table[cid][kd], crisis_table[cid][kk]
            d1d = f"{cd['days_to_le100']}d" if cd["days_to_le100"] is not None else "—"
            d2d = f"{cd['days_to_le75']}d" if cd["days_to_le75"] is not None else "—"
            d1k = f"{ck['days_to_le100']}d" if ck["days_to_le100"] is not None else "—"
            d2k = f"{ck['days_to_le75']}d" if ck["days_to_le75"] is not None else "—"
            print(
                f"  {pair_lbl:<22} | Dual: Ret {cd['period_ret_pct']:+6.1f}%, MDD -{cd['period_mdd_pct']:4.1f}%, "
                f"<=1.0/{'<=.75'}: {d1d:>4}/{d2d:<4}, minB {cd['min_beta']:.2f}"
                f" || KF: Ret {ck['period_ret_pct']:+6.1f}%, MDD -{ck['period_mdd_pct']:4.1f}%, "
                f"<=1.0/{'<=.75'}: {d1k:>4}/{d2k:<4}, minB {ck['min_beta']:.2f}"
            )

    # ── Dedicated Model B (2001–2026 Live ^VXN) Paired MC & Crisis Analysis ──
    if data.vxn_available:
        idx_vxn_start = next((i for i, v in enumerate(data.vxn_lag) if v is not None), None)
        if idx_vxn_start is not None:
            print(
                f"\n=== 7. MODEL B (HV + ^VXN) DEDICATED 2001–2026 PAIRED MC "
                f"({args.sims:,} sims, {args.mc_years}Y, L={args.block_len}, sample >= {data.dates[idx_vxn_start]}) ==="
            )
            paths_2001 = _generate_bootstrap_paths(
                data.n, idx_vxn_start, args.sims, args.mc_years, args.block_len, args.seed + 2001
            )
            payload_2001 = {**payload, "paths": paths_2001}
            b_keys = [
                "rk_dual_15", f"rk_{best_kf_key}_15", "rk_kf_w5_p98_15",
                "rk_kf_b_smooth_15", "rk_kf_b_fast_15", "rk_vxn_hybrid_15",
                "lo28_dual_15", f"lo28_{best_kf_key}_15", "lo28_kf_b_smooth_15", "lo28_vxn_hybrid_15",
                "lo20_dual_15", f"lo20_{best_kf_key}_15", "lo20_kf_b_smooth_15",
                "rlo_dual_15", f"rlo_{best_kf_key}_15", "rlo_kf_b_smooth_15", "rlo_vxn_hybrid_15",
                "bh_100",
            ]
            spec_map = {s.key: s for s in specs}
            b_specs = [spec_map[k] for k in b_keys if k in spec_map]
            b_tasks = [(sp, sp.vol_key) for sp in b_specs]
            boot_2001: Dict[str, Dict[str, Any]] = {}
            if args.workers > 1:
                with mp.Pool(processes=args.workers, initializer=_init_boot_worker, initargs=(payload_2001,)) as pool:
                    for k, res in pool.map(_run_boot_strategy, b_tasks):
                        boot_2001[k] = res
            else:
                _init_boot_worker(payload_2001)
                for t in b_tasks:
                    k, res = _run_boot_strategy(t)
                    boot_2001[k] = res

            print(
                f"{'Strategy + Vol Core (2001–2026 MC)':<46} | {'CAGR P5/P50/P95':>20} | {'Sharpe P5/P50/P95':>19} | "
                f"{'MDD P5/P50/P95':>19} | {'Tr50':>5} | {'TO50':>5}"
            )
            print("-" * 126)
            for sp in b_specs:
                b = boot_2001[sp.key]
                lbl = f"{sp.name} [{sp.vol_label}]"
                c_str = f"{b['cagr_p5']:5.1f}/{b['cagr_p50']:5.1f}/{b['cagr_p95']:5.1f}%"
                s_str = f"{b['sharpe_p5']:.2f}/{b['sharpe_p50']:.2f}/{b['sharpe_p95']:.2f}"
                m_str = f"{b['mdd_p5']:4.1f}/{b['mdd_p50']:4.1f}/{b['mdd_p95']:4.1f}%"
                print(f"{lbl:<46} | {c_str:>20} | {s_str:>19} | {m_str:>19} | {b['trades_p50']:5.1f} | {b['turnover_p50']:4.0f}%")

            print("\n--- Model B Paired Win Rates (2001–2026 MC, 1,200 identical paths) ---")
            for lbl_p, k_base, k_test in [
                ("RK: KF-B1(VXN) vs Dual-HV",    "rk_dual_15",         "rk_kf_b_smooth_15"),
                ("RK: KF-B1(VXN) vs Model A",    f"rk_{best_kf_key}_15", "rk_kf_b_smooth_15"),
                ("RK: KF-B2(5d+VXN) vs Dual-HV", "rk_dual_15",         "rk_kf_b_fast_15"),
                ("RK: VXN-Hybrid vs Dual-HV",    "rk_dual_15",         "rk_vxn_hybrid_15"),
                ("Lo28: KF-B1(VXN) vs Dual-HV",  "lo28_dual_15",       "lo28_kf_b_smooth_15"),
                ("Lo28: VXN-Hybrid vs Dual-HV",  "lo28_dual_15",       "lo28_vxn_hybrid_15"),
                ("Lo20: KF-B1(VXN) vs Dual-HV",  "lo20_dual_15",       "lo20_kf_b_smooth_15"),
                ("Rate-Lo: KF-B1 vs Dual-HV",    "rlo_dual_15",        "rlo_kf_b_smooth_15"),
            ]:
                if k_base not in boot_2001 or k_test not in boot_2001:
                    continue
                b0, b1 = boot_2001[k_base], boot_2001[k_test]
                ns = len(b0["cagr_raw"])
                wc = sum(1 for i in range(ns) if b1["cagr_raw"][i] > b0["cagr_raw"][i]) / ns * 100
                ws = sum(1 for i in range(ns) if b1["sharpe_raw"][i] > b0["sharpe_raw"][i]) / ns * 100
                wm = sum(1 for i in range(ns) if b1["mdd_raw"][i] < b0["mdd_raw"][i]) / ns * 100
                print(f"  {lbl_p:<30} | Wins: CAGR {wc:5.1f}%, Sharpe {ws:5.1f}%, Shallower MDD {wm:5.1f}%")

            print("\n--- Model B Crisis Reaction Speed (2008 GFC, 2020 COVID, 2022 Hiking Bear) ---")
            for cid, clbl, sd, ed in CRISES:
                if cid in ("1987_crash", "2000_dotcom"):
                    continue
                bh_c = crisis_table[cid]["bh_100"]
                print(f"\n  [{clbl}] NDX B&H: Ret {bh_c['period_ret_pct']:+.1f}%, MDD -{bh_c['period_mdd_pct']:.1f}%")
                for k_show in [
                    "rk_dual_15", f"rk_{best_kf_key}_15", "rk_kf_b_smooth_15", "rk_kf_b_fast_15", "rk_vxn_hybrid_15",
                    "lo28_dual_15", "lo28_kf_b_smooth_15", "lo28_vxn_hybrid_15",
                ]:
                    if k_show not in crisis_table[cid]:
                        continue
                    c = crisis_table[cid][k_show]
                    sp = spec_map[k_show]
                    d1 = f"{c['days_to_le100']}d" if c["days_to_le100"] is not None else "—"
                    d2 = f"{c['days_to_le75']}d" if c["days_to_le75"] is not None else "—"
                    print(
                        f"    {(sp.name + ' [' + sp.vol_label + ']'):<44} | Ret {c['period_ret_pct']:+6.1f}%, "
                        f"MDD -{c['period_mdd_pct']:4.1f}%, <=1.0/<=.75: {d1:>4}/{d2:<4}, minB {c['min_beta']:.2f}"
                    )

    # ── Generate HTML Report ─────────────────────────────────────────────────
    report_path = os.path.join(REPORTS_DIR, "kalman_vs_dual_hv.html")
    meta = {
        "start_date": hist_full["bh_100"]["start_date"],
        "end_date": hist_full["bh_100"]["end_date"],
        "years": hist_full["bh_100"]["years"],
        "rf_source": data.rf_source,
        "sims": args.sims,
        "mc_years": args.mc_years,
        "block_len": args.block_len,
        "vxn_available": data.vxn_available,
        "best_kf_key": best_kf_key,
    }
    generate_html_report(
        out_path=report_path,
        data=data,
        kf_outputs=kf_outputs,
        vol_diag=vol_diag,
        specs=specs,
        hist_full=hist_full,
        hist_2001=hist_2001,
        boot_res=boot_res,
        crisis_table=crisis_table,
        best_kf_key=best_kf_key,
        meta=meta,
    )
    elapsed = time.time() - t0
    print(f"\n[Done] Report saved to {report_path} ({elapsed:.1f}s)")


if __name__ == "__main__":
    main()
