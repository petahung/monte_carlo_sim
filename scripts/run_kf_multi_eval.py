#!/usr/bin/env python3
"""
run_kf_multi_eval.py — Track B `KF-Multi` Ablation Evaluation (HV10 / VXN / IRX)
==============================================================================
Pre-registered per `STRATEGY_BENCHMARK_SPEC.md` (§1 invariants, §2 gates) and
`reports/LESSONS_LEARNED.md` §3.5 Track B. Research-only: this script never
touches `index.html`, `gas/BetaMonitor.gs` or `ARCHITECTURE_SPEC.md`.

Models (all sized by Rate-Kelly: mu=16%, k=0.50, s=0.75%, L_max=1.6x, delta=0.15x)
  Baselines
    * 1D KF raw        — live `KF-Smooth↑` (HV10 only, 1.0x, ex-ante)   [formal benchmark]
    * Dual-HV          — max(HV21, HV125)
    * VXN-EMA5-Hybrid  — max(EMA5(VXN), Dual-HV); causal fallback to Dual-HV when VXN(t-1) missing
  2x1 ablation (no VXN)   z = [ln(HV10) - BIAS_10, r_f],  state [x, r],  H = I_2
    * KF-2D A          — pure state filter (sigma_hat, r_hat)
    * KF-2D B          — A + ^IRX upward shock (+50 bps / 21d) coupled into Q_x (x5)
  3x1 main experiment     z = [ln(HV10) - BIAS_10, ln(VXN), r_f],  state [x, b (log VRP), r]
    * KF-3D A          — pure 3D filter
    * KF-3D B          — 3D + ^IRX upward shock coupled into Q_x
    * Missing VXN (< first VXN close): row 2 of H is dropped dynamically -> [HV10, IRX] update.

Causality: the signal for trading day t only uses closes <= t-1 (HV windows end at
t-1; VXN(t-1); IRX(t-1)). Verified at runtime by a perturbation test.
No ex-post scalars: raw strategies use multiplier 1.0. Same-Beta multipliers are
solved per window ONLY as evaluation diagnostics.

Filter constants are inherited verbatim from the pre-registered Step-1 script
`scripts/run_kf_multi_verify.js` (no re-tuning in this evaluation).

Pure Python standard library (repo convention, no numpy/pandas).

Usage:
    python3 scripts/run_kf_multi_eval.py                  # full run, writes report
    python3 scripts/run_kf_multi_eval.py --mc-paths 200 --inpath-paths 50   # quick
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
import sys
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DATA = os.path.join(ROOT, "data")
NAN = float("nan")
SQRT252 = math.sqrt(252.0)

# ── Rate-Kelly sizing (frozen, STRATEGY_BENCHMARK_SPEC §1.3) ────────────────
MU, KELLY_K, SPREAD, L_MAX, DELTA = 0.16, 0.50, 0.0075, 1.60, 0.15
COST_BASE_BPS, COST_STRESS_BPS = 5.0, 20.0

# ── 1D KF-Smooth↑ (live spec, LESSONS §1.1 footnote) ───────────────────────
BIAS_10 = -0.05760323520651889   # E[ln s_10 - ln sigma] (chi^2 log-std moment, n=10)
R_10 = 0.06218127575867008       # Exact Var[ln s_10 - ln sigma] = 0.25 * trigamma(4.5)
PHI, Q_BASE, Q_MULT = 0.98, 0.0005, 25.0
X_BAR = math.log(0.22)
SIG_MIN, SIG_MAX = 0.04, 2.50

# ── Multi-observation constants (inherited from run_kf_multi_verify.js) ────
PHI_B, B_BAR = 0.995, 0.12       # log-VRP state: slow AR(1) around ln(VXN/sigma) ~ 0.12
Q_B = 0.00005                    # VRP process noise
Q_R = 0.000002                   # T-bill random-walk process noise (annual decimal^2)
R_VXN = 0.015                    # ln(VXN) observation noise
R_RF = 0.000001                  # ^IRX observation noise
R0 = 0.04                        # initial r state (prior; washed out in warm-up)
RATE_SHOCK_BPS, RATE_SHOCK_LB, RATE_QX_MULT = 50.0, 21, 5.0

# ── Evaluation windows / protocol ──────────────────────────────────────────
WIN_3D_START = "2001-01-23"      # first VXN close; first VXN-informed signal is next day
WIN_FULL_START = "1986-09-25"
MC_YEARS, MC_BLOCK, MC_SEED = 20, 126, 20261222
INPATH_WARMUP = 252

CRISES = [
    ("1987", "1987 黑色星期一", "1987-08-25", "1987-12-31"),
    ("2000", "2000–2002 網路泡沫", "2000-03-27", "2002-10-09"),
    ("2008", "2008 金融海嘯", "2007-10-31", "2009-03-09"),
    ("2015", "2015 人民幣閃崩（雙底）", "2015-07-20", "2016-02-09"),
    ("2020", "2020 疫情熔斷", "2020-02-19", "2020-06-30"),
    ("2022", "2022 升息熊市", "2021-11-19", "2022-12-28"),
    ("2024", "2024 日圓套利平倉 V 轉", "2024-07-10", "2024-09-30"),
]

BENCH = "1D KF raw"
CTRL = "Dual-HV"
CANDIDATES = ["KF-2D A", "KF-2D B", "KF-3D A", "KF-3D B"]
STRATS = ["Dual-HV", "VXN-EMA5-Hybrid", "1D KF raw"] + CANDIDATES

# Operational pass criteria for STRATEGY_BENCHMARK_SPEC §2 (declared before the run)
GATE_TURNOVER_MAX = 2.50          # < 250 %/yr
GATE_MC_SH_WIN_MIN = 55.0         # paired MC Sharpe win-rate vs 1D KF raw (LESSONS §4 re-eval cond.)


# ═════════════════════════════════════════════════════════════════════════════
# 1. Data (Phase 0)
# ═════════════════════════════════════════════════════════════════════════════
def load_data(rf_source: str) -> Dict[str, Any]:
    with open(os.path.join(DATA, "ndx_leveraged.csv"), newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    with open(os.path.join(DATA, "irx_history.csv"), newline="", encoding="utf-8") as f:
        irx_rows = [(r["Date"].strip(), float(r["IRX_Annual_Pct"]) / 100.0) for r in csv.DictReader(f)
                    if r.get("IRX_Annual_Pct") not in (None, "", "nan")]
    with open(os.path.join(DATA, "vxn_history.csv"), newline="", encoding="utf-8") as f:
        vxn_map = {}
        for r in csv.DictReader(f):
            try:
                v = float(r["VXN_Close"]) / 100.0
            except (TypeError, ValueError):
                continue
            if v > 0.02:
                vxn_map[r["Date"].strip()] = v

    # Deduplicate (keep last occurrence) & sort
    by_date: Dict[str, Dict[str, str]] = {}
    for r in rows:
        by_date[r["Date"].strip()] = r
    dates = sorted(by_date)
    n_dupes = len(rows) - len(dates)
    irx_rows.sort()
    irx_dates = [d for d, _ in irx_rows]
    if len(set(irx_dates)) != len(irx_dates):
        dd: Dict[str, float] = {}
        for d, v in irx_rows:
            dd[d] = v
        irx_rows = sorted(dd.items())

    r_arr, rf_csv, irx_arr, vxn_arr = [], [], [], []
    j, last_irx, n_irx_carry, last_rf = 0, NAN, 0, 0.04
    for d in dates:
        row = by_date[d]
        r_arr.append(float(row["NDX_DailyReturn"]) / 100.0)
        try:
            last_rf = float(row["RF_Annual_Pct"]) / 100.0
        except (TypeError, ValueError):
            pass
        rf_csv.append(last_rf)
        # ^IRX: exact match or carry forward the most recent prior close (<= d), never future
        exact = False
        while j < len(irx_rows) and irx_rows[j][0] <= d:
            last_irx = irx_rows[j][1]
            exact = irx_rows[j][0] == d
            j += 1
        if not exact:
            n_irx_carry += 1
        irx_arr.append(last_irx)
        vxn_arr.append(vxn_map.get(d, NAN))

    rf_mkt = irx_arr if rf_source == "irx" else rf_csv
    first_vxn = min(vxn_map) if vxn_map else None
    vxn_gaps = sum(1 for d, v in zip(dates, vxn_arr) if first_vxn and d >= first_vxn and not math.isfinite(v))
    return {
        "dates": dates, "r": r_arr, "irx": irx_arr, "vxn": vxn_arr, "rf_mkt": rf_mkt,
        "rf_source": rf_source,
        "phase0": {
            "ndx_rows": len(rows), "ndx_dupes_removed": n_dupes, "first": dates[0], "last": dates[-1],
            "irx_carry_forward_days": n_irx_carry, "first_vxn": first_vxn,
            "vxn_gaps_after_first": vxn_gaps, "nan_returns": sum(1 for x in r_arr if not math.isfinite(x)),
        },
    }


# ═════════════════════════════════════════════════════════════════════════════
# 2. Causal estimators
# ═════════════════════════════════════════════════════════════════════════════
def _inv(S: List[List[float]]) -> List[List[float]]:
    m = len(S)
    if m == 1:
        return [[1.0 / S[0][0]]]
    if m == 2:
        a, b, c, d = S[0][0], S[0][1], S[1][0], S[1][1]
        det = a * d - b * c
        return [[d / det, -b / det], [-c / det, a / det]]
    (a, b, c), (d, e, f), (g, h, i) = S
    A, B, C = e * i - f * h, -(d * i - f * g), d * h - e * g
    D, E, F = -(b * i - c * h), a * i - c * g, -(a * h - b * g)
    G, H, I = b * f - c * e, -(a * f - c * d), a * e - b * d
    det = a * A + b * B + c * C
    return [[A / det, D / det, G / det], [B / det, E / det, H / det], [C / det, F / det, I / det]]


class MultiKF:
    """Joint linear-Gaussian KF over [x, (b), r] with dynamic observation rows.

    x = ln(sigma) (AR(1) to X_BAR), b = ln(VXN/sigma) VRP state (AR(1) to B_BAR, 3D only),
    r = T-bill rate (random walk). Observation rows:
      HV row  : ln(HV10) - BIAS_10 = x + e,              Var R_10
      VXN row : ln(VXN)            = x + b + e,          Var R_VXN   (3D only, dropped if missing)
      IRX row : IRX                = r + e,              Var R_RF
    Upward-only crisis trigger (HV innovation, or VXN innovation in 3D) > 2 sqrt(S) => Q_x *= 25.
    Variant B: IRX(t-1) - IRX(t-22) > +50 bps => Q_x = Q_BASE * 5 (crisis trigger still overrides).
    """

    __slots__ = ("use_vxn", "rate_couple", "n", "s", "P", "f", "mean", "sig", "rf", "ir")

    def __init__(self, use_vxn: bool, rate_couple: bool) -> None:
        self.use_vxn, self.rate_couple = use_vxn, rate_couple
        if use_vxn:
            self.n, self.s, self.f, self.mean = 3, [X_BAR, B_BAR, R0], [PHI, PHI_B, 1.0], [X_BAR, B_BAR, None]
            self.P = [[0.05, 0.0, 0.0], [0.0, 0.02, 0.0], [0.0, 0.0, 1e-4]]
        else:
            self.n, self.s, self.f, self.mean = 2, [X_BAR, R0], [PHI, 1.0], [X_BAR, None]
            self.P = [[0.05, 0.0], [0.0, 1e-4]]
        self.ir = self.n - 1
        self.sig = math.exp(X_BAR + 0.025)
        self.rf = R0

    def step(self, hv10: float, vxn_prev: float, rf_prev: float, shock: bool) -> None:
        n, s, P, f, mean = self.n, self.s, self.P, self.f, self.mean
        sp = [s[i] if mean[i] is None else mean[i] + f[i] * (s[i] - mean[i]) for i in range(n)]
        FPF = [[f[i] * f[j] * P[i][j] for j in range(n)] for i in range(n)]
        qx = Q_BASE * (RATE_QX_MULT if (self.rate_couple and shock) else 1.0)
        qd = [qx, Q_B, Q_R] if n == 3 else [qx, Q_R]

        has_v = self.use_vxn and math.isfinite(vxn_prev) and vxn_prev > 0.02
        has_r = math.isfinite(rf_prev)
        z_hv = math.log(hv10) - BIAS_10
        H: List[List[float]] = []
        z: List[float] = []
        Rd: List[float] = []
        e0 = [0.0] * n; e0[0] = 1.0
        H.append(e0); z.append(z_hv); Rd.append(R_10)
        if has_v:
            hv = [1.0, 1.0, 0.0]
            H.append(hv); z.append(math.log(vxn_prev)); Rd.append(R_VXN)
        if has_r:
            er = [0.0] * n; er[self.ir] = 1.0
            H.append(er); z.append(rf_prev); Rd.append(R_RF)
        m = len(H)
        innov = [z[k] - sum(H[k][i] * sp[i] for i in range(n)) for k in range(m)]

        def build(qx_: float):
            Pp = [row[:] for row in FPF]
            Pp[0][0] += qx_
            for i in range(1, n):
                Pp[i][i] += qd[i]
            PHt = [[sum(Pp[i][l] * H[k][l] for l in range(n)) for k in range(m)] for i in range(n)]
            S = [[sum(H[a][i] * PHt[i][b] for i in range(n)) + (Rd[a] if a == b else 0.0)
                  for b in range(m)] for a in range(m)]
            return Pp, PHt, S

        Pp, PHt, S = build(qx)
        crisis = innov[0] > 2.0 * math.sqrt(S[0][0]) or (has_v and innov[1] > 2.0 * math.sqrt(S[1][1]))
        if crisis:
            Pp, PHt, S = build(Q_BASE * Q_MULT)
        Si = _inv(S)
        K = [[sum(PHt[i][l] * Si[l][k] for l in range(m)) for k in range(m)] for i in range(n)]
        self.s = [sp[i] + sum(K[i][k] * innov[k] for k in range(m)) for i in range(n)]
        # True Joseph form: P = (I - K H) Pp (I - K H)^T + K R K^T ; symmetrised
        IKH = [[(1.0 if i == j else 0.0) - sum(K[i][k] * H[k][j] for k in range(m))
                for j in range(n)] for i in range(n)]
        IKHP = [[sum(IKH[i][l] * Pp[l][j] for l in range(n)) for j in range(n)] for i in range(n)]
        Pn = [[sum(IKHP[i][l] * IKH[j][l] for l in range(n)) +
               sum(K[i][k] * Rd[k] * K[j][k] for k in range(m))
               for j in range(n)] for i in range(n)]
        self.P = [[0.5 * (Pn[i][j] + Pn[j][i]) for j in range(n)] for i in range(n)]
        self.sig = min(SIG_MAX, max(SIG_MIN, math.exp(self.s[0] + 0.5 * max(0.0, self.P[0][0]))))
        self.rf = max(0.0, self.s[self.ir])


def compute_signals(r: Sequence[float], vxn: Sequence[float], irx: Sequence[float]) -> Dict[str, Any]:
    """Return per-day sigma (and r_hat for KF-Multi) where index t uses data <= t-1 only."""
    N = len(r)
    out = {k: [0.0] * N for k in STRATS}
    rf_hat = {k: [0.0] * N for k in CANDIDATES}
    vrp3a = [NAN] * N
    shock_flag = [False] * N
    hv10_lag = [NAN] * N
    kfs = {
        "KF-2D A": MultiKF(False, False), "KF-2D B": MultiKF(False, True),
        "KF-3D A": MultiKF(True, False), "KF-3D B": MultiKF(True, True),
    }
    s10 = q10 = s21 = q21 = s125 = q125 = 0.0
    hv21 = hv125 = 0.20
    kx, kp = X_BAR, 0.05
    kf1 = math.exp(kx + 0.5 * kp)
    ema = NAN
    a5 = 2.0 / 6.0
    for i in range(N):
        # rolling sums currently hold returns [i-W, i-1]
        if i >= 21:
            mm = s21 / 21.0
            hv21 = math.sqrt(max(0.0, (q21 - 21.0 * mm * mm) / 20.0)) * SQRT252
        if i >= 125:
            mm = s125 / 125.0
            hv125 = math.sqrt(max(0.0, (q125 - 125.0 * mm * mm) / 124.0)) * SQRT252
        dual = max(hv21, hv125, SIG_MIN)
        vprev = vxn[i - 1] if i >= 1 else NAN
        if math.isfinite(vprev):
            ema = a5 * vprev + (1.0 - a5) * ema if math.isfinite(ema) else vprev
        else:
            ema = NAN  # reset: never carry a stale EMA across a VXN gap
        if i >= 10:
            mm = s10 / 10.0
            hv10 = max(0.02, math.sqrt(max(0.0, (q10 - 10.0 * mm * mm) / 9.0)) * SQRT252)
            z = math.log(hv10) - BIAS_10
            xp = X_BAR + PHI * (kx - X_BAR)
            pp = PHI * PHI * kp + Q_BASE
            e = z - xp
            S = pp + R_10
            if e > 2.0 * math.sqrt(S):
                pp = PHI * PHI * kp + Q_BASE * Q_MULT
                S = pp + R_10
            K = pp / S
            kx, kp = xp + K * e, (1.0 - K) * pp
            kf1 = min(SIG_MAX, max(SIG_MIN, math.exp(kx + 0.5 * kp)))
            rf_prev = irx[i - 1]
            shock = i > RATE_SHOCK_LB and (irx[i - 1] - irx[i - 1 - RATE_SHOCK_LB]) * 1e4 > RATE_SHOCK_BPS
            shock_flag[i] = shock
            hv10_lag[i] = hv10
            for kf in kfs.values():
                kf.step(hv10, vprev, rf_prev, shock)
        out["Dual-HV"][i] = dual
        out["VXN-EMA5-Hybrid"][i] = max(ema, dual) if math.isfinite(ema) else dual
        out["1D KF raw"][i] = kf1
        for k, kf in kfs.items():
            out[k][i] = kf.sig
            rf_hat[k][i] = kf.rf if i >= 10 else (irx[i - 1] if i >= 1 else NAN)
        vrp3a[i] = math.exp(kfs["KF-3D A"].s[1])
        x = r[i]
        s10 += x; q10 += x * x; s21 += x; q21 += x * x; s125 += x; q125 += x * x
        if i >= 10:
            o = r[i - 10]; s10 -= o; q10 -= o * o
        if i >= 21:
            o = r[i - 21]; s21 -= o; q21 -= o * o
        if i >= 125:
            o = r[i - 125]; s125 -= o; q125 -= o * o
    return {"sig": out, "rf_hat": rf_hat, "vrp3a": vrp3a, "shock": shock_flag, "hv10": hv10_lag}


def kf_series(hv10_lag: Sequence[float], vxn: Sequence[float], irx: Sequence[float],
              use_vxn: bool, shock: Sequence[bool]) -> Tuple[List[float], List[float]]:
    """Re-run one Variant-B filter with an arbitrary (e.g. placebo) shock indicator."""
    N = len(hv10_lag)
    kf = MultiKF(use_vxn, True)
    sig, rf = [0.0] * N, [0.0] * N
    for i in range(N):
        if i >= 10:
            kf.step(hv10_lag[i], vxn[i - 1], irx[i - 1], shock[i])
        sig[i] = kf.sig
        rf[i] = kf.rf if i >= 10 else (irx[i - 1] if i >= 1 else NAN)
    return sig, rf


# ═════════════════════════════════════════════════════════════════════════════
# 3. Evaluation primitives
# ═════════════════════════════════════════════════════════════════════════════
def vol_quality(r: Sequence[float], sig: Sequence[float], s: int, e: int) -> Dict[str, float]:
    sq = sj = sv = 0.0
    cq = cj = 0
    for i in range(s, e):
        sv += sig[i]
        if i > s:
            sj += abs(sig[i] - sig[i - 1]); cj += 1
        if i + 21 <= e:  # forward RV is an ex-post evaluation target only
            a = b = 0.0
            for t in range(i, i + 21):
                a += r[t]; b += r[t] * r[t]
            m = a / 21.0
            rv2 = max(1e-6, (b - 21.0 * m * m) / 20.0 * 252.0)
            fv2 = max(1e-6, sig[i] * sig[i])
            q = rv2 / fv2
            sq += q - math.log(q) - 1.0; cq += 1
    return {"avg_vol": sv / (e - s), "jump_bps": sj / max(1, cj) * 1e4, "qlike": sq / max(1, cq)}


def kelly_target(sig: float, rf: float, mult: float) -> float:
    v = (sig * mult) ** 2
    wc = max(0.0, KELLY_K * (MU - rf) / v)
    wl = max(0.0, KELLY_K * (MU - rf - SPREAD) / v)
    w = wc if wc <= 1.0 else (wl if wl > 1.0 else 1.0)
    return max(0.0, min(L_MAX, w))


def backtest(r: Sequence[float], rf_mkt: Sequence[float], sig: Optional[Sequence[float]],
             rf_sig: Optional[Sequence[float]], s: int, e: int, cost_bps: float,
             mult: float = 1.0, record: bool = False) -> Dict[str, Any]:
    """Rebalance at the open of day i using the (<= i-1) signal, then earn day-i return."""
    cost = cost_bps / 1e4
    eq = peak = 1.0
    mdd = 0.0
    w = 1.0
    sw = sto = sx = sxx = 0.0
    trades = 0
    days = e - s
    rets = [0.0] * days
    betas = [0.0] * days if record else None
    eqs = [0.0] * days if record else None
    for k, i in enumerate(range(s, e)):
        rfm = rf_mkt[i - 1]
        tc = 0.0
        if sig is not None:
            tgt = kelly_target(sig[i], rf_sig[i] if rf_sig is not None else rfm, mult)
            d = abs(tgt - w)
            if d >= DELTA:
                tc = d * cost
                sto += d; trades += 1; w = tgt
        fin = (w - 1.0) * (rfm + SPREAD) / 252.0 if w > 1.0 else -(1.0 - w) * rfm / 252.0
        pr = w * r[i] - fin
        net = (1.0 - tc) * (1.0 + pr) - 1.0
        rets[k] = net
        eq *= 1.0 + net
        if eq > peak:
            peak = eq
        dd = eq / peak - 1.0
        if dd < mdd:
            mdd = dd
        ex = net - rfm / 252.0
        sx += ex; sxx += ex * ex; sw += w
        if record:
            betas[k] = w; eqs[k] = eq
    yrs = days / 252.0
    cagr = eq ** (1.0 / yrs) - 1.0
    mx = sx / days
    sd = math.sqrt(max(1e-18, sxx / days - mx * mx))
    res = {"cagr": cagr, "sharpe": mx / sd * SQRT252, "mdd": mdd, "calmar": cagr / abs(mdd) if mdd < 0 else NAN,
           "avg_beta": sw / days, "trades_yr": trades / yrs, "turnover": sto / yrs, "rets": rets}
    if record:
        res["betas"], res["eqs"] = betas, eqs
    return res


def solve_same_beta(r, rf_mkt, sig, rf_sig, s, e, target_beta) -> float:
    """EVALUATION-ONLY ex-post sigma multiplier matching the benchmark's average Beta."""
    lo, hi = 0.50, 2.00
    for _ in range(30):
        mid = 0.5 * (lo + hi)
        if backtest(r, rf_mkt, sig, rf_sig, s, e, COST_BASE_BPS, mid)["avg_beta"] > target_beta:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def crisis_stats(dates: Sequence[str], s: int, res: Dict[str, Any], sd: str, ed: str) -> Optional[Dict[str, Any]]:
    betas, eqs = res["betas"], res["eqs"]
    ds = dates[s:s + len(eqs)]
    si = next((k for k, d in enumerate(ds) if d >= sd), None)
    ei = max((k for k, d in enumerate(ds) if d <= ed), default=None)
    if si is None or ei is None or ei <= si:
        return None
    base = eqs[si - 1] if si > 0 else 1.0
    peak, mdd, d75 = base, 0.0, None
    for k in range(si, ei + 1):
        v = eqs[k]
        peak = max(peak, v)
        mdd = min(mdd, v / peak - 1.0)
        if d75 is None and betas[k] <= 0.75 + 1e-12:
            d75 = k - si
    return {"ret": eqs[ei] / base - 1.0, "mdd": mdd, "d75": d75, "b0": betas[si]}


# ═════════════════════════════════════════════════════════════════════════════
# 4. Paired Monte Carlo (Stationary Block Bootstrap) — return resampling
# ═════════════════════════════════════════════════════════════════════════════
_G: Dict[str, Any] = {}


def _path_idx(rng: random.Random, M: int, T: int, L: int) -> List[int]:
    p = 1.0 / L
    cur = rng.randrange(M)
    idx = [0] * T
    for t in range(T):
        if t > 0:
            cur = rng.randrange(M) if rng.random() < p else (cur + 1) % M
        idx[t] = cur
    return idx


def _mc_init(payload):
    _G.update(payload)


def _mc_one(p: int) -> Dict[str, Tuple[float, float, float]]:
    rng = random.Random(MC_SEED * 1000 + p)
    rets, rfd = _G["rets"], _G["rfd"]
    T = _G["T"]
    idx = _path_idx(rng, len(rfd), T, MC_BLOCK)
    out = {}
    for k, arr in rets.items():
        eq = pk = 1.0
        mdd = sx = sxx = 0.0
        for j in idx:
            x = arr[j]
            eq *= 1.0 + x
            if eq > pk:
                pk = eq
            dd = eq / pk - 1.0
            if dd < mdd:
                mdd = dd
            ex = x - rfd[j]
            sx += ex; sxx += ex * ex
        m = sx / T
        sd = math.sqrt(max(1e-18, sxx / T - m * m))
        out[k] = (eq ** (252.0 / T) - 1.0, m / sd * SQRT252, mdd)
    return out


def run_mc(rets: Dict[str, List[float]], rfd: List[float], n_paths: int, workers: int):
    T = 252 * MC_YEARS
    payload = {"rets": rets, "rfd": rfd, "T": T}
    if workers > 1:
        with mp.Pool(workers, initializer=_mc_init, initargs=(payload,)) as pool:
            res = pool.map(_mc_one, range(n_paths), chunksize=max(1, n_paths // (workers * 8)))
    else:
        _mc_init(payload)
        res = [_mc_one(p) for p in range(n_paths)]
    return {k: [x[k] for x in res] for k in rets}


# ── In-path audit: recompute every filter inside each resampled path ──────
def _inpath_one(p: int) -> Dict[str, Tuple[float, float, float]]:
    rng = random.Random(MC_SEED * 7919 + p)
    r, vxn, irx, rfm = _G["r"], _G["vxn"], _G["irx"], _G["rfm"]
    T, W = _G["T"], INPATH_WARMUP
    idx = _path_idx(rng, len(r), T + W, MC_BLOCK)
    pr = [r[j] for j in idx]; pv = [vxn[j] for j in idx]; pi = [irx[j] for j in idx]; pf = [rfm[j] for j in idx]
    sigs = compute_signals(pr, pv, pi)
    out = {}
    for k in STRATS:
        rs = sigs["rf_hat"].get(k)
        if rs is None:
            rs = [pi[i - 1] if i >= 1 else pi[0] for i in range(len(pi))] if _G["rf_source"] == "irx" else \
                 [pf[i - 1] if i >= 1 else pf[0] for i in range(len(pf))]
        b = backtest(pr, pf, sigs["sig"][k], rs, W, W + T, COST_BASE_BPS)
        out[k] = (b["cagr"], b["sharpe"], b["mdd"])
    return out


def run_inpath(D, s: int, e: int, n_paths: int, workers: int):
    if n_paths <= 0:
        return None
    T = 252 * MC_YEARS
    # pool of joint daily tuples (r_t, VXN_t, IRX_t, rf_t) from the window
    payload = {"r": D["r"][s:e], "vxn": D["vxn"][s:e], "irx": D["irx"][s:e], "rfm": D["rf_mkt"][s:e],
               "T": T, "rf_source": D["rf_source"]}
    if workers > 1:
        with mp.Pool(workers, initializer=_mc_init, initargs=(payload,)) as pool:
            res = pool.map(_inpath_one, range(n_paths), chunksize=1)
    else:
        _mc_init(payload)
        res = [_inpath_one(p) for p in range(n_paths)]
    return {k: [x[k] for x in res] for k in STRATS}


def pctl(a: Sequence[float], q: float) -> float:
    s = sorted(a)
    return s[min(len(s) - 1, int(len(s) * q))]


def win(a, b, j: int) -> float:
    return 100.0 * sum(1 for x, y in zip(a, b) if x[j] > y[j]) / len(a)


# ═════════════════════════════════════════════════════════════════════════════
# 5. Causality self-test (perturbation: altering day T data must not move signals <= T)
# ═════════════════════════════════════════════════════════════════════════════
def causality_test(D, base: Dict[str, Any], n_checks: int = 6) -> Dict[str, Any]:
    N = len(D["r"])
    rng = random.Random(7)
    Ts = sorted(rng.sample(range(300, N - 5), n_checks))
    max_dev = 0.0
    for T in Ts:
        r = list(D["r"]); v = list(D["vxn"]); ir = list(D["irx"])
        r[T] = -0.25; ir[T] = ir[T] + 0.05
        v[T] = 1.50 if math.isfinite(v[T]) else NAN
        sig = compute_signals(r, v, ir)
        for k in STRATS:
            for i in range(T + 1):
                max_dev = max(max_dev, abs(sig["sig"][k][i] - base["sig"][k][i]))
        for k in CANDIDATES:
            for i in range(T + 1):
                max_dev = max(max_dev, abs(sig["rf_hat"][k][i] - base["rf_hat"][k][i]))
        moved = abs(sig["sig"]["1D KF raw"][T + 1] - base["sig"]["1D KF raw"][T + 1]) > 0
    return {"dates": [D["dates"][t] for t in Ts], "max_dev_upto_T": max_dev, "t_plus_1_responds": moved,
            "pass": max_dev == 0.0}


# ═════════════════════════════════════════════════════════════════════════════
# 6. Window evaluation
# ═════════════════════════════════════════════════════════════════════════════
def eval_window(D, base, start_date: str, args) -> Dict[str, Any]:
    dates, r, rfm = D["dates"], D["r"], D["rf_mkt"]
    # first trading day whose signal can use a close >= start_date (t-1 rule)
    s = next(i for i, d in enumerate(dates) if d >= start_date)
    if start_date == WIN_3D_START:
        s += 1  # VXN close of 2001-01-23 first enters the 2001-01-24 signal
    e = len(dates)
    sig, rfh = base["sig"], base["rf_hat"]
    rf_lag = [rfm[i - 1] if i >= 1 else NAN for i in range(e)]
    irx_lag = [D["irx"][i - 1] if i >= 1 else NAN for i in range(e)]
    base_rf = irx_lag if D["rf_source"] == "irx" else rf_lag

    def rf_in(k):
        return rfh.get(k, base_rf)

    W: Dict[str, Any] = {"start": dates[s], "end": dates[e - 1], "s": s, "e": e,
                         "years": (e - s) / 252.0}
    W["vol"] = {k: vol_quality(r, sig[k], s, e) for k in STRATS}

    raw5, raw20 = {}, {}
    bh = backtest(r, rfm, None, None, s, e, COST_BASE_BPS)
    for k in STRATS:
        raw5[k] = backtest(r, rfm, sig[k], rf_in(k), s, e, COST_BASE_BPS, record=True)
        raw20[k] = backtest(r, rfm, sig[k], rf_in(k), s, e, COST_STRESS_BPS)
    W["bh"], W["raw5"], W["raw20"] = bh, raw5, raw20

    tgt = raw5[BENCH]["avg_beta"]
    sb5, sb20, mult = {}, {}, {}
    for k in STRATS:
        if k == BENCH:
            continue
        m = solve_same_beta(r, rfm, sig[k], rf_in(k), s, e, tgt)
        mult[k] = m
        sb5[k] = backtest(r, rfm, sig[k], rf_in(k), s, e, COST_BASE_BPS, m)
        sb20[k] = backtest(r, rfm, sig[k], rf_in(k), s, e, COST_STRESS_BPS, m)
    W["sb_target"], W["sb_mult"], W["sb5"], W["sb20"] = tgt, mult, sb5, sb20

    # Paired MC on realized 5 bps & 20 bps net returns (raw + Same-Beta diagnostics)
    t0 = time.time()
    rets5 = {"B&H": bh["rets"]}
    rets20 = {"B&H": bh["rets"]}
    for k in STRATS:
        rets5[k] = raw5[k]["rets"]
        rets20[k] = raw20[k]["rets"]
    for k in CANDIDATES:
        rets5[k + " 同β"] = sb5[k]["rets"]
        rets20[k + " 同β"] = sb20[k]["rets"]
    rfd = [rfm[i - 1] / 252.0 for i in range(s, e)]
    W["mc"] = run_mc(rets5, rfd, args.mc_paths, args.workers)
    W["mc20"] = run_mc(rets20, rfd, args.mc_paths, args.workers)
    W["mc_secs"] = time.time() - t0
    t0 = time.time()
    W["inpath"] = run_inpath(D, s, e, args.inpath_paths, args.workers)
    W["inpath_secs"] = time.time() - t0

    # seam diagnostic at VXN switch-on (3D)
    k0 = next(i for i, d in enumerate(dates) if d > WIN_3D_START)
    W["seam"] = {k: (sig[k][k0] - sig[k][k0 - 1]) * 1e4 for k in STRATS}
    W["seam_date"] = dates[k0]
    W["shock_days"] = sum(1 for i in range(s, e) if base["shock"][i])
    return W


# ═════════════════════════════════════════════════════════════════════════════
# 6b. IRX-timing placebo (does Variant B's gain depend on *when* IRX shocks occur?)
# ═════════════════════════════════════════════════════════════════════════════
def _placebo_one(off: int) -> Dict[str, Tuple[float, float]]:
    g = _G
    sh, N = g["shock"], len(g["shock"])
    lo = RATE_SHOCK_LB + 1
    span = N - lo
    shifted = [False] * N
    for i in range(lo, N):
        shifted[i] = sh[lo + ((i - lo + off) % span)]
    out = {}
    for name, use_vxn in (("KF-2D B", False), ("KF-3D B", True)):
        sig, rf = kf_series(g["hv10"], g["vxn"], g["irx"], use_vxn, shifted)
        out[name] = tuple(backtest(g["r"], g["rfm"], sig, rf, s, g["e"], COST_BASE_BPS)["sharpe"]
                          for s in (g["s1"], g["s2"]))
    return out


def run_placebo(D, base, W1, W2, n: int, workers: int) -> Optional[Dict[str, Any]]:
    if n <= 0:
        return None
    N = len(D["r"])
    rng = random.Random(MC_SEED + 99)
    offs = [rng.randrange(252, N - 252) for _ in range(n)]
    payload = {"shock": base["shock"], "hv10": base["hv10"], "vxn": D["vxn"], "irx": D["irx"],
               "r": D["r"], "rfm": D["rf_mkt"], "s1": W1["s"], "s2": W2["s"], "e": W1["e"]}
    if workers > 1:
        with mp.Pool(workers, initializer=_mc_init, initargs=(payload,)) as pool:
            res = pool.map(_placebo_one, offs, chunksize=1)
    else:
        _mc_init(payload)
        res = [_placebo_one(o) for o in offs]
    out = {}
    for name, a_name in (("KF-2D B", "KF-2D A"), ("KF-3D B", "KF-3D A")):
        row = {}
        for j, W in enumerate((W1, W2)):
            actual = W["raw5"][name]["sharpe"] - W["raw5"][a_name]["sharpe"]
            plac = [x[name][j] - W["raw5"][a_name]["sharpe"] for x in res]
            row[j] = {"actual": actual, "p50": pctl(plac, 0.5), "p95": pctl(plac, 0.95),
                      "p": (1 + sum(1 for v in plac if v >= actual)) / (1 + len(plac))}
        out[name] = row
    return {"n": n, "res": out}


# ═════════════════════════════════════════════════════════════════════════════
# 6c. Phase 3 — cross-market zero-tuning OOS (VXN-free variants only)
# ═════════════════════════════════════════════════════════════════════════════
MARKETS = [
    ("S&P 500 TR", "sp500tr_leveraged.csv"), ("VT", "vt_leveraged.csv"),
    ("TAIEX TR", "ir0001_tw_leveraged.csv"), ("0050.TW", "0050_tw_leveraged.csv"),
    ("Nikkei 225", "n225_leveraged.csv"), ("Hang Seng", "hsi_leveraged.csv"),
    ("SSE Composite", "000001_ss_leveraged.csv"), ("DAX TR", "gdaxi_leveraged.csv"),
    ("FTSE 100", "ftse_leveraged.csv"), ("CAC 40", "fchi_leveraged.csv"),
]
P3_OOS_SKIP, P3_PATHS, P3_YEARS = 1512, 500, 10
P3_MODELS = ["1D KF raw", "KF-2D A", "KF-2D B"]


def _p3_market(item: Tuple[str, str]) -> Dict[str, Any]:
    name, fn = item
    with open(os.path.join(DATA, fn), encoding="utf-8-sig") as f:
        lines = [ln for ln in f if ln.strip() and not ln.lstrip().startswith("#")]
    rows = {}
    for row in csv.DictReader(lines):
        try:
            rows[row["Date"].strip()] = (float(row["NDX_DailyReturn"]) / 100.0, float(row["RF_Annual_Pct"]) / 100.0)
        except (KeyError, ValueError, TypeError):
            continue
    ds = sorted(rows)
    r = [rows[d][0] for d in ds]
    rf = [rows[d][1] for d in ds]  # US ^IRX via rf_loader (USD financing convention of the repo)
    sigs = compute_signals(r, [NAN] * len(r), rf)
    s, e = P3_OOS_SKIP, len(r)
    rets5, rets20, hist = {}, {}, {}
    for k in P3_MODELS:
        rs = sigs["rf_hat"].get(k)
        if rs is None:
            rs = [rf[i - 1] if i >= 1 else NAN for i in range(e)]
        b5 = backtest(r, rf, sigs["sig"][k], rs, s, e, COST_BASE_BPS)
        b20 = backtest(r, rf, sigs["sig"][k], rs, s, e, COST_STRESS_BPS)
        rets5[k], rets20[k] = b5["rets"], b20["rets"]
        hist[k] = {m: b5[m] for m in ("cagr", "sharpe", "mdd", "turnover")}
    rfd = [rf[i - 1] / 252.0 for i in range(s, e)]
    T = 252 * P3_YEARS
    rng = random.Random(MC_SEED + sum(ord(c) for c in name))
    w5 = {k: [0, 0, 0] for k in ("KF-2D A", "KF-2D B")}
    w20 = {k: [0, 0, 0] for k in ("KF-2D A", "KF-2D B")}
    for _ in range(P3_PATHS):
        idx = _path_idx(rng, len(rfd), T, MC_BLOCK)
        for rset, wmap in ((rets5, w5), (rets20, w20)):
            stat = {}
            for k in P3_MODELS:
                arr = rset[k]
                eq = pk = 1.0
                mdd = sx = sxx = 0.0
                for j in idx:
                    x = arr[j]
                    eq *= 1.0 + x
                    if eq > pk:
                        pk = eq
                    dd = eq / pk - 1.0
                    if dd < mdd:
                        mdd = dd
                    ex = x - rfd[j]
                    sx += ex; sxx += ex * ex
                m = sx / T
                stat[k] = (eq, m / math.sqrt(max(1e-18, sxx / T - m * m)), mdd)
            for k in wmap:
                for q in range(3):
                    wmap[k][q] += stat[k][q] > stat["1D KF raw"][q]
    return {"name": name, "start": ds[s], "end": ds[-1], "years": (e - s) / 252.0, "hist": hist,
            "win_vs_1d": {k: 100.0 * w5[k][1] / P3_PATHS for k in w5},
            "win5": {k: [100.0 * v / P3_PATHS for v in w5[k]] for k in w5},
            "win20": {k: [100.0 * v / P3_PATHS for v in w20[k]] for k in w20}}


def run_phase3(workers: int) -> List[Dict[str, Any]]:
    if workers > 1:
        with mp.Pool(workers) as pool:
            return pool.map(_p3_market, MARKETS, chunksize=1)
    return [_p3_market(m) for m in MARKETS]


# ═════════════════════════════════════════════════════════════════════════════
# 7. Report
# ═════════════════════════════════════════════════════════════════════════════
def P(x: float, d: int = 2) -> str:
    return f"{x * 100:.{d}f}%"


def S(x: float, d: int = 3) -> str:
    return f"{x:.{d}f}"


def gates(W1, W2, P3=None) -> Dict[str, Dict[str, Any]]:
    g = {}
    for c in CANDIDATES:
        row: Dict[str, Any] = {}
        q_ok = all(W["vol"][c]["qlike"] <= W["vol"][BENCH]["qlike"] for W in (W1, W2))
        row["p1"] = q_ok
        checks = []
        for W in (W1, W2):
            checks.append(W["sb5"][c]["sharpe"] > W["raw5"][BENCH]["sharpe"])
            checks.append(W["raw20"][c]["sharpe"] > W["raw20"][BENCH]["sharpe"])
            checks.append(W["raw5"][c]["turnover"] < GATE_TURNOVER_MAX)
            mc = W["mc"]
            checks.append(win(mc[c], mc[BENCH], 1) > GATE_MC_SH_WIN_MIN)
        row["p2_detail"] = checks
        row["p2"] = all(checks)
        if "3D" in c:
            row["p3"], row["p3_ok"] = "N/A（需 VXN；10 國無對應隱含波動 → 退化為 2D）", False
        elif P3:
            n_win = sum(1 for m in P3 if m["win_vs_1d"][c] > 50.0)
            row["p3_ok"] = n_win >= 6
            row["p3"] = f"{'✅' if row['p3_ok'] else '❌'} {n_win}/10"
        else:
            row["p3"], row["p3_ok"] = "未執行", False
        row["p4"] = "不適用（本任務禁止修改正式環境）"
        g[c] = row
    return g


def placebo_section(PL) -> str:
    if not PL:
        return ""
    L = ["## 3b. IRX-Timing Placebo (Variant B vs A)", "",
         f"Variant B's `^IRX` shock indicator is circularly shifted by `{PL['n']}` random offsets (≥ 1y), preserving the number and clustering "
         "of shock days but destroying their alignment with actual rate hikes. If coupling is genuinely informative, the real ΔSharpe(B − A) "
         "should sit in the upper tail of the placebo distribution (raw `5 bps`).", "",
         "| Model | Window | Actual ΔSharpe (B − A) | Placebo P50 / P95 | One-sided p |", "| :--- | :---: | :---: | :---: | :---: |"]
    for name, row in PL["res"].items():
        for j, lab in ((0, "2001–"), (1, "1986–")):
            x = row[j]
            L.append(f"| {name} | {lab} | {x['actual']:+.4f} | {x['p50']:+.4f} / {x['p95']:+.4f} | {x['p']:.3f} |")
    L.append("")
    return "\n".join(L)


def phase3_section(P3) -> str:
    if not P3:
        return ""
    def fmt3(a_):
        return f"{a_[0]:.1f}/{a_[1]:.1f}/{a_[2]:.1f}%"
    L = ["## 3c. Phase 3 — Cross-Market Zero-Tuning OOS (VXN-free variants)", "",
         f"Protocol mirrors [`LESSONS_LEARNED.md` §3.4](./LESSONS_LEARNED.md#34-deferred-follow-up-items-completed--phase-34-2026-12-19): "
         f"same frozen parameters (μ=16%, k=0.50, no `×1.113`), strictly OOS after first `{P3_OOS_SKIP}` days, `5 bps` & `20 bps` stress, "
         f"`{P3_PATHS}` paired `{P3_YEARS}y` paths (`L={MC_BLOCK}d`). `r_f`/IRX observation = file `RF_Annual_Pct` (US `^IRX`, USD financing convention). "
         "*(註：`0050.TW` / `TAIEX TR` 未額外模擬台灣 ETF 賣出證交稅 `0.1%` 與延遲執行 `t-2` 滑價，與既有 `run_cross_market_check.py` 口徑一致。)* "
         "Pass: candidate beats `1D KF raw` on paired MC Sharpe (> 50%) in ≥ 6/10 markets.", "",
         "| Market | OOS span | 1D KF raw CAGR / Sh / MDD | KF-2D A Sh (5bp C/S/M · 20bp C/S/M 勝率) | KF-2D B CAGR / Sh / MDD | KF-2D B MC 勝率 vs 1D (5bp C/S/M · 20bp C/S/M) |",
         "| :--- | :---: | :---: | :---: | :---: | :---: |"]
    for m in P3:
        h = m["hist"]
        b, a_, bb = h["1D KF raw"], h["KF-2D A"], h["KF-2D B"]
        L.append(f"| {m['name']} | `{m['start']}~` ({m['years']:.1f}y) | {P(b['cagr'], 1)} / {b['sharpe']:.3f} / {P(b['mdd'], 1)} | "
                 f"{a_['sharpe']:.3f} ({fmt3(m['win5']['KF-2D A'])} · {fmt3(m['win20']['KF-2D A'])}) | "
                 f"{P(bb['cagr'], 1)} / {bb['sharpe']:.3f} / {P(bb['mdd'], 1)} | "
                 f"{fmt3(m['win5']['KF-2D B'])} · {fmt3(m['win20']['KF-2D B'])} |")
    nb = sum(1 for m in P3 if m["win_vs_1d"]["KF-2D B"] > 50)
    na = sum(1 for m in P3 if m["win_vs_1d"]["KF-2D A"] > 50)
    nb20 = sum(1 for m in P3 if m["win20"]["KF-2D B"][1] > 50)
    na20 = sum(1 for m in P3 if m["win20"]["KF-2D A"][1] > 50)
    L += ["", f"Markets won vs `1D KF raw` (Sharpe): **KF-2D B `{nb}/10` (5bp) / `{nb20}/10` (20bp)**, KF-2D A `{na}/10` (5bp) / `{na20}/10` (20bp).", ""]
    return "\n".join(L)


def build_report(D, W1, W2, causal, args, elapsed) -> str:
    L: List[str] = []
    a = L.append
    names_all = STRATS
    a("# Track B — `KF-Multi` Ablation Report (HV10 / VXN / IRX)")
    a("")
    a(f"> Generated by [`scripts/run_kf_multi_eval.py`](../scripts/run_kf_multi_eval.py) on {dt.date.today().isoformat()} "
      f"(data through `{D['dates'][-1]}`, runtime {elapsed / 60:.1f} min).")
    a("> Protocol: [`STRATEGY_BENCHMARK_SPEC.md` §1–§2](../STRATEGY_BENCHMARK_SPEC.md#1-core-backtest-invariants-non-negotiable) · "
      "pre-registration: [`LESSONS_LEARNED.md` §3.5 Track B](./LESSONS_LEARNED.md#35-pre-registered-research-backlog-2026-12-22--2026-12-23).")
    a(f"> Sizing: `Rate-Kelly` μ=16%, k=0.50, s=0.75%, L_max=1.6×, δ=0.15× · cost `5 bps` (stress `20 bps`) one-way · "
      f"market r_f / financing = `{'^IRX (data/irx_history.csv, t-1, carry-forward)' if D['rf_source'] == 'irx' else 'RF_Annual_Pct (ndx_leveraged.csv)'}` · "
      f"MC: Stationary Block Bootstrap `L={MC_BLOCK}d`, `{args.mc_paths}` paired paths × `{MC_YEARS}y` (+ `{args.inpath_paths}`-path in-path filter-recompute audit).")
    a("> **Benchmark** = ex-ante `1D KF raw` (`KF-Smooth↑`, 1.0×, no `×1.113`, exact `R_10=0.06218128`). Same-Beta multipliers below are ex-post, evaluation-only diagnostics.")
    a("")
    a("## 0. Phase 0 — Data & Causality Integrity")
    a("")
    p0 = D["phase0"]
    a(f"- NDX rows `{p0['ndx_rows']}` (`{p0['first']} ~ {p0['last']}`), duplicates removed `{p0['ndx_dupes_removed']}`, NaN returns `{p0['nan_returns']}`.")
    a(f"- `^IRX` aligned by strict carry-forward of the latest close `<= t` on `{p0['irx_carry_forward_days']}` bond-holiday dates; signals consume `IRX(t-1)`.")
    a(f"- `^VXN` first close `{p0['first_vxn']}`, gaps after first close `{p0['vxn_gaps_after_first']}`; before it, KF-3D drops the VXN row of `H` "
      f"(→ `[HV10, IRX]`) and `VXN-EMA5-Hybrid` falls back to `Dual-HV`. First VXN-informed signal: `{W1['seam_date']}`.")
    a(f"- **Perturbation look-ahead test** ({len(causal['dates'])} random dates; day-T return/VXN/IRX overwritten): max |Δsignal| on days `≤ T` = "
      f"`{causal['max_dev_upto_T']:.3g}` → **{'PASS' if causal['pass'] else 'FAIL'}** (day T+1 responds: `{causal['t_plus_1_responds']}`).")
    eq2d = max(abs(a_ - b_) for a_, b_ in zip(D['_sig']['KF-2D A'], D['_sig']['1D KF raw']))
    eq3d = max(abs(D['_sig']['KF-3D A'][i] - D['_sig']['1D KF raw'][i]) for i in range(W1['s'] - 1))
    a(f"- Structural identity checks: max |σ̂(KF-2D A) − σ̂(1D KF)| = `{eq2d:.2e}` (full sample; `F,Q,H,R` block-diagonal ⇒ IRX row cannot move σ̂); "
      f"max |σ̂(KF-3D A) − σ̂(1D KF)| before VXN = `{eq3d:.2e}` (degraded 3D ≡ 2D ≡ 1D in σ̂).")
    a(f"- VXN switch-on seam ({W1['seam_date']}): Δσ̂ KF-3D A `{W1['seam']['KF-3D A']:+.0f} bps`, KF-3D B `{W1['seam']['KF-3D B']:+.0f} bps` "
      f"(vs 1D KF `{W1['seam']['1D KF raw']:+.0f} bps`).")
    a(f"- IRX upward-shock days (`ΔIRX_21d > +{RATE_SHOCK_BPS:.0f} bps`, Variant B active): `{W2['shock_days']}` of `{W2['e'] - W2['s']}` days in 1986–, `{W1['shock_days']}` in 2001–.")
    a("")

    for tag, W in (("A", W1), ("B", W2)):
        title = "2001-01-23 ~ 最新（完整 3D 視窗）" if tag == "A" else "1986-09-25 ~ 最新（完整 40 年視窗，含 pre-2001 降級）"
        a(f"## {'1' if tag == 'A' else '2'}. Window {tag}: {title}")
        a("")
        a(f"Evaluated `{W['start']} ~ {W['end']}` ({W['years']:.1f}y).")
        a("")
        a("### Phase 1 — Forecast quality (strictly t-1)")
        a("")
        a("| Estimator | Avg σ̂ | Daily Jump (bps) | Fwd-21d QLIKE (↓) |")
        a("| :--- | :---: | :---: | :---: |")
        for k in names_all:
            v = W["vol"][k]
            nm = f"**{k}** *(benchmark)*" if k == BENCH else k
            a(f"| {nm} | {P(v['avg_vol'])} | {v['jump_bps']:.1f} | {v['qlike']:.4f} |")
        a("")
        a("*(Note: `Dual-HV = max(HV21, HV125)` is an upward-biased conservative envelope that stays elevated ~6 months after spikes, "
          "not an unbiased volatility forecast; QLIKE scores unbiased variance-forecast accuracy.)*")
        a("")
        a("### Phase 2 — Raw performance (`5 bps`), `20 bps` stress, Same-Beta diagnostic")
        a("")
        a("| Strategy | CAGR | Sharpe | Calmar | MDD | Avg β | Trades/yr | Turnover | CAGR @20bp (Δ) | Sharpe @20bp (Δ) |")
        a("| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |")
        bh = W["bh"]
        a(f"| 100% NDX B&H | {P(bh['cagr'])} | {S(bh['sharpe'])} | {S(bh['calmar'])} | {P(bh['mdd'], 1)} | 1.00× | 0.0 | 0% | — | — |")
        for k in names_all:
            x, y = W["raw5"][k], W["raw20"][k]
            nm = f"**{k}** *(benchmark)*" if k == BENCH else k
            a(f"| {nm} | {P(x['cagr'])} | {S(x['sharpe'])} | {S(x['calmar'])} | {P(x['mdd'], 1)} | {x['avg_beta']:.2f}× | "
              f"{x['trades_yr']:.1f} | {x['turnover'] * 100:.0f}% | {P(y['cagr'])} ({(y['cagr'] - x['cagr']) * 100:+.2f}pp) | "
              f"{S(y['sharpe'])} ({y['sharpe'] - x['sharpe']:+.3f}) |")
        a("")
        a(f"*Same-Beta diagnostic (ex-post σ̂ multiplier aligning Avg β to `1D KF raw` = `{W['sb_target']:.3f}×`; evaluation-only, never production):*")
        a("")
        a("| Strategy (同β) | ×mult | CAGR | Sharpe | Calmar | MDD | Turnover | CAGR @20bp | Sharpe @20bp | ΔSharpe vs bench (5bp / 20bp) |")
        a("| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |")
        b5, b20 = W["raw5"][BENCH], W["raw20"][BENCH]
        for k in names_all:
            if k == BENCH:
                continue
            x, y = W["sb5"][k], W["sb20"][k]
            a(f"| {k} 同β | ×{W['sb_mult'][k]:.3f} | {P(x['cagr'])} | {S(x['sharpe'])} | {S(x['calmar'])} | {P(x['mdd'], 1)} | "
              f"{x['turnover'] * 100:.0f}% | {P(y['cagr'])} | {S(y['sharpe'])} | {x['sharpe'] - b5['sharpe']:+.3f} / {y['sharpe'] - b20['sharpe']:+.3f} |")
        a("")
        a(f"### Paired Monte Carlo (`{args.mc_paths}` × `{MC_YEARS}y`, `L={MC_BLOCK}d`, `5 bps` & `20 bps`, realized-return resampling)")
        a("")
        a("| Strategy | CAGR P5 / P50 / P95 | Sharpe P50 | MDD P50 / P95 (worst 5%) | vs `1D KF raw` (5bp · 20bp): C/S/M 勝率 | vs `Dual-HV` (5bp · 20bp): C/S/M 勝率 |")
        a("| :--- | :---: | :---: | :---: | :---: | :---: |")
        mc = W["mc"]
        mc20 = W["mc20"]
        for k in ["B&H"] + names_all + [c + " 同β" for c in CANDIDATES]:
            st = mc[k]
            st20 = mc20[k]
            cg = [x[0] for x in st]; sh = [x[1] for x in st]; md = [x[2] for x in st]
            vb = "—" if k == BENCH else (
                f"{win(st, mc[BENCH], 0):.1f}/{win(st, mc[BENCH], 1):.1f}/{win(st, mc[BENCH], 2):.1f}% · "
                f"{win(st20, mc20[BENCH], 0):.1f}/{win(st20, mc20[BENCH], 1):.1f}/{win(st20, mc20[BENCH], 2):.1f}%"
            )
            vd = "—" if k == CTRL else (
                f"{win(st, mc[CTRL], 0):.1f}/{win(st, mc[CTRL], 1):.1f}/{win(st, mc[CTRL], 2):.1f}% · "
                f"{win(st20, mc20[CTRL], 0):.1f}/{win(st20, mc20[CTRL], 1):.1f}/{win(st20, mc20[CTRL], 2):.1f}%"
            )
            a(f"| {k} | {P(pctl(cg, .05), 1)} / {P(pctl(cg, .5), 1)} / {P(pctl(cg, .95), 1)} | {pctl(sh, .5):.3f} | "
              f"{P(pctl(md, .5), 1)} / {P(pctl(md, .05), 1)} | {vb} | {vd} |")
        a("")
        a("*Ablation pairs (paired MC win-rate, row beats column; CAGR / Sharpe / 淺MDD):*")
        a("")
        a("| Pair | Raw (5 bps · 20 bps) | Same-Beta (5 bps · 20 bps) |")
        a("| :--- | :---: | :---: |")
        for x_, y_ in (("KF-3D A", "KF-2D A"), ("KF-3D B", "KF-2D B"), ("KF-2D B", "KF-2D A"), ("KF-3D B", "KF-3D A")):
            rw = (f"{win(mc[x_], mc[y_], 0):.1f}/{win(mc[x_], mc[y_], 1):.1f}/{win(mc[x_], mc[y_], 2):.1f}% · "
                  f"{win(mc20[x_], mc20[y_], 0):.1f}/{win(mc20[x_], mc20[y_], 1):.1f}/{win(mc20[x_], mc20[y_], 2):.1f}%")
            sbx, sby = mc[x_ + ' 同β'], mc[y_ + ' 同β']
            sbx20, sby20 = mc20[x_ + ' 同β'], mc20[y_ + ' 同β']
            sw = (f"{win(sbx, sby, 0):.1f}/{win(sbx, sby, 1):.1f}/{win(sbx, sby, 2):.1f}% · "
                  f"{win(sbx20, sby20, 0):.1f}/{win(sbx20, sby20, 1):.1f}/{win(sbx20, sby20, 2):.1f}%")
            a(f"| {x_} vs {y_} | {rw} | {sw} |")
        a("")
        ip = W["inpath"]
        if ip:
            a(f"*In-path audit (`{len(ip[BENCH])}` paths; every filter, HV window, VXN-EMA and `^IRX` shock flag recomputed inside each "
              f"bootstrapped path from joint `(r, VXN, IRX)` daily tuples, `{INPATH_WARMUP}d` warm-up; stitch-boundary jumps are seen by the filters):*")
            a("")
            a("| Strategy | Sharpe P50 | CAGR P50 | MDD P50 | vs `1D KF raw` C/S/M 勝率 | vs `Dual-HV` C/S/M 勝率 |")
            a("| :--- | :---: | :---: | :---: | :---: | :---: |")
            for k in names_all:
                st = ip[k]
                vb = "—" if k == BENCH else f"{win(st, ip[BENCH], 0):.1f}% / {win(st, ip[BENCH], 1):.1f}% / {win(st, ip[BENCH], 2):.1f}%"
                vd = "—" if k == CTRL else f"{win(st, ip[CTRL], 0):.1f}% / {win(st, ip[CTRL], 1):.1f}% / {win(st, ip[CTRL], 2):.1f}%"
                a(f"| {k} | {pctl([x[1] for x in st], .5):.3f} | {P(pctl([x[0] for x in st], .5), 1)} | {P(pctl([x[2] for x in st], .5), 1)} | "
                  f"{vb} | {vd} |")
            a("")

    # Crisis table (continuous 1986– simulation)
    a("## 3. Crisis Micro-Table (continuous `1986–` raw `5 bps` simulation)")
    a("")
    a("Cell = period return / period MDD / trading days from event start until held β ≤ 0.75× (`0` = already ≤0.75× at start; `never` = not reached).")
    a("")
    hdr = "| Strategy | " + " | ".join(f"{c[1]}<br>`{c[2]}~{c[3]}`" for c in CRISES) + " |"
    a(hdr)
    a("| :--- | " + " | ".join(":---:" for _ in CRISES) + " |")
    s2 = W2["s"]
    bhres = backtest(D["r"], D["rf_mkt"], None, None, s2, W2["e"], COST_BASE_BPS, record=True)
    cells = []
    for c in CRISES:
        cs = crisis_stats(D["dates"], s2, bhres, c[2], c[3])
        cells.append(f"{P(cs['ret'], 1)} / {P(cs['mdd'], 1)}" if cs else "—")
    a("| 100% NDX B&H | " + " | ".join(cells) + " |")
    W2["crisis"] = {}
    for k in names_all:
        cells = []
        W2["crisis"][k] = {}
        for c in CRISES:
            cs = crisis_stats(D["dates"], s2, W2["raw5"][k], c[2], c[3])
            W2["crisis"][k][c[0]] = cs
            if cs is None:
                cells.append("—")
            else:
                d = "never" if cs["d75"] is None else f"{cs['d75']}d"
                cells.append(f"{P(cs['ret'], 1)} / {P(cs['mdd'], 1)} / {d}")
        nm = f"**{k}**" if k == BENCH else k
        a(f"| {nm} | " + " | ".join(cells) + " |")
    a("")
    return "\n".join(L)


def conclusions(D, W1, W2, G) -> str:
    L: List[str] = []
    a = L.append

    def d(W, x, y, key, src="raw5"):
        return W[src][x][key] - W[src][y][key]

    a("## 4. Gate Scorecard (`STRATEGY_BENCHMARK_SPEC.md` §2)")
    a("")
    a(f"Operational criteria fixed before the run: **Phase 1** QLIKE ≤ `1D KF raw` in both windows · **Phase 2** in *both* windows: "
      f"Same-Beta Sharpe > benchmark raw Sharpe, `20 bps` Sharpe > benchmark `20 bps` Sharpe, turnover < `{GATE_TURNOVER_MAX * 100:.0f}%`/yr, "
      f"paired MC Sharpe win-rate vs `1D KF raw` > `{GATE_MC_SH_WIN_MIN:.0f}%` (LESSONS §4 re-evaluation condition) · **Phase 3** ≥ 6/10 markets · **Phase 4** parity.")
    a("")
    a("| Candidate | Phase 0 | Phase 1 (QLIKE) | Phase 2 (同β Sh / 20bp Sh / TO / MC勝率) — 2001– ; 1986– | Phase 3 | Phase 4 | Verdict |")
    a("| :--- | :---: | :---: | :--- | :---: | :---: | :---: |")
    for c in CANDIDATES:
        g = G[c]
        ck = ["✅" if x else "❌" for x in g["p2_detail"]]
        p2 = f"{''.join(ck[:4])} ; {''.join(ck[4:])}"
        if g["p1"] and g["p2"] and g.get("p3_ok"):
            verdict = "Phase 0–3 ✅ / Phase 4 pending → **not promoted**"
        else:
            failed = [p for p, ok in (("P1", g["p1"]), ("P2", g["p2"]), ("P3", g.get("p3_ok"))) if not ok]
            verdict = f"**Rejected** ({', '.join(failed)})"
        a(f"| {c} | ✅ | {'✅' if g['p1'] else '❌'} | {p2} | {g['p3']} | {g['p4']} | {verdict} |")
    a("")
    return "\n".join(L)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mc-paths", type=int, default=1000)
    ap.add_argument("--inpath-paths", type=int, default=300)
    ap.add_argument("--placebo", type=int, default=200, help="IRX-timing placebo shifts (0 = skip)")
    ap.add_argument("--no-phase3", dest="phase3", action="store_false", help="skip cross-market Phase 3")
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 1)))
    ap.add_argument("--rf-source", choices=["irx", "ndx_csv"], default="irx",
                    help="market r_f for financing/cash/Sharpe & baseline Kelly input (KF always observes ^IRX)")
    ap.add_argument("--out", default=os.path.join(ROOT, "reports", "kf_multi_ablation_report.md"))
    ap.add_argument("--json", default=None, help="optional path for machine-readable summary")
    args = ap.parse_args()

    t0 = time.time()
    D = load_data(args.rf_source)
    print(f"[data] {D['phase0']}", flush=True)
    base = compute_signals(D["r"], D["vxn"], D["irx"])
    D["_sig"] = base["sig"]
    print(f"[signals] done {time.time() - t0:.1f}s", flush=True)
    causal = causality_test(D, base)
    print(f"[causality] {causal}", flush=True)
    W1 = eval_window(D, base, WIN_3D_START, args)
    print(f"[window 2001] done (mc {W1['mc_secs']:.0f}s, inpath {W1['inpath_secs']:.0f}s)", flush=True)
    W2 = eval_window(D, base, WIN_FULL_START, args)
    print(f"[window 1986] done (mc {W2['mc_secs']:.0f}s, inpath {W2['inpath_secs']:.0f}s)", flush=True)
    t1 = time.time()
    PL = run_placebo(D, base, W1, W2, args.placebo, args.workers)
    print(f"[placebo] done {time.time() - t1:.0f}s", flush=True)
    t1 = time.time()
    P3 = run_phase3(args.workers) if args.phase3 else None
    print(f"[phase3] done {time.time() - t1:.0f}s", flush=True)
    G = gates(W1, W2, P3)
    body = build_report(D, W1, W2, causal, args, time.time() - t0)
    body += "\n" + placebo_section(PL) + "\n" + phase3_section(P3) + "\n" + conclusions(D, W1, W2, G)

    # Keep any hand-written narrative section (between markers) across re-runs
    marker = "<!-- NARRATIVE:BEGIN -->"
    narrative = ""
    if os.path.exists(args.out):
        old = open(args.out, encoding="utf-8").read()
        if marker in old:
            narrative = old[old.index(marker):]
    if not narrative:
        narrative = marker + "\n\n## 5. Conclusions\n\n_(to be written after review of the tables above)_\n\n<!-- NARRATIVE:END -->\n"
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(body + "\n" + narrative)
    print(f"[report] wrote {args.out}", flush=True)

    summary = {}
    for tag, W in (("2001", W1), ("1986", W2)):
        mc = W["mc"]
        summary[tag] = {
            "start": W["start"], "end": W["end"],
            "vol": W["vol"],
            "raw5": {k: {m: v for m, v in W["raw5"][k].items() if m not in ("rets", "betas", "eqs")} for k in STRATS},
            "raw20": {k: {m: v for m, v in W["raw20"][k].items() if m != "rets"} for k in STRATS},
            "sb5": {k: {m: v for m, v in W["sb5"][k].items() if m != "rets"} for k in W["sb5"]},
            "sb20": {k: {m: v for m, v in W["sb20"][k].items() if m != "rets"} for k in W["sb20"]},
            "sb_mult": W["sb_mult"], "sb_target": W["sb_target"],
            "mc_win_vs_bench": {k: [win(mc[k], mc[BENCH], j) for j in range(3)] for k in mc},
            "mc_win_vs_dual": {k: [win(mc[k], mc[CTRL], j) for j in range(3)] for k in mc},
            "mc_pairs": {f"{x} vs {y}": [win(mc[x], mc[y], j) for j in range(3)]
                         for x, y in (("KF-3D A", "KF-2D A"), ("KF-3D B", "KF-2D B"), ("KF-2D B", "KF-2D A"), ("KF-3D B", "KF-3D A"),
                                      ("KF-3D A 同β", "KF-2D A 同β"), ("KF-3D B 同β", "KF-2D B 同β"),
                                      ("KF-2D B 同β", "KF-2D A 同β"), ("KF-3D B 同β", "KF-3D A 同β"))},
            "inpath_win_vs_bench": {k: win(W["inpath"][k], W["inpath"][BENCH], 1) for k in STRATS} if W["inpath"] else None,
        }
    summary["crisis"] = W2.get("crisis")
    summary["gates"] = {c: {k: v for k, v in g.items()} for c, g in G.items()}
    summary["causality"] = causal
    summary["placebo"] = PL
    summary["phase3"] = P3
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=1, default=str)
        print(f"[json] wrote {args.json}", flush=True)
    print(f"[done] {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
