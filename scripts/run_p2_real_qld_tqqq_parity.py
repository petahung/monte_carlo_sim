#!/usr/bin/env python3
"""
scripts/run_p2_real_qld_tqqq_parity.py — P2 Real QLD/TQQQ & Total Return Parity Audit
========================================================================================
Validates the synthetic 2x/3x ETF model (L*r - (L-1)*rf/252 - ER/252 on price-only NDX)
against actual dividend-adjusted QLD (2006-06-22 ~ 2026-04-24) and TQQQ (2010-02-12 ~ 2026-04-24):
  1. Daily return correlation, RMSE, and annualized tracking difference (Real vs Sim_Adj & Sim_Gross),
     across full history, ZIRP (<=2021), High-Rate (2022-2026), and major crisis slices.
  2. Strategy replay (S2a, S2b 1.0x, S2b-beta, S2m, S4, S3a, 1x B&H) on 2006-06-22 ~ 2026-04-24
     swapping synthetic NDX2L_Adj for real QLD daily returns (5 bps & 20 bps).
  3. 1,000-path Paired MC + 200-path Matched-Seed In-Path Recompute on the 2006-2026 QLD window.
"""

from __future__ import annotations

import math
import multiprocessing as mp
import os
import sys
import time
from typing import Any, Dict, List, Tuple

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(SCRIPT_DIR)
sys.path.insert(0, SCRIPT_DIR)

from run_track_a_batch4 import (  # noqa: E402
    SQRT_252,
    TRADING_DAYS_PER_YEAR,
    WARMUP_DAYS,
    _gen_paths,
    _init_worker,
    _mc_inpath_worker,
    _mc_stitched_worker,
    build_targets,
    compute_signals,
    load_leveraged_csv,
    simulate_range,
)


def load_compare_csv(rel_path: str) -> Dict[str, Any]:
    path = os.path.join(ROOT_DIR, rel_path)
    with open(path, "r", encoding="utf-8-sig") as f:
        lines = [ln.strip() for ln in f if ln.strip()]
    hdr = [s.strip().strip('"') for s in lines[0].split(",")]
    i_d = hdr.index("Date")
    i_etf = hdr.index("ETF_Idx")
    i_gross = hdr.index("Sim_Gross")
    i_adj = hdr.index("Sim_Adj")

    dates, etf, gross, adj = [], [], [], []
    for ln in lines[1:]:
        c = [s.strip().strip('"') for s in ln.split(",")]
        dates.append(c[i_d])
        etf.append(float(c[i_etf]))
        gross.append(float(c[i_gross]))
        adj.append(float(c[i_adj]))
    return {"dates": dates, "etf": etf, "gross": gross, "adj": adj, "n": len(dates)}


def _pct(vals: List[float], q: float) -> float:
    s = sorted(vals)
    pos = q * (len(s) - 1)
    lo = int(math.floor(pos))
    hi = min(len(s) - 1, lo + 1)
    return s[lo] + (pos - lo) * (s[hi] - s[lo])


def analyze_tracking(label: str, C: Dict[str, Any], slices: List[Tuple[str, str, str]]) -> None:
    print(f"\n=== {label} ===")
    dates = C["dates"]
    for slbl, d0, d1 in slices:
        s_i = next((i for i, d in enumerate(dates) if d >= d0), None)
        e_i = max((i for i, d in enumerate(dates) if d <= d1), default=None)
        if s_i is None or e_i is None or e_i - s_i < 20:
            continue
        r_etf, r_adj, r_grs = [], [], []
        for i in range(s_i + 1, e_i + 1):
            r_etf.append(C["etf"][i] / C["etf"][i - 1] - 1.0)
            r_adj.append(C["adj"][i] / C["adj"][i - 1] - 1.0)
            r_grs.append(C["gross"][i] / C["gross"][i - 1] - 1.0)
        n = len(r_etf)
        yrs = n / TRADING_DAYS_PER_YEAR
        cagr_etf = math.pow(C["etf"][e_i] / C["etf"][s_i], 1.0 / yrs) - 1.0
        cagr_adj = math.pow(C["adj"][e_i] / C["adj"][s_i], 1.0 / yrs) - 1.0
        cagr_grs = math.pow(C["gross"][e_i] / C["gross"][s_i], 1.0 / yrs) - 1.0

        m_e, m_a = sum(r_etf) / n, sum(r_adj) / n
        cov = sum((r_etf[k] - m_e) * (r_adj[k] - m_a) for k in range(n))
        sd_e = math.sqrt(sum((u - m_e) ** 2 for u in r_etf))
        sd_a = math.sqrt(sum((u - m_a) ** 2 for u in r_adj))
        corr = cov / (sd_e * sd_a) if sd_e * sd_a > 0 else 0.0
        rmse_bps = math.sqrt(sum((r_etf[k] - r_adj[k]) ** 2 for k in range(n)) / n) * 1e4
        te_ann = math.sqrt(sum((r_etf[k] - r_adj[k]) ** 2 for k in range(n)) / (n - 1)) * SQRT_252 * 100.0
        print(
            f"  {slbl:<22} ({dates[s_i]}~{dates[e_i]}, {yrs:4.1f}y) | "
            f"Real {cagr_etf*100:6.2f}% vs Sim_Adj {cagr_adj*100:6.2f}% (Δ {(cagr_etf-cagr_adj)*100:+5.2f}pp) | "
            f"Sim_Gross {cagr_grs*100:6.2f}% | r={corr:.5f} | RMSE {rmse_bps:4.1f}bp | TE {te_ann:4.2f}%/yr"
        )


def main() -> None:
    t0 = time.time()
    qld_cmp = load_compare_csv("data/compare_NDX2L_vs_QLD.csv")
    tqqq_cmp = load_compare_csv("data/compare_NDX3L_vs_TQQQ.csv")

    print("=== 1. REAL ETF vs SYNTHETIC SIM PARITY (Total Return QLD/TQQQ vs Price-Only NDX Sim) ===")
    analyze_tracking(
        "QLD (2x) vs NDX2L_Adj",
        qld_cmp,
        [
            ("Full Overlap", "2006-06-22", "2026-04-24"),
            ("ZIRP Era", "2009-01-02", "2021-12-31"),
            ("High-Rate Era", "2022-01-03", "2026-04-24"),
            ("2008 GFC", "2007-10-31", "2009-03-31"),
            ("2020 COVID", "2020-02-19", "2020-04-30"),
            ("2022 Bear", "2021-11-19", "2022-12-30"),
        ],
    )
    analyze_tracking(
        "TQQQ (3x) vs NDX3L_Adj",
        tqqq_cmp,
        [
            ("Full Overlap", "2010-02-12", "2026-04-24"),
            ("ZIRP Era", "2010-02-12", "2021-12-31"),
            ("High-Rate Era", "2022-01-03", "2026-04-24"),
            ("2020 COVID", "2020-02-19", "2020-04-30"),
            ("2022 Bear", "2021-11-19", "2022-12-30"),
        ],
    )

    # ── 2. Strategy Replay: Synthetic NDX2L_Adj vs Real QLD (2006-06-22 ~ 2026-04-24) ──
    ndx = load_leveraged_csv("data/ndx_leveraged.csv")
    sigs = compute_signals(ndx["r1"], ndx["rf_a"])

    qld_ret_map: Dict[str, float] = {}
    for i in range(1, qld_cmp["n"]):
        qld_ret_map[qld_cmp["dates"][i]] = qld_cmp["etf"][i] / qld_cmp["etf"][i - 1] - 1.0

    dates = ndx["dates"]
    s_i = next(i for i, d in enumerate(dates) if d >= "2006-06-23")
    e_i = max(i for i, d in enumerate(dates) if d <= "2026-04-24") + 1

    ndx_real_qld = {
        "dates": ndx["dates"],
        "r1": ndx["r1"],
        "r2": [qld_ret_map.get(dates[i], ndx["r2"][i]) for i in range(ndx["n"])],
        "rf_a": ndx["rf_a"],
        "rf_d": ndx["rf_d"],
        "n": ndx["n"],
    }

    arms = [
        ("s2a_rk_dual",  "S2a Rate-Kelly Dual-HV",    1.0,    False),
        ("s2b_rk_kf",    "S2b Rate-Kelly KF (1.0x)",  1.0,    False),
        ("s2b_rk_kf_sb", "S2b-β Rate-Kelly KF 同β",   1.0990, False),
        ("s2m_mm_kf",    "S2m Moreira-Muir KF (1.0x)",1.0,    False),
        ("s4_rate_lo",   "S4 Rate-Lo Dual-HV",        1.0,    False),
        ("s3a_lo_20_12", "S3a Lo 20%/1.2x Dual",      1.0,    False),
        ("bh1",          "1x Buy & Hold",             1.0,    True),
    ]

    print(f"\n=== 2. STRATEGY REPLAY ON {dates[s_i]} ~ {dates[e_i-1]}: SYNTHETIC NDX2L_Adj vs REAL QLD (5bp / 20bp) ===")
    for ak, albl, sc, is_st in arms:
        base_sk = "s2b_rk_kf" if ak == "s2b_rk_kf_sb" else ak
        tgts = build_targets(sigs, base_sk, vol_scale=sc)
        syn5 = simulate_range(ndx, tgts, s_i, e_i, cost_bps=5.0, is_static=is_st)
        syn20 = simulate_range(ndx, tgts, s_i, e_i, cost_bps=20.0, is_static=is_st)
        real5 = simulate_range(ndx_real_qld, tgts, s_i, e_i, cost_bps=5.0, is_static=is_st)
        real20 = simulate_range(ndx_real_qld, tgts, s_i, e_i, cost_bps=20.0, is_static=is_st)
        print(
            f"  {albl:<26} | Syn 5bp {syn5['cagr']*100:5.2f}%/Sh{syn5['sharpe']:.3f}/MDD{syn5['mdd']*100:5.1f}% (20bp {syn20['cagr']*100:5.2f}%) | "
            f"RealQLD 5bp {real5['cagr']*100:5.2f}%/Sh{real5['sharpe']:.3f}/MDD{real5['mdd']*100:5.1f}% (20bp {real20['cagr']*100:5.2f}%)"
        )

    # ── 3. Paired MC & Matched In-Path on 2006-2026 Overlap Slice ──────────
    sub_start = s_i - WARMUP_DAYS
    sub_ndx = {k: v[sub_start:e_i] if isinstance(v, list) else (e_i - sub_start) for k, v in ndx.items()}
    sub_real = {k: v[sub_start:e_i] if isinstance(v, list) else (e_i - sub_start) for k, v in ndx_real_qld.items()}
    sub_sigs = compute_signals(sub_ndx["r1"], sub_ndx["rf_a"])

    sims, in_sims, seed = 1000, 200, 42
    paths = _gen_paths(sub_ndx["n"], WARMUP_DAYS, sims, 20, 126, seed)
    warm_prefixes = _gen_paths(sub_ndx["n"], WARMUP_DAYS, in_sims, 1, 126, seed + 10000)
    inpath_paths = [warm_prefixes[s][:WARMUP_DAYS] + paths[s] for s in range(in_sims)]

    print(f"\n=== 3. PAIRED MC ({sims}p) & IN-PATH ({in_sims}p) ON 2006-2026 OVERLAP: REAL QLD vs SYNTHETIC ===")
    for eng_lbl, D_use in [("Synthetic NDX2L_Adj", sub_ndx), ("Real QLD", sub_real)]:
        mc_tasks, in_tasks = [], []
        for bps in (5.0, 20.0):
            for ak, _, sc, is_st in arms[:3]:
                base_sk = "s2b_rk_kf" if ak == "s2b_rk_kf_sb" else ak
                mc_tasks.append({"key": ak, "targets": build_targets(sub_sigs, base_sk, vol_scale=sc), "is_static": is_st, "cost_bps": bps})
                in_tasks.append({"key": ak, "strat": base_sk, "vol_scale": sc, "cost_bps": bps})
        with mp.Pool(min(mp.cpu_count() or 2, len(mc_tasks)), initializer=_init_worker, initargs=({"D": D_use, "paths": paths},)) as pool:
            mc_out = pool.map(_mc_stitched_worker, mc_tasks)
        with mp.Pool(min(mp.cpu_count() or 2, len(in_tasks)), initializer=_init_worker, initargs=({"D": D_use, "paths": inpath_paths},)) as pool:
            in_out = pool.map(_mc_inpath_worker, in_tasks)
        mc_map = {(m["key"], m["cost_bps"]): m for m in mc_out}
        in_map = {(m["key"], m["cost_bps"]): m for m in in_out}

        print(f"\n--- {eng_lbl} ---")
        for mode_lbl, mp_map, n_p in [(f"Stitched {sims}p", mc_map, sims), (f"In-Path  {in_sims}p", in_map, in_sims)]:
            for ak, albl, _, _ in arms[:3]:
                parts = []
                for bps in (5.0, 20.0):
                    c0 = mp_map[("s2a_rk_dual", bps)]
                    m = mp_map[(ak, bps)]
                    c50 = _pct(m["cagr"], 0.50) * 100
                    m95 = _pct(m["mdd"], 0.05) * 100
                    if ak == "s2a_rk_dual":
                        parts.append(f"{int(bps)}bp C50 {c50:4.1f}% M95 {m95:5.1f}%")
                    else:
                        wc = sum(1 for i in range(n_p) if m["cagr"][i] > c0["cagr"][i]) / n_p * 100.0
                        ws = sum(1 for i in range(n_p) if m["sh"][i] > c0["sh"][i]) / n_p * 100.0
                        wm = sum(1 for i in range(n_p) if m["mdd"][i] > c0["mdd"][i]) / n_p * 100.0
                        parts.append(f"{int(bps)}bp C/S/M: {wc:4.1f}/{ws:4.1f}/{wm:4.1f}% (C50 {c50:4.1f}% M95 {m95:5.1f}%)")
                print(f"  [{mode_lbl}] {albl:<26} | " + " | ".join(parts))

    print(f"\n[Done] P2 Real QLD/TQQQ Parity completed in {time.time() - t0:.2f}s")


if __name__ == "__main__":
    main()
