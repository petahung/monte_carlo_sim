#!/usr/bin/env python3
"""
run_cross_market_check.py — Phase 3–4 Cross-Market Zero-Tuning Sanity Check
===========================================================================
Applies the frozen NDX strategy formulas and hyperparameters UNCHANGED
(zero per-market re-tuning, including the frozen KF-Smooth↑ ×1.113 multiplier)
across 9 broad equity indices spanning US, Global, Taiwan, Japan, China, and Europe:

  US / Global : S&P 500 TR (^SP500TR), VT
  Taiwan      : TAIEX TR (IR0001.TW), 0050.TW
  Japan       : Nikkei 225 (^N225)
  China       : Hang Seng (^HSI), CSI 300 (000300.SS)
  Europe      : DAX TR (^GDAXI), Euro Stoxx 50 (^STOXX50E)

Strictly zero look-ahead (t-1 signals), 5 bps one-way cost, 0.75% borrow spread,
δ=15% deadband, 252-day warmup, plus 500-path paired Stationary Block Bootstrap
(10Y horizon, L=126d) per market.

Outputs:
  - reports/cross_market_results.json
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import multiprocessing as mp
import os
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(SCRIPT_DIR)
DATA_DIR = os.path.join(ROOT_DIR, "data")
REPORTS_DIR = os.path.join(ROOT_DIR, "reports")
sys.path.insert(0, SCRIPT_DIR)

import benchmark_strategies as bs  # noqa: E402
from benchmark_strategies import (  # noqa: E402
    Dataset,
    KFSpec,
    StratDef,
    WARMUP_DAYS,
    _gen_paths,
    _init_worker,
    _pct,
    _run_boot_one,
    compute_kalman_vol,
    simulate_historical,
)

# Frozen NDX Same-Beta safety multiplier (zero re-tuning!)
FROZEN_KFS_MULT = 1.113

MARKETS = [
    {"id": "sp500tr",  "name": "S&P 500 TR",    "region": "美國", "ticker": "^SP500TR",  "file": "sp500tr_leveraged.csv",   "tr": True},
    {"id": "vt",       "name": "VT 全球股市",    "region": "全球", "ticker": "VT",        "file": "vt_leveraged.csv",        "tr": True},
    {"id": "taiex",    "name": "TAIEX TR",      "region": "台灣", "ticker": "IR0001.TW", "file": "ir0001_tw_leveraged.csv", "tr": True},
    {"id": "tw0050",   "name": "元大台50 TR",    "region": "台灣", "ticker": "0050.TW",   "file": "0050_tw_leveraged.csv",   "tr": True},
    {"id": "n225",     "name": "Nikkei 225",    "region": "日本", "ticker": "^N225",     "file": "n225_leveraged.csv",      "tr": False},
    {"id": "hsi",      "name": "Hang Seng",     "region": "中國", "ticker": "^HSI",      "file": "hsi_leveraged.csv",       "tr": False},
    {"id": "sse",      "name": "SSE Composite", "region": "中國", "ticker": "000001.SS", "file": "000001_ss_leveraged.csv", "tr": False},
    {"id": "gdaxi",    "name": "DAX TR",        "region": "歐洲", "ticker": "^GDAXI",    "file": "gdaxi_leveraged.csv",     "tr": True},
    {"id": "ftse",     "name": "FTSE 100",      "region": "歐洲", "ticker": "^FTSE",     "file": "ftse_leveraged.csv",      "tr": False},
    {"id": "fchi",     "name": "CAC 40",        "region": "歐洲", "ticker": "^FCHI",     "file": "fchi_leveraged.csv",      "tr": False},
]


def load_cross_market_dataset(csv_path: str) -> Dataset:
    """Loads any *_leveraged.csv (ignoring # ASSET=... comment lines) into Dataset."""
    dates: List[str] = []
    close: List[float] = []
    r1: List[float] = []
    r2: List[float] = []
    r3: List[float] = []
    rf_d: List[float] = []
    rf_ann: List[float] = []

    with open(csv_path, "r", encoding="utf-8-sig") as f:
        lines = [ln for ln in f if ln.strip() and not ln.lstrip().startswith("#")]
    reader = csv.DictReader(lines)
    for row in reader:
        d = (row.get("Date") or "").strip()
        if not d:
            continue
        try:
            cl = float(row.get("Asset_Close") or row.get("NDX_Indexed") or 100.0)
            v1 = float(row["NDX_DailyReturn"]) / 100.0
            v2 = float(row["NDX2L_Adj_DailyReturn"]) / 100.0
            v3 = float(row["NDX3L_Adj_DailyReturn"]) / 100.0
            rfd = float(row["RF_Daily_Pct"]) / 100.0
            rfa = float(row["RF_Annual_Pct"]) / 100.0
        except (KeyError, ValueError):
            continue
        if not (math.isfinite(v1) and math.isfinite(v2) and math.isfinite(rfd)):
            continue
        dates.append(d)
        close.append(cl)
        r1.append(v1)
        r2.append(v2)
        r3.append(v3)
        rf_d.append(rfd)
        rf_ann.append(rfa)

    n = len(dates)
    rf_ann_lag = [rf_ann[0]] + rf_ann[:-1]
    hv5 = bs._lagged_hv(r1, 5)
    hv10 = bs._lagged_hv(r1, 10)
    hv21 = bs._lagged_hv(r1, 21)
    hv125 = bs._lagged_hv(r1, 125)
    sigma_dual = [max(hv21[i], hv125[i]) for i in range(n)]
    ewma60 = bs._lagged_ewma_vol(r1, 60.0)
    mom252, mom_blend = bs._lagged_tsmom_signals(r1, rf_d)

    return Dataset(
        dates=dates,
        close=close,
        ndx_r=r1,
        ndx_2l_r=r2,
        ndx_3l_r=r3,
        rf_d=rf_d,
        rf_ann_lag=rf_ann_lag,
        hv5_lag=hv5,
        hv10_lag=hv10,
        hv21_lag=hv21,
        hv125_lag=hv125,
        sigma_dual_lag=sigma_dual,
        sigma_ewma60_lag=ewma60,
        mom252_lag=mom252,
        mom_blend_lag=mom_blend,
        vxn_lag=[None] * n,
        vxn_available=False,
        vxn_start_idx=None,
        down10_lag=hv10,
        down21_lag=hv21,
        down125_lag=hv125,
        sigma_down_dual_lag=sigma_dual,
        sigma_cf63_lag=sigma_dual,
        skew10_lag=[None] * n,
        skew_available=False,
        skew_start_idx=None,
    )


# Frozen NDX Same-Beta safety multiplier (zero re-tuning!)
FROZEN_KFS_MULT = 1.113
MU_EST_YEARS = 6
MU_EST_DAYS = MU_EST_YEARS * 252  # 1,512 trading days -> strictly OOS evaluation starts after this


def build_frozen_specs(mu: float) -> List[StratDef]:
    return [
        StratDef("s0_bh",         "S0a",   "Buy & Hold 原型 (1×)",       "bh",         "dual_hv",      "無濾波",          mu=mu, color="#94a3b8"),
        StratDef("s0b_bh2x",      "S0b",   "Buy & Hold 單日2×",          "bh_2x",      "dual_hv",      "無濾波(2×)",       mu=mu, color="#64748b"),
        StratDef("s2a_rk_dual",   "S2a",   "Rate-Kelly (δ=15%)",         "rate_kelly", "dual_hv",      "Dual-HV",         deadband=0.15, mu=mu, color="#f59e0b"),
        StratDef("s2b_rk_kfs",    "S2b",   "Rate-Kelly (δ=15%)",         "rate_kelly", "kf_smooth",    "KF-Smooth↑(10d)", deadband=0.15, mu=mu, color="#22c55e"),
        StratDef("s2b_rk_kfs_sb", "S2b-β", "Rate-Kelly 凍結同β (×1.113)","rate_kelly", "kf_smooth_sb", "KF-Smooth↑×1.113",deadband=0.15, mu=mu, color="#4ade80"),
        StratDef("s2b_rk_kff",    "S2b-F", "Rate-Kelly (δ=15%)",         "rate_kelly", "kf_fast",      "KF-Fast(5d)",     deadband=0.15, mu=mu, color="#10b981"),
        StratDef("s3a_lo20_dual", "S3a",   "Lo 防禦 20%/1.2× (δ=15%)",   "lo",         "dual_hv",      "Dual-HV",         deadband=0.15, vol_target=0.20, l_max=1.20, mu=mu, color="#818cf8"),
        StratDef("s4_rlo_065",    "S4",    "Rate-Lo SR=0.65 (δ=15%)",    "rate_lo",    "dual_hv",      "Dual-HV",         deadband=0.15, sr_target=0.65, l_max=1.60, mu=mu, color="#ec4899"),
    ]


def main() -> None:
    ap = argparse.ArgumentParser(description="Cross-Market Zero-Tuning Sanity Check")
    ap.add_argument("--sims", type=int, default=500, help="Bootstrap simulations per market (default: 500)")
    ap.add_argument("--mc-years", type=int, default=10, help="Bootstrap horizon in years (default: 10)")
    ap.add_argument("--block-len", type=int, default=126, help="Expected block length in days (default: 126)")
    ap.add_argument("--seed", type=int, default=20261219, help="RNG seed")
    ap.add_argument("--workers", type=int, default=max(1, min(8, (os.cpu_count() or 2))))
    args = ap.parse_args()

    t0 = time.time()
    specs_meta = build_frozen_specs(0.16)
    out_markets: List[Dict[str, Any]] = []

    print(f"[Cross-Market] First-{MU_EST_YEARS}Y μ calibration (strictly OOS after {MU_EST_DAYS}d) | Frozen KF×{FROZEN_KFS_MULT} | MC {args.sims} paths × {args.mc_years}Y (L={args.block_len})")

    for m_idx, m in enumerate(MARKETS):
        path = os.path.join(DATA_DIR, m["file"])
        if not os.path.exists(path):
            print(f"  [SKIP] {m['name']} ({m['file']}) not found")
            continue

        D = load_cross_market_dataset(path)
        if D.n <= MU_EST_DAYS + 252:
            print(f"  [SKIP] {m['name']} too few rows ({D.n})")
            continue

        # Strictly causal: estimate annualized arithmetic drift mu from first 6 trading years only
        r_est = D.ndx_r[:MU_EST_DAYS]
        mu_6y = (sum(r_est) / len(r_est)) * 252.0
        mu_win_start, mu_win_end = D.dates[0], D.dates[MU_EST_DAYS - 1]
        oos_start_date = D.dates[MU_EST_DAYS]
        specs = build_frozen_specs(mu_6y)

        kf_smooth, _ = compute_kalman_vol(D, KFSpec("kf_smooth", "KF-Smooth↑(10d)", obs_window=10, phi=0.98, q_base=0.0005, q_crisis_mult=25.0, asym_up_only=True))
        kf_fast, _ = compute_kalman_vol(D, KFSpec("kf_fast", "KF-Fast(5d)", obs_window=5, phi=0.98, q_base=0.0040, q_crisis_mult=10.0, asym_up_only=False))
        kf_smooth_sb = [v * FROZEN_KFS_MULT for v in kf_smooth]

        vol_map = {
            "dual_hv": D.sigma_dual_lag,
            "kf_smooth": kf_smooth,
            "kf_smooth_sb": kf_smooth_sb,
            "kf_fast": kf_fast,
        }

        # Evaluate strictly OOS starting at oos_start_date (day MU_EST_DAYS)
        hist_res: Dict[str, Any] = {}
        for sp in specs:
            h = simulate_historical(D, vol_map[sp.vol_key], sp, start_date=oos_start_date, record_daily=False)
            hist_res[sp.key] = {k: (round(v, 4) if isinstance(v, float) else v) for k, v in h.items()}

        # Sample MC paths strictly from OOS indices [MU_EST_DAYS .. D.n - 1]
        paths = _gen_paths(D.n, MU_EST_DAYS, args.sims, args.mc_years, args.block_len, args.seed + m_idx * 100)
        payload = {
            "ndx_r": D.ndx_r, "r2l": D.ndx_2l_r, "r3l": D.ndx_3l_r,
            "rf_d": D.rf_d, "rf_ann": D.rf_ann_lag,
            "mom252": D.mom252_lag, "mom_blend": D.mom_blend_lag,
            "skew10": D.skew10_lag, "vol_map": vol_map, "years": args.mc_years,
            "paths": paths,
        }
        boot_res: Dict[str, Any] = {}
        boot_raw: Dict[str, Any] = {}
        with mp.Pool(processes=args.workers, initializer=_init_worker, initargs=(payload,)) as pool:
            for k, res in pool.map(_run_boot_one, specs):
                boot_raw[k] = res
                boot_res[k] = {rk: (round(rv, 4) if isinstance(rv, float) else rv) for rk, rv in res.items() if not rk.endswith("_raw")}

        # Directional pass criteria vs S0a (1x B&H) & S2a (Dual-HV)
        h_bh = hist_res["s0_bh"]
        h_s2a = hist_res["s2a_rk_dual"]
        h_kfsb = hist_res["s2b_rk_kfs_sb"]
        b_bh = boot_res["s0_bh"]
        b_kfsb = boot_res["s2b_rk_kfs_sb"]

        ns = len(boot_raw["s2a_rk_dual"]["c_raw"])
        win_kfsb_vs_dual_sh = round(sum(1 for i in range(ns) if boot_raw["s2b_rk_kfs_sb"]["s_raw"][i] > boot_raw["s2a_rk_dual"]["s_raw"][i]) / ns * 100.0, 1)
        win_kfsb_vs_bh_p5 = b_kfsb["cagr_p5"] > b_bh["cagr_p5"]
        win_kfsb_vs_bh_mdd = h_kfsb["mdd"] < h_bh["mdd"] and b_kfsb["mdd_p95"] < b_bh["mdd_p95"]
        pass_tail = bool(win_kfsb_vs_bh_p5 and win_kfsb_vs_bh_mdd)

        m_entry = {
            **m,
            "mu_est_pct": round(mu_6y * 100.0, 2),
            "mu_window": f"{mu_win_start} ~ {mu_win_end}",
            "start": h_bh["start_date"],
            "end": h_bh["end_date"],
            "years": round(h_bh["years"], 1),
            "rows": D.n - MU_EST_DAYS,
            "hist": hist_res,
            "boot": boot_res,
            "checks": {
                "pass_left_tail": pass_tail,
                "kfsb_beats_bh_p5": bool(win_kfsb_vs_bh_p5),
                "kfsb_beats_bh_mdd": bool(win_kfsb_vs_bh_mdd),
                "kfsb_beats_dual_sh_hist": bool(h_kfsb["sharpe"] >= h_s2a["sharpe"]),
                "kfsb_vs_dual_mc_sh_win": win_kfsb_vs_dual_sh,
            },
        }
        out_markets.append(m_entry)

        print(f"\n=== {m['name']} ({m['region']} | {m['ticker']} | 6Y μ={mu_6y*100:.2f}% [{mu_win_start[:4]}–{mu_win_end[:4]}] | OOS {h_bh['start_date']} ~ {h_bh['end_date']}, {h_bh['years']:.1f}y) ===")
        for sp in specs:
            hh = hist_res[sp.key]
            bb = boot_res[sp.key]
            print(
                f"  {sp.code:<6} {sp.vol_label:<16} | Mul {hh['end_mul']:6.2f}x | CAGR {hh['cagr']:5.2f}% | Sh {hh['sharpe']:6.3f} | "
                f"MDD -{hh['mdd']:4.1f}% | B {hh['avg_beta']:4.2f}x | TO {hh['ann_turnover_pct']:4.0f}% | "
                f"MC P5/P50 {bb['cagr_p5']:+5.1f}/{bb['cagr_p50']:+5.1f}% | MC MDD95 -{bb['mdd_p95']:4.1f}%"
            )
        print(f"  -> Left-Tail Pass={pass_tail} | S2b-β vs Dual-HV MC Sharpe Win={win_kfsb_vs_dual_sh:.1f}%")

    os.makedirs(REPORTS_DIR, exist_ok=True)
    out_path = os.path.join(REPORTS_DIR, "cross_market_results.json")
    payload_out = {
        "meta": {
            "generated_at": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()),
            "frozen_kfs_mult": FROZEN_KFS_MULT,
            "mu_mode": f"first_{MU_EST_YEARS}y_arith_strict_oos",
            "mu_est_years": MU_EST_YEARS,
            "sims": args.sims,
            "mc_years": args.mc_years,
            "block_len": args.block_len,
        },
        "specs": [{"key": s.key, "code": s.code, "name": s.name, "vol_label": s.vol_label, "color": s.color} for s in specs_meta],
        "markets": out_markets,
    }
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(payload_out, f, ensure_ascii=False, separators=(",", ":"))
    print(f"\n[Done] Cross-market results ({len(out_markets)} markets) saved to {out_path} ({time.time() - t0:.1f}s)")


if __name__ == "__main__":
    main()
