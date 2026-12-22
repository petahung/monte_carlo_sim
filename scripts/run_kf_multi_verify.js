#!/usr/bin/env node
/**
 * Track B — Pre-Registered 3D State-Space Kalman Filter (`KF-Multi`: HV10 + VXN + IRX)
 * Step 1 Verification Suite (per STRATEGY_BENCHMARK_SPEC.md & LESSONS_LEARNED.md §3.5)
 *
 * Strictly causal (day t uses <= t-1 closing data). Zero ex-post constants in raw strategies.
 * Same-Beta matching is computed ONLY as an evaluation diagnostic.
 */

const fs = require("fs");
const path = require("path");

// ── 1. Load & Align Data (NDX + IRX + VXN) ───────────────────────────────
function loadData() {
  const ndxPath = path.join(__dirname, "..", "data", "ndx_leveraged.csv");
  const vxnPath = path.join(__dirname, "..", "data", "vxn_history.csv");

  const vxnMap = new Map();
  const vxnLines = fs.readFileSync(vxnPath, "utf8").trim().split(/\r?\n/);
  for (let i = 1; i < vxnLines.length; i++) {
    const cols = vxnLines[i].split(",");
    const d = cols[0].trim();
    const v = parseFloat(cols[1]) / 100.0;
    if (d && isFinite(v) && v > 0.01) vxnMap.set(d, v);
  }

  const lines = fs.readFileSync(ndxPath, "utf8").trim().split(/\r?\n/);
  const hdr = lines[0].split(",").map(s => s.trim());
  const iDate = hdr.indexOf("Date");
  const iRet = hdr.indexOf("NDX_DailyReturn");
  const iRf = hdr.indexOf("RF_Annual_Pct");

  const N = lines.length - 1;
  const dates = new Array(N);
  const ndxR = new Float64Array(N);
  const rfArr = new Float64Array(N);
  const vxnArr = new Float64Array(N); // NaN when missing

  let lastRf = 0.04;
  for (let i = 0; i < N; i++) {
    const cols = lines[i + 1].split(",");
    const d = cols[iDate].trim();
    dates[i] = d;
    const r = parseFloat(cols[iRet]) / 100.0;
    ndxR[i] = isFinite(r) ? r : 0.0;
    const rf = parseFloat(cols[iRf]) / 100.0;
    if (isFinite(rf)) lastRf = rf;
    rfArr[i] = lastRf;
    vxnArr[i] = vxnMap.has(d) ? vxnMap.get(d) : NaN;
  }
  return { N, dates, ndxR, rfArr, vxnArr };
}

// ── 2. Small Matrix Helpers (3x3 / 2x3 / 3x2 / 2x2) ──────────────────────
function matMul(A, B) {
  const m = A.length, k = A[0].length, n = B[0].length;
  const C = Array.from({ length: m }, () => new Array(n).fill(0));
  for (let i = 0; i < m; i++) {
    for (let j = 0; j < n; j++) {
      let s = 0;
      for (let t = 0; t < k; t++) s += A[i][t] * B[t][j];
      C[i][j] = s;
    }
  }
  return C;
}
function matT(A) {
  const m = A.length, n = A[0].length;
  const T = Array.from({ length: n }, () => new Array(m).fill(0));
  for (let i = 0; i < m; i++) for (let j = 0; j < n; j++) T[j][i] = A[i][j];
  return T;
}
function matAdd(A, B) {
  return A.map((row, i) => row.map((v, j) => v + B[i][j]));
}
function matSub(A, B) {
  return A.map((row, i) => row.map((v, j) => v - B[i][j]));
}
function matInv(M) {
  const n = M.length;
  if (n === 2) {
    const det = M[0][0] * M[1][1] - M[0][1] * M[1][0];
    return [
      [ M[1][1] / det, -M[0][1] / det],
      [-M[1][0] / det,  M[0][0] / det]
    ];
  }
  // 3x3 cofactor inversion
  const [[a, b, c], [d, e, f], [g, h, i]] = M;
  const A = e * i - f * h, B = -(d * i - f * g), C = d * h - e * g;
  const D = -(b * i - c * h), E = a * i - c * g, F = -(a * h - b * g);
  const G = b * f - c * e, H = -(a * f - c * d), I = a * e - b * d;
  const det = a * A + b * B + c * C;
  return [
    [A / det, D / det, G / det],
    [B / det, E / det, H / det],
    [C / det, F / det, I / det]
  ];
}

// ── 2b. Exact Digamma / Trigamma Self-Check (χ² df=9 for W=10) ───────────
function digamma(x) {
  let r = 0;
  while (x < 12) { r -= 1 / x; x += 1; }
  const inv = 1 / x, inv2 = inv * inv;
  return r + Math.log(x) - 0.5 * inv - inv2 * (1 / 12 - inv2 * (1 / 120 - inv2 / 252));
}
function trigamma(x) {
  let r = 0;
  while (x < 12) { r += 1 / (x * x); x += 1; }
  const inv = 1 / x, inv2 = inv * inv;
  return r + inv + 0.5 * inv2 + inv * inv2 * (1 / 6 - inv2 * (1 / 30 - inv2 / 42));
}

// ── 3. Causal Volatility & Rate Estimators (t-1 -> day t) ────────────────
function computeEstimators(data) {
  const { N, ndxR, rfArr, vxnArr } = data;
  const SQRT252 = Math.sqrt(252);
  // Exact χ²(df=9) log-std bias & variance:
  //   E[ln(HV_10)]   = ln(σ) + 0.5 * (ψ(4.5) - ln(4.5))  = -0.05760323520651889
  //   Var[ln(HV_10)] = 0.25 * ψ₁(4.5)                    =  0.06218127575867008
  // Note: Frozen production 1D KF-Smooth↑ (index.html & gas/BetaMonitor.gs) uses
  //   R_10_PROD = 0.5 * ψ₁(4.5) = 0.12436255151734016 (2× smoother Q/R ratio).
  // We keep R_10_PROD for the 1D KF production baseline (0.000% parity) and use
  // the mathematically exact R_10_EXACT for 3D KF-Multi so R_10 / R_VXN is exact (4.15×).
  const BIAS_10    = -0.05760323520651889;
  const R_10_PROD  =  0.12436255151734016; // 0.50 * ψ₁(4.5) — frozen 1D KF parity
  const R_10_EXACT =  0.06218127575867008; // 0.25 * ψ₁(4.5) — exact Var[ln(HV_10)]
  const PHI = 0.98, Q_BASE = 0.0005, Q_MULT = 25.0, X_BAR = Math.log(0.22);

  // Runtime self-check of χ² constants
  const chkBias = 0.5 * (digamma(4.5) - Math.log(4.5));
  const chkR    = 0.25 * trigamma(4.5);
  if (Math.abs(chkBias - BIAS_10) > 1e-10 || Math.abs(chkR - R_10_EXACT) > 1e-10) {
    throw new Error(`χ² constant mismatch: BIAS=${chkBias}, R_EXACT=${chkR}`);
  }

  const sigDual = new Float64Array(N);
  const sigKf1d = new Float64Array(N);
  const sigVxnEma5Hybrid = new Float64Array(N);
  const sigMultiA = new Float64Array(N);
  const rfMultiA = new Float64Array(N);
  const sigMultiB = new Float64Array(N);
  const rfMultiB = new Float64Array(N);
  const vrpMultiA = new Float64Array(N);

  // Rolling windows for [i-W .. i-1]
  let sum10 = 0, sumSq10 = 0, sum21 = 0, sumSq21 = 0, sum125 = 0, sumSq125 = 0;
  let hv21 = 0.20, hv125 = 0.20;

  // 1D KF state (frozen production spec: R_10_PROD)
  let kfX = X_BAR, kfP = 0.05;
  let kf1dVal = Math.exp(kfX + 0.5 * kfP);

  // VXN-EMA5-Hybrid state
  let vxnEma = NaN;
  const alphaEma5 = 2.0 / (5 + 1);

  // 3D KF-Multi state factory (Variant A & Variant B, using exact R_10_EXACT)
  function initMulti() {
    return {
      // s = [x = ln(sigma), b = ln(VRP), r = rf]
      s: [X_BAR, 0.12, 0.04],
      P: [
        [0.05, 0.0, 0.0],
        [0.0, 0.02, 0.0],
        [0.0, 0.0, 0.0001]
      ],
      sig: Math.exp(X_BAR + 0.5 * 0.05),
      rf: 0.04
    };
  }
  const mA = initMulti();
  const mB = initMulti();

  const PHI_B = 0.995;
  const B_BAR = 0.12;
  const Q_B = 0.00005;   // slowly time-varying VRP
  const Q_R = 0.000002;  // smooth random walk for T-bill rate
  const R_VXN = 0.015;   // VXN log-vol observation variance (R_10_EXACT / R_VXN ≈ 4.15×)
  const R_RF = 0.000001; // ^IRX observation variance

  const F = [
    [PHI, 0, 0],
    [0, PHI_B, 0],
    [0, 0, 1.0]
  ];
  const FT = matT(F);

  function stepMulti(st, hv10, vxnPrev, rfPrev, rateShockUp) {
    // 1. Predict
    const sPred = [
      X_BAR + PHI * (st.s[0] - X_BAR),
      B_BAR + PHI_B * (st.s[1] - B_BAR),
      st.s[2]
    ];
    let qx = Q_BASE;
    if (rateShockUp) qx = Q_BASE * 5.0; // Variant B: faster vol adaptation under rapid Fed hike shock

    let Q = [
      [qx, 0, 0],
      [0, Q_B, 0],
      [0, 0, Q_R]
    ];
    let Ppred = matAdd(matMul(matMul(F, st.P), FT), Q);

    // 2. Build dynamic H, z, R (drop VXN row if missing pre-2001)
    const hasVxn = isFinite(vxnPrev) && vxnPrev > 0.02;
    const zHv = Math.log(hv10) - BIAS_10;
    const zVxn = hasVxn ? Math.log(vxnPrev) : 0;
    const zRf = rfPrev;

    const H = hasVxn
      ? [[1, 0, 0], [1, 1, 0], [0, 0, 1]]
      : [[1, 0, 0], [0, 0, 1]];
    const R = hasVxn
      ? [[R_10_EXACT, 0, 0], [0, R_VXN, 0], [0, 0, R_RF]]
      : [[R_10_EXACT, 0], [0, R_RF]];
    const z = hasVxn ? [zHv, zVxn, zRf] : [zHv, zRf];

    // Check upward-only crisis innovation on HV or VXN
    const HT = matT(H);
    let S = matAdd(matMul(matMul(H, Ppred), HT), R);
    const eHv = zHv - sPred[0];
    const eVxn = hasVxn ? (zVxn - (sPred[0] + sPred[1])) : 0;
    const crisisHv = eHv > 2.0 * Math.sqrt(S[0][0]);
    const crisisVxn = hasVxn && (eVxn > 2.0 * Math.sqrt(S[1][1]));

    if (crisisHv || crisisVxn) {
      Q[0][0] = Q_BASE * Q_MULT;
      Ppred = matAdd(matMul(matMul(F, st.P), FT), Q);
      S = matAdd(matMul(matMul(H, Ppred), HT), R);
    }

    // 3. Update (True Joseph stabilized form: (I-KH) P_pred (I-KH)^T + K R K^T)
    const Sinv = matInv(S);
    const K = matMul(matMul(Ppred, HT), Sinv); // 3 x m
    const innov = hasVxn
      ? [z[0] - sPred[0], z[1] - (sPred[0] + sPred[1]), z[2] - sPred[2]]
      : [z[0] - sPred[0], z[1] - sPred[2]];

    const sNew = [sPred[0], sPred[1], sPred[2]];
    for (let i = 0; i < 3; i++) {
      for (let j = 0; j < innov.length; j++) sNew[i] += K[i][j] * innov[j];
    }
    const I3 = [[1, 0, 0], [0, 1, 0], [0, 0, 1]];
    const IKH = matSub(I3, matMul(K, H));
    const Pjoseph = matAdd(
      matMul(matMul(IKH, Ppred), matT(IKH)),
      matMul(matMul(K, R), matT(K))
    );
    // Enforce exact symmetry against floating-point drift
    const Pnew = Pjoseph.map((row, i) => row.map((v, j) => 0.5 * (v + Pjoseph[j][i])));

    st.s = sNew;
    st.P = Pnew;
    st.sig = Math.max(0.04, Math.min(2.50, Math.exp(sNew[0] + 0.5 * Math.max(0, Pnew[0][0]))));
    st.rf = Math.max(0, sNew[2]);
  }

  for (let i = 0; i < N; i++) {
    // At day i, sums hold strictly [i-W .. i-1], and vxnArr[i-1], rfArr[i-1] are t-1 close!
    if (i >= 21) {
      const m = sum21 / 21;
      hv21 = Math.sqrt(Math.max(0, (sumSq21 - 21 * m * m) / 20)) * SQRT252;
    }
    if (i >= 125) {
      const m = sum125 / 125;
      hv125 = Math.sqrt(Math.max(0, (sumSq125 - 125 * m * m) / 124)) * SQRT252;
    }
    const dual = Math.max(hv21, hv125, 0.04);

    if (i >= 1 && isFinite(vxnArr[i - 1])) {
      vxnEma = isFinite(vxnEma) ? (alphaEma5 * vxnArr[i - 1] + (1 - alphaEma5) * vxnEma) : vxnArr[i - 1];
    }

    if (i >= 10) {
      const m10 = sum10 / 10;
      const hv10 = Math.max(0.02, Math.sqrt(Math.max(0, (sumSq10 - 10 * m10 * m10) / 9)) * SQRT252);

      // 1D KF-Smooth↑ (frozen production parity: R_10_PROD)
      const z = Math.log(hv10) - BIAS_10;
      const xPred = X_BAR + PHI * (kfX - X_BAR);
      let pPred = PHI * PHI * kfP + Q_BASE;
      const innov = z - xPred;
      let S = pPred + R_10_PROD;
      if (innov > 2.0 * Math.sqrt(S)) {
        pPred = PHI * PHI * kfP + Q_BASE * Q_MULT;
        S = pPred + R_10_PROD;
      }
      const K = pPred / S;
      kfX = xPred + K * innov;
      kfP = (1.0 - K) * pPred;
      kf1dVal = Math.max(0.04, Math.min(2.50, Math.exp(kfX + 0.5 * kfP)));

      // 3D KF-Multi A & B (exact R_10_EXACT)
      const vxnPrev = vxnArr[i - 1];
      const rfPrev = rfArr[i - 1];
      const rateShockUp = (i >= 22) && ((rfArr[i - 1] - rfArr[i - 22]) > 0.005); // +50 bps in 21d
      stepMulti(mA, hv10, vxnPrev, rfPrev, false);
      stepMulti(mB, hv10, vxnPrev, rfPrev, rateShockUp);
    }

    sigDual[i] = dual;
    sigKf1d[i] = kf1dVal;
    sigVxnEma5Hybrid[i] = isFinite(vxnEma) ? Math.max(vxnEma, dual) : dual;
    sigMultiA[i] = mA.sig;
    rfMultiA[i] = mA.rf;
    sigMultiB[i] = mB.sig;
    rfMultiB[i] = mB.rf;
    vrpMultiA[i] = Math.exp(mA.s[1]);

    // Advance rolling sums with day i return
    const r = ndxR[i];
    sum10 += r; sumSq10 += r * r;
    if (i >= 10) { const o = ndxR[i - 10]; sum10 -= o; sumSq10 -= o * o; }
    sum21 += r; sumSq21 += r * r;
    if (i >= 21) { const o = ndxR[i - 21]; sum21 -= o; sumSq21 -= o * o; }
    sum125 += r; sumSq125 += r * r;
    if (i >= 125) { const o = ndxR[i - 125]; sum125 -= o; sumSq125 -= o * o; }
  }

  return { sigDual, sigKf1d, sigVxnEma5Hybrid, sigMultiA, rfMultiA, sigMultiB, rfMultiB, vrpMultiA };
}

// ── 4. Forward-21d QLIKE & Daily Jump ────────────────────────────────────
function evalVolQuality(ndxR, sigArr, startIdx, endIdx) {
  const SQRT252 = Math.sqrt(252);
  let sumQlike = 0, cntQ = 0, sumJump = 0, cntJ = 0, sumVol = 0, cntV = 0;
  for (let i = startIdx; i < endIdx; i++) {
    sumVol += sigArr[i]; cntV++;
    if (i > startIdx) { sumJump += Math.abs(sigArr[i] - sigArr[i - 1]); cntJ++; }
    if (i + 21 <= endIdx) {
      let s = 0, sq = 0;
      for (let j = i; j < i + 21; j++) { s += ndxR[j]; sq += ndxR[j] * ndxR[j]; }
      const m = s / 21;
      const rv2 = Math.max(1e-6, ((sq - 21 * m * m) / 20) * 252);
      const fv2 = Math.max(1e-6, sigArr[i] * sigArr[i]);
      const ratio = rv2 / fv2;
      sumQlike += (ratio - Math.log(ratio) - 1.0);
      cntQ++;
    }
  }
  return {
    avgVol: sumVol / cntV,
    jumpBps: (sumJump / cntJ) * 10000,
    qlike: sumQlike / cntQ
  };
}

// ── 5. Strategy Backtest Engine (Rate-Kelly k=0.50, δ=0.15, L_max=1.60) ──
function rateKellyTarget(sig, rf, mult) {
  const s = sig * (mult || 1.0);
  const v = s * s, mu = 0.16, k = 0.50, sp = 0.0075;
  const wc = Math.max(0, k * (mu - rf) / v);
  const wl = Math.max(0, k * (mu - rf - sp) / v);
  return Math.max(0, Math.min(1.60, wc <= 1.0 ? wc : (wl > 1.0 ? wl : 1.0)));
}

function runBacktest(data, sigArr, rfSigArr, startIdx, endIdx, costBps, mult) {
  const { ndxR, rfArr } = data;
  const spread = 0.0075, cost = costBps / 10000.0, delta = 0.15;
  let eq = 1.0, peak = 1.0, mdd = 0.0, w = 1.0;
  let sumW = 0, sumTO = 0, trades = 0, days = 0;
  let sumEx = 0, sumExSq = 0;
  const dailyRet = new Float64Array(endIdx - startIdx);

  for (let i = startIdx; i < endIdx; i++) {
    const rfMarket = rfArr[i - 1];
    const rfSig = rfSigArr ? rfSigArr[i] : rfMarket;
    const tgt = sigArr ? rateKellyTarget(sigArr[i], rfSig, mult) : 1.0;
    let tc = 0;
    if (sigArr && Math.abs(tgt - w) >= delta) {
      const to = Math.abs(tgt - w);
      tc = to * cost;
      eq *= (1 - tc);
      sumTO += to;
      trades++;
      w = tgt;
    }
    const r = ndxR[i];
    const rfD = rfMarket / 252.0;
    const finD = w > 1 ? (w - 1) * (rfMarket + spread) / 252.0 : -(1 - w) * rfD;
    const portR = w * r - finD;
    const netR = (1 - tc) * (1 + portR) - 1;
    dailyRet[days] = netR;
    eq *= (1 + portR);
    if (eq > peak) peak = eq;
    const dd = eq / peak - 1;
    if (dd < mdd) mdd = dd;
    const ex = netR - rfD;
    sumEx += ex; sumExSq += ex * ex;
    sumW += w; days++;
  }
  const yrs = days / 252.0;
  const cagr = Math.pow(eq, 1 / yrs) - 1;
  const meanEx = sumEx / days;
  const stdEx = Math.sqrt(Math.max(0, sumExSq / days - meanEx * meanEx));
  const sharpe = (meanEx / stdEx) * Math.sqrt(252);
  const calmar = cagr / Math.abs(mdd);
  return {
    cagr, sharpe, calmar, mdd,
    avgBeta: sumW / days,
    tradesPerYr: trades / yrs,
    turnover: sumTO / yrs,
    dailyRet
  };
}

// Binary search ex-post Same-Beta multiplier (EVALUATION DIAGNOSTIC ONLY)
function solveSameBetaMult(data, sigArr, rfSigArr, startIdx, endIdx, targetBeta) {
  let lo = 0.70, hi = 1.40;
  for (let it = 0; it < 22; it++) {
    const mid = 0.5 * (lo + hi);
    const res = runBacktest(data, sigArr, rfSigArr, startIdx, endIdx, 5, mid);
    if (res.avgBeta > targetBeta) lo = mid; else hi = mid;
  }
  return 0.5 * (lo + hi);
}

// ── 6. Paired Stationary Block Bootstrap MC (1,000 paths x 20y, L=126) ───
function runPairedMC(retMap, rfArrSlice, nPaths = 1000, pathDays = 252 * 20, blockLen = 126) {
  const M = rfArrSlice.length;
  const keys = Object.keys(retMap);
  const stats = {};
  keys.forEach(k => stats[k] = { cagr: new Float64Array(nPaths), sh: new Float64Array(nPaths), mdd: new Float64Array(nPaths) });

  // Deterministic PRNG (Mulberry32)
  let seed = 20261222;
  const rand = () => {
    seed |= 0; seed = (seed + 0x6D2B79F5) | 0;
    let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
  const pNewBlock = 1.0 / blockLen;
  const idxBuf = new Int32Array(pathDays);

  for (let p = 0; p < nPaths; p++) {
    let cur = Math.floor(rand() * M);
    for (let t = 0; t < pathDays; t++) {
      if (t > 0) cur = rand() < pNewBlock ? Math.floor(rand() * M) : (cur + 1) % M;
      idxBuf[t] = cur;
    }
    for (const k of keys) {
      const rArr = retMap[k];
      let eq = 1.0, pk = 1.0, mdd = 0.0, sEx = 0, sEx2 = 0;
      for (let t = 0; t < pathDays; t++) {
        const idx = idxBuf[t];
        const r = rArr[idx];
        eq *= (1 + r);
        if (eq > pk) pk = eq;
        const dd = eq / pk - 1;
        if (dd < mdd) mdd = dd;
        const ex = r - rfArrSlice[idx] / 252.0;
        sEx += ex; sEx2 += ex * ex;
      }
      const cagr = Math.pow(eq, 252 / pathDays) - 1;
      const mEx = sEx / pathDays;
      const sdEx = Math.sqrt(Math.max(1e-12, sEx2 / pathDays - mEx * mEx));
      stats[k].cagr[p] = cagr;
      stats[k].sh[p] = (mEx / sdEx) * Math.sqrt(252);
      stats[k].mdd[p] = mdd;
    }
  }
  return stats;
}

function pct(arr, q) {
  const s = Array.from(arr).sort((a, b) => a - b);
  return s[Math.min(s.length - 1, Math.floor(s.length * q))];
}
function winRate(a, b) {
  let w = 0;
  for (let i = 0; i < a.length; i++) if (a[i] > b[i]) w++;
  return (w / a.length) * 100;
}

// ── 7. Run Suite ─────────────────────────────────────────────────────────
function runWindow(label, data, est, startDate) {
  const startIdx = data.dates.findIndex(d => d >= startDate);
  const endIdx = data.N;
  console.log(`\n==================== ${label} (${data.dates[startIdx]} ~ ${data.dates[endIdx - 1]}) ====================`);

  // Phase 1: QLIKE
  console.log("\n[Phase 1: Volatility Estimator Quality (Strictly t-1)]");
  console.log("Estimator        | AvgVol | Jump(bps) | Fwd-21d QLIKE (↓)");
  const estList = [
    ["Dual-HV",          est.sigDual],
    ["1D KF raw",        est.sigKf1d],
    ["VXN-EMA5-Hybrid",  est.sigVxnEma5Hybrid],
    ["KF-Multi A",       est.sigMultiA],
    ["KF-Multi B",       est.sigMultiB]
  ];
  for (const [name, arr] of estList) {
    const q = evalVolQuality(data.ndxR, arr, startIdx, endIdx);
    console.log(`${name.padEnd(16)} | ${(q.avgVol*100).toFixed(2)}% | ${q.jumpBps.toFixed(1).padStart(9)} | ${q.qlike.toFixed(4)}`);
  }

  // Phase 2: Backtest (5bps & 20bps + Same-Beta diagnostic)
  const dualRes5 = runBacktest(data, est.sigDual, null, startIdx, endIdx, 5, 1.0);
  const tgtBeta = dualRes5.avgBeta;

  const mult1d = solveSameBetaMult(data, est.sigKf1d, null, startIdx, endIdx, tgtBeta);
  const multA  = solveSameBetaMult(data, est.sigMultiA, est.rfMultiA, startIdx, endIdx, tgtBeta);
  const multB  = solveSameBetaMult(data, est.sigMultiB, est.rfMultiB, startIdx, endIdx, tgtBeta);

  const k1dSbName = `1D KF 同β (×${mult1d.toFixed(3)})`;
  const configs = [
    ["100% NDX (B&H)",                null,                 null,         1.0],
    ["Dual-HV (k=0.50)",              est.sigDual,          null,         1.0],
    ["VXN-EMA5-Hybrid (k=0.50)",      est.sigVxnEma5Hybrid, null,         1.0],
    ["1D KF raw (k=0.50)",            est.sigKf1d,          null,         1.0],
    ["KF-Multi A raw (k=0.50)",       est.sigMultiA,        est.rfMultiA, 1.0],
    ["KF-Multi B raw (k=0.50)",       est.sigMultiB,        est.rfMultiB, 1.0],
    [k1dSbName,                       est.sigKf1d,          null,         mult1d],
    [`KF-Multi A 同β (×${multA.toFixed(3)})`, est.sigMultiA, est.rfMultiA, multA],
    [`KF-Multi B 同β (×${multB.toFixed(3)})`, est.sigMultiB, est.rfMultiB, multB]
  ];

  console.log("\n[Phase 2: Backtest & 5–20 bps Stress]");
  console.log("Strategy                  | CAGR(5bp) | CAGR(20bp) | Sh(5bp) | Sh(20bp) | Calmar |  MDD   | Avgβ  | Tr/yr |  TO%");
  const retMap5 = {};
  for (const [name, sArr, rArr, mult] of configs) {
    const r5  = runBacktest(data, sArr, rArr, startIdx, endIdx, 5, mult);
    const r20 = runBacktest(data, sArr, rArr, startIdx, endIdx, 20, mult);
    retMap5[name] = r5.dailyRet;
    console.log(
      `${name.padEnd(25)} | ${(r5.cagr*100).toFixed(2).padStart(8)}% | ${(r20.cagr*100).toFixed(2).padStart(9)}% | ${r5.sharpe.toFixed(3).padStart(7)} | ${r20.sharpe.toFixed(3).padStart(8)} | ${r5.calmar.toFixed(3).padStart(6)} | ${(r5.mdd*100).toFixed(1).padStart(5)}% | ${r5.avgBeta.toFixed(2)}× | ${r5.tradesPerYr.toFixed(1).padStart(5)} | ${(r5.turnover*100).toFixed(0).padStart(4)}%`
    );
  }

  // Paired MC (1,000 paths x 20y; pre-computed daily returns fast screen — see LESSONS_LEARNED §3.3 for in-path audit)
  const rfSlice = data.rfArr.slice(startIdx - 1, endIdx - 1);
  const mc = runPairedMC(retMap5, rfSlice, 1000, 252 * 20, 126);
  const kDual = "Dual-HV (k=0.50)";
  const k1d   = "1D KF raw (k=0.50)";
  console.log("\n[Paired MC (1,000 × 20y, L=126d, 5bps; pre-computed return screen) — vs 1D KF raw, 1D KF 同β & Dual-HV]");
  console.log("Strategy                  | MC P5  | MC P50 | MDD P50 | MDD P95 | WinSh vs raw | WinSh vs 1D同β | WinSh vs Dual | WinMDD vs 1D同β");
  for (const [name] of configs) {
    const s = mc[name];
    console.log(
      `${name.padEnd(25)} | ${(pct(s.cagr,0.05)*100).toFixed(1).padStart(5)}% | ${(pct(s.cagr,0.50)*100).toFixed(1).padStart(5)}% | ${(pct(s.mdd,0.50)*100).toFixed(1).padStart(6)}% | ${(pct(s.mdd,0.05)*100).toFixed(1).padStart(6)}% | ${winRate(s.sh, mc[k1d].sh).toFixed(1).padStart(11)}% | ${winRate(s.sh, mc[k1dSbName].sh).toFixed(1).padStart(13)}% | ${winRate(s.sh, mc[kDual].sh).toFixed(1).padStart(12)}% | ${winRate(s.mdd, mc[k1dSbName].mdd).toFixed(1).padStart(14)}%`
    );
  }
}

const data = loadData();
const est = computeEstimators(data);

runWindow("WINDOW 1: FULL 3D COVERAGE (2001–2026)", data, est, "2001-01-24");
runWindow("WINDOW 2: FULL HISTORY WITH PRE-2001 FALLBACK (1986–2026)", data, est, "1986-09-25");

// Latest live signal snapshot (strictly t-1 aligned: inputs from obs_close_date = last-1, signal active for signal_for_date = last)
const last = data.N - 1;
const obs = last - 1;
console.log(`\n[Latest Causal Signal Snapshot (signal_for=${data.dates[last]}, obs_close=${data.dates[obs]})]`);
console.log(JSON.stringify({
  signal_for_date: data.dates[last],
  obs_close_date: data.dates[obs],
  rf_ann_pct: +(data.rfArr[obs] * 100).toFixed(2),
  vxn_pct: +(data.vxnArr[obs] * 100).toFixed(2),
  dual_hv_pct: +(est.sigDual[last] * 100).toFixed(2),
  kf_1d_raw_pct: +(est.sigKf1d[last] * 100).toFixed(2),
  kf_multi_a_pct: +(est.sigMultiA[last] * 100).toFixed(2),
  kf_multi_a_vrp_ratio: +est.vrpMultiA[last].toFixed(3),
  kf_multi_b_pct: +(est.sigMultiB[last] * 100).toFixed(2),
  target_beta_1d_raw: +rateKellyTarget(est.sigKf1d[last], data.rfArr[obs], 1.0).toFixed(3),
  target_beta_multi_a: +rateKellyTarget(est.sigMultiA[last], est.rfMultiA[last], 1.0).toFixed(3),
  target_beta_multi_b: +rateKellyTarget(est.sigMultiB[last], est.rfMultiB[last], 1.0).toFixed(3)
}, null, 2));
