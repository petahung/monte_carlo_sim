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
    if (Math.abs(det) < 1e-18) throw new Error("Singular 2x2 matrix in matInv");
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
  if (Math.abs(det) < 1e-18) throw new Error("Singular 3x3 matrix in matInv");
  return [
    [A / det, D / det, G / det],
    [B / det, E / det, H / det],
    [C / det, F / det, I / det]
  ];
}

// ── 3. Causal Volatility & Rate Estimators (t-1 -> day t) ────────────────
function computeEstimators(data) {
  const { N, ndxR, rfArr, vxnArr } = data;
  const SQRT252 = Math.sqrt(252);
  const BIAS_10 = -0.05760323520651889; // Exact 0.5 * (digamma(4.5) - ln(4.5))
  const R_10 = 0.06218127575867008;     // Exact Var[ln(HV10)] = 0.25 * trigamma(4.5)
  const PHI = 0.98, Q_BASE = 0.0005, Q_MULT = 25.0, X_BAR = Math.log(0.22);

  const sigDual = new Float64Array(N);
  const sigKf1d = new Float64Array(N);
  const sigVxnEma5 = new Float64Array(N);
  const sigMultiA = new Float64Array(N);
  const rfMultiA = new Float64Array(N);
  const sigMultiB = new Float64Array(N);
  const rfMultiB = new Float64Array(N);
  const vrpMultiA = new Float64Array(N);

  // Rolling windows for [i-W .. i-1]
  let sum10 = 0, sumSq10 = 0, sum21 = 0, sumSq21 = 0, sum125 = 0, sumSq125 = 0;
  let hv21 = 0.20, hv125 = 0.20;

  // 1D KF state
  let kfX = X_BAR, kfP = 0.05;
  let kf1dVal = Math.exp(kfX + 0.5 * kfP);

  // VXN-EMA5 state
  let vxnEma = NaN;
  const alphaEma5 = 2.0 / (5 + 1);

  // 3D KF-Multi state factory (Variant A & Variant B)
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
  const R_VXN = 0.015;   // VXN log-vol observation variance (much cleaner than 10d HV)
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
      ? [[R_10, 0, 0], [0, R_VXN, 0], [0, 0, R_RF]]
      : [[R_10, 0], [0, R_RF]];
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

    // 3. Update (True Joseph form for symmetric PSD guarantees)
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
    const Pnew = matAdd(matMul(matMul(IKH, Ppred), matT(IKH)), matMul(matMul(K, R), matT(K)));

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

      // 1D KF-Smooth↑
      const z = Math.log(hv10) - BIAS_10;
      const xPred = X_BAR + PHI * (kfX - X_BAR);
      let pPred = PHI * PHI * kfP + Q_BASE;
      const innov = z - xPred;
      let S = pPred + R_10;
      if (innov > 2.0 * Math.sqrt(S)) {
        pPred = PHI * PHI * kfP + Q_BASE * Q_MULT;
        S = pPred + R_10;
      }
      const K = pPred / S;
      kfX = xPred + K * innov;
      kfP = (1.0 - K) * pPred;
      kf1dVal = Math.max(0.04, Math.min(2.50, Math.exp(kfX + 0.5 * kfP)));

      // 3D KF-Multi A & B
      const vxnPrev = vxnArr[i - 1];
      const rfPrev = rfArr[i - 1];
      const rateShockUp = (i >= 22) && ((rfArr[i - 1] - rfArr[i - 22]) > 0.005); // +50 bps in 21d
      stepMulti(mA, hv10, vxnPrev, rfPrev, false);
      stepMulti(mB, hv10, vxnPrev, rfPrev, rateShockUp);
    }

    sigDual[i] = dual;
    sigKf1d[i] = kf1dVal;
    sigVxnEma5[i] = isFinite(vxnEma) ? Math.max(vxnEma, dual) : dual;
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

  return { sigDual, sigKf1d, sigVxnEma5, sigMultiA, rfMultiA, sigMultiB, rfMultiB, vrpMultiA };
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
    ["Dual-HV",         est.sigDual],
    ["1D KF raw",       est.sigKf1d],
    ["VXN-EMA5-Hybrid", est.sigVxnEma5],
    ["KF-Multi A",      est.sigMultiA],
    ["KF-Multi B",      est.sigMultiB]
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

  const k1dSb = `1D KF 同β (×${mult1d.toFixed(3)})`;
  const configs = [
    ["100% NDX (B&H)",             null,           null,         1.0],
    ["Dual-HV (k=0.50)",           est.sigDual,    null,         1.0],
    ["VXN-EMA5-Hybrid (k=0.50)",   est.sigVxnEma5, null,         1.0],
    ["1D KF raw (k=0.50)",         est.sigKf1d,    null,         1.0],
    ["KF-Multi A raw (k=0.50)",    est.sigMultiA,  est.rfMultiA, 1.0],
    ["KF-Multi B raw (k=0.50)",    est.sigMultiB,  est.rfMultiB, 1.0],
    [k1dSb,                        est.sigKf1d,    null,         mult1d],
    [`KF-Multi A 同β (×${multA.toFixed(3)})`, est.sigMultiA,  est.rfMultiA, multA],
    [`KF-Multi B 同β (×${multB.toFixed(3)})`, est.sigMultiB,  est.rfMultiB, multB]
  ];

  console.log("\n[Phase 2: Backtest & 5–20 bps Stress]");
  console.log("Strategy                  | CAGR(5bp) | CAGR(20bp) | Sh(5bp) | Sh(20bp) | Calmar |  MDD   | Avgβ  | Tr/yr |  TO%");
  const retMap5 = {};
  const retMap20 = {};
  for (const [name, sArr, rArr, mult] of configs) {
    const r5  = runBacktest(data, sArr, rArr, startIdx, endIdx, 5, mult);
    const r20 = runBacktest(data, sArr, rArr, startIdx, endIdx, 20, mult);
    retMap5[name] = r5.dailyRet;
    retMap20[name] = r20.dailyRet;
    console.log(
      `${name.padEnd(25)} | ${(r5.cagr*100).toFixed(2).padStart(8)}% | ${(r20.cagr*100).toFixed(2).padStart(9)}% | ${r5.sharpe.toFixed(3).padStart(7)} | ${r20.sharpe.toFixed(3).padStart(8)} | ${r5.calmar.toFixed(3).padStart(6)} | ${(r5.mdd*100).toFixed(1).padStart(5)}% | ${r5.avgBeta.toFixed(2)}× | ${r5.tradesPerYr.toFixed(1).padStart(5)} | ${(r5.turnover*100).toFixed(0).padStart(4)}%`
    );
  }

  // Paired MC (1,000 paths x 20y, 5bps & 20bps): report ALL 3 paired win-rates (CAGR / Sharpe / shallower MDD)
  const rfSlice = data.rfArr.slice(startIdx - 1, endIdx - 1);
  const mc5  = runPairedMC(retMap5,  rfSlice, 1000, 252 * 20, 126);
  const mc20 = runPairedMC(retMap20, rfSlice, 1000, 252 * 20, 126);
  const kDual = "Dual-HV (k=0.50)";
  const k1d   = "1D KF raw (k=0.50)";
  console.log("\n[Paired MC (1,000 × 20y, L=126d, 5bps) — Full Win-Rates (CAGR / Sh / MDD) vs 1D KF raw, 1D KF 同β & Dual-HV]");
  console.log("Strategy                  | P5/P50/P95 CAGR     | MDD P50/P95  | vs 1DRaw (C/S/M)     | vs 1DSB (C/S/M)      | vs Dual (C/S/M)");
  for (const [name] of configs) {
    const s = mc5[name];
    const fmt3 = (b) => `${winRate(s.cagr, b.cagr).toFixed(1)}/${winRate(s.sh, b.sh).toFixed(1)}/${winRate(s.mdd, b.mdd).toFixed(1)}%`;
    console.log(
      `${name.padEnd(25)} | ${(pct(s.cagr,0.05)*100).toFixed(1)}/${(pct(s.cagr,0.50)*100).toFixed(1)}/${(pct(s.cagr,0.95)*100).toFixed(1)}%`.padEnd(47) +
      ` | ${(pct(s.mdd,0.50)*100).toFixed(1)}/${(pct(s.mdd,0.05)*100).toFixed(1)}%`.padEnd(15) +
      ` | ${fmt3(mc5[k1d]).padEnd(20)} | ${fmt3(mc5[k1dSb]).padEnd(20)} | ${fmt3(mc5[kDual])}`
    );
  }
  console.log("\n[Paired MC (1,000 × 20y, L=126d, 20bps Stress) — Full Win-Rates (CAGR / Sh / MDD) vs 1D KF raw, 1D KF 同β & Dual-HV]");
  console.log("Strategy                  | P5/P50/P95 CAGR     | MDD P50/P95  | vs 1DRaw (C/S/M)     | vs 1DSB (C/S/M)      | vs Dual (C/S/M)");
  for (const [name] of configs) {
    const s = mc20[name];
    const fmt3 = (b) => `${winRate(s.cagr, b.cagr).toFixed(1)}/${winRate(s.sh, b.sh).toFixed(1)}/${winRate(s.mdd, b.mdd).toFixed(1)}%`;
    console.log(
      `${name.padEnd(25)} | ${(pct(s.cagr,0.05)*100).toFixed(1)}/${(pct(s.cagr,0.50)*100).toFixed(1)}/${(pct(s.cagr,0.95)*100).toFixed(1)}%`.padEnd(47) +
      ` | ${(pct(s.mdd,0.50)*100).toFixed(1)}/${(pct(s.mdd,0.05)*100).toFixed(1)}%`.padEnd(15) +
      ` | ${fmt3(mc20[k1d]).padEnd(20)} | ${fmt3(mc20[k1dSb]).padEnd(20)} | ${fmt3(mc20[kDual])}`
    );
  }
}

// Strict in-path filter recomputation spot-check (200 paired paths x 20y + 252d warmup, per STRATEGY_BENCHMARK_SPEC.md §1.1)
function runInPathSpotCheck(data, startDate, nPaths = 200, warmup = 252, evalDays = 252 * 20, blockLen = 126) {
  const startIdx = data.dates.findIndex(d => d >= startDate);
  const M = data.N - startIdx;
  const totalDays = warmup + evalDays;
  const pNewBlock = 1.0 / blockLen;
  let seed = 20261223;
  const rand = () => {
    seed |= 0; seed = (seed + 0x6D2B79F5) | 0;
    let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };

  const keys = ["Dual-HV", "1D KF raw", "KF-Multi A"];
  const stats = {};
  keys.forEach(k => stats[k] = { cagr: new Float64Array(nPaths), sh: new Float64Array(nPaths), mdd: new Float64Array(nPaths) });

  // Note: computeEstimators() enables 3D VXN updates strictly from numeric vxnArr values
  // (`isFinite(vxnPrev) && vxnPrev > 0.02` in stepMulti), never from data.dates.
  const synData = {
    N: totalDays,
    dates: new Array(totalDays).fill(""),
    ndxR: new Float64Array(totalDays),
    rfArr: new Float64Array(totalDays),
    vxnArr: new Float64Array(totalDays)
  };

  for (let p = 0; p < nPaths; p++) {
    let cur = Math.floor(rand() * M);
    let validVxnCount = 0;
    for (let t = 0; t < totalDays; t++) {
      if (t > 0) cur = rand() < pNewBlock ? Math.floor(rand() * M) : (cur + 1) % M;
      const src = startIdx + cur;
      synData.ndxR[t] = data.ndxR[src];
      synData.rfArr[t] = data.rfArr[src];
      synData.vxnArr[t] = data.vxnArr[src];
      if (isFinite(synData.vxnArr[t]) && synData.vxnArr[t] > 0.02) validVxnCount++;
    }
    if (p === 0 && validVxnCount < evalDays * 0.95) {
      throw new Error(`In-path spot-check expected 3D VXN coverage >=95%, got ${validVxnCount}/${totalDays}`);
    }
    const synEst = computeEstimators(synData);
    const resMap = {
      "Dual-HV":    runBacktest(synData, synEst.sigDual,   null,           warmup, totalDays, 5, 1.0),
      "1D KF raw":  runBacktest(synData, synEst.sigKf1d,   null,           warmup, totalDays, 5, 1.0),
      "KF-Multi A": runBacktest(synData, synEst.sigMultiA, synEst.rfMultiA, warmup, totalDays, 5, 1.0)
    };
    for (const k of keys) {
      stats[k].cagr[p] = resMap[k].cagr;
      stats[k].sh[p]   = resMap[k].sharpe;
      stats[k].mdd[p]  = resMap[k].mdd;
    }
  }
  console.log(`\n[Strict In-Path Filter Recomputation Check (${startDate}+, ${nPaths} paired paths × 20y + ${warmup}d warmup, 5bps)]`);
  for (const k of keys) {
    const s = stats[k];
    const ref = stats["1D KF raw"];
    const dRef = stats["Dual-HV"];
    console.log(
      `  ${k.padEnd(12)} | Med CAGR=${(pct(s.cagr,0.5)*100).toFixed(2)}% | Med Sh=${pct(s.sh,0.5).toFixed(3)} | Med MDD=${(pct(s.mdd,0.5)*100).toFixed(1)}% | vs 1DKF (C/S/M)=${winRate(s.cagr,ref.cagr).toFixed(1)}/${winRate(s.sh,ref.sh).toFixed(1)}/${winRate(s.mdd,ref.mdd).toFixed(1)}% | vs Dual (C/S/M)=${winRate(s.cagr,dRef.cagr).toFixed(1)}/${winRate(s.sh,dRef.sh).toFixed(1)}/${winRate(s.mdd,dRef.mdd).toFixed(1)}%`
    );
  }
}

const data = loadData();
const est = computeEstimators(data);

runWindow("WINDOW 1: FULL 3D COVERAGE (2001–2026)", data, est, "2001-01-24");
runWindow("WINDOW 2: FULL HISTORY WITH PRE-2001 FALLBACK (1986–2026)", data, est, "1986-09-25");
runInPathSpotCheck(data, "2001-01-24", 200);

// Latest live signal snapshot (est.*[last] uses strictly <= last-1 closing data)
const last = data.N - 1;
console.log("\n[Latest Signal Snapshot (trade day " + data.dates[last] + ", inputs through t-1 close " + data.dates[last - 1] + ")]");
console.log(JSON.stringify({
  trade_date: data.dates[last],
  signal_close_date: data.dates[last - 1],
  rf_ann_pct: +(data.rfArr[last - 1] * 100).toFixed(2),
  vxn_pct: +(data.vxnArr[last - 1] * 100).toFixed(2),
  dual_hv_pct: +(est.sigDual[last] * 100).toFixed(2),
  kf_1d_raw_pct: +(est.sigKf1d[last] * 100).toFixed(2),
  kf_multi_a_pct: +(est.sigMultiA[last] * 100).toFixed(2),
  kf_multi_a_vrp_ratio: +est.vrpMultiA[last].toFixed(3),
  kf_multi_b_pct: +(est.sigMultiB[last] * 100).toFixed(2),
  target_beta_1d_raw: +rateKellyTarget(est.sigKf1d[last], data.rfArr[last - 1], 1.0).toFixed(3),
  target_beta_multi_a: +rateKellyTarget(est.sigMultiA[last], est.rfMultiA[last], 1.0).toFixed(3),
  target_beta_multi_b: +rateKellyTarget(est.sigMultiB[last], est.rfMultiB[last], 1.0).toFixed(3)
}, null, 2));
