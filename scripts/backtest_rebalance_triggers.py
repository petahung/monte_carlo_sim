#!/usr/bin/env python3
"""
backtest_rebalance_triggers.py
==============================
NDX Asset Allocation Rebalancing & Volatility Targeting Backtest Engine
with Dual-Track Validation (Historical Backtest + Stationary Block Bootstrap).

Features:
  1. Reuses project data (data/ndx_leveraged.csv & USD money-market RF CSV).
  2. Auto-fetches & caches CBOE volatility indices (^VXN, ^VIX, ^VIX3M) to
     data/volatility_indices.csv via yfinance (with CBOE CSV fallback), and
     gracefully falls back to a clearly flagged realized-volatility proxy when
     run in an offline environment.
  3. Strictly eliminates look-ahead bias: day-t target weights use ONLY signals
     computed up to close of day t-1 (hv21, hv125, VXN, VIX, VIX3M).
  4. Evaluates 6 core strategy groups (including both the original index.html
     `smart` strategy and the `433_smart` specification as independent controls)
     plus a full 54-config Andrew Lo parameter grid.
  5. Runs 1,000-path Stationary Block Bootstrap (Politis & Romano 1994,
     L=126/252) with joint-row sampling (returns + precomputed rolling vol + RF
     + VXN/VIX/VIX3M sampled together per row to avoid seam distortion).
  6. Exports structured JSON results (data/rebalance_backtest_results.json) and
     generates a self-contained interactive Chart.js HTML report
     (rebalance_backtest_report.html) styled identically to index.html.

Usage:
    python3 scripts/backtest_rebalance_triggers.py
    python3 scripts/backtest_rebalance_triggers.py --fetch-vol --sims 1000 --block-len 126
    python3 scripts/backtest_rebalance_triggers.py --borrow-spread 0.0075 --tx-cost-bps 5.0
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
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(SCRIPT_DIR)
DATA_DIR = os.path.join(ROOT_DIR, "data")

TRADING_DAYS_PER_YEAR = 252
SQRT_252 = math.sqrt(TRADING_DAYS_PER_YEAR)


# ─────────────────────────────────────────────────────────────────────────────
# 1. Data Loading, Volatility Index Caching & Lagged Indicator Precomputation
# ─────────────────────────────────────────────────────────────────────────────


@dataclass
class MarketDataset:
    dates: List[str]
    close: List[float]
    r_ndx: List[float]
    r_2x_adj: List[float]
    rf_annual: List[float]
    rf_daily: List[float]
    hv21_lag1: List[float]
    hv125_lag1: List[float]
    vxn_lag1: List[Optional[float]]
    vix_lag1: List[Optional[float]]
    vix3m_lag1: List[Optional[float]]
    vol_source: str  # "cboe_yfinance" | "offline_proxy_hv"
    is_year_end: List[bool]

    @property
    def n(self) -> int:
        return len(self.dates)

    def slice_from_date(self, start_date: str) -> "MarketDataset":
        idx = 0
        for i, d in enumerate(self.dates):
            if d >= start_date:
                idx = i
                break
        return MarketDataset(
            dates=self.dates[idx:],
            close=self.close[idx:],
            r_ndx=self.r_ndx[idx:],
            r_2x_adj=self.r_2x_adj[idx:],
            rf_annual=self.rf_annual[idx:],
            rf_daily=self.rf_daily[idx:],
            hv21_lag1=self.hv21_lag1[idx:],
            hv125_lag1=self.hv125_lag1[idx:],
            vxn_lag1=self.vxn_lag1[idx:],
            vix_lag1=self.vix_lag1[idx:],
            vix3m_lag1=self.vix3m_lag1[idx:],
            vol_source=self.vol_source,
            is_year_end=self.is_year_end[idx:],
        )


def _fetch_vol_indices_online(out_csv: str, start: str = "1990-01-01") -> bool:
    """Download ^VXN, ^VIX, ^VIX3M via yfinance (or CBOE CDN fallback) and cache to CSV."""
    series_map: Dict[str, Dict[str, float]] = {"VXN": {}, "VIX": {}, "VIX3M": {}}

    # Attempt 1: yfinance
    try:
        import yfinance as yf  # type: ignore

        tickers = {"VXN": "^VXN", "VIX": "^VIX", "VIX3M": "^VIX3M"}
        for key, tk in tickers.items():
            raw = yf.download(
                tk, start=start, auto_adjust=False, progress=False, multi_level_index=False
            )
            if raw is not None and not raw.empty and "Close" in raw.columns:
                for idx_dt, val in raw["Close"].dropna().items():
                    d_str = idx_dt.strftime("%Y-%m-%d")
                    series_map[key][d_str] = float(val)
    except Exception:
        pass

    # Attempt 2: CBOE direct daily historical CSVs for any missing series
    cboe_urls = {
        "VXN": "https://cdn.cboe.com/api/global/us_indices/daily_prices/VXN_History.csv",
        "VIX": "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv",
        "VIX3M": "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX3M_History.csv",
    }
    ctx = ssl.create_default_context()
    for key, url in cboe_urls.items():
        if series_map[key]:
            continue
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=8, context=ctx) as resp:
                text = resp.read().decode("utf-8", errors="ignore")
            reader = csv.DictReader(text.splitlines())
            for row in reader:
                d_raw = (row.get("DATE") or row.get("Date") or "").strip()
                c_raw = (row.get("CLOSE") or row.get("Close") or "").strip()
                if not d_raw or not c_raw:
                    continue
                try:
                    if "/" in d_raw:
                        d_obj = dt.datetime.strptime(d_raw, "%m/%d/%Y")
                    else:
                        d_obj = dt.datetime.strptime(d_raw[:10], "%Y-%m-%d")
                    series_map[key][d_obj.strftime("%Y-%m-%d")] = float(c_raw)
                except ValueError:
                    continue
        except Exception:
            continue

    all_dates = sorted(
        set(series_map["VXN"]) | set(series_map["VIX"]) | set(series_map["VIX3M"])
    )
    if not all_dates or not series_map["VXN"]:
        return False

    with open(out_csv, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["Date", "VXN", "VIX", "VIX3M"])
        for d in all_dates:
            w.writerow(
                [
                    d,
                    f"{series_map['VXN'][d]:.4f}" if d in series_map["VXN"] else "",
                    f"{series_map['VIX'][d]:.4f}" if d in series_map["VIX"] else "",
                    f"{series_map['VIX3M'][d]:.4f}" if d in series_map["VIX3M"] else "",
                ]
            )
    return True


def _load_vol_cache(vol_csv: str) -> Dict[str, Tuple[Optional[float], Optional[float], Optional[float]]]:
    data: Dict[str, Tuple[Optional[float], Optional[float], Optional[float]]] = {}
    if not os.path.exists(vol_csv):
        return data
    with open(vol_csv, "r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            d = row["Date"].strip()
            vxn = float(row["VXN"]) if row.get("VXN") else None
            vix = float(row["VIX"]) if row.get("VIX") else None
            vix3m = float(row["VIX3M"]) if row.get("VIX3M") else None
            data[d] = (vxn, vix, vix3m)
    return data


def _rolling_sample_std_ann(returns: List[float], window: int) -> List[Optional[float]]:
    """
    Compute strictly lagged rolling annualized sample std:
      out[t] = sample_std(returns[t-window : t]) * sqrt(252)
    Uses ONLY returns up to t-1 (zero look-ahead bias).
    """
    n = len(returns)
    out: List[Optional[float]] = [None] * n
    if n <= window:
        return out
    for t in range(window, n):
        # Numerically stable two-pass variance on the window [t-window .. t-1]
        s = 0.0
        start = t - window
        for k in range(start, t):
            s += returns[k]
        mean = s / window
        ss = 0.0
        for k in range(start, t):
            diff = returns[k] - mean
            ss += diff * diff
        out[t] = math.sqrt(ss / (window - 1)) * SQRT_252
    return out


def load_market_dataset(fetch_vol: bool = False) -> MarketDataset:
    ndx_csv = os.path.join(DATA_DIR, "ndx_leveraged.csv")
    if not os.path.exists(ndx_csv):
        raise FileNotFoundError(f"Missing required project dataset: {ndx_csv}")

    # Deduplicate by Date and sort ascending
    by_date: Dict[str, Dict[str, str]] = {}
    with open(ndx_csv, "r", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            d = row["Date"].strip()
            if d:
                by_date[d] = row

    sorted_dates = sorted(by_date.keys())
    dates: List[str] = []
    close: List[float] = []
    r_ndx: List[float] = []
    r_2x_adj: List[float] = []
    rf_annual: List[float] = []
    rf_daily: List[float] = []

    if SCRIPT_DIR not in sys.path:
        sys.path.insert(0, SCRIPT_DIR)
    from rf_loader import build_rf_lookup

    rf_lookup = build_rf_lookup(DATA_DIR)
    er2_daily = 0.0095 / TRADING_DAYS_PER_YEAR
    irx_used_count = 0

    for d in sorted_dates:
        row = by_date[d]
        dates.append(d)
        close.append(float(row["NDX_Close"]))
        r_d = float(row["NDX_DailyReturn"]) / 100.0
        r_ndx.append(r_d)

        rf_pct, rf_src = rf_lookup.lookup_with_source(d)
        if rf_src in ("irx_exact", "irx_prior", "irx_carry"):
            rf_ann = rf_pct / 100.0
            rf_d = rf_ann / TRADING_DAYS_PER_YEAR
            r_2x = 2.0 * r_d - rf_d - er2_daily
            irx_used_count += 1
        else:
            rf_ann = float(row["RF_Annual_Pct"]) / 100.0
            rf_d = rf_ann / TRADING_DAYS_PER_YEAR
            r_2x = float(row["NDX2L_Adj_DailyReturn"]) / 100.0

        r_2x_adj.append(r_2x)
        rf_annual.append(rf_ann)
        rf_daily.append(rf_d)

    if irx_used_count > 0:
        print(
            f"[Data] Risk-free rate: matched {irx_used_count:,}/{len(dates):,} trading days "
            f"from data/irx_history.csv (^IRX daily close)"
        )

    # Precompute strictly lagged rolling historical volatility (t-1 close)
    hv21_all = _rolling_sample_std_ann(r_ndx, 21)
    hv125_all = _rolling_sample_std_ann(r_ndx, 125)

    # Load or fetch CBOE volatility indices
    vol_csv = os.path.join(DATA_DIR, "volatility_indices.csv")
    if fetch_vol or not os.path.exists(vol_csv):
        fetched = _fetch_vol_indices_online(vol_csv)
        if fetched:
            print(f"[Data] Downloaded and cached volatility indices to {vol_csv}")
        elif not os.path.exists(vol_csv):
            print(
                "[Data] Offline / unreachable Yahoo Finance & CBOE CDN: "
                "using clearly labeled HV21/HV125 realized-volatility proxy for Strategy 6."
            )

    vol_cache = _load_vol_cache(vol_csv)
    has_real_vol = bool(vol_cache)

    # Align and strictly lag by 1 trading day (close of t-1) with forward-fill
    vxn_lag1_all: List[Optional[float]] = [None] * len(dates)
    vix_lag1_all: List[Optional[float]] = [None] * len(dates)
    vix3m_lag1_all: List[Optional[float]] = [None] * len(dates)

    if has_real_vol:
        last_vxn: Optional[float] = None
        last_vix: Optional[float] = None
        last_vix3m: Optional[float] = None
        for t, d in enumerate(dates):
            # Signal on day t uses values known at close of day t-1
            vxn_lag1_all[t] = last_vxn
            vix_lag1_all[t] = last_vix
            vix3m_lag1_all[t] = last_vix3m
            if d in vol_cache:
                vx, vi, vi3 = vol_cache[d]
                if vx is not None:
                    last_vxn = vx
                if vi is not None:
                    last_vix = vi
                if vi3 is not None:
                    last_vix3m = vi3
        vol_source = "cboe_yfinance"
    else:
        # Offline proxy strictly from lagged HV21 / HV125
        for t in range(len(dates)):
            if hv21_all[t] is not None:
                vxn_lag1_all[t] = hv21_all[t] * 100.0
                vix_lag1_all[t] = hv21_all[t] * 100.0
            if hv125_all[t] is not None:
                vix3m_lag1_all[t] = hv125_all[t] * 100.0
        vol_source = "offline_proxy_hv"

    # Trim initial 125-day warmup so EVERY strategy starts cleanly on identical date
    # with valid hv21_lag1 and hv125_lag1 (zero NaN, zero warmup bias)
    w = 125
    dates_t = dates[w:]
    n_t = len(dates_t)
    is_year_end = [False] * n_t
    for i in range(n_t - 1):
        if dates_t[i][:4] != dates_t[i + 1][:4]:
            is_year_end[i] = True

    return MarketDataset(
        dates=dates_t,
        close=close[w:],
        r_ndx=r_ndx[w:],
        r_2x_adj=r_2x_adj[w:],
        rf_annual=rf_annual[w:],
        rf_daily=rf_daily[w:],
        hv21_lag1=[float(x) for x in hv21_all[w:]],
        hv125_lag1=[float(x) for x in hv125_all[w:]],
        vxn_lag1=vxn_lag1_all[w:],
        vix_lag1=vix_lag1_all[w:],
        vix3m_lag1=vix3m_lag1_all[w:],
        vol_source=vol_source,
        is_year_end=is_year_end,
    )


# ─────────────────────────────────────────────────────────────────────────────
# 2. Strategy Definitions & Modular Simulation Engine
# ─────────────────────────────────────────────────────────────────────────────


@dataclass
class StrategyConfig:
    key: str
    name: str
    group: str
    kind: str  # "benchmark" | "calendar" | "drift" | "433_smart" | "project_smart" | "433_naive" | "lo" | "hybrid_drift_vxn" | "hybrid_lo_vxn" | "hybrid_lo_term"
    params: Dict[str, Any]
    headline: bool = True
    color: str = "#3b82f6"


def build_default_strategies() -> Tuple[List[StrategyConfig], List[StrategyConfig]]:
    """Return (headline_strategies, lo_grid_strategies)."""
    headline = [
        StrategyConfig(
            key="benchmark_ndx",
            name="1. Benchmark (100% NDX B&H)",
            group="Benchmark",
            kind="benchmark",
            params={},
            color="#94a3b8",
        ),
        StrategyConfig(
            key="cal_70_30_q",
            name="2a. 定期再平衡 70/30 (每季63日)",
            group="Calendar",
            kind="calendar",
            params={"target_w": 0.70, "interval": 63},
            color="#64748b",
        ),
        StrategyConfig(
            key="cal_70_30_y",
            name="2b. 定期再平衡 70/30 (每年252日)",
            group="Calendar",
            kind="calendar",
            params={"target_w": 0.70, "interval": 252},
            color="#475569",
        ),
        StrategyConfig(
            key="433_naive",
            name="2c. 433 無腦定期再平衡 (年調回40/30/30)",
            group="Calendar",
            kind="433_naive",
            params={"alloc": (0.40, 0.30, 0.30)},
            color="#f59e0b",
        ),
        StrategyConfig(
            key="drift_70_30_3pct",
            name="3a. 比例偏移 70/30 (±3% 日檢)",
            group="Drift",
            kind="drift",
            params={"target_w": 0.70, "threshold": 0.03, "check_interval": 1},
            color="#06b6d4",
        ),
        StrategyConfig(
            key="drift_70_30_5pct",
            name="3b. 比例偏移 70/30 (±5% 日檢)",
            group="Drift",
            kind="drift",
            params={"target_w": 0.70, "threshold": 0.05, "check_interval": 1},
            color="#0ea5e9",
        ),
        StrategyConfig(
            key="drift_70_30_10pct",
            name="3c. 比例偏移 70/30 (±10% 日檢)",
            group="Drift",
            kind="drift",
            params={"target_w": 0.70, "threshold": 0.10, "check_interval": 1},
            color="#38bdf8",
        ),
        StrategyConfig(
            key="433_smart",
            name="4a. 433 聰明再平衡 (規格: 漲賣30%/跌補2%)",
            group="433_Smart",
            kind="433_smart",
            params={"alloc": (0.40, 0.30, 0.30), "gain_pct": 0.30, "down_pct": 0.02},
            color="#ef4444",
        ),
        StrategyConfig(
            key="project_smart_433",
            name="4b. 專案原版 Smart (index.html: 漲賣40%/跌補2%/息再投)",
            group="433_Smart",
            kind="project_smart",
            params={
                "alloc": (0.40, 0.30, 0.30),
                "gain_pct": 0.40,
                "down_pct": 0.02,
                "cash_reinvest": True,
            },
            color="#f97316",
        ),
        StrategyConfig(
            key="lo_base_169_13_b0",
            name="5a. Andrew Lo 原版 (σ=16.9%, L=1.3, 21d, δ=0%)",
            group="Lo_VolTarget",
            kind="lo",
            params={"sigma_target": 0.169, "l_max": 1.3, "dual": False, "band": 0.00},
            color="#a78bfa",
        ),
        StrategyConfig(
            key="lo_base_20_13_b5",
            name="5b. Andrew Lo 基礎+緩衝 (σ=20%, L=1.3, 21d, δ=5%)",
            group="Lo_VolTarget",
            kind="lo",
            params={"sigma_target": 0.20, "l_max": 1.3, "dual": False, "band": 0.05},
            color="#8b5cf6",
        ),
        StrategyConfig(
            key="lo_dual_20_13_b5",
            name="5c. Andrew Lo 雙窗口防禦 (σ=20%, L=1.3, max21/125, δ=5%)",
            group="Lo_VolTarget",
            kind="lo",
            params={"sigma_target": 0.20, "l_max": 1.3, "dual": True, "band": 0.05},
            color="#22c55e",
        ),
        StrategyConfig(
            key="lo_dual_24_15_b5",
            name="5d. Andrew Lo 積極雙窗口 (σ=24%, L=1.5, max21/125, δ=5%)",
            group="Lo_VolTarget",
            kind="lo",
            params={"sigma_target": 0.24, "l_max": 1.5, "dual": True, "band": 0.05},
            color="#10b981",
        ),
        StrategyConfig(
            key="lo_dual_20_10_b5",
            name="5e. Andrew Lo 無槓桿雙窗口 (σ=20%, L=1.0, max21/125, δ=5%)",
            group="Lo_VolTarget",
            kind="lo",
            params={"sigma_target": 0.20, "l_max": 1.0, "dual": True, "band": 0.05},
            color="#34d399",
        ),
        StrategyConfig(
            key="hybrid_drift_vxn",
            name="6a. 混合濾網: Drift ±5% + VXN>30 減半補倉",
            group="Hybrid",
            kind="hybrid_drift_vxn",
            params={"target_w": 0.70, "threshold": 0.05, "vxn_thr": 30.0},
            color="#ec4899",
        ),
        StrategyConfig(
            key="hybrid_lo_vxn",
            name="6b. 混合濾網: Lo 雙窗口(20%/1.3/5%) + VXN>30 降槓桿",
            group="Hybrid",
            kind="hybrid_lo_vxn",
            params={
                "sigma_target": 0.20,
                "l_max": 1.3,
                "dual": True,
                "band": 0.05,
                "vxn_warn": 30.0,
                "vxn_panic": 40.0,
            },
            color="#3b82f6",
        ),
        StrategyConfig(
            key="hybrid_lo_term",
            name="6c. 混合濾網: Lo 雙窗口(20%/1.3/5%) + VIX 期限結構切換",
            group="Hybrid",
            kind="hybrid_lo_term",
            params={"sigma_target": 0.20, "l_max": 1.3, "dual": True, "band": 0.05},
            color="#eab308",
        ),
        # ── Initial Beta 1.2 Comparison Suite ────────────────────────────────
        StrategyConfig(
            key="b12_bh_80_20",
            name="B1.2-1. Benchmark 80% NDX + 20% 2× (不再平衡)",
            group="Beta12",
            kind="multi_bh",
            params={"alloc": (0.80, 0.20, 0.00)},
            color="#cbd5e1",
        ),
        StrategyConfig(
            key="b12_cal_80_20_y",
            name="B1.2-2a. 定期年再平衡 80% NDX + 20% 2×",
            group="Beta12",
            kind="433_naive",
            params={"alloc": (0.80, 0.20, 0.00)},
            color="#94a3b8",
        ),
        StrategyConfig(
            key="b12_drift_80_20_5pct",
            name="B1.2-2b. Beta 偏移閾值 80/20 (±0.05 日檢)",
            group="Beta12",
            kind="multi_drift_beta",
            params={"alloc": (0.80, 0.20, 0.00), "target_beta": 1.20, "beta_thr": 0.05},
            color="#38bdf8",
        ),
        StrategyConfig(
            key="b12_442_naive",
            name="B1.2-3a. 442 無腦年再平衡 (40% 1× / 40% 2× / 20% 現金)",
            group="Beta12",
            kind="433_naive",
            params={"alloc": (0.40, 0.40, 0.20)},
            color="#f59e0b",
        ),
        StrategyConfig(
            key="b12_442_smart",
            name="B1.2-3b. 442 聰明再平衡 (規格: 漲賣30%/跌補2%)",
            group="Beta12",
            kind="433_smart",
            params={"alloc": (0.40, 0.40, 0.20), "gain_pct": 0.30, "down_pct": 0.02},
            color="#ef4444",
        ),
        StrategyConfig(
            key="b12_project_smart_442",
            name="B1.2-3c. 專案原版 Smart 442 (漲賣40%/跌補2%/息再投)",
            group="Beta12",
            kind="project_smart",
            params={
                "alloc": (0.40, 0.40, 0.20),
                "gain_pct": 0.40,
                "down_pct": 0.02,
                "cash_reinvest": True,
            },
            color="#f97316",
        ),
        StrategyConfig(
            key="b12_253_smart",
            name="B1.2-3d. 253 聰明再平衡 (20% 1× / 50% 2× / 30% 現金)",
            group="Beta12",
            kind="433_smart",
            params={"alloc": (0.20, 0.50, 0.30), "gain_pct": 0.30, "down_pct": 0.02},
            color="#fb7185",
        ),
        StrategyConfig(
            key="b12_lo_dual_20_12_b5",
            name="B1.2-4a. Andrew Lo 雙窗口 (初始/上限1.2×, σ=20%, δ=5%)",
            group="Beta12",
            kind="lo",
            params={"sigma_target": 0.20, "l_max": 1.2, "dual": True, "band": 0.05},
            color="#22c55e",
        ),
        StrategyConfig(
            key="b12_lo_dual_24_12_b5",
            name="B1.2-4b. Andrew Lo 雙窗口 (初始/上限1.2×, σ=24%, δ=5%)",
            group="Beta12",
            kind="lo",
            params={"sigma_target": 0.24, "l_max": 1.2, "dual": True, "band": 0.05},
            color="#10b981",
        ),
        StrategyConfig(
            key="b12_lo_dual_28_16_b5",
            name="B1.2-4c. Andrew Lo 雙窗口 (長期平均Beta≈1.2, σ=28%, L=1.6, δ=5%)",
            group="Beta12",
            kind="lo",
            params={"sigma_target": 0.28, "l_max": 1.6, "dual": True, "band": 0.05},
            color="#a78bfa",
        ),
    ]

    # Full 54-configuration Andrew Lo grid: 2 windows x 3 targets x 3 L_max x 3 bands
    lo_grid: List[StrategyConfig] = []
    for dual in (False, True):
        win_lbl = "dual" if dual else "21d"
        for st in (0.169, 0.20, 0.24):
            for lm in (1.0, 1.3, 1.5):
                for band in (0.00, 0.03, 0.05):
                    key = f"grid_lo_{win_lbl}_s{int(round(st*1000))}_L{int(round(lm*10))}_b{int(round(band*100))}"
                    lo_grid.append(
                        StrategyConfig(
                            key=key,
                            name=f"Lo {win_lbl} σ={st*100:.1f}% L={lm:.1f} δ={band*100:.0f}%",
                            group="Lo_Grid",
                            kind="lo",
                            params={
                                "sigma_target": st,
                                "l_max": lm,
                                "dual": dual,
                                "band": band,
                            },
                            headline=False,
                        )
                    )
    return headline, lo_grid


def simulate_path(
    cfg: StrategyConfig,
    r_ndx: List[float],
    r_2x_adj: List[float],
    rf_daily: List[float],
    hv21_lag1: List[float],
    hv125_lag1: List[float],
    vxn_lag1: List[Optional[float]],
    vix_lag1: List[Optional[float]],
    vix3m_lag1: List[Optional[float]],
    is_year_end: Optional[List[bool]],
    borrow_spread: float,
    tx_cost_rate: float,
    record_series: bool = False,
) -> Dict[str, Any]:
    """
    Simulate one path (either historical or one bootstrapped sequence).
    Returns summary metrics and optionally daily equity & effective beta curves.
    """
    n = len(r_ndx)
    kind = cfg.kind
    p = cfg.params
    spread_daily = borrow_spread / TRADING_DAYS_PER_YEAR

    nav = 1.0
    peak = 1.0
    max_dd = 0.0
    beta_sum = 0.0
    turnover_sum = 0.0
    rebal_trades = 0

    # For Sharpe & Sortino (daily excess returns over rf)
    ex_sum = 0.0
    ex_sq_sum = 0.0
    down_sq_sum = 0.0
    ret_sum = 0.0
    ret_sq_sum = 0.0

    nav_series = [0.0] * n if record_series else None
    beta_series = [0.0] * n if record_series else None

    # ── Branch A: Multi-sleeve strategies (1x NDX + 2x NDX2L_adj + Cash) ──
    if kind in ("433_smart", "project_smart", "433_naive", "multi_bh", "multi_drift_beta"):
        a0, a1, a3 = p["alloc"]
        v0, v1, v3 = a0, a1, a3
        ys1 = v1
        gain_pct = p.get("gain_pct", 0.30)
        down_pct = p.get("down_pct", 0.02)
        cash_reinvest = p.get("cash_reinvest", False)
        target_beta = p.get("target_beta", a0 + 2.0 * a1)
        beta_thr = p.get("beta_thr", 0.05)
        risk_denom = a0 + a1

        for t in range(n):
            rn = r_ndx[t]
            r2 = r_2x_adj[t]
            rf = rf_daily[t]

            prev_nav = v0 + v1 + v3
            if prev_nav <= 1e-12:
                if record_series:
                    nav_series[t] = 0.0
                    beta_series[t] = 0.0
                continue

            # Effective beta held during day t (before return realization)
            day_beta = (v0 + 2.0 * v1) / prev_nav
            beta_sum += day_beta

            # Apply daily returns
            v0 *= 1.0 + rn
            if v0 < 0.0:
                v0 = 0.0
            v1 *= 1.0 + r2
            if v1 < 0.0:
                v1 = 0.0
            ci = v3 * rf
            v3 += ci

            if cash_reinvest and ci > 0.0 and risk_denom > 0.0:
                v0 += ci * (a0 / risk_denom)
                v1 += ci * (a1 / risk_denom)
                v3 -= ci

            tv = v0 + v1 + v3

            # Determine rebalance trigger
            if kind == "multi_bh":
                do_rebal = False
            elif kind == "multi_drift_beta":
                cur_beta = (v0 + 2.0 * v1) / tv if tv > 1e-12 else 0.0
                do_rebal = abs(cur_beta - target_beta) > beta_thr
            elif kind == "project_smart" or is_year_end is None:
                do_rebal = ((t + 1) % TRADING_DAYS_PER_YEAR) == 0
            else:
                do_rebal = is_year_end[t]

            if do_rebal and tv > 1e-12:
                if kind in ("433_naive", "multi_drift_beta"):
                    nw0, nw1, nw3 = tv * a0, tv * a1, tv * a3
                    to = 0.5 * (abs(nw0 - v0) + abs(nw1 - v1) + abs(nw3 - v3)) / tv
                    cost = to * tx_cost_rate
                    scale = max(0.0, 1.0 - cost)
                    v0, v1, v3 = nw0 * scale, nw1 * scale, nw3 * scale
                    if to > 1e-9:
                        turnover_sum += to
                        rebal_trades += 1
                else:
                    # 433_smart / project_smart
                    if v1 > ys1:
                        move = (v1 - ys1) * gain_pct
                        v1 -= move
                        v3 += move
                    else:
                        move = min(tv * down_pct, v3)
                        v3 -= move
                        v1 += move
                    to = move / tv
                    if to > 1e-9:
                        cost = move * tx_cost_rate
                        # Deduct trading fee from cash if available, else proportionally
                        if v3 >= cost:
                            v3 -= cost
                        else:
                            scale = max(0.0, (tv - cost) / tv)
                            v0 *= scale
                            v1 *= scale
                            v3 *= scale
                        turnover_sum += to
                        rebal_trades += 1
                    ys1 = v1

            nav = v0 + v1 + v3
            rp = (nav / prev_nav) - 1.0
            ex = rp - rf
            ret_sum += rp
            ret_sq_sum += rp * rp
            ex_sum += ex
            ex_sq_sum += ex * ex
            if ex < 0.0:
                down_sq_sum += ex * ex

            if nav > peak:
                peak = nav
            dd = (nav - peak) / peak
            if dd < max_dd:
                max_dd = dd

            if record_series:
                nav_series[t] = nav
                beta_series[t] = day_beta

    # ── Branch B: Single-exposure / Dynamic-Beta strategies ──
    else:
        if kind == "benchmark":
            w_actual = 1.0
        elif kind in ("calendar", "drift", "hybrid_drift_vxn"):
            w_actual = p["target_w"]
        else:
            # Initialize on day 0 using day-0 lagged vol
            sig0 = (
                max(hv21_lag1[0], hv125_lag1[0])
                if p.get("dual", False)
                else hv21_lag1[0]
            )
            w_actual = min(p["l_max"], p["sigma_target"] / max(sig0, 0.01))

        # Pre-extract hot parameters to local variables for speed
        target_w = p.get("target_w", 1.0)
        interval = p.get("interval", 252)
        threshold = p.get("threshold", 0.05)
        check_int = p.get("check_interval", 1)
        sigma_target = p.get("sigma_target", 0.20)
        l_max = p.get("l_max", 1.3)
        dual = p.get("dual", False)
        band = p.get("band", 0.0)
        vxn_thr = p.get("vxn_thr", 30.0)
        vxn_warn = p.get("vxn_warn", 30.0)
        vxn_panic = p.get("vxn_panic", 40.0)

        for t in range(n):
            rn = r_ndx[t]
            rf = rf_daily[t]

            # Step 1: Decide day-t target weight w_t using ONLY t-1 information
            w_t = w_actual
            traded = False
            to = 0.0

            if kind == "benchmark":
                w_t = 1.0

            elif kind == "calendar":
                if t > 0 and (t % interval == 0):
                    to = abs(target_w - w_actual)
                    w_t = target_w
                    traded = to > 1e-9

            elif kind == "drift":
                if t > 0 and (check_int == 1 or t % check_int == 0):
                    if abs(w_actual - target_w) > threshold:
                        to = abs(target_w - w_actual)
                        w_t = target_w
                        traded = True

            elif kind == "hybrid_drift_vxn":
                if t > 0 and abs(w_actual - target_w) > threshold:
                    vx = vxn_lag1[t]
                    if w_actual < target_w and vx is not None and vx > vxn_thr:
                        # High-vol dip-buy throttle: only restore half the deficit
                        w_new = w_actual + 0.5 * (target_w - w_actual)
                    else:
                        w_new = target_w
                    to = abs(w_new - w_actual)
                    w_t = w_new
                    traded = to > 1e-9

            elif kind == "lo":
                sig = (
                    hv21_lag1[t]
                    if not dual
                    else (hv21_lag1[t] if hv21_lag1[t] >= hv125_lag1[t] else hv125_lag1[t])
                )
                w_star = sigma_target / (sig if sig > 0.01 else 0.01)
                if w_star > l_max:
                    w_star = l_max
                diff = abs(w_star - w_actual)
                if t > 0 and diff >= band and diff > 1e-9:
                    to = diff
                    w_t = w_star
                    traded = True

            elif kind == "hybrid_lo_vxn":
                sig = (
                    hv21_lag1[t]
                    if not dual
                    else (hv21_lag1[t] if hv21_lag1[t] >= hv125_lag1[t] else hv125_lag1[t])
                )
                w_star = sigma_target / (sig if sig > 0.01 else 0.01)
                eff_lmax = l_max
                vx = vxn_lag1[t]
                if vx is not None:
                    if vx > vxn_panic:
                        eff_lmax = min(eff_lmax, 0.60)
                    elif vx > vxn_warn:
                        eff_lmax = min(eff_lmax, 1.00)
                        w_star *= 0.85
                if w_star > eff_lmax:
                    w_star = eff_lmax
                diff = abs(w_star - w_actual)
                if t > 0 and diff >= band and diff > 1e-9:
                    to = diff
                    w_t = w_star
                    traded = True

            elif kind == "hybrid_lo_term":
                sig = (
                    hv21_lag1[t]
                    if not dual
                    else (hv21_lag1[t] if hv21_lag1[t] >= hv125_lag1[t] else hv125_lag1[t])
                )
                w_star = sigma_target / (sig if sig > 0.01 else 0.01)
                vi = vix_lag1[t]
                vi3 = vix3m_lag1[t]
                # Contango (VIX < VIX3M): full L_max; Backwardation (VIX >= VIX3M): cap leverage at 1.0
                if vi is not None and vi3 is not None and vi >= vi3:
                    eff_lmax = min(l_max, 1.0)
                else:
                    eff_lmax = l_max
                if w_star > eff_lmax:
                    w_star = eff_lmax
                diff = abs(w_star - w_actual)
                if t > 0 and diff >= band and diff > 1e-9:
                    to = diff
                    w_t = w_star
                    traded = True

            # Step 2: Apply transaction cost on turnover, then realize day-t return
            cost = to * tx_cost_rate if traded else 0.0
            if traded:
                turnover_sum += to
                rebal_trades += 1

            beta_sum += w_t

            if w_t <= 1.0:
                gross_ret = w_t * rn + (1.0 - w_t) * rf
            else:
                gross_ret = w_t * rn - (w_t - 1.0) * (rf + spread_daily)

            rp = (1.0 - cost) * (1.0 + gross_ret) - 1.0
            if rp <= -0.9999:
                rp = -0.9999

            nav *= 1.0 + rp

            # Step 3: Compute post-close drifted actual weight for next day's No-Trade Band check
            if kind == "benchmark":
                w_actual = 1.0
            else:
                denom = 1.0 + gross_ret
                if denom > 1e-6:
                    w_actual = (w_t * (1.0 + rn)) / denom
                    if w_actual < 0.0:
                        w_actual = 0.0
                    elif w_actual > 3.0:
                        w_actual = 3.0
                else:
                    w_actual = 0.0

            ex = rp - rf
            ret_sum += rp
            ret_sq_sum += rp * rp
            ex_sum += ex
            ex_sq_sum += ex * ex
            if ex < 0.0:
                down_sq_sum += ex * ex

            if nav > peak:
                peak = nav
            dd = (nav - peak) / peak
            if dd < max_dd:
                max_dd = dd

            if record_series:
                nav_series[t] = nav
                beta_series[t] = w_t

    # ── Compute Summary Statistics ──
    years = n / TRADING_DAYS_PER_YEAR
    cagr = (nav ** (1.0 / years) - 1.0) if (nav > 0.0 and years > 0.0) else -1.0

    mean_ret = ret_sum / n
    var_ret = max(0.0, (ret_sq_sum / n) - mean_ret * mean_ret)
    # Use sample correction n/(n-1)
    if n > 1:
        var_ret *= n / (n - 1)
    ann_vol = math.sqrt(var_ret) * SQRT_252

    mean_ex = ex_sum / n
    var_ex = max(0.0, (ex_sq_sum / n) - mean_ex * mean_ex)
    if n > 1:
        var_ex *= n / (n - 1)
    std_ex = math.sqrt(var_ex)
    sharpe = (mean_ex / std_ex * SQRT_252) if std_ex > 1e-12 else 0.0

    down_dev = math.sqrt(down_sq_sum / n)
    sortino = (mean_ex / down_dev * SQRT_252) if down_dev > 1e-12 else 0.0

    calmar = (cagr / abs(max_dd)) if abs(max_dd) > 1e-9 else 0.0
    avg_beta = beta_sum / n
    ann_turnover = turnover_sum / years if years > 0.0 else 0.0

    res: Dict[str, Any] = {
        "final_nav": nav,
        "cagr": cagr,
        "ann_vol": ann_vol,
        "sharpe": sharpe,
        "sortino": sortino,
        "calmar": calmar,
        "mdd": max_dd,
        "avg_beta": avg_beta,
        "ann_turnover": ann_turnover,
        "trades": rebal_trades,
    }
    if record_series:
        res["nav_series"] = nav_series
        res["beta_series"] = beta_series
    return res


# ─────────────────────────────────────────────────────────────────────────────
# 3. Crisis Stress-Test Analyzer
# ─────────────────────────────────────────────────────────────────────────────

CRISIS_WINDOWS = [
    {
        "id": "dotcom_2000",
        "label": "2000–2002 網路泡沫",
        "peak_start": "1999-10-01",
        "peak_end": "2000-06-01",
        "trough_end": "2003-03-31",
    },
    {
        "id": "gfc_2008",
        "label": "2008 金融海嘯",
        "peak_start": "2007-07-01",
        "peak_end": "2008-01-01",
        "trough_end": "2009-06-30",
    },
    {
        "id": "covid_2020",
        "label": "2020 疫情熔斷",
        "peak_start": "2020-01-01",
        "peak_end": "2020-02-28",
        "trough_end": "2020-05-01",
    },
    {
        "id": "ratehike_2022",
        "label": "2022 升息熊市",
        "peak_start": "2021-09-01",
        "peak_end": "2022-01-15",
        "trough_end": "2023-03-31",
    },
]


def analyze_crises(
    dates: List[str], nav_series: List[float], beta_series: List[float]
) -> Dict[str, Dict[str, Any]]:
    """Measure each strategy's drawdown, trough date, average beta, and recovery days."""
    n = len(dates)
    out: Dict[str, Dict[str, Any]] = {}
    for cw in CRISIS_WINDOWS:
        # Locate local pre-crash peak index
        p_idx = -1
        p_val = -1.0
        for i in range(n):
            d = dates[i]
            if cw["peak_start"] <= d <= cw["peak_end"]:
                if nav_series[i] > p_val:
                    p_val = nav_series[i]
                    p_idx = i
        if p_idx < 0:
            continue

        # Locate trough from p_idx through trough_end
        t_idx = p_idx
        t_val = p_val
        b_sum = 0.0
        b_cnt = 0
        for i in range(p_idx, n):
            d = dates[i]
            if d > cw["trough_end"]:
                break
            b_sum += beta_series[i]
            b_cnt += 1
            if nav_series[i] < t_val:
                t_val = nav_series[i]
                t_idx = i

        mdd = (t_val - p_val) / p_val if p_val > 0 else 0.0

        # Recovery days: trading days from peak p_idx until nav >= p_val after trough
        rec_days: Optional[int] = None
        rec_date: Optional[str] = None
        for i in range(t_idx + 1, n):
            if nav_series[i] >= p_val:
                rec_days = i - p_idx
                rec_date = dates[i]
                break

        out[cw["id"]] = {
            "label": cw["label"],
            "peak_date": dates[p_idx],
            "trough_date": dates[t_idx],
            "mdd": mdd,
            "recovery_days": rec_days,
            "recovery_date": rec_date,
            "avg_beta": b_sum / max(b_cnt, 1),
        }
    return out


# ─────────────────────────────────────────────────────────────────────────────
# 4. Stationary Block Bootstrap (Politis & Romano 1994) with Joint Row Sampling
# ─────────────────────────────────────────────────────────────────────────────


def generate_stationary_block_indices(
    n_source: int, path_len: int, avg_block_len: float, n_sims: int, seed: int = 42
) -> List[List[int]]:
    """
    Generate n_sims index paths of length path_len using Stationary Block Bootstrap.
    Geometric block length with mean L => jump probability p = 1 / L.
    Uses Common Random Numbers so all strategies face identical bootstrapped regimes.
    """
    rng = random.Random(seed)
    p_jump = 1.0 / avg_block_len
    paths: List[List[int]] = []
    for _ in range(n_sims):
        seq = [0] * path_len
        cur = rng.randrange(n_source)
        seq[0] = cur
        for t in range(1, path_len):
            if rng.random() < p_jump:
                cur = rng.randrange(n_source)
            else:
                cur += 1
                if cur >= n_source:
                    cur = 0
            seq[t] = cur
        paths.append(seq)
    return paths


def _percentile(sorted_vals: List[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    pos = (len(sorted_vals) - 1) * q
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return sorted_vals[lo]
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


# Global shared state for multiprocessing workers (forked on Linux, zero-copy)
_MP_DATA: Optional[Dict[str, Any]] = None


def _bootstrap_worker(cfg: StrategyConfig) -> Tuple[str, Dict[str, Any]]:
    assert _MP_DATA is not None
    ds: MarketDataset = _MP_DATA["ds"]
    paths: List[List[int]] = _MP_DATA["paths"]
    borrow_spread: float = _MP_DATA["borrow_spread"]
    tx_cost_rate: float = _MP_DATA["tx_cost_rate"]

    r_ndx_src = ds.r_ndx
    r_2x_src = ds.r_2x_adj
    rf_src = ds.rf_daily
    hv21_src = ds.hv21_lag1
    hv125_src = ds.hv125_lag1
    vxn_src = ds.vxn_lag1
    vix_src = ds.vix_lag1
    vix3m_src = ds.vix3m_lag1

    n_sims = len(paths)
    cagrs = [0.0] * n_sims
    sharpes = [0.0] * n_sims
    mdds = [0.0] * n_sims
    betas = [0.0] * n_sims
    tos = [0.0] * n_sims

    for s, idx_seq in enumerate(paths):
        # Joint row extraction: returns + precomputed lagged vol + RF + VXN/VIX/VIX3M
        r_n = [r_ndx_src[i] for i in idx_seq]
        r_2 = [r_2x_src[i] for i in idx_seq]
        rf_d = [rf_src[i] for i in idx_seq]
        h21 = [hv21_src[i] for i in idx_seq]
        h125 = [hv125_src[i] for i in idx_seq]
        vxn = [vxn_src[i] for i in idx_seq]
        vix = [vix_src[i] for i in idx_seq]
        v3m = [vix3m_src[i] for i in idx_seq]

        res = simulate_path(
            cfg=cfg,
            r_ndx=r_n,
            r_2x_adj=r_2,
            rf_daily=rf_d,
            hv21_lag1=h21,
            hv125_lag1=h125,
            vxn_lag1=vxn,
            vix_lag1=vix,
            vix3m_lag1=v3m,
            is_year_end=None,  # 252-day annual boundaries in bootstrap
            borrow_spread=borrow_spread,
            tx_cost_rate=tx_cost_rate,
            record_series=False,
        )
        cagrs[s] = res["cagr"]
        sharpes[s] = res["sharpe"]
        mdds[s] = res["mdd"]
        betas[s] = res["avg_beta"]
        tos[s] = res["ann_turnover"]

    cagrs.sort()
    sharpes.sort()
    mdds.sort()
    betas.sort()
    tos.sort()

    def pcts(arr: List[float]) -> Dict[str, float]:
        return {
            "p5": _percentile(arr, 0.05),
            "p25": _percentile(arr, 0.25),
            "p50": _percentile(arr, 0.50),
            "p75": _percentile(arr, 0.75),
            "p95": _percentile(arr, 0.95),
            "mean": sum(arr) / len(arr),
            "min": arr[0],
            "max": arr[-1],
        }

    return cfg.key, {
        "cagr": pcts(cagrs),
        "sharpe": pcts(sharpes),
        "mdd": pcts(mdds),
        "avg_beta": pcts(betas),
        "ann_turnover": pcts(tos),
    }


def run_stationary_bootstrap(
    ds: MarketDataset,
    strategies: List[StrategyConfig],
    n_sims: int,
    sim_years: int,
    block_len: int,
    borrow_spread: float,
    tx_cost_rate: float,
    seed: int = 42,
) -> Dict[str, Dict[str, Any]]:
    global _MP_DATA
    path_len = sim_years * TRADING_DAYS_PER_YEAR
    paths = generate_stationary_block_indices(ds.n, path_len, float(block_len), n_sims, seed=seed)

    _MP_DATA = {
        "ds": ds,
        "paths": paths,
        "borrow_spread": borrow_spread,
        "tx_cost_rate": tx_cost_rate,
    }
    n_workers = max(1, min(os.cpu_count() or 1, len(strategies)))
    out: Dict[str, Dict[str, Any]] = {}
    if n_workers > 1:
        with mp.Pool(processes=n_workers) as pool:
            for key, stats in pool.map(_bootstrap_worker, strategies):
                out[key] = stats
    else:
        for cfg in strategies:
            key, stats = _bootstrap_worker(cfg)
            out[key] = stats
    return out


# ─────────────────────────────────────────────────────────────────────────────
# 5. Interactive HTML Report Generator (Chart.js, index.html Theme Parity)
# ─────────────────────────────────────────────────────────────────────────────


def _downsample_indices(n: int, step: int = 5) -> List[int]:
    idxs = list(range(0, n, step))
    if idxs[-1] != n - 1:
        idxs.append(n - 1)
    return idxs


def generate_html_report(report_data: Dict[str, Any], output_path: str) -> None:
    json_payload = json.dumps(report_data, ensure_ascii=False)
    html = f"""<!DOCTYPE html>
<html lang="zh-TW">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>NDX 再平衡與波動率目標控管回測驗證報表</title>
<link rel="icon" type="image/svg+xml" href="favicon.svg">
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/chartjs-plugin-annotation@3.0.1/dist/chartjs-plugin-annotation.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/@sgratzl/chartjs-chart-boxplot@4.4.0/build/index.umd.min.js"></script>
<style>
:root{{
  --bg-base:#0a0d14;--bg-surface:#111827;--bg-card:#151e2d;--bg-input:#0f172a;
  --bg-hover:#1a2540;--bg-btn:#1f2937;--bg-btn-hover:#273549;
  --border:#1f2937;--border-mid:#374151;--grid:#1f2937;--chart-grid:#1f2937;
  --text:#cbd5e1;--text-bright:#e2e8f0;--text-dim:#94a3b8;--text-muted:#64748b;
  --accent:#3b82f6;--accent-hover:#2563eb;--accent-text:#93c5fd;--accent-title:#60a5fa;
  --tab-act-bg:#1e3356;--tab-act-border:#3b82f6;--tab-act-text:#93c5fd;
  --th-color:#7dd3fc;--td-key:#93c5fd;
  --ai-bg:#0d1829;--ai-border:#1e3a5f;
  --ok:#4ade80;--warn:#fde047;--err:#f87171;
}}
[data-theme="light"]{{
  --bg-base:#f0f4f8;--bg-surface:#ffffff;--bg-card:#f8fafc;--bg-input:#ffffff;
  --bg-hover:#e2e8f0;--bg-btn:#e2e8f0;--bg-btn-hover:#cbd5e1;
  --border:#e2e8f0;--border-mid:#cbd5e1;--grid:rgba(0,0,0,0.07);--chart-grid:rgba(0,0,0,0.06);
  --text:#334155;--text-bright:#1e293b;--text-dim:#475569;--text-muted:#64748b;
  --accent:#2563eb;--accent-hover:#1d4ed8;--accent-text:#1d4ed8;--accent-title:#1d4ed8;
  --tab-act-bg:#dbeafe;--tab-act-border:#2563eb;--tab-act-text:#1d4ed8;
  --th-color:#1d4ed8;--td-key:#2563eb;
  --ai-bg:#eff6ff;--ai-border:#bfdbfe;
  --ok:#16a34a;--warn:#ca8a04;--err:#dc2626;
}}
*{{box-sizing:border-box;margin:0;padding:0}}
body{{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;background:var(--bg-base);color:var(--text);font-size:13px;line-height:1.55}}
.topbar{{background:var(--bg-surface);border-bottom:1px solid var(--border);display:flex;align-items:center;padding:10px 18px;gap:12px;position:sticky;top:0;z-index:20}}
.topbar h1{{font-size:1.05rem;font-weight:700;color:var(--accent-title);flex:1}}
.badge{{display:inline-block;padding:2px 9px;border-radius:10px;font-size:0.72rem;font-weight:600}}
.badge-ok{{background:#14532d;color:#4ade80}}
.badge-warn{{background:#713f12;color:#fde047}}
.badge-info{{background:#1e3a5f;color:#93c5fd}}
.theme-btn,.btn-sm{{padding:4px 10px;font-size:0.76rem;border-radius:5px;border:1px solid var(--border-mid);background:var(--bg-btn);color:var(--text-dim);cursor:pointer}}
.theme-btn:hover,.btn-sm:hover{{background:var(--bg-btn-hover);color:var(--text-bright)}}
.btn-sm.act{{background:var(--accent);color:#fff;border-color:var(--accent)}}
.wrap{{max-width:1460px;margin:0 auto;padding:16px}}
.stat-grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:10px;margin-bottom:14px}}
.stat{{background:var(--bg-card);border:1px solid var(--border);border-radius:8px;padding:12px}}
.stat-l{{font-size:0.72rem;color:var(--text-muted);text-transform:uppercase;letter-spacing:.04em;margin-bottom:4px}}
.stat-v{{font-size:1.25rem;font-weight:700;color:var(--text-bright)}}
.stat-s{{font-size:0.74rem;color:var(--text-dim);margin-top:3px}}
.callout{{background:var(--ai-bg);border:1px solid var(--ai-border);border-radius:8px;padding:12px 15px;margin-bottom:14px;font-size:0.8rem}}
.callout h3{{font-size:0.84rem;color:var(--accent-title);margin-bottom:6px}}
.tabs{{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:14px}}
.tab{{padding:6px 14px;border-radius:6px;border:1px solid var(--border);cursor:pointer;font-size:0.82rem;color:var(--text-dim);background:var(--bg-surface);font-weight:600}}
.tab.act{{background:var(--tab-act-bg);color:var(--tab-act-text);border-color:var(--tab-act-border)}}
.tab-body{{display:none}}
.tab-body.act{{display:block}}
.chart-box{{background:var(--bg-card);border:1px solid var(--border);border-radius:8px;padding:14px;margin-bottom:14px}}
.chart-header{{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:8px;margin-bottom:10px}}
.chart-title{{font-size:0.78rem;font-weight:700;text-transform:uppercase;letter-spacing:.05em;color:var(--text-dim)}}
.chart-wrap{{position:relative;height:400px}}
.chart-wrap-sm{{position:relative;height:330px}}
.grid-2{{display:grid;grid-template-columns:repeat(auto-fit,minmax(460px,1fr));gap:14px}}
.tbl-wrap{{overflow-x:auto}}
table{{width:100%;border-collapse:collapse;font-size:0.77rem}}
th{{background:var(--bg-btn);color:var(--th-color);padding:7px 9px;text-align:right;font-weight:600;white-space:nowrap;cursor:pointer}}
th:first-child{{text-align:left}}
td{{padding:6px 9px;text-align:right;border-bottom:1px solid var(--border);color:var(--text-bright);white-space:nowrap;font-variant-numeric:tabular-nums}}
td:first-child{{text-align:left;color:var(--td-key);white-space:normal;min-width:210px;font-weight:500}}
tr:hover td{{background:var(--bg-hover)}}
tr.hl-row td{{background:rgba(34,197,94,0.09);font-weight:600}}
.pos{{color:var(--ok)}} .neg{{color:var(--err)}} .neu{{color:var(--warn)}}
.filter-row{{display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-bottom:10px}}
select{{background:var(--bg-input);border:1px solid var(--border-mid);border-radius:5px;color:var(--text-bright);padding:4px 8px;font-size:0.78rem}}
.footer{{margin-top:24px;padding:14px 0;border-top:1px solid var(--border);text-align:center;font-size:0.73rem;color:var(--text-muted)}}
</style>
</head>
<body>
<div class="topbar">
  <h1>NDX 資產配置再平衡與波動率目標控管 — 雙軌回測驗證報表</h1>
  <span id="meta-range" class="badge badge-info"></span>
  <span id="meta-vol" class="badge"></span>
  <button class="theme-btn" id="theme-toggle" onclick="toggleTheme()">☀️ 亮色</button>
</div>

<div class="wrap">
  <div class="stat-grid" id="kpi-cards"></div>

  <div class="callout" id="precheck-callout"></div>

  <div class="tabs">
    <button class="tab act" onclick="switchTab(0)">1. 歷史路徑回測 & 股災壓力測試</button>
    <button class="tab" onclick="switchTab(1)">2. 動態有效 Beta 曝險對比 (433 vs Lo)</button>
    <button class="tab" onclick="switchTab(2)">3. Andrew Lo 54 組參數網格 & 死區緩衝</button>
    <button class="tab" onclick="switchTab(3)">4. Stationary Block Bootstrap (1,000 次模擬)</button>
    <button class="tab" onclick="switchTab(4)">5. 初始 Beta 1.2 專區對比</button>
  </div>

  <!-- TAB 0: Historical -->
  <div class="tab-body act" id="tab-0">
    <div class="chart-box">
      <div class="chart-header">
        <span class="chart-title">對數淨值曲線（初始淨值 = 1.0，扣除融資成本與交易滑價）</span>
        <div style="display:flex;gap:6px;flex-wrap:wrap">
          <button class="btn-sm act" id="p-full" onclick="setPeriod('full')">全區間 (1986–2026)</button>
          <button class="btn-sm" id="p-2001" onclick="setPeriod('2001')">VXN 區間 (2001–2026)</button>
          <button class="btn-sm" id="p-2004" onclick="setPeriod('2004')">VIX3M 區間 (2004–2026)</button>
        </div>
      </div>
      <div class="chart-wrap"><canvas id="chart-equity"></canvas></div>
    </div>

    <div class="chart-box">
      <div class="chart-header">
        <span class="chart-title">核心策略績效總表（點擊欄位標題可排序）</span>
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
          <select id="f-group" onchange="renderHistTable();renderCrisesTable();">
            <option value="base">基準版 (原 17 組策略)</option>
            <option value="beta12">初始 Beta 1.2 專區 (+NDX 對照)</option>
            <option value="all">全部 27 組策略</option>
          </select>
          <span id="tbl-period-label" style="font-size:0.75rem;color:var(--text-muted)"></span>
        </div>
      </div>
      <div class="tbl-wrap"><table id="tbl-hist"></table></div>
    </div>

    <div class="chart-box">
      <div class="chart-header">
        <span class="chart-title">四大關鍵股災表現與復原天數（Peak-to-Trough MDD / 復原交易日數 / 災期平均 Beta）</span>
      </div>
      <div class="tbl-wrap"><table id="tbl-crises"></table></div>
    </div>
  </div>

  <!-- TAB 1: Beta Exposure -->
  <div class="tab-body" id="tab-1">
    <div class="chart-box">
      <div class="chart-header">
        <span class="chart-title">動態有效 Beta 曝險走勢對照（433 棘輪萎縮效應 vs Andrew Lo 波動率自適應控管）</span>
      </div>
      <div class="chart-wrap"><canvas id="chart-beta"></canvas></div>
    </div>
    <div class="chart-box">
      <div class="chart-header">
        <span class="chart-title">歷史 21 日 vs 125 日年化滾動波動率（t-1 訊號）</span>
      </div>
      <div class="chart-wrap-sm"><canvas id="chart-vol"></canvas></div>
    </div>
  </div>

  <!-- TAB 2: Andrew Lo Grid -->
  <div class="tab-body" id="tab-2">
    <div class="grid-2">
      <div class="chart-box">
        <div class="chart-header"><span class="chart-title">No-Trade Band (δ) 對 Sharpe Ratio 與年周轉率之影響</span></div>
        <div class="chart-wrap-sm"><canvas id="chart-band-tradeoff"></canvas></div>
      </div>
      <div class="chart-box">
        <div class="chart-header"><span class="chart-title">21d 基礎版 vs max(21d, 125d) 雙窗口防禦版 — MDD 與 Calmar 對比</span></div>
        <div class="chart-wrap-sm"><canvas id="chart-dual-compare"></canvas></div>
      </div>
    </div>
    <div class="chart-box">
      <div class="chart-header">
        <span class="chart-title">Andrew Lo 全 54 組參數網格（1986–2026 全歷史區間）</span>
        <div class="filter-row" style="margin:0">
          <select id="f-win" onchange="renderGridTable()"><option value="all">全部窗口</option><option value="21d">21d 基礎版</option><option value="dual">max(21d,125d) 雙窗口</option></select>
          <select id="f-band" onchange="renderGridTable()"><option value="all">全部緩衝 δ</option><option value="0">δ=0%</option><option value="3">δ=3%</option><option value="5">δ=5%</option></select>
        </div>
      </div>
      <div class="tbl-wrap"><table id="tbl-grid"></table></div>
    </div>
  </div>

  <!-- TAB 3: Bootstrap -->
  <div class="tab-body" id="tab-3">
    <div class="grid-2">
      <div class="chart-box">
        <div class="chart-header"><span class="chart-title">Stationary Block Bootstrap — Sharpe Ratio 分佈 (P5 / P25 / P50 / P75 / P95)</span></div>
        <div class="chart-wrap-sm"><canvas id="chart-bs-sharpe"></canvas></div>
      </div>
      <div class="chart-box">
        <div class="chart-header"><span class="chart-title">Stationary Block Bootstrap — CAGR (%) 分佈 (P5–P95)</span></div>
        <div class="chart-wrap-sm"><canvas id="chart-bs-cagr"></canvas></div>
      </div>
    </div>
    <div class="chart-box">
      <div class="chart-header"><span class="chart-title">Stationary Block Bootstrap — 最大回撤 MDD (%) 分佈 (P5–P95)</span></div>
      <div class="chart-wrap-sm"><canvas id="chart-bs-mdd"></canvas></div>
    </div>
    <div class="chart-box">
      <div class="chart-header"><span class="chart-title">1,000 條平穩區塊抽樣模擬路徑 — 完整百分位數統計表</span></div>
      <div class="tbl-wrap"><table id="tbl-bs"></table></div>
    </div>
  </div>

  <!-- TAB 4: Initial Beta 1.2 Dedicated Suite -->
  <div class="tab-body" id="tab-4">
    <div class="callout">
      <h3>初始 Beta 1.2 專區設計說明（與 100% NDX 基準同步對照）</h3>
      <div>
        所有專區策略於起始日皆設定為<strong>初始有效 Beta = 1.20×</strong>（涵蓋純 80% 1× / 20% 2×、442 含 20% 現金緩衝、253 保留與 433 相同 30% 現金緩衝，以及 Andrew Lo 雙窗口上限 1.2× 與長期平均 Beta ≈ 1.2× 版本），在完全相同的融資成本與 5 bps 滑價假設下進行歷史與 1,000 次 Stationary Block Bootstrap 驗證。
      </div>
    </div>
    <div class="chart-box">
      <div class="chart-header">
        <span class="chart-title">初始 Beta 1.2 — 對數淨值曲線（1986–2026，附 100% NDX 虛線參考）</span>
      </div>
      <div class="chart-wrap"><canvas id="chart-b12-equity"></canvas></div>
    </div>
    <div class="chart-box">
      <div class="chart-header">
        <span class="chart-title">初始 Beta 1.2 — 歷史全區間績效與四大股災對照表</span>
      </div>
      <div class="tbl-wrap"><table id="tbl-b12-hist"></table></div>
    </div>
    <div class="chart-box">
      <div class="chart-header">
        <span class="chart-title">初始 Beta 1.2 — 動態有效 Beta 曝險走勢（1.2× 基準線 vs 442/253 聰明版萎縮 vs Andrew Lo）</span>
      </div>
      <div class="chart-wrap-sm"><canvas id="chart-b12-beta"></canvas></div>
    </div>
    <div class="grid-2">
      <div class="chart-box">
        <div class="chart-header"><span class="chart-title">初始 Beta 1.2 — Bootstrap Sharpe 分佈 (P5–P95)</span></div>
        <div class="chart-wrap-sm"><canvas id="chart-b12-bs-sharpe"></canvas></div>
      </div>
      <div class="chart-box">
        <div class="chart-header"><span class="chart-title">初始 Beta 1.2 — Bootstrap MDD (%) 分佈 (P5–P95)</span></div>
        <div class="chart-wrap-sm"><canvas id="chart-b12-bs-mdd"></canvas></div>
      </div>
    </div>
    <div class="chart-box">
      <div class="chart-header"><span class="chart-title">初始 Beta 1.2 — 1,000 次 Stationary Block Bootstrap 百分位數統計表</span></div>
      <div class="tbl-wrap"><table id="tbl-b12-bs"></table></div>
    </div>
  </div>

  <div class="footer">
    由 <code>scripts/backtest_rebalance_triggers.py</code> 自動產出 · 嚴格無前視偏誤（所有訊號均採用 t-1 日收盤數據）· 僅供量化研究與教育用途，不構成投資建議。
  </div>
</div>

<script>
const R = {json_payload};

let currentPeriod = 'full';
let charts = {{}};
let sortState = {{ col: 'sharpe', asc: false }};

const fmtPct = (v, d=2) => (v*100).toFixed(d) + '%';
const fmtNum = (v, d=2) => Number(v).toFixed(d);

function getThemeColors() {{
  const light = document.documentElement.getAttribute('data-theme') === 'light';
  return {{
    text: light ? '#334155' : '#cbd5e1',
    grid: light ? 'rgba(0,0,0,0.08)' : 'rgba(148,163,184,0.12)',
  }};
}}

function toggleTheme() {{
  const cur = document.documentElement.getAttribute('data-theme');
  const next = cur === 'light' ? 'dark' : 'light';
  document.documentElement.setAttribute('data-theme', next);
  document.getElementById('theme-toggle').textContent = next === 'light' ? '🌙 暗色' : '☀️ 亮色';
  renderAllCharts();
}}

function switchTab(idx) {{
  document.querySelectorAll('.tab').forEach((el,i)=>el.classList.toggle('act', i===idx));
  document.querySelectorAll('.tab-body').forEach((el,i)=>el.classList.toggle('act', i===idx));
  Object.values(charts).forEach(c => c && c.resize());
}}

function setPeriod(p) {{
  currentPeriod = p;
  ['full','2001','2004'].forEach(k => document.getElementById('p-'+k).classList.toggle('act', k===p));
  renderEquityChart();
  renderHistTable();
}}

function renderHeaderAndKPIs() {{
  const m = R.meta;
  document.getElementById('meta-range').textContent = `${{m.start_date}} ~ ${{m.end_date}} (${{m.trading_days.toLocaleString()}} 日)`;
  const volBadge = document.getElementById('meta-vol');
  if (m.vol_source === 'cboe_yfinance') {{
    volBadge.textContent = 'VXN/VIX/VIX3M: 實盤 CBOE/Yahoo 資料';
    volBadge.className = 'badge badge-ok';
  }} else {{
    volBadge.textContent = '策略6 VXN/期限結構: 離線 HV21/HV125 代理模式';
    volBadge.className = 'badge badge-warn';
  }}

  const histFull = R.historical.full.metrics;
  const bs = R.bootstrap.results;
  const winnerKey = R.meta.recommended_key;
  const winH = histFull[winnerKey];
  const winB = bs[winnerKey];
  const bmh = histFull['benchmark_ndx'];
  const s433 = histFull['433_smart'];

  const cards = [
    {{
      l: '勝出推薦策略 (風險調整後最優)',
      v: R.strategies[winnerKey].name.replace(/^\\d+[a-z]?\\.\\s*/,''),
      s: `歷史 Sharpe ${{fmtNum(winH.sharpe)}} · Calmar ${{fmtNum(winH.calmar)}} · 週轉率 ${{fmtPct(winH.ann_turnover,0)}}/yr`
    }},
    {{
      l: '歷史全區間報酬 / 最大回撤',
      v: `${{fmtPct(winH.cagr)}} / ${{fmtPct(winH.mdd)}}`,
      s: `對照 100% NDX: ${{fmtPct(bmh.cagr)}} / ${{fmtPct(bmh.mdd)}} (回撤大幅收斂)`
    }},
    {{
      l: '433 聰明再平衡 vs 專案原版 Smart',
      v: `Sharpe ${{fmtNum(s433.sharpe)}} vs ${{fmtNum(histFull['project_smart_433'].sharpe)}}`,
      s: `433 聰明版平均 Beta 僅 ${{fmtNum(s433.avg_beta)}} (大跌後曝險萎縮)`
    }},
    {{
      l: `Bootstrap 1,000 次模擬中位數 (L=${{m.bootstrap_block_len}}d, ${{m.bootstrap_sim_years}}Y)`,
      v: `Sharpe P50 = ${{fmtNum(winB.sharpe.p50)}}`,
      s: `CAGR P5–P95: ${{fmtPct(winB.cagr.p5,1)}} ~ ${{fmtPct(winB.cagr.p95,1)}} · MDD P50: ${{fmtPct(winB.mdd.p50,1)}}`
    }},
    {{
      l: '交易成本與融資假設',
      v: `Spread ${{(m.borrow_spread*100).toFixed(2)}}% · 滑價 ${{m.tx_cost_bps}} bps`,
      s: '日頻無風險利率取自 data/irx_history.csv（^IRX 13 週美債殖利率）'
    }}
  ];
  document.getElementById('kpi-cards').innerHTML = cards.map(c =>
    `<div class="stat"><div class="stat-l">${{c.l}}</div><div class="stat-v">${{c.v}}</div><div class="stat-s">${{c.s}}</div></div>`
  ).join('');

  document.getElementById('precheck-callout').innerHTML = `
    <h3>前置檢核摘要：專案原版 <code>index.html</code> Smart 策略 vs 規格 <code>433_smart</code> 差異對照</h3>
    <div>
      經逐行比對 <code>index.html</code> 中 <code>doAnnualRebal(s=4)</code> 與 UI 預設值，發現三項實作差異，本回測引擎已同時保留兩者為獨立對照組：
      <strong>(1) 上漲年轉移比例</strong>：<code>index.html</code> 預設 <code>gainPct = 40%</code>，而 <code>433_smart</code> 為 <code>30%</code>；
      <strong>(2) 現金利息再投入</strong>：<code>index.html</code> UI 預設開啟 <code>cashReinvest = true</code>（每日將現金孳息按比例投入風險資產），<code>433_smart</code> 則保留於現金部位複利；
      <strong>(3) 檢視週期</strong>：<code>index.html</code> 採固定每 <code>252</code> 交易日結算，<code>433_smart</code> 歷史回測採實際日曆年底結算。
    </div>`;
}}

function renderEquityChart() {{
  const tc = getThemeColors();
  const block = R.historical[currentPeriod];
  const dates = block.dates;
  const keys = Object.keys(block.series);
  const defaultShown = new Set([
    'benchmark_ndx','cal_70_30_y','drift_70_30_5pct','433_smart','project_smart_433',
    'lo_base_169_13_b0','lo_dual_20_13_b5','lo_dual_24_15_b5','hybrid_lo_vxn','hybrid_lo_term'
  ]);
  const datasets = keys.map(k => ({{
    label: R.strategies[k].name,
    data: block.series[k].nav,
    borderColor: R.strategies[k].color,
    backgroundColor: R.strategies[k].color,
    borderWidth: (k === R.meta.recommended_key || k === 'benchmark_ndx' || k === '433_smart') ? 2.2 : 1.3,
    pointRadius: 0,
    hidden: !defaultShown.has(k),
    tension: 0.05
  }}));

  if (charts.equity) charts.equity.destroy();
  charts.equity = new Chart(document.getElementById('chart-equity'), {{
    type: 'line',
    data: {{ labels: dates, datasets }},
    options: {{
      responsive: true, maintainAspectRatio: false,
      interaction: {{ mode: 'index', intersect: false }},
      scales: {{
        x: {{ ticks: {{ color: tc.text, maxTicksLimit: 12 }}, grid: {{ color: tc.grid }} }},
        y: {{ type: 'logarithmic', ticks: {{ color: tc.text, callback: v => v.toLocaleString()+'x' }}, grid: {{ color: tc.grid }} }}
      }},
      plugins: {{
        legend: {{ position: 'bottom', labels: {{ color: tc.text, boxWidth: 12, font: {{ size: 11 }} }} }},
        tooltip: {{ callbacks: {{ label: ctx => `${{ctx.dataset.label}}: ${{ctx.parsed.y.toFixed(2)}}x` }} }}
      }}
    }}
  }});
}}

function getFilteredKeys() {{
  const mode = document.getElementById('f-group')?.value || 'base';
  const allKeys = Object.keys(R.strategies);
  if (mode === 'base') return allKeys.filter(k => R.strategies[k].group !== 'Beta12');
  if (mode === 'beta12') return ['benchmark_ndx', ...allKeys.filter(k => R.strategies[k].group === 'Beta12')];
  return allKeys;
}}

function renderHistTable() {{
  const block = R.historical[currentPeriod];
  document.getElementById('tbl-period-label').textContent = `區間：${{block.start_date}} ~ ${{block.end_date}} (${{block.days.toLocaleString()}} 交易日)`;
  const cols = [
    {{ k:'name', l:'策略名稱' }},
    {{ k:'cagr', l:'CAGR' }},
    {{ k:'ann_vol', l:'年化波動率' }},
    {{ k:'sharpe', l:'Sharpe' }},
    {{ k:'sortino', l:'Sortino' }},
    {{ k:'calmar', l:'Calmar' }},
    {{ k:'mdd', l:'最大回撤 MDD' }},
    {{ k:'avg_beta', l:'平均 Beta' }},
    {{ k:'ann_turnover', l:'年周轉率' }},
    {{ k:'trades', l:'交易次數' }},
  ];
  const allowed = new Set(getFilteredKeys());
  const rows = Object.entries(block.metrics)
    .filter(([k]) => allowed.has(k))
    .map(([k,m]) => ({{ key:k, name:R.strategies[k].name, ...m }}));
  rows.sort((a,b) => {{
    const va = a[sortState.col], vb = b[sortState.col];
    if (typeof va === 'string') return sortState.asc ? va.localeCompare(vb) : vb.localeCompare(va);
    return sortState.asc ? va - vb : vb - va;
  }});
  const thead = `<thead><tr>${{cols.map(c => `<th onclick="sortHist('${{c.k}}')">${{c.l}}${{sortState.col===c.k?(sortState.asc?' ▲':' ▼'):''}}</th>`).join('')}}</tr></thead>`;
  const tbody = `<tbody>${{rows.map(r => `
    <tr class="${{r.key===R.meta.recommended_key?'hl-row':''}}">
      <td>${{r.name}}</td>
      <td class="pos">${{fmtPct(r.cagr)}}</td>
      <td>${{fmtPct(r.ann_vol)}}</td>
      <td><strong>${{fmtNum(r.sharpe)}}</strong></td>
      <td>${{fmtNum(r.sortino)}}</td>
      <td>${{fmtNum(r.calmar)}}</td>
      <td class="neg">${{fmtPct(r.mdd)}}</td>
      <td>${{fmtNum(r.avg_beta)}}</td>
      <td>${{fmtPct(r.ann_turnover,1)}}</td>
      <td>${{r.trades.toLocaleString()}}</td>
    </tr>`).join('')}}</tbody>`;
  document.getElementById('tbl-hist').innerHTML = thead + tbody;
}}

function sortHist(col) {{
  if (sortState.col === col) sortState.asc = !sortState.asc;
  else {{ sortState.col = col; sortState.asc = false; }}
  renderHistTable();
}}

function renderCrisesTable() {{
  const crises = R.crises;
  const cIds = ['dotcom_2000','gfc_2008','covid_2020','ratehike_2022'];
  const cLabels = {{
    dotcom_2000: '2000–2002 網路泡沫',
    gfc_2008: '2008 金融海嘯',
    covid_2020: '2020 疫情熔斷',
    ratehike_2022: '2022 升息熊市'
  }};
  const allowed = new Set(getFilteredKeys());
  const keys = Object.keys(crises).filter(k => allowed.has(k));
  const thead = `<thead><tr><th>策略名稱</th>${{cIds.map(id=>`<th>${{cLabels[id]}}<br><span style="font-weight:400;font-size:10px">MDD / 復原日 / Beta</span></th>`).join('')}}</tr></thead>`;
  const tbody = `<tbody>${{keys.map(k => {{
    const row = crises[k];
    return `<tr class="${{k===R.meta.recommended_key?'hl-row':''}}"><td>${{R.strategies[k].name}}</td>${{
      cIds.map(id => {{
        const c = row[id];
        if (!c) return '<td>—</td>';
        const rec = c.recovery_days !== null ? `${{c.recovery_days.toLocaleString()}}d` : '<span class="neg">未復原</span>';
        return `<td><span class="neg">${{fmtPct(c.mdd,1)}}</span> / ${{rec}} / <span class="neu">${{fmtNum(c.avg_beta,2)}}</span></td>`;
      }}).join('')
    }}</tr>`;
  }}).join('')}}</tbody>`;
  document.getElementById('tbl-crises').innerHTML = thead + tbody;
}}

function renderBetaAndVolCharts() {{
  const tc = getThemeColors();
  const block = R.historical.full;
  const betaKeys = ['433_smart','project_smart_433','433_naive','lo_base_169_13_b0','lo_dual_20_13_b5','hybrid_lo_vxn'];
  if (charts.beta) charts.beta.destroy();
  charts.beta = new Chart(document.getElementById('chart-beta'), {{
    type: 'line',
    data: {{
      labels: block.dates,
      datasets: betaKeys.map(k => ({{
        label: R.strategies[k].name,
        data: block.series[k].beta,
        borderColor: R.strategies[k].color,
        borderWidth: (k==='433_smart'||k==='lo_dual_20_13_b5') ? 2.2 : 1.4,
        pointRadius: 0,
        tension: 0.05
      }}))
    }},
    options: {{
      responsive: true, maintainAspectRatio: false,
      interaction: {{ mode: 'index', intersect: false }},
      scales: {{
        x: {{ ticks: {{ color: tc.text, maxTicksLimit: 12 }}, grid: {{ color: tc.grid }} }},
        y: {{ min: 0, max: 1.6, ticks: {{ color: tc.text, callback: v => v.toFixed(1)+'x' }}, grid: {{ color: tc.grid }} }}
      }},
      plugins: {{
        legend: {{ position: 'bottom', labels: {{ color: tc.text, boxWidth: 12, font: {{ size: 11 }} }} }},
        annotation: {{
          annotations: {{
            line1: {{ type:'line', yMin:1.0, yMax:1.0, borderColor:'rgba(148,163,184,0.5)', borderDash:[5,5], borderWidth:1 }}
          }}
        }}
      }}
    }}
  }});

  if (charts.vol) charts.vol.destroy();
  charts.vol = new Chart(document.getElementById('chart-vol'), {{
    type: 'line',
    data: {{
      labels: block.dates,
      datasets: [
        {{ label:'21日年化滾動波動率 HV21 (t-1)', data: block.hv21.map(v=>v*100), borderColor:'#38bdf8', borderWidth:1.3, pointRadius:0 }},
        {{ label:'125日年化滾動波動率 HV125 (t-1)', data: block.hv125.map(v=>v*100), borderColor:'#f59e0b', borderWidth:1.8, pointRadius:0 }}
      ]
    }},
    options: {{
      responsive: true, maintainAspectRatio: false,
      scales: {{
        x: {{ ticks: {{ color: tc.text, maxTicksLimit: 12 }}, grid: {{ color: tc.grid }} }},
        y: {{ ticks: {{ color: tc.text, callback: v => v+'%' }}, grid: {{ color: tc.grid }} }}
      }},
      plugins: {{ legend: {{ position: 'bottom', labels: {{ color: tc.text }} }} }}
    }}
  }});
}}

function renderLoGridChartsAndTable() {{
  const tc = getThemeColors();
  const g = R.lo_grid;
  const sub = g.filter(x => Math.abs(x.sigma_target - 0.20) < 0.001 && Math.abs(x.l_max - 1.3) < 0.01);
  const labels = ['δ = 0% (無緩衝)', 'δ = 3%', 'δ = 5%'];
  const getVal = (dual, band, field) => {{
    const row = sub.find(x => x.dual === dual && Math.abs(x.band - band) < 0.001);
    return row ? row[field] : 0;
  }};
  if (charts.band) charts.band.destroy();
  charts.band = new Chart(document.getElementById('chart-band-tradeoff'), {{
    type: 'bar',
    data: {{
      labels,
      datasets: [
        {{ label:'21d 年周轉率 (%)', data:[0,0.03,0.05].map(b=>getVal(false,b,'ann_turnover')*100), backgroundColor:'rgba(139,92,246,0.7)', yAxisID:'y' }},
        {{ label:'雙窗口 年周轉率 (%)', data:[0,0.03,0.05].map(b=>getVal(true,b,'ann_turnover')*100), backgroundColor:'rgba(34,197,94,0.75)', yAxisID:'y' }},
        {{ label:'雙窗口 Sharpe', data:[0,0.03,0.05].map(b=>getVal(true,b,'sharpe')), type:'line', borderColor:'#f59e0b', backgroundColor:'#f59e0b', borderWidth:2.5, yAxisID:'y1' }}
      ]
    }},
    options: {{
      responsive:true, maintainAspectRatio:false,
      scales: {{
        x: {{ ticks:{{ color:tc.text }}, grid:{{ color:tc.grid }} }},
        y: {{ position:'left', title:{{ display:true, text:'年周轉率 (%)', color:tc.text }}, ticks:{{ color:tc.text }}, grid:{{ color:tc.grid }} }},
        y1: {{ position:'right', min:0.5, max:0.85, title:{{ display:true, text:'Sharpe Ratio', color:'#f59e0b' }}, ticks:{{ color:'#f59e0b' }}, grid:{{ drawOnChartArea:false }} }}
      }},
      plugins: {{ legend:{{ position:'bottom', labels:{{ color:tc.text }} }} }}
    }}
  }});

  const sub5 = g.filter(x => Math.abs(x.band - 0.05) < 0.001);
  const combos = [];
  [0.169,0.20,0.24].forEach(s => [1.0,1.3,1.5].forEach(l => combos.push([s,l])));
  if (charts.dual) charts.dual.destroy();
  charts.dual = new Chart(document.getElementById('chart-dual-compare'), {{
    type: 'bar',
    data: {{
      labels: combos.map(([s,l]) => `σ=${{(s*100).toFixed(1)}}% L=${{l.toFixed(1)}}`),
      datasets: [
        {{ label:'21d 基礎版 Calmar', data: combos.map(([s,l]) => sub5.find(x=>!x.dual && Math.abs(x.sigma_target-s)<0.001 && Math.abs(x.l_max-l)<0.01)?.calmar || 0), backgroundColor:'rgba(139,92,246,0.7)' }},
        {{ label:'雙窗口防禦版 Calmar', data: combos.map(([s,l]) => sub5.find(x=>x.dual && Math.abs(x.sigma_target-s)<0.001 && Math.abs(x.l_max-l)<0.01)?.calmar || 0), backgroundColor:'rgba(34,197,94,0.8)' }}
      ]
    }},
    options: {{
      responsive:true, maintainAspectRatio:false,
      scales: {{
        x: {{ ticks:{{ color:tc.text, font:{{size:10}} }}, grid:{{ color:tc.grid }} }},
        y: {{ ticks:{{ color:tc.text }}, grid:{{ color:tc.grid }} }}
      }},
      plugins: {{ legend:{{ position:'bottom', labels:{{ color:tc.text }} }} }}
    }}
  }});

  renderGridTable();
}}

function renderGridTable() {{
  const fw = document.getElementById('f-win').value;
  const fb = document.getElementById('f-band').value;
  let rows = R.lo_grid.slice();
  if (fw === '21d') rows = rows.filter(r => !r.dual);
  if (fw === 'dual') rows = rows.filter(r => r.dual);
  if (fb !== 'all') rows = rows.filter(r => Math.round(r.band*100) === parseInt(fb));
  rows.sort((a,b) => b.sharpe - a.sharpe);

  const thead = `<thead><tr><th>窗口模式</th><th>目標波動率 σ*</th><th>槓桿上限 L</th><th>死區緩衝 δ</th><th>CAGR</th><th>年化波動</th><th>Sharpe</th><th>Sortino</th><th>Calmar</th><th>MDD</th><th>平均 Beta</th><th>年周轉率</th></tr></thead>`;
  const tbody = `<tbody>${{rows.map(r => `<tr>
    <td>${{r.dual ? 'max(21d, 125d) 雙窗口' : '21d 基礎版'}}</td>
    <td>${{(r.sigma_target*100).toFixed(1)}}%</td>
    <td>${{r.l_max.toFixed(1)}}x</td>
    <td>${{(r.band*100).toFixed(0)}}%</td>
    <td class="pos">${{fmtPct(r.cagr)}}</td>
    <td>${{fmtPct(r.ann_vol)}}</td>
    <td><strong>${{fmtNum(r.sharpe)}}</strong></td>
    <td>${{fmtNum(r.sortino)}}</td>
    <td>${{fmtNum(r.calmar)}}</td>
    <td class="neg">${{fmtPct(r.mdd)}}</td>
    <td>${{fmtNum(r.avg_beta)}}</td>
    <td>${{fmtPct(r.ann_turnover,1)}}</td>
  </tr>`).join('')}}</tbody>`;
  document.getElementById('tbl-grid').innerHTML = thead + tbody;
}}

function renderBoxplotHelper(canvasId, keys, metricKey, scale, titleUnit) {{
  const tc = getThemeColors();
  const bs = R.bootstrap.results;
  const shortName = k => R.strategies[k].name.replace(/^(B1\\.2-)?\\d+[a-z]?\\.\\s*/,'').slice(0,22);
  if (charts[canvasId]) charts[canvasId].destroy();
  const boxData = keys.map(k => {{
    const m = bs[k][metricKey];
    return {{ min: m.p5*scale, q1: m.p25*scale, median: m.p50*scale, q3: m.p75*scale, max: m.p95*scale, mean: m.mean*scale }};
  }});
  charts[canvasId] = new Chart(document.getElementById(canvasId), {{
    type: 'boxplot',
    data: {{
      labels: keys.map(shortName),
      datasets: [{{
        label: titleUnit,
        data: boxData,
        backgroundColor: keys.map(k => R.strategies[k].color + '55'),
        borderColor: keys.map(k => R.strategies[k].color),
        borderWidth: 1.8,
        medianColor: '#ffffff',
        meanBackgroundColor: '#fde047',
        itemRadius: 0
      }}]
    }},
    options: {{
      responsive:true, maintainAspectRatio:false,
      scales: {{
        x: {{ ticks:{{ color:tc.text, font:{{size:10}}, maxRotation:42, minRotation:25 }}, grid:{{ color:tc.grid }} }},
        y: {{ ticks:{{ color:tc.text }}, grid:{{ color:tc.grid }} }}
      }},
      plugins: {{ legend:{{ display:false }} }}
    }}
  }});
}}

function renderBootstrapChartsAndTable() {{
  const bs = R.bootstrap.results;
  const keys = Object.keys(bs).filter(k => R.strategies[k].group !== 'Beta12');
  renderBoxplotHelper('chart-bs-sharpe', keys, 'sharpe', 1, 'Sharpe Ratio (P5–P95)');
  renderBoxplotHelper('chart-bs-cagr', keys, 'cagr', 100, 'CAGR % (P5–P95)');
  renderBoxplotHelper('chart-bs-mdd', keys, 'mdd', 100, 'MDD % (P5–P95)');

  const thead = `<thead><tr>
    <th>策略名稱</th>
    <th>CAGR P5</th><th>CAGR P25</th><th>CAGR P50</th><th>CAGR P75</th><th>CAGR P95</th>
    <th>Sharpe P5</th><th>Sharpe P50</th><th>Sharpe P95</th>
    <th>MDD P5 (最差)</th><th>MDD P50</th><th>MDD P95</th>
    <th>Beta P50</th>
  </tr></thead>`;
  const tbody = `<tbody>${{keys.map(k => {{
    const m = bs[k];
    return `<tr class="${{k===R.meta.recommended_key?'hl-row':''}}">
      <td>${{R.strategies[k].name}}</td>
      <td>${{fmtPct(m.cagr.p5,1)}}</td><td>${{fmtPct(m.cagr.p25,1)}}</td><td class="pos"><strong>${{fmtPct(m.cagr.p50,1)}}</strong></td><td>${{fmtPct(m.cagr.p75,1)}}</td><td>${{fmtPct(m.cagr.p95,1)}}</td>
      <td>${{fmtNum(m.sharpe.p5)}}</td><td><strong>${{fmtNum(m.sharpe.p50)}}</strong></td><td>${{fmtNum(m.sharpe.p95)}}</td>
      <td class="neg">${{fmtPct(m.mdd.p5,1)}}</td><td class="neg">${{fmtPct(m.mdd.p50,1)}}</td><td>${{fmtPct(m.mdd.p95,1)}}</td>
      <td>${{fmtNum(m.avg_beta.p50)}}</td>
    </tr>`;
  }}).join('')}}</tbody>`;
  document.getElementById('tbl-bs').innerHTML = thead + tbody;
}}

function renderBeta12Tab() {{
  const tc = getThemeColors();
  const block = R.historical.full;
  const b12Keys = ['benchmark_ndx', ...Object.keys(R.strategies).filter(k => R.strategies[k].group === 'Beta12')];

  // 1. Equity curve
  if (charts.b12Eq) charts.b12Eq.destroy();
  charts.b12Eq = new Chart(document.getElementById('chart-b12-equity'), {{
    type: 'line',
    data: {{
      labels: block.dates,
      datasets: b12Keys.map(k => ({{
        label: R.strategies[k].name,
        data: block.series[k].nav,
        borderColor: R.strategies[k].color,
        borderDash: k === 'benchmark_ndx' ? [6, 4] : [],
        borderWidth: (k==='b12_lo_dual_28_16_b5'||k==='b12_lo_dual_20_12_b5'||k==='b12_442_smart') ? 2.2 : 1.4,
        pointRadius: 0,
        tension: 0.05
      }}))
    }},
    options: {{
      responsive:true, maintainAspectRatio:false,
      interaction:{{ mode:'index', intersect:false }},
      scales: {{
        x: {{ ticks:{{ color:tc.text, maxTicksLimit:12 }}, grid:{{ color:tc.grid }} }},
        y: {{ type:'logarithmic', ticks:{{ color:tc.text, callback: v => v.toLocaleString()+'x' }}, grid:{{ color:tc.grid }} }}
      }},
      plugins: {{ legend:{{ position:'bottom', labels:{{ color:tc.text, boxWidth:12, font:{{size:11}} }} }} }}
    }}
  }});

  // 2. Historical + Crisis combined table
  const thead = `<thead><tr>
    <th>策略名稱</th><th>CAGR</th><th>年化波動</th><th>Sharpe</th><th>Calmar</th><th>最大回撤 MDD</th>
    <th>平均 Beta</th><th>年周轉率</th><th>2000 泡沫 (MDD/復原)</th><th>2008 海嘯 (MDD/復原)</th><th>2022 熊市 (MDD/復原)</th>
  </tr></thead>`;
  const tbody = `<tbody>${{b12Keys.map(k => {{
    const m = block.metrics[k];
    const cr = R.crises[k] || {{}};
    const fmtC = id => cr[id] ? `<span class="neg">${{fmtPct(cr[id].mdd,1)}}</span> / ${{cr[id].recovery_days!==null?cr[id].recovery_days+'d':'未復原'}}` : '—';
    const isBest = k === 'b12_lo_dual_20_12_b5' || k === 'b12_lo_dual_28_16_b5';
    return `<tr class="${{isBest?'hl-row':''}}">
      <td>${{R.strategies[k].name}}</td>
      <td class="pos">${{fmtPct(m.cagr)}}</td><td>${{fmtPct(m.ann_vol)}}</td>
      <td><strong>${{fmtNum(m.sharpe)}}</strong></td><td>${{fmtNum(m.calmar)}}</td>
      <td class="neg">${{fmtPct(m.mdd)}}</td><td>${{fmtNum(m.avg_beta)}}</td><td>${{fmtPct(m.ann_turnover,1)}}</td>
      <td>${{fmtC('dotcom_2000')}}</td><td>${{fmtC('gfc_2008')}}</td><td>${{fmtC('ratehike_2022')}}</td>
    </tr>`;
  }}).join('')}}</tbody>`;
  document.getElementById('tbl-b12-hist').innerHTML = thead + tbody;

  // 3. Dynamic Beta chart (1.2x reference line)
  const b12BetaKeys = ['b12_442_naive','b12_442_smart','b12_project_smart_442','b12_253_smart','b12_lo_dual_20_12_b5','b12_lo_dual_24_12_b5','b12_lo_dual_28_16_b5'];
  if (charts.b12Beta) charts.b12Beta.destroy();
  charts.b12Beta = new Chart(document.getElementById('chart-b12-beta'), {{
    type: 'line',
    data: {{
      labels: block.dates,
      datasets: b12BetaKeys.map(k => ({{
        label: R.strategies[k].name,
        data: block.series[k].beta,
        borderColor: R.strategies[k].color,
        borderWidth: (k==='b12_442_smart'||k==='b12_lo_dual_28_16_b5'||k==='b12_lo_dual_20_12_b5') ? 2.2 : 1.3,
        pointRadius: 0,
        tension: 0.05
      }}))
    }},
    options: {{
      responsive:true, maintainAspectRatio:false,
      interaction:{{ mode:'index', intersect:false }},
      scales: {{
        x: {{ ticks:{{ color:tc.text, maxTicksLimit:12 }}, grid:{{ color:tc.grid }} }},
        y: {{ min:0, max:1.7, ticks:{{ color:tc.text, callback: v => v.toFixed(1)+'x' }}, grid:{{ color:tc.grid }} }}
      }},
      plugins: {{
        legend:{{ position:'bottom', labels:{{ color:tc.text, boxWidth:12, font:{{size:11}} }} }},
        annotation:{{ annotations:{{ line12:{{ type:'line', yMin:1.2, yMax:1.2, borderColor:'rgba(250,204,21,0.75)', borderDash:[6,4], borderWidth:1.5 }} }} }}
      }}
    }}
  }});

  // 4. Bootstrap Boxplots + Table
  renderBoxplotHelper('chart-b12-bs-sharpe', b12Keys, 'sharpe', 1, 'Sharpe Ratio (P5–P95)');
  renderBoxplotHelper('chart-b12-bs-mdd', b12Keys, 'mdd', 100, 'MDD % (P5–P95)');
  const bs = R.bootstrap.results;
  const bsHead = `<thead><tr>
    <th>策略名稱</th><th>CAGR P5</th><th>CAGR P50</th><th>CAGR P95</th>
    <th>Sharpe P5</th><th>Sharpe P50</th><th>Sharpe P95</th>
    <th>MDD P5 (最差)</th><th>MDD P50</th><th>MDD P95</th><th>Beta P50</th>
  </tr></thead>`;
  const bsBody = `<tbody>${{b12Keys.map(k => {{
    const m = bs[k];
    const isBest = k === 'b12_lo_dual_20_12_b5' || k === 'b12_lo_dual_28_16_b5';
    return `<tr class="${{isBest?'hl-row':''}}">
      <td>${{R.strategies[k].name}}</td>
      <td>${{fmtPct(m.cagr.p5,1)}}</td><td class="pos"><strong>${{fmtPct(m.cagr.p50,1)}}</strong></td><td>${{fmtPct(m.cagr.p95,1)}}</td>
      <td>${{fmtNum(m.sharpe.p5)}}</td><td><strong>${{fmtNum(m.sharpe.p50)}}</strong></td><td>${{fmtNum(m.sharpe.p95)}}</td>
      <td class="neg">${{fmtPct(m.mdd.p5,1)}}</td><td class="neg">${{fmtPct(m.mdd.p50,1)}}</td><td>${{fmtPct(m.mdd.p95,1)}}</td>
      <td>${{fmtNum(m.avg_beta.p50)}}</td>
    </tr>`;
  }}).join('')}}</tbody>`;
  document.getElementById('tbl-b12-bs').innerHTML = bsHead + bsBody;
}}

function renderAllCharts() {{
  renderEquityChart();
  renderBetaAndVolCharts();
  renderLoGridChartsAndTable();
  renderBootstrapChartsAndTable();
  renderBeta12Tab();
}}

renderHeaderAndKPIs();
renderHistTable();
renderCrisesTable();
renderAllCharts();
</script>
</body>
</html>
"""
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(html)


# ─────────────────────────────────────────────────────────────────────────────
# 6. CLI Entrypoint & Execution Orchestration
# ─────────────────────────────────────────────────────────────────────────────


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        description="NDX Rebalancing & Volatility Targeting Dual-Track Backtest Engine"
    )
    ap.add_argument("--fetch-vol", action="store_true", help="Attempt online fetch of ^VXN/^VIX/^VIX3M")
    ap.add_argument("--borrow-spread", type=float, default=0.0075, help="Dynamic leverage borrow spread p.a. (default 0.0075 = 0.75%%)")
    ap.add_argument("--tx-cost-bps", type=float, default=5.0, help="One-way transaction cost + slippage in bps (default 5 bps)")
    ap.add_argument("--sims", type=int, default=1000, help="Number of Stationary Block Bootstrap paths (default 1000)")
    ap.add_argument("--sim-years", type=int, default=20, help="Horizon in years per bootstrap path (default 20)")
    ap.add_argument("--block-len", type=int, default=126, help="Average block length L in trading days (default 126)")
    ap.add_argument("--seed", type=int, default=2026, help="Random seed for reproducible bootstrap")
    ap.add_argument("--out-json", default=os.path.join(DATA_DIR, "rebalance_backtest_results.json"))
    ap.add_argument("--out-html", default=os.path.join(ROOT_DIR, "rebalance_backtest_report.html"))
    return ap.parse_args()


def run_period_backtest(
    ds: MarketDataset,
    strategies: List[StrategyConfig],
    borrow_spread: float,
    tx_cost_rate: float,
    downsample_step: int = 5,
) -> Dict[str, Any]:
    ds_idx = _downsample_indices(ds.n, step=downsample_step)
    metrics: Dict[str, Dict[str, Any]] = {}
    series: Dict[str, Dict[str, List[float]]] = {}
    full_navs: Dict[str, List[float]] = {}
    full_betas: Dict[str, List[float]] = {}

    for cfg in strategies:
        res = simulate_path(
            cfg=cfg,
            r_ndx=ds.r_ndx,
            r_2x_adj=ds.r_2x_adj,
            rf_daily=ds.rf_daily,
            hv21_lag1=ds.hv21_lag1,
            hv125_lag1=ds.hv125_lag1,
            vxn_lag1=ds.vxn_lag1,
            vix_lag1=ds.vix_lag1,
            vix3m_lag1=ds.vix3m_lag1,
            is_year_end=ds.is_year_end,
            borrow_spread=borrow_spread,
            tx_cost_rate=tx_cost_rate,
            record_series=True,
        )
        nav_full = res.pop("nav_series")
        beta_full = res.pop("beta_series")
        metrics[cfg.key] = res
        full_navs[cfg.key] = nav_full
        full_betas[cfg.key] = beta_full
        series[cfg.key] = {
            "nav": [round(nav_full[i], 4) for i in ds_idx],
            "beta": [round(beta_full[i], 3) for i in ds_idx],
        }

    return {
        "start_date": ds.dates[0],
        "end_date": ds.dates[-1],
        "days": ds.n,
        "dates": [ds.dates[i] for i in ds_idx],
        "hv21": [round(ds.hv21_lag1[i], 4) for i in ds_idx],
        "hv125": [round(ds.hv125_lag1[i], 4) for i in ds_idx],
        "metrics": metrics,
        "series": series,
        "_full_navs": full_navs,
        "_full_betas": full_betas,
    }


def main() -> None:
    t0 = time.time()
    args = parse_args()
    tx_cost_rate = args.tx_cost_bps / 10000.0

    print("═" * 78)
    print("  NDX Asset Allocation Rebalancing & Volatility Targeting Backtest Engine")
    print("═" * 78)

    ds_full = load_market_dataset(fetch_vol=args.fetch_vol)
    ds_2001 = ds_full.slice_from_date("2001-01-23")
    ds_2004 = ds_full.slice_from_date("2004-01-02")

    print(
        f"[Data] Full period (post-125d warmup): {ds_full.dates[0]} ~ {ds_full.dates[-1]} "
        f"({ds_full.n:,} trading days)"
    )
    print(
        f"[Data] Assumptions: borrow_spread={args.borrow_spread*100:.2f}%/yr, "
        f"tx_cost={args.tx_cost_bps:.1f} bps one-way, vol_source={ds_full.vol_source}"
    )

    headline, lo_grid = build_default_strategies()

    # 1. Historical Backtests across 3 windows
    print("\n[1/4] Running historical backtests (1986+, 2001+, 2004+) ...")
    hist_full = run_period_backtest(ds_full, headline, args.borrow_spread, tx_cost_rate, downsample_step=5)
    hist_2001 = run_period_backtest(ds_2001, headline, args.borrow_spread, tx_cost_rate, downsample_step=3)
    hist_2004 = run_period_backtest(ds_2004, headline, args.borrow_spread, tx_cost_rate, downsample_step=3)

    # Crisis stress tests on full historical series
    crises_out: Dict[str, Dict[str, Any]] = {}
    for cfg in headline:
        crises_out[cfg.key] = analyze_crises(
            ds_full.dates, hist_full["_full_navs"][cfg.key], hist_full["_full_betas"][cfg.key]
        )

    # Remove heavy full arrays before JSON export
    for b in (hist_full, hist_2001, hist_2004):
        b.pop("_full_navs", None)
        b.pop("_full_betas", None)

    # 2. Andrew Lo 54-config Parameter Grid
    print("[2/4] Running 54-configuration Andrew Lo parameter grid ...")
    lo_grid_results: List[Dict[str, Any]] = []
    for cfg in lo_grid:
        res = simulate_path(
            cfg=cfg,
            r_ndx=ds_full.r_ndx,
            r_2x_adj=ds_full.r_2x_adj,
            rf_daily=ds_full.rf_daily,
            hv21_lag1=ds_full.hv21_lag1,
            hv125_lag1=ds_full.hv125_lag1,
            vxn_lag1=ds_full.vxn_lag1,
            vix_lag1=ds_full.vix_lag1,
            vix3m_lag1=ds_full.vix3m_lag1,
            is_year_end=ds_full.is_year_end,
            borrow_spread=args.borrow_spread,
            tx_cost_rate=tx_cost_rate,
            record_series=False,
        )
        lo_grid_results.append(
            {
                "key": cfg.key,
                "dual": cfg.params["dual"],
                "sigma_target": cfg.params["sigma_target"],
                "l_max": cfg.params["l_max"],
                "band": cfg.params["band"],
                **res,
            }
        )

    # 3. Stationary Block Bootstrap (1,000 simulations, L=126 & sensitivity L=252)
    print(
        f"[3/4] Running Stationary Block Bootstrap ({args.sims} paths x {args.sim_years}Y, "
        f"L={args.block_len}d, joint-row sampling) ..."
    )
    bs_t0 = time.time()
    bs_results = run_stationary_bootstrap(
        ds=ds_full,
        strategies=headline,
        n_sims=args.sims,
        sim_years=args.sim_years,
        block_len=args.block_len,
        borrow_spread=args.borrow_spread,
        tx_cost_rate=tx_cost_rate,
        seed=args.seed,
    )
    print(f"      Bootstrap L={args.block_len}d completed in {time.time() - bs_t0:.2f}s")

    # Also run L=252 robustness check on core top strategies
    alt_block = 252 if args.block_len != 252 else 126
    bs_t1 = time.time()
    bs_alt_results = run_stationary_bootstrap(
        ds=ds_full,
        strategies=headline,
        n_sims=args.sims,
        sim_years=args.sim_years,
        block_len=alt_block,
        borrow_spread=args.borrow_spread,
        tx_cost_rate=tx_cost_rate,
        seed=args.seed + 1,
    )
    print(f"      Bootstrap L={alt_block}d robustness check completed in {time.time() - bs_t1:.2f}s")

    # Determine recommended strategy (highest combined Historical + Bootstrap P50 Sharpe & Calmar,
    # preferring practical turnover < 250%/yr)
    def score_strategy(k: str) -> float:
        hm = hist_full["metrics"][k]
        bm = bs_results[k]
        # Exclude pure offline proxy from primary recommendation if real VXN unavailable
        if ds_full.vol_source != "cboe_yfinance" and k.startswith("hybrid_"):
            return -1e9
        turnover_penalty = max(0.0, hm["ann_turnover"] - 2.5) * 0.05
        return 0.45 * hm["sharpe"] + 0.35 * bm["sharpe"]["p50"] + 0.20 * hm["calmar"] - turnover_penalty

    recommended_key = max([c.key for c in headline], key=score_strategy)

    # 4. Print Concise Console Tables
    print("\n" + "─" * 116)
    print(f"  HISTORICAL BACKTEST SUMMARY ({ds_full.dates[0]} ~ {ds_full.dates[-1]})")
    print("─" * 116)
    print(
        f"{'Strategy':<44} {'CAGR':>7} {'Vol':>7} {'Sharpe':>7} {'Sortino':>8} "
        f"{'Calmar':>7} {'MDD':>8} {'Beta':>6} {'TO/yr':>7} {'Trades':>7}"
    )
    print("─" * 116)
    for c in headline:
        m = hist_full["metrics"][c.key]
        mark = " ★" if c.key == recommended_key else ""
        print(
            f"{(c.key + mark):<44} {m['cagr']*100:>6.2f}% {m['ann_vol']*100:>6.2f}% "
            f"{m['sharpe']:>7.3f} {m['sortino']:>8.3f} {m['calmar']:>7.3f} "
            f"{m['mdd']*100:>7.2f}% {m['avg_beta']:>6.2f} {m['ann_turnover']*100:>6.1f}% {m['trades']:>7d}"
        )

    print("\n" + "─" * 116)
    print(f"  STATIONARY BLOCK BOOTSTRAP ({args.sims} paths x {args.sim_years}Y, L={args.block_len}d)")
    print("─" * 116)
    print(
        f"{'Strategy':<28} {'CAGR P5':>8} {'P50':>7} {'P95':>7} | "
        f"{'Shrp P5':>7} {'P50':>6} {'P95':>6} | {'MDD P5':>8} {'P50':>8} {'P95':>8}"
    )
    print("─" * 116)
    for c in headline:
        b = bs_results[c.key]
        print(
            f"{c.key:<28} {b['cagr']['p5']*100:>7.2f}% {b['cagr']['p50']*100:>6.2f}% {b['cagr']['p95']*100:>6.2f}% | "
            f"{b['sharpe']['p5']:>7.3f} {b['sharpe']['p50']:>6.3f} {b['sharpe']['p95']:>6.3f} | "
            f"{b['mdd']['p5']*100:>7.2f}% {b['mdd']['p50']*100:>7.2f}% {b['mdd']['p95']*100:>7.2f}%"
        )

    print(f"\n★ Recommended Winner Strategy: {recommended_key}")

    # 5. Export JSON + Interactive HTML Report
    print("\n[4/4] Exporting JSON and interactive HTML report ...")
    report_data = {
        "meta": {
            "generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "start_date": ds_full.dates[0],
            "end_date": ds_full.dates[-1],
            "trading_days": ds_full.n,
            "borrow_spread": args.borrow_spread,
            "tx_cost_bps": args.tx_cost_bps,
            "vol_source": ds_full.vol_source,
            "bootstrap_sims": args.sims,
            "bootstrap_sim_years": args.sim_years,
            "bootstrap_block_len": args.block_len,
            "bootstrap_alt_block_len": alt_block,
            "recommended_key": recommended_key,
        },
        "strategies": {
            c.key: {
                "name": c.name,
                "group": c.group,
                "kind": c.kind,
                "params": c.params,
                "color": c.color,
            }
            for c in headline
        },
        "historical": {
            "full": hist_full,
            "2001": hist_2001,
            "2004": hist_2004,
        },
        "crises": crises_out,
        "lo_grid": lo_grid_results,
        "bootstrap": {
            "block_len": args.block_len,
            "results": bs_results,
            "alt_block_len": alt_block,
            "alt_results": bs_alt_results,
        },
    }

    with open(args.out_json, "w", encoding="utf-8") as f:
        json.dump(report_data, f, ensure_ascii=False, indent=2)
    generate_html_report(report_data, args.out_html)

    print(f"✓ Saved JSON : {args.out_json}")
    print(f"✓ Saved HTML : {args.out_html}")
    print(f"✓ Total runtime: {time.time() - t0:.2f}s")


if __name__ == "__main__":
    main()
