#!/usr/bin/env node
/**
 * Track A — Full-Strategy Parameter Sensitivity & Misspecification Suite
 * Per STRATEGY_BENCHMARK_SPEC.md §3.2 & LESSONS_LEARNED.md §3.5
 *
 * Usage: node scripts/run_param_sensitivity.js --batch 1
 * Strictly causal (day t uses <= t-1 close). Zero ex-post constants (1D KF raw = 1.0x).
 * Exact chi2(9) log-std observation variance R_10 = 0.25 * trigamma(4.5) = 0.06218127575867008.
 */

const fs = require("fs");
const path = require("path");

const BIAS_10 = -0.05760323520651889;
const R_10    =  0.06218127575867008; // Exact Var[ln(HV10)] = 0.25 * trigamma(4.5)
const SQRT252 = Math.sqrt(252);

function digamma(x) {
  let res = 0;
  while (x < 8) { res -= 1 / x; x += 1; }
  const inv = 1 / x, inv2 = inv * inv;
  return res + Math.log(x) - 0.5 * inv - inv2 * (1 / 12 - inv2 * (1 / 120 - inv2 * (1 / 252 - inv2 / 240)));
}
function trigamma(x) {
  let res = 0;
  while (x < 8) { res += 1 / (x * x); x += 1; }
  const inv = 1 / x, inv2 = inv * inv;
  return res + inv + 0.5 * inv2 + inv2 * inv * (1 / 6 - inv2 * (1 / 30 - inv2 * (1 / 42 - inv2 / 30)));
}
function chi2LogStdMoments(w) {
  const a = 0.5 * (w - 1);
  return { bias: 0.5 * (digamma(a) - Math.log(a)), R: 0.25 * trigamma(a) };
}

function loadNdxVxnSkew() {
  const ndxPath  = path.join(__dirname, "..", "data", "ndx_leveraged.csv");
  const vxnPath  = path.join(__dirname, "..", "data", "vxn_history.csv");
  const skewPath = path.join(__dirname, "..", "data", "skew_history.csv");

  const vxnMap = new Map();
  const vLines = fs.readFileSync(vxnPath, "utf8").trim().split(/\r?\n/);
  for (let i = 1; i < vLines.length; i++) {
    const c = vLines[i].split(",");
    const v = parseFloat(c[1]) / 100.0;
    if (c[0] && isFinite(v) && v > 0.01) vxnMap.set(c[0].trim(), v);
  }

  const skewMap = new Map();
  if (fs.existsSync(skewPath)) {
    const sLines = fs.readFileSync(skewPath, "utf8").trim().split(/\r?\n/);
    for (let i = 1; i < sLines.length; i++) {
      const c = sLines[i].split(",");
      const v = parseFloat(c[1]);
      if (c[0] && isFinite(v) && v >= 80 && v <= 250) skewMap.set(c[0].trim(), v);
    }
  }

  const lines = fs.readFileSync(ndxPath, "utf8").trim().split(/\r?\n/);
  const hdr = lines[0].split(",").map(s => s.trim());
  const iDate = hdr.indexOf("Date");
  const iClose = hdr.indexOf("NDX_Close");
  const iRet = hdr.indexOf("NDX_DailyReturn");
  const iRf = hdr.indexOf("RF_Annual_Pct");

  const N = lines.length - 1;
  const dates   = new Array(N);
  const close   = new Float64Array(N);
  const ndxR    = new Float64Array(N);
  const rfArr   = new Float64Array(N);
  const vxnArr  = new Float64Array(N);
  const skew10  = new Float64Array(N);
  skew10.fill(NaN);

  let lastRf = 0.04, lastCl = 100;
  let lastSkew = NaN;
  const skewBuf = [];
  let skewStartIdx = -1;

  for (let i = 0; i < N; i++) {
    const c = lines[i + 1].split(",");
    const d = c[iDate].trim();
    dates[i] = d;
    const cl = parseFloat(c[iClose]);
    if (isFinite(cl) && cl > 0) lastCl = cl;
    close[i] = lastCl;
    const r = parseFloat(c[iRet]) / 100.0;
    ndxR[i] = isFinite(r) ? r : 0.0;
    const rf = parseFloat(c[iRf]) / 100.0;
    if (isFinite(rf)) lastRf = rf;
    rfArr[i] = lastRf;
    vxnArr[i] = vxnMap.has(d) ? vxnMap.get(d) : NaN;

    // Strictly t-1 10d rolling average of ^SKEW
    if (skewBuf.length >= 10) {
      let sSum = 0;
      for (let k = skewBuf.length - 10; k < skewBuf.length; k++) sSum += skewBuf[k];
      skew10[i] = sSum / 10.0;
      if (skewStartIdx < 0) skewStartIdx = i;
    }
    if (skewMap.has(d)) lastSkew = skewMap.get(d);
    if (isFinite(lastSkew)) skewBuf.push(lastSkew);
  }
  return { N, dates, close, ndxR, rfArr, vxnArr, skew10, skewStartIdx };
}

// Compute strictly causal t-1 signals (used for trading day t)
function buildSignals(data) {
  const { N, close, ndxR, rfArr, vxnArr } = data;
  const sigDual   = new Float64Array(N);
  const sigKf     = new Float64Array(N);
  const sigKfFast = new Float64Array(N);
  const sigVxnH   = new Float64Array(N);
  const sigEwma60 = new Float64Array(N);
  const sigDownKf = new Float64Array(N);
  const ma200     = new Float64Array(N);
  const eqIdx     = new Float64Array(N + 1);
  const rfIdx     = new Float64Array(N + 1);
  eqIdx[0] = 1.0; rfIdx[0] = 1.0;

  let s5 = 0, sq5 = 0, s10 = 0, sq10 = 0, s21 = 0, sq21 = 0, s125 = 0, sq125 = 0, sCl200 = 0, downSq10 = 0;
  let hv21 = 0.20, hv125 = 0.20;
  let kfX = Math.log(0.22), kfP = 0.05;
  let kfVal = Math.exp(kfX + 0.5 * kfP);
  const mom5 = chi2LogStdMoments(5);
  let kfFX = Math.log(0.22), kfFP = 0.05;
  let kfFVal = Math.exp(kfFX + 0.5 * kfFP);
  let vxnEma = NaN;
  const a5 = 2.0 / 6.0;

  // EWMA 60d (AQR Moskowitz-Ooi-Pedersen 2012, delta=60/61)
  const ewmaDelta = 60.0 / 61.0, ewmaAlpha = 1.0 - ewmaDelta;
  let ewmaMean = 0.0, ewmaVar = (0.20 / SQRT252) ** 2;

  // S6a: Downside Semivariance Adaptive Log-KF (10d, eff_w=6 -> a=2.5, causal mean-ratio aligned)
  const downMom = chi2LogStdMoments(6);
  let dKfX = Math.log(0.22), dKfP = 0.05;
  let sumRefKf = 0, sumRawDown = 0, calCnt = 0;

  for (let i = 0; i < N; i++) {
    if (i >= 21) { const m = s21 / 21; hv21 = Math.sqrt(Math.max(0, (sq21 - 21 * m * m) / 20)) * SQRT252; }
    if (i >= 125) { const m = s125 / 125; hv125 = Math.sqrt(Math.max(0, (sq125 - 125 * m * m) / 124)) * SQRT252; }
    if (i >= 200) ma200[i] = sCl200 / 200;
    if (i >= 1 && isFinite(vxnArr[i - 1])) {
      vxnEma = isFinite(vxnEma) ? (a5 * vxnArr[i - 1] + (1 - a5) * vxnEma) : vxnArr[i - 1];
    }
    if (i >= 5) {
      const m5 = s5 / 5;
      const hv5 = Math.max(0.02, Math.sqrt(Math.max(0, (sq5 - 5 * m5 * m5) / 4)) * SQRT252);
      const z5 = Math.log(hv5) - mom5.bias;
      const fxPred = Math.log(0.22) + 0.98 * (kfFX - Math.log(0.22));
      let fpPred = 0.98 * 0.98 * kfFP + 0.0040;
      const fInnov = z5 - fxPred;
      let fS = fpPred + mom5.R;
      if (Math.abs(fInnov) > 2.0 * Math.sqrt(fS)) {
        fpPred = 0.98 * 0.98 * kfFP + 0.0040 * 10.0;
        fS = fpPred + mom5.R;
      }
      const fK = fpPred / fS;
      kfFX = fxPred + fK * fInnov;
      kfFP = (1.0 - fK) * fpPred;
      kfFVal = Math.max(0.04, Math.min(2.50, Math.exp(kfFX + 0.5 * kfFP)));
    }
    if (i >= 10) {
      const m10 = s10 / 10;
      const hv10 = Math.max(0.02, Math.sqrt(Math.max(0, (sq10 - 10 * m10 * m10) / 9)) * SQRT252);
      const z = Math.log(hv10) - BIAS_10;
      const xPred = Math.log(0.22) + 0.98 * (kfX - Math.log(0.22));
      let pPred = 0.98 * 0.98 * kfP + 0.0005;
      const innov = z - xPred;
      let S = pPred + R_10;
      if (innov > 2.0 * Math.sqrt(S)) {
        pPred = 0.98 * 0.98 * kfP + 0.0005 * 25.0;
        S = pPred + R_10;
      }
      const K = pPred / S;
      kfX = xPred + K * innov;
      kfP = (1.0 - K) * pPred;
      kfVal = Math.max(0.04, Math.min(2.50, Math.exp(kfX + 0.5 * kfP)));

      // S6a Downside Semivariance KF (strictly causal t-1)
      const down10 = Math.max(0.03, Math.sqrt(Math.max(0, downSq10 / 10.0)) * SQRT252 * Math.SQRT2);
      const zd = Math.log(down10) - downMom.bias;
      const dxPred = Math.log(0.22) + 0.98 * (dKfX - Math.log(0.22));
      let dpPred = 0.98 * 0.98 * dKfP + 0.0005;
      const dInnov = zd - dxPred;
      let dS = dpPred + downMom.R;
      if (dInnov > 2.0 * Math.sqrt(dS)) {
        dpPred = 0.98 * 0.98 * dKfP + 0.0005 * 25.0;
        dS = dpPred + downMom.R;
      }
      const dK = dpPred / dS;
      dKfX = dxPred + dK * dInnov;
      dKfP = (1.0 - dK) * dpPred;
      const dRaw = Math.max(0.04, Math.min(2.50, Math.exp(dKfX + 0.5 * dKfP)));
      const scale = (calCnt >= 60 && sumRawDown > 1e-6) ? Math.max(0.75, Math.min(1.35, sumRefKf / sumRawDown)) : 1.0;
      sigDownKf[i] = Math.max(0.04, Math.min(2.50, dRaw * scale));
      sumRefKf += kfVal;
      sumRawDown += dRaw;
      calCnt++;
    } else {
      sigDownKf[i] = Math.max(0.04, Math.exp(dKfX + 0.5 * dKfP));
    }

    const dual = Math.max(hv21, hv125, 0.04);
    sigDual[i]   = dual;
    sigKf[i]     = kfVal;
    sigKfFast[i] = kfFVal;
    sigVxnH[i]   = isFinite(vxnEma) ? Math.max(vxnEma, dual) : dual;
    sigEwma60[i] = Math.max(0.04, Math.sqrt(Math.max(ewmaVar, 1e-12)) * SQRT252);

    const r = ndxR[i];
    const rfD = (i > 0 ? rfArr[i - 1] : rfArr[0]) / 252.0;
    eqIdx[i + 1] = eqIdx[i] * Math.max(1e-9, 1.0 + r);
    rfIdx[i + 1] = rfIdx[i] * Math.max(1e-9, 1.0 + rfD);

    ewmaMean = ewmaDelta * ewmaMean + ewmaAlpha * r;
    const ed = r - ewmaMean;
    ewmaVar = ewmaDelta * ewmaVar + ewmaAlpha * (ed * ed);

    s5 += r; sq5 += r * r; if (i >= 5) { const o = ndxR[i - 5]; s5 -= o; sq5 -= o * o; }
    s10 += r; sq10 += r * r; if (r < 0) downSq10 += r * r;
    if (i >= 10) { const o = ndxR[i - 10]; s10 -= o; sq10 -= o * o; if (o < 0) downSq10 -= o * o; }
    s21 += r; sq21 += r * r; if (i >= 21) { const o = ndxR[i - 21]; s21 -= o; sq21 -= o * o; }
    s125 += r; sq125 += r * r; if (i >= 125) { const o = ndxR[i - 125]; s125 -= o; sq125 -= o * o; }
    sCl200 += close[i]; if (i >= 200) sCl200 -= close[i - 200];
  }
  return { sigDual, sigKf, sigKfFast, sigVxnH, sigEwma60, sigDownKf, ma200, eqIdx, rfIdx };
}

function tsmomInd(sigs, i, h) {
  if (i < h) return 1.0;
  return (sigs.eqIdx[i] / sigs.eqIdx[i - h]) > (sigs.rfIdx[i] / sigs.rfIdx[i - h]) ? 1.0 : 0.0;
}

// Generic dynamic strategy simulator (strictly t-1 target Beta, 0.75% spread on w > 1)
function simDynamic(data, startIdx, endIdx, targetFn, delta, costBps, initW = 1.0) {
  const { ndxR, rfArr } = data;
  const spread = 0.0075, cost = costBps / 10000.0;
  let eq = 1.0, peak = 1.0, mdd = 0.0, w = initW;
  let sumW = 0, sumTO = 0, trades = 0, days = 0, sumEx = 0, sumExSq = 0;

  for (let i = startIdx; i < endIdx; i++) {
    const rfPrev = rfArr[i - 1];
    const tgt = targetFn(i, rfPrev);
    let tc = 0;
    if (Math.abs(tgt - w) >= delta) {
      const to = Math.abs(tgt - w);
      tc = to * cost;
      eq *= (1 - tc);
      sumTO += to;
      trades++;
      w = tgt;
    }
    const r = ndxR[i];
    const rfD = rfPrev / 252.0;
    const finD = w > 1 ? (w - 1) * (rfPrev + spread) / 252.0 : -(1 - w) * rfD;
    const portR = w * r - finD;
    const netR = (1 - tc) * (1 + portR) - 1;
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
  const mEx = sumEx / days;
  const sdEx = Math.sqrt(Math.max(1e-12, sumExSq / days - mEx * mEx));
  const sharpe = (mEx / sdEx) * SQRT252;
  const calmar = cagr / Math.abs(mdd);
  return { cagr, sharpe, calmar, mdd, avgBeta: sumW / days, tradesPerYr: trades / yrs, turnover: sumTO / yrs };
}

// Traditional Control 1: B1.2 Beta Drift (80% 1x + 20% 2x -> target Beta 1.20, min 5d cooldown)
function simBetaDrift(data, startIdx, endIdx, thr, costBps) {
  const { ndxR, rfArr } = data;
  const spread = 0.0075, cost = costBps / 10000.0;
  let v1 = 0.80, v2 = 0.20;
  let peak = 1.0, mdd = 0.0, sumW = 0, sumTO = 0, trades = 0, days = 0, sumEx = 0, sumExSq = 0;
  let cooldown = 0;

  for (let i = startIdx; i < endIdx; i++) {
    const rfPrev = rfArr[i - 1];
    const totBefore = v1 + v2;
    const curBeta = (v1 * 1.0 + v2 * 2.0) / totBefore;
    let tc = 0;
    if (cooldown <= 0 && Math.abs(curBeta - 1.20) >= thr) {
      const tgt1 = totBefore * 0.80, tgt2 = totBefore * 0.20;
      // 1x <-> 2x ETF rebalance requires selling one leg and buying the other (2-leg notional)
      const twoLegTo = (Math.abs(tgt1 - v1) + Math.abs(tgt2 - v2)) / totBefore;
      tc = twoLegTo * cost;
      const netTot = totBefore * (1 - tc);
      v1 = netTot * 0.80; v2 = netTot * 0.20;
      sumTO += twoLegTo; trades++; cooldown = 5;
    } else if (cooldown > 0) {
      cooldown--;
    }
    const r = ndxR[i];
    const r2 = 2 * r - (rfPrev + spread) / 252.0;
    const totPre = v1 + v2;
    const effW = (v1 + 2 * v2) / totPre;
    v1 = Math.max(0, v1 * (1 + r));
    v2 = Math.max(0, v2 * (1 + r2));
    const totAfter = v1 + v2;
    const netR = (1 - tc) * (totAfter / totPre) - 1;
    if (totAfter > peak) peak = totAfter;
    const dd = totAfter / peak - 1;
    if (dd < mdd) mdd = dd;
    const ex = netR - rfPrev / 252.0;
    sumEx += ex; sumExSq += ex * ex;
    sumW += effW; days++;
  }
  const yrs = days / 252.0;
  const cagr = Math.pow(v1 + v2, 1 / yrs) - 1;
  const mEx = sumEx / days;
  const sdEx = Math.sqrt(Math.max(1e-12, sumExSq / days - mEx * mEx));
  return { cagr, sharpe: (mEx / sdEx) * SQRT252, calmar: cagr / Math.abs(mdd), mdd, avgBeta: sumW / days, tradesPerYr: trades / yrs, turnover: sumTO / yrs };
}

// Traditional Control 2: 433 Smart Rebalancing (40% 1x, 30% 2x, 30% Cash; annual 252d check)
function simSmart433(data, startIdx, endIdx, gainPct, downPct, costBps) {
  const { ndxR, rfArr } = data;
  const spread = 0.0075, cost = costBps / 10000.0;
  let v1 = 0.40, v2 = 0.30, vc = 0.30;
  let ys2 = v2;
  let peak = 1.0, mdd = 0.0, sumW = 0, sumTO = 0, trades = 0, days = 0, sumEx = 0, sumExSq = 0;

  for (let i = startIdx; i < endIdx; i++) {
    const rfPrev = rfArr[i - 1];
    let tc = 0;
    if (days > 0 && days % 252 === 0) {
      const tot = v1 + v2 + vc;
      let deltaV2 = 0;
      if (v2 > ys2) {
        deltaV2 = -(v2 - ys2) * gainPct; // lock gains into cash
      } else if (v2 < ys2 && vc > 0) {
        deltaV2 = Math.min(vc, tot * downPct); // buy dip from cash
      }
      if (Math.abs(deltaV2) > 1e-6) {
        const to = Math.abs(deltaV2) / tot;
        tc = to * cost;
        v2 += deltaV2;
        vc -= deltaV2;
        const scale = 1 - tc;
        v1 *= scale; v2 *= scale; vc *= scale;
        sumTO += to; trades++;
      }
      ys2 = v2;
    }
    const r = ndxR[i];
    const rfD = rfPrev / 252.0;
    const r2 = 2 * r - (rfPrev + spread) / 252.0;
    const totPre = v1 + v2 + vc;
    const effW = (v1 + 2 * v2) / totPre;
    v1 = Math.max(0, v1 * (1 + r));
    v2 = Math.max(0, v2 * (1 + r2));
    vc = vc * (1 + rfD);
    const totAfter = v1 + v2 + vc;
    const netR = (1 - tc) * (totAfter / totPre) - 1;
    if (totAfter > peak) peak = totAfter;
    const dd = totAfter / peak - 1;
    if (dd < mdd) mdd = dd;
    const ex = netR - rfD;
    sumEx += ex; sumExSq += ex * ex;
    sumW += effW; days++;
  }
  const yrs = days / 252.0;
  const cagr = Math.pow(v1 + v2 + vc, 1 / yrs) - 1;
  const mEx = sumEx / days;
  const sdEx = Math.sqrt(Math.max(1e-12, sumExSq / days - mEx * mEx));
  return { cagr, sharpe: (mEx / sdEx) * SQRT252, calmar: cagr / Math.abs(mdd), mdd, avgBeta: sumW / days, tradesPerYr: trades / yrs, turnover: sumTO / yrs };
}

function rkTarget(sig, rf, mu, k, lMax) {
  const v = sig * sig, sp = 0.0075;
  const wc = Math.max(0, k * (mu - rf) / v);
  const wl = Math.max(0, k * (mu - rf - sp) / v);
  return Math.max(0, Math.min(lMax, wc <= 1 ? wc : (wl > 1 ? wl : 1)));
}
function rloTarget(sig, rf, mu, sr, lMax) {
  const d = sr * sig, sp = 0.0075;
  const wc = Math.max(0, (mu - rf) / d);
  const wl = Math.max(0, (mu - rf - sp) / d);
  return Math.max(0, Math.min(lMax, wc <= 1 ? wc : (wl > 1 ? wl : 1)));
}

function printSweep(title, rows, defaultIdx, pm25Indices) {
  console.log(`\n### ${title}`);
  console.log("Param              | CAGR(5bp) | CAGR(20bp) | Sh(5bp) | Sh(20bp) | Calmar |  MDD   | Avgβ  | TO%");
  for (let i = 0; i < rows.length; i++) {
    const [lbl, r5, r20] = rows[i];
    const mark = i === defaultIdx ? "*" : " ";
    console.log(
      `${(mark + lbl).padEnd(18)} | ${(r5.cagr*100).toFixed(2).padStart(8)}% | ${(r20.cagr*100).toFixed(2).padStart(9)}% | ${r5.sharpe.toFixed(3).padStart(7)} | ${r20.sharpe.toFixed(3).padStart(8)} | ${r5.calmar.toFixed(3).padStart(6)} | ${(r5.mdd*100).toFixed(1).padStart(5)}% | ${r5.avgBeta.toFixed(2)}× | ${(r5.turnover*100).toFixed(0).padStart(4)}%`
    );
  }
  const b5 = rows[defaultIdx][1], b20 = rows[defaultIdx][2];
  let maxSh5 = 0, maxMdd5 = 0, maxSh20 = 0, maxMdd20 = 0;
  for (const idx of pm25Indices) {
    const r5 = rows[idx][1], r20 = rows[idx][2];
    maxSh5  = Math.max(maxSh5,  b5.sharpe  - r5.sharpe);
    maxMdd5 = Math.max(maxMdd5, (b5.mdd    - r5.mdd)  * 100);
    maxSh20  = Math.max(maxSh20,  b20.sharpe - r20.sharpe);
    maxMdd20 = Math.max(maxMdd20, (b20.mdd   - r20.mdd) * 100);
  }
  const pass5 = maxSh5 <= 0.05 && maxMdd5 <= 10.0;
  const pass20 = maxSh20 <= 0.05 && maxMdd20 <= 10.0;
  const pass = pass5 && pass20;
  console.log(`=> ±25% Plateau Gate (ΔSh≤0.05, ΔMDD≤10pp): 5bp(ΔSh=${maxSh5.toFixed(3)}, ΔMDD=${maxMdd5.toFixed(1)}pp) | 20bp(ΔSh=${maxSh20.toFixed(3)}, ΔMDD=${maxMdd20.toFixed(1)}pp) -> ${pass ? "PASS" : "FAIL"}`);
}

function runBatch1(data, sigs) {
  const s1986 = data.dates.findIndex(d => d >= "1986-09-25");
  const s1990 = data.skewStartIdx >= 0 ? data.skewStartIdx : data.dates.findIndex(d => d >= "1990-01-16");
  const s2001 = data.dates.findIndex(d => d >= "2001-01-24");
  const end = data.N;

  console.log(`=== TRACK A — BATCH 1 (Full S0–S6b): Core Forecast & Risk Parameter Sensitivity (NDX ${data.dates[s1986]} ~ ${data.dates[end - 1]}) ===`);
  const bh1 = simDynamic(data, s1986, end, () => 1.0, 99, 5, 1.0);
  const bh2 = simDynamic(data, s1986, end, () => 2.0, 99, 5, 2.0);
  console.log(`[S0a] 1× NDX B&H (zero-param): CAGR=${(bh1.cagr*100).toFixed(2)}% | Sh=${bh1.sharpe.toFixed(3)} | Cal=${bh1.calmar.toFixed(3)} | MDD=${(bh1.mdd*100).toFixed(1)}%`);
  console.log(`[S0b] 2× NDX B&H (zero-param): CAGR=${(bh2.cagr*100).toFixed(2)}% | Sh=${bh2.sharpe.toFixed(3)} | Cal=${bh2.calmar.toFixed(3)} | MDD=${(bh2.mdd*100).toFixed(1)}%`);

  // 1. S2b: Rate-Kelly (1D KF raw, k=0.50) vs mu
  const mus = [0.08, 0.10, 0.12, 0.14, 0.16, 0.20];
  printSweep("1. [S2b] Rate-Kelly (1D KF raw, k=0.50) — sweep μ (default 16%)",
    mus.map(mu => [`μ=${(mu*100).toFixed(0)}%`,
      simDynamic(data, s1986, end, (i, rf) => rkTarget(sigs.sigKf[i], rf, mu, 0.50, 1.60), 0.15, 5),
      simDynamic(data, s1986, end, (i, rf) => rkTarget(sigs.sigKf[i], rf, mu, 0.50, 1.60), 0.15, 20)
    ]), 4, [2, 3, 5]); // 12%, 14%, 20% = ±25% of 16%

  // 2. S2a: Rate-Kelly (Dual-HV, k=0.50) vs mu
  printSweep("2. [S2a] Rate-Kelly (Dual-HV, k=0.50) — sweep μ (default 16%)",
    mus.map(mu => [`μ=${(mu*100).toFixed(0)}%`,
      simDynamic(data, s1986, end, (i, rf) => rkTarget(sigs.sigDual[i], rf, mu, 0.50, 1.60), 0.15, 5),
      simDynamic(data, s1986, end, (i, rf) => rkTarget(sigs.sigDual[i], rf, mu, 0.50, 1.60), 0.15, 20)
    ]), 4, [2, 3, 5]);

  // 3. S2m: Moreira-Muir (1D KF raw) vs c (exact ±25%: 0.055 * 0.75 = 0.04125, 0.055 * 1.25 = 0.06875)
  const cs = [0.035, 0.04125, 0.055, 0.06875, 0.075];
  printSweep("3. [S2m] Moreira-Muir 1/σ² (1D KF raw) — sweep c (default 0.055)",
    cs.map(c => [`c=${c.toFixed(5).replace(/0+$/, "").replace(/\.$/, "")}`,
      simDynamic(data, s1986, end, (i) => Math.max(0, Math.min(1.60, c / (sigs.sigKf[i] ** 2))), 0.15, 5),
      simDynamic(data, s1986, end, (i) => Math.max(0, Math.min(1.60, c / (sigs.sigKf[i] ** 2))), 0.15, 20)
    ]), 2, [1, 3]);

  // 4. S4: Rate-Lo (Dual-HV) vs SR & mu
  const srs = [0.50, 0.65, 0.80];
  printSweep("4a. [S4] Rate-Lo (Dual-HV, μ=16%) — sweep SR (default 0.65)",
    srs.map(sr => [`SR=${sr.toFixed(2)}`,
      simDynamic(data, s1986, end, (i, rf) => rloTarget(sigs.sigDual[i], rf, 0.16, sr, 1.60), 0.15, 5),
      simDynamic(data, s1986, end, (i, rf) => rloTarget(sigs.sigDual[i], rf, 0.16, sr, 1.60), 0.15, 20)
    ]), 1, [0, 2]);
  printSweep("4b. [S4] Rate-Lo (Dual-HV, SR=0.65) — sweep μ (default 16%)",
    [0.10, 0.12, 0.16, 0.20].map(mu => [`μ=${(mu*100).toFixed(0)}%`,
      simDynamic(data, s1986, end, (i, rf) => rloTarget(sigs.sigDual[i], rf, mu, 0.65, 1.60), 0.15, 5),
      simDynamic(data, s1986, end, (i, rf) => rloTarget(sigs.sigDual[i], rf, mu, 0.65, 1.60), 0.15, 20)
    ]), 2, [1, 3]);

  // 5. S3a / S3b: Lo Dual 防禦 & 成長 + Lo KF 成長 vs sigma_tgt
  const tgts = [0.15, 0.20, 0.25, 0.30];
  printSweep("5a. [S3a] Lo Dual 防禦 (L_max=1.2×) — sweep σ_tgt (default 20%)",
    tgts.map(vt => [`σ_tgt=${(vt*100).toFixed(0)}%`,
      simDynamic(data, s1986, end, (i) => Math.max(0, Math.min(1.20, vt / sigs.sigDual[i])), 0.15, 5),
      simDynamic(data, s1986, end, (i) => Math.max(0, Math.min(1.20, vt / sigs.sigDual[i])), 0.15, 20)
    ]), 1, [0, 2]);
  printSweep("5b. [S3a] Lo Dual 成長 (L_max=1.6×) — sweep σ_tgt (default 28%)",
    [0.21, 0.28, 0.35].map(vt => [`σ_tgt=${(vt*100).toFixed(0)}%`,
      simDynamic(data, s1986, end, (i) => Math.max(0, Math.min(1.60, vt / sigs.sigDual[i])), 0.15, 5),
      simDynamic(data, s1986, end, (i) => Math.max(0, Math.min(1.60, vt / sigs.sigDual[i])), 0.15, 20)
    ]), 1, [0, 2]);
  printSweep("5c. [S3b] Lo KF 成長 (1D KF raw, L_max=1.6×) — sweep σ_tgt (default 28%)",
    [0.21, 0.28, 0.35].map(vt => [`σ_tgt=${(vt*100).toFixed(0)}%`,
      simDynamic(data, s1986, end, (i) => Math.max(0, Math.min(1.60, vt / sigs.sigKf[i])), 0.15, 5),
      simDynamic(data, s1986, end, (i) => Math.max(0, Math.min(1.60, vt / sigs.sigKf[i])), 0.15, 20)
    ]), 1, [0, 2]);

  // 6. S5a / S5b: AQR TSMOM
  printSweep("6a. [S5a] AQR TSMOM 252d (EWMA60, L=1.6×) — sweep σ_tgt (default 24%)",
    [0.18, 0.24, 0.30].map(vt => [`σ_tgt=${(vt*100).toFixed(0)}%`,
      simDynamic(data, s1986, end, (i) => tsmomInd(sigs, i, 252) * Math.max(0, Math.min(1.60, vt / sigs.sigEwma60[i])), 0.15, 5),
      simDynamic(data, s1986, end, (i) => tsmomInd(sigs, i, 252) * Math.max(0, Math.min(1.60, vt / sigs.sigEwma60[i])), 0.15, 20)
    ]), 1, [0, 2]);
  printSweep("6b. [S5a] AQR TSMOM (EWMA60, σ=24%) — sweep lookback h (default 252d)",
    [126, 189, 252, 315].map(h => [`h=${h}d`,
      simDynamic(data, s1986, end, (i) => tsmomInd(sigs, i, h) * Math.max(0, Math.min(1.60, 0.24 / sigs.sigEwma60[i])), 0.15, 5),
      simDynamic(data, s1986, end, (i) => tsmomInd(sigs, i, h) * Math.max(0, Math.min(1.60, 0.24 / sigs.sigEwma60[i])), 0.15, 20)
    ]), 2, [1, 3]);
  printSweep("6c. [S5b] AQR Multi-TSMOM 21/63/252 (1D KF raw, L=1.6×) — sweep σ_tgt (default 24%)",
    [0.18, 0.24, 0.30].map(vt => [`σ_tgt=${(vt*100).toFixed(0)}%`,
      simDynamic(data, s1986, end, (i) => {
        const mb = (tsmomInd(sigs, i, 21) + tsmomInd(sigs, i, 63) + tsmomInd(sigs, i, 252)) / 3.0;
        return mb * Math.max(0, Math.min(1.60, vt / sigs.sigKf[i]));
      }, 0.15, 5),
      simDynamic(data, s1986, end, (i) => {
        const mb = (tsmomInd(sigs, i, 21) + tsmomInd(sigs, i, 63) + tsmomInd(sigs, i, 252)) / 3.0;
        return mb * Math.max(0, Math.min(1.60, vt / sigs.sigKf[i]));
      }, 0.15, 20)
    ]), 1, [0, 2]);

  // 7. S6a / S6b: Downside Semivariance KF & ^SKEW Guardrail
  printSweep("7a. [S6a] Rate-Kelly (Down-KF-Smooth↑, k=0.50) — sweep μ (default 16%)",
    [0.10, 0.12, 0.14, 0.16, 0.20].map(mu => [`μ=${(mu*100).toFixed(0)}%`,
      simDynamic(data, s1986, end, (i, rf) => rkTarget(sigs.sigDownKf[i], rf, mu, 0.50, 1.60), 0.15, 5),
      simDynamic(data, s1986, end, (i, rf) => rkTarget(sigs.sigDownKf[i], rf, mu, 0.50, 1.60), 0.15, 20)
    ]), 3, [1, 2, 4]);
  printSweep(`7b. [S6b] Rate-Kelly (1D KF raw) + ^SKEW 護欄 (${data.dates[s1990]}~2026) — sweep thresh (default 140)`,
    [125, 130, 140, 150, 160, 999].map(th => [th === 999 ? "無護欄(∞)" : `SKEW>${th}`,
      simDynamic(data, s1990, end, (i, rf) => {
        const cap = (isFinite(data.skew10[i]) && data.skew10[i] > th) ? 1.0 : 1.60;
        return rkTarget(sigs.sigKf[i], rf, 0.16, 0.50, cap);
      }, 0.15, 5),
      simDynamic(data, s1990, end, (i, rf) => {
        const cap = (isFinite(data.skew10[i]) && data.skew10[i] > th) ? 1.0 : 1.60;
        return rkTarget(sigs.sigKf[i], rf, 0.16, 0.50, cap);
      }, 0.15, 20)
    ]), 2, [1, 3]);

  // 8. Phase 1-2 Extra Candidates: MA200 & VXN-EMA5-Hybrid
  const bms = [0.00, 0.25, 0.50, 0.75, 1.00];
  printSweep("8. [MA200] MA200 × Lo Dual (28%/1.6×) — sweep bearMult (default 0.50)",
    bms.map(bm => [`bear=${bm.toFixed(2)}`,
      simDynamic(data, s1986, end, (i) => {
        const base = Math.max(0, Math.min(1.60, 0.28 / sigs.sigDual[i]));
        return (sigs.ma200[i] > 0 && data.close[i - 1] < sigs.ma200[i]) ? base * bm : base;
      }, 0.15, 5),
      simDynamic(data, s1986, end, (i) => {
        const base = Math.max(0, Math.min(1.60, 0.28 / sigs.sigDual[i]));
        return (sigs.ma200[i] > 0 && data.close[i - 1] < sigs.ma200[i]) ? base * bm : base;
      }, 0.15, 20)
    ]), 2, [1, 3]);

  printSweep("9. [VXN-H] VXN-EMA5-Hybrid Rate-Kelly (2001–26) — sweep μ (default 16%)",
    [0.10, 0.12, 0.16, 0.20].map(mu => [`μ=${(mu*100).toFixed(0)}%`,
      simDynamic(data, s2001, end, (i, rf) => rkTarget(sigs.sigVxnH[i], rf, mu, 0.50, 1.60), 0.15, 5),
      simDynamic(data, s2001, end, (i, rf) => rkTarget(sigs.sigVxnH[i], rf, mu, 0.50, 1.60), 0.15, 20)
    ]), 2, [1, 3]);

  // 10. Traditional Controls: S1a B1.2 Beta Drift & S1b 433 Smart Rebalancing
  const thrs = [0.03, 0.05, 0.10, 0.15, 0.20];
  printSweep("10. [S1a] B1.2 Beta Drift — sweep ±thr (default ±0.05)",
    thrs.map(t => [`±${t.toFixed(2)}`,
      simBetaDrift(data, s1986, end, t, 5),
      simBetaDrift(data, s1986, end, t, 20)
    ]), 1, [0, 2]);

  const s433Combos = [[0.20,0.02],[0.30,0.02],[0.40,0.02],[0.30,0.05],[0.30,0.10]];
  printSweep("11. [S1b] 433 聰明再平衡 — sweep ↑gain / ↓down (default ↑30%/↓2%)",
    s433Combos.map(([g, d]) => [`↑${(g*100).toFixed(0)}%/↓${(d*100).toFixed(0)}%`,
      simSmart433(data, s1986, end, g, d, 5),
      simSmart433(data, s1986, end, g, d, 20)
    ]), 1, [0, 2, 3]);
}

function printBatch2Sweep(title, rows, defaultIdx, pmIndices) {
  console.log(`\n### ${title}`);
  console.log("Delta    | CAGR(5bp) | CAGR(20bp) | Δ20bp  | Sh(5bp) | Sh(20bp) |  MDD   | Tr/Y | TO%");
  for (let i = 0; i < rows.length; i++) {
    const [lbl, r5, r20] = rows[i];
    const mark = i === defaultIdx ? "*" : " ";
    const drag = (r20.cagr - r5.cagr) * 100;
    console.log(
      `${(mark + lbl).padEnd(8)} | ${(r5.cagr*100).toFixed(2).padStart(8)}% | ${(r20.cagr*100).toFixed(2).padStart(9)}% | ${drag.toFixed(2).padStart(5)}pp | ${r5.sharpe.toFixed(3).padStart(7)} | ${r20.sharpe.toFixed(3).padStart(8)} | ${(r5.mdd*100).toFixed(1).padStart(5)}% | ${r5.tradesPerYr.toFixed(1).padStart(4)} | ${(r5.turnover*100).toFixed(0).padStart(4)}%`
    );
  }
  const b5 = rows[defaultIdx][1], b20 = rows[defaultIdx][2];
  let maxSh5 = 0, maxMdd5 = 0, maxSh20 = 0, maxMdd20 = 0;
  for (const idx of pmIndices) {
    const r5 = rows[idx][1], r20 = rows[idx][2];
    maxSh5  = Math.max(maxSh5,  b5.sharpe  - r5.sharpe);
    maxMdd5 = Math.max(maxMdd5, (b5.mdd    - r5.mdd)  * 100);
    maxSh20  = Math.max(maxSh20,  b20.sharpe - r20.sharpe);
    maxMdd20 = Math.max(maxMdd20, (b20.mdd   - r20.mdd) * 100);
  }
  const pass = (maxSh5 <= 0.05 && maxMdd5 <= 10.0) && (maxSh20 <= 0.05 && maxMdd20 <= 10.0);
  console.log(`=> Deadband Plateau (δ=0.10..0.20, ΔSh≤0.05, ΔMDD≤10pp): 5bp(ΔSh=${maxSh5.toFixed(3)}, ΔMDD=${maxMdd5.toFixed(1)}pp) | 20bp(ΔSh=${maxSh20.toFixed(3)}, ΔMDD=${maxMdd20.toFixed(1)}pp) -> ${pass ? "PASS" : "FAIL"}`);
}

function runBatch2(data, sigs) {
  const s1986 = data.dates.findIndex(d => d >= "1986-09-25");
  const s2001 = data.dates.findIndex(d => d >= "2001-01-24");
  const end = data.N;
  const deltas = [0.05, 0.10, 0.15, 0.20, 0.25, 0.30];

  console.log(`=== TRACK A — BATCH 2: Trigger Deadband δ & Whipsaw Cost Curve (NDX ${data.dates[s1986]} ~ ${data.dates[end - 1]}) ===`);
  const sweepDelta = (title, sIdx, targetFn) => {
    printBatch2Sweep(title,
      deltas.map(d => [`δ=${(d*100).toFixed(0).padStart(2)}%`,
        simDynamic(data, sIdx, end, targetFn, d, 5),
        simDynamic(data, sIdx, end, targetFn, d, 20)
      ]), 2, [1, 3]); // default δ=15%, plateau check δ=10% & δ=20% (±33%)
  };

  sweepDelta("1. [S2b] Rate-Kelly (1D KF-Smooth↑ raw, k=0.50)", s1986, (i, rf) => rkTarget(sigs.sigKf[i], rf, 0.16, 0.50, 1.60));
  sweepDelta("2. [S2b-F] Rate-Kelly (1D KF-Fast 5d, k=0.50)", s1986, (i, rf) => rkTarget(sigs.sigKfFast[i], rf, 0.16, 0.50, 1.60));
  sweepDelta("3. [S2a] Rate-Kelly (Dual-HV, k=0.50)", s1986, (i, rf) => rkTarget(sigs.sigDual[i], rf, 0.16, 0.50, 1.60));
  sweepDelta("4. [S2m] Moreira-Muir 1/σ² (1D KF raw, c=0.055)", s1986, (i) => Math.max(0, Math.min(1.60, 0.055 / (sigs.sigKf[i] ** 2))));
  sweepDelta("5. [S4] Rate-Lo (Dual-HV, SR=0.65)", s1986, (i, rf) => rloTarget(sigs.sigDual[i], rf, 0.16, 0.65, 1.60));
  sweepDelta("6. [S3a] Lo Dual 防禦 (20%/1.2×)", s1986, (i) => Math.max(0, Math.min(1.20, 0.20 / sigs.sigDual[i])));
  sweepDelta("7. [S3a] Lo Dual 成長 (28%/1.6×)", s1986, (i) => Math.max(0, Math.min(1.60, 0.28 / sigs.sigDual[i])));
  sweepDelta("8. [VXN-H] VXN-EMA5-Hybrid Rate-Kelly (2001–26)", s2001, (i, rf) => rkTarget(sigs.sigVxnH[i], rf, 0.16, 0.50, 1.60));
  sweepDelta("9. [S5a] AQR TSMOM 252d (EWMA60, 24%/1.6×)", s1986, (i) => tsmomInd(sigs, i, 252) * Math.max(0, Math.min(1.60, 0.24 / sigs.sigEwma60[i])));
  sweepDelta("10. [S5b] AQR Multi-TSMOM 21/63/252 (1D KF raw, 24%/1.6×)", s1986, (i) => {
    const mb = (tsmomInd(sigs, i, 21) + tsmomInd(sigs, i, 63) + tsmomInd(sigs, i, 252)) / 3.0;
    return mb * Math.max(0, Math.min(1.60, 0.24 / sigs.sigKf[i]));
  });
  sweepDelta("11. [MA200] MA200 × Lo Dual (28%/1.6×, bear=0.50)", s1986, (i) => {
    const base = Math.max(0, Math.min(1.60, 0.28 / sigs.sigDual[i]));
    return (sigs.ma200[i] > 0 && data.close[i - 1] < sigs.ma200[i]) ? base * 0.50 : base;
  });
}

function buildCustomKf(data, { phi = 0.98, qBase = 0.0005, qMult = 25.0, sigmaBar = 0.22, expandingBar = false, rObs = R_10 } = {}) {
  const { N, ndxR } = data;
  const out = new Float64Array(N);
  let s10 = 0, sq10 = 0;
  let kfX = Math.log(sigmaBar), kfP = 0.05;
  let kfVal = Math.exp(kfX + 0.5 * kfP);
  let sumZ = 0, cntZ = 0;

  for (let i = 0; i < N; i++) {
    if (i >= 10) {
      const m10 = s10 / 10;
      const hv10 = Math.max(0.02, Math.sqrt(Math.max(0, (sq10 - 10 * m10 * m10) / 9)) * SQRT252);
      const z = Math.log(hv10) - BIAS_10;
      const xBar = (expandingBar && cntZ >= 60) ? (sumZ / cntZ) : Math.log(sigmaBar);
      const xPred = xBar + phi * (kfX - xBar);
      let pPred = phi * phi * kfP + qBase;
      const innov = z - xPred;
      let S = pPred + rObs;
      if (innov > 2.0 * Math.sqrt(S)) {
        pPred = phi * phi * kfP + qBase * qMult;
        S = pPred + rObs;
      }
      const K = pPred / S;
      kfX = xPred + K * innov;
      kfP = (1.0 - K) * pPred;
      kfVal = Math.max(0.04, Math.min(2.50, Math.exp(kfX + 0.5 * kfP)));
      sumZ += z; cntZ++;
    }
    out[i] = kfVal;
    const r = ndxR[i];
    s10 += r; sq10 += r * r;
    if (i >= 10) { const o = ndxR[i - 10]; s10 -= o; sq10 -= o * o; }
  }
  return out;
}

function buildCustomDual(data, wShort, wLong) {
  const { N, ndxR } = data;
  const out = new Float64Array(N);
  let sS = 0, sqS = 0, sL = 0, sqL = 0;
  let hvS = 0.20, hvL = 0.20;
  for (let i = 0; i < N; i++) {
    if (i >= wShort) { const m = sS / wShort; hvS = Math.sqrt(Math.max(0, (sqS - wShort * m * m) / (wShort - 1))) * SQRT252; }
    if (i >= wLong)  { const m = sL / wLong;  hvL = Math.sqrt(Math.max(0, (sqL - wLong * m * m) / (wLong - 1))) * SQRT252; }
    out[i] = Math.max(hvS, hvL, 0.04);
    const r = ndxR[i];
    sS += r; sqS += r * r; if (i >= wShort) { const o = ndxR[i - wShort]; sS -= o; sqS -= o * o; }
    sL += r; sqL += r * r; if (i >= wLong)  { const o = ndxR[i - wLong];  sL -= o; sqL -= o * o; }
  }
  return out;
}

function buildCustomMa(data, wMa) {
  const { N, close } = data;
  const out = new Float64Array(N);
  let s = 0;
  for (let i = 0; i < N; i++) {
    if (i >= wMa) out[i] = s / wMa;
    s += close[i];
    if (i >= wMa) s -= close[i - wMa];
  }
  return out;
}

function buildCustomVxnH(data, sigDual, emaDays) {
  const { N, vxnArr } = data;
  const out = new Float64Array(N);
  const alpha = 2.0 / (emaDays + 1.0);
  let ema = NaN;
  for (let i = 0; i < N; i++) {
    if (i >= 1 && isFinite(vxnArr[i - 1])) {
      ema = (emaDays <= 1 || !isFinite(ema)) ? vxnArr[i - 1] : (alpha * vxnArr[i - 1] + (1 - alpha) * ema);
    }
    out[i] = isFinite(ema) ? Math.max(ema, sigDual[i]) : sigDual[i];
  }
  return out;
}

function runBatch3(data, sigs) {
  const s1986 = data.dates.findIndex(d => d >= "1986-09-25");
  const s2001 = data.dates.findIndex(d => d >= "2001-01-24");
  const end = data.N;

  console.log(`=== TRACK A — BATCH 3: Estimator & Filter Internal Parameter Plateaus (NDX ${data.dates[s1986]} ~ ${data.dates[end - 1]}) ===`);
  const evalKf = (opts) => {
    const sk = buildCustomKf(data, opts);
    return [
      simDynamic(data, s1986, end, (i, rf) => rkTarget(sk[i], rf, 0.16, 0.50, 1.60), 0.15, 5),
      simDynamic(data, s1986, end, (i, rf) => rkTarget(sk[i], rf, 0.16, 0.50, 1.60), 0.15, 20),
    ];
  };

  // 1a. KF phi
  printSweep("1a. [S2b] 1D KF-Smooth↑ — sweep φ (default 0.98)",
    [0.95, 0.97, 0.98, 0.99, 0.995].map(phi => [`φ=${phi.toFixed(3)}`, ...evalKf({ phi })]),
    2, [1, 3]);

  // 1b. KF Q_base
  printSweep("1b. [S2b] 1D KF-Smooth↑ — sweep Q_base (default 0.0005)",
    [0.0002, 0.00035, 0.0005, 0.00075, 0.0010, 0.0020].map(qBase => [`Q=${qBase.toFixed(5)}`, ...evalKf({ qBase })]),
    2, [1, 3]);

  // 1c. KF Q_mult
  printSweep("1c. [S2b] 1D KF-Smooth↑ — sweep Q_mult (default 25×; 1× = no crisis jump)",
    [1, 10, 15, 25, 40, 50].map(qMult => [`Q_mult=${qMult}×`, ...evalKf({ qMult })]),
    3, [2, 4]);

  // 1d. KF X_BAR
  const xBars = [
    ["σ̄=15%", { sigmaBar: 0.15 }],
    ["σ̄=18%", { sigmaBar: 0.18 }],
    ["σ̄=22%", { sigmaBar: 0.22 }],
    ["σ̄=26%", { sigmaBar: 0.26 }],
    ["σ̄=30%", { sigmaBar: 0.30 }],
    ["expanding(causal)", { sigmaBar: 0.22, expandingBar: true }],
  ];
  printSweep("1d. [S2b] 1D KF-Smooth↑ — sweep X_BAR / σ̄ (default 22%)",
    xBars.map(([lbl, opts]) => [lbl, ...evalKf(opts)]),
    2, [1, 3, 5]);

  // 1e. KF R_10 (Exact vs Live 2x diagnostic per LESSONS_LEARNED §5.2)
  printSweep("1e. [S2b] 1D KF-Smooth↑ — diagnostic R_10 (exact 0.06218 vs live 0.12436)",
    [
      ["R=0.03109 (0.5×)", { rObs: R_10 * 0.5 }],
      ["R=0.06218 (exact)", { rObs: R_10 }],
      ["R=0.12436 (live)", { rObs: R_10 * 2.0 }],
    ].map(([lbl, opts]) => [lbl, ...evalKf(opts)]),
    1, [0, 2]);

  // 2. Dual-HV (short x long) windows
  const dualPairs = [
    [10, 63], [10, 125], [10, 250],
    [21, 63], [21, 125], [21, 250],
    [30, 63], [30, 125], [30, 250],
  ];
  printSweep("2. [S2a] Rate-Kelly (Dual-HV) — sweep (short, long) windows (default 21d/125d)",
    dualPairs.map(([ws, wl]) => {
      const sd = buildCustomDual(data, ws, wl);
      return [`(${ws}d, ${wl}d)`,
        simDynamic(data, s1986, end, (i, rf) => rkTarget(sd[i], rf, 0.16, 0.50, 1.60), 0.15, 5),
        simDynamic(data, s1986, end, (i, rf) => rkTarget(sd[i], rf, 0.16, 0.50, 1.60), 0.15, 20),
      ];
    }), 4, [1, 3, 5, 7]);

  // 3. MA length on MA x Lo Dual
  printSweep("3. [MA] MA × Lo Dual (28%/1.6×, bear=0.50) — sweep MA length (default 200d)",
    [100, 150, 200, 250].map(w => {
      const ma = buildCustomMa(data, w);
      const fn = (i) => {
        const base = Math.max(0, Math.min(1.60, 0.28 / sigs.sigDual[i]));
        return (ma[i] > 0 && data.close[i - 1] < ma[i]) ? base * 0.50 : base;
      };
      return [`MA=${w}d`, simDynamic(data, s1986, end, fn, 0.15, 5), simDynamic(data, s1986, end, fn, 0.15, 20)];
    }), 2, [1, 3]);

  // 4. VXN-EMA days (2001-2026)
  printSweep("4. [VXN-H] VXN-EMA-Hybrid Rate-Kelly (2001–26) — sweep EMA days (default 5d)",
    [1, 3, 5, 7, 10].map(d => {
      const sv = buildCustomVxnH(data, sigs.sigDual, d);
      return [`EMA=${d}d`,
        simDynamic(data, s2001, end, (i, rf) => rkTarget(sv[i], rf, 0.16, 0.50, 1.60), 0.15, 5),
        simDynamic(data, s2001, end, (i, rf) => rkTarget(sv[i], rf, 0.16, 0.50, 1.60), 0.15, 20),
      ];
    }), 2, [1, 3]);
}

const argIdx = process.argv.indexOf("--batch");
const batch = argIdx >= 0 ? Number(process.argv[argIdx + 1]) : 1;
const data = loadNdxVxnSkew();
const sigs = buildSignals(data);

if (batch === 1) {
  runBatch1(data, sigs);
} else if (batch === 2) {
  runBatch2(data, sigs);
} else if (batch === 3) {
  runBatch3(data, sigs);
} else {
  console.error("Supported batches currently: --batch 1 | 2 | 3 (Batch 4 will be added next)");
  process.exit(1);
}
