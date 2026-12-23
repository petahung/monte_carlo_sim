#!/usr/bin/env node
/**
 * P0 Phase 4 Parity Diagnostic: R_10 = 0.12436255 (legacy 0.5*ψ₁) vs 0.06218128 (exact 0.25*ψ₁)
 * Strictly t-1 causal; 1x/2x/Cash ETF engine matching index.html (0.95% 2x ER, 0.75% spread, 5/20 bps).
 */
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const BIAS_10 = -0.05760323520651889;
const R_OLD   =  0.12436255151734016; // legacy 0.5 * trigamma(4.5)
const R_EXACT =  0.06218127575867008; // exact 0.25 * trigamma(4.5)
const SQRT252 = Math.sqrt(252);

const CRISES = [
  ["1987 Black Mon",  "1987-10-01", "1987-12-31"],
  ["2000–02 DotCom",  "2000-03-24", "2002-10-09"],
  ["2008 GFC",        "2007-10-31", "2009-03-09"],
  ["2020 COVID",      "2020-02-19", "2020-03-23"],
  ["2022 Rate Hike",  "2021-11-19", "2022-12-28"],
];

function loadNdx() {
  const lines = fs.readFileSync(path.join(__dirname, "..", "data", "ndx_leveraged.csv"), "utf8").trim().split(/\r?\n/);
  const hdr = lines[0].split(",").map(s => s.trim());
  const idx = k => hdr.indexOf(k);
  const [iD, iR1, iR2, iRfA, iRfD] = ["Date", "NDX_DailyReturn", "NDX2L_Adj_DailyReturn", "RF_Annual_Pct", "RF_Daily_Pct"].map(idx);
  const N = lines.length - 1;
  const dates = new Array(N), r1 = new Float64Array(N), r2 = new Float64Array(N), rfA = new Float64Array(N), rfD = new Float64Array(N);
  for (let i = 0; i < N; i++) {
    const c = lines[i + 1].split(",");
    dates[i] = c[iD].trim();
    r1[i]  = parseFloat(c[iR1]) / 100;
    r2[i]  = parseFloat(c[iR2]) / 100;
    rfA[i] = parseFloat(c[iRfA]) / 100;
    rfD[i] = parseFloat(c[iRfD]) / 100;
    if (!isFinite(r1[i]) || !isFinite(r2[i]) || !isFinite(rfA[i])) throw new Error(`Bad row ${i + 1}`);
  }
  return { N, dates, r1, r2, rfA, rfD };
}

function runKfSeries(r1, rObs) {
  const N = r1.length, sig = new Float64Array(N);
  let x = Math.log(0.22), P = 0.05, val = Math.exp(x + 0.5 * P);
  for (let i = 0; i < N; i++) {
    if (i >= 10) {
      let s = 0, ss = 0;
      for (let k = i - 10; k < i; k++) s += r1[k];
      const m = s / 10;
      for (let k = i - 10; k < i; k++) { const d = r1[k] - m; ss += d * d; }
      const hv10 = Math.max(0.02, Math.sqrt(ss / 9) * SQRT252);
      const z = Math.log(hv10) - BIAS_10;
      const xP = Math.log(0.22) + 0.98 * (x - Math.log(0.22));
      let pP = 0.98 * 0.98 * P + 0.0005, e = z - xP, S = pP + rObs;
      if (e > 2.0 * Math.sqrt(S)) { pP = 0.98 * 0.98 * P + 0.0005 * 25.0; S = pP + rObs; }
      const K = pP / S;
      x = xP + K * e; P = (1 - K) * pP;
      val = Math.max(0.04, Math.min(2.50, Math.exp(x + 0.5 * P)));
    }
    sig[i] = val;
  }
  return sig;
}

function rkTarget(sig, rf) {
  const v = sig * sig, wc = Math.max(0, 0.50 * (0.16 - rf) / v), wl = Math.max(0, 0.50 * (0.16 - rf - 0.0075) / v);
  return Math.max(0, Math.min(1.60, wc <= 1 ? wc : (wl > 1 ? wl : 1)));
}

function simEtf(D, sig, sIdx, costBps) {
  const N = D.N, cost = costBps / 1e4;
  let v1 = 100, v2 = 0, vc = 0, peak = 100, mdd = 0, trades = 0, toSum = 0;
  let sumEx = 0, sumEx2 = 0, sumB = 0;
  const eq = new Float64Array(N), beta = new Float64Array(N), tgtArr = new Float64Array(N);
  let prevTv = 100;
  for (let i = sIdx; i < N; i++) {
    const gross = v1 + v2 + vc;
    const tgt = rkTarget(sig[i], D.rfA[i - 1]);
    tgtArr[i] = tgt;
    const curB = (v1 + 2 * v2) / gross;
    if (i === sIdx || Math.abs(tgt - curB) >= 0.15) {
      const t1 = tgt <= 1 ? tgt : 2 - tgt, t2 = tgt <= 1 ? 0 : tgt - 1, tc = tgt <= 1 ? 1 - tgt : 0;
      const toAbs = 0.5 * (Math.abs(gross * t1 - v1) + Math.abs(gross * t2 - v2) + Math.abs(gross * tc - vc));
      const g2 = i === sIdx ? gross : Math.max(0, gross - toAbs * cost);
      v1 = g2 * t1; v2 = g2 * t2; vc = g2 * tc;
      if (i > sIdx) { trades++; toSum += toAbs / gross; }
    }
    v1 = Math.max(0, v1 * (1 + D.r1[i]));
    v2 = Math.max(0, v2 * (1 + D.r2[i]));
    vc *= (1 + D.rfD[i]);
    const tv = Math.max(1e-9, v1 + v2 + vc), b = (v1 + 2 * v2) / tv;
    eq[i] = tv; beta[i] = b; sumB += b;
    const rp = tv / prevTv - 1, ex = rp - D.rfD[i];
    sumEx += ex; sumEx2 += ex * ex; prevTv = tv;
    if (tv > peak) peak = tv;
    const dd = tv / peak - 1; if (dd < mdd) mdd = dd;
  }
  const days = N - sIdx, yrs = days / 252, cagr = Math.pow(prevTv / 100, 1 / yrs) - 1;
  const m = sumEx / days, sd = Math.sqrt(Math.max(1e-12, sumEx2 / days - m * m));
  return { cagr, sharpe: (m / sd) * SQRT252, calmar: cagr / Math.abs(mdd), mdd, avgBeta: sumB / days, tradesPerYr: trades / yrs, to: toSum / yrs, eq, beta, tgtArr };
}

function crisisStats(D, sim, sd, ed) {
  const si = D.dates.findIndex(d => d >= sd);
  let ei = D.dates.length - 1;
  for (let i = si; i < D.dates.length; i++) if (D.dates[i] <= ed) ei = i;
  let peak = sim.eq[si], mdd = 0, minB = 9, d10 = null, d75 = null;
  for (let i = si; i <= ei; i++) {
    if (sim.eq[i] > peak) peak = sim.eq[i];
    const dd = sim.eq[i] / peak - 1; if (dd < mdd) mdd = dd;
    if (sim.beta[i] < minB) minB = sim.beta[i];
    if (d10 === null && sim.beta[i] <= 1.00) d10 = i - si;
    if (d75 === null && sim.beta[i] <= 0.75) d75 = i - si;
  }
  return { ret: sim.eq[ei] / sim.eq[si] - 1, mdd, minB, d10, d75 };
}

const D = loadNdx();
const s86 = D.dates.findIndex(d => d >= "1986-09-25");
const sigOld = runKfSeries(D.r1, R_OLD);
const sigNew = runKfSeries(D.r1, R_EXACT);

const old5 = simEtf(D, sigOld, s86, 5), old20 = simEtf(D, sigOld, s86, 20);
const new5 = simEtf(D, sigNew, s86, 5), new20 = simEtf(D, sigNew, s86, 20);

console.log("=== 1. FULL-PERIOD 1x/2x ETF ENGINE COMPARISON (1986-09-25 ~ " + D.dates[D.N - 1] + ") ===");
for (const [lbl, r5, r20] of [["Legacy R=0.12436", old5, old20], ["Exact  R=0.06218", new5, new20]]) {
  console.log(`${lbl} | CAGR(5/20bp): ${(r5.cagr*100).toFixed(2)}% / ${(r20.cagr*100).toFixed(2)}% | Sh(5/20bp): ${r5.sharpe.toFixed(3)} / ${r20.sharpe.toFixed(3)} | Cal: ${r5.calmar.toFixed(3)} | MDD: ${(r5.mdd*100).toFixed(1)}% | Avgβ: ${r5.avgBeta.toFixed(3)}× | Tr/Y: ${r5.tradesPerYr.toFixed(1)} | TO: ${(r5.to*100).toFixed(0)}%`);
}

// Target Beta delta distribution
const diffs = [], absDiffs = [];
for (let i = s86; i < D.N; i++) { const d = new5.tgtArr[i] - old5.tgtArr[i]; diffs.push(d); absDiffs.push(Math.abs(d)); }
absDiffs.sort((a, b) => a - b);
const mean = arr => arr.reduce((a, b) => a + b, 0) / arr.length;
const pct = (arr, p) => arr[Math.min(arr.length - 1, Math.floor(p * arr.length))];
console.log(`\n=== 2. DAILY TARGET BETA DELTA (Exact - Legacy, N=${diffs.length}) ===`);
console.log(`mean Δβ=${mean(diffs).toFixed(4)} | mean |Δβ|=${mean(absDiffs).toFixed(4)} | P50=${pct(absDiffs, 0.5).toFixed(4)} | P90=${pct(absDiffs, 0.9).toFixed(4)} | P99=${pct(absDiffs, 0.99).toFixed(4)} | max=${absDiffs[absDiffs.length - 1].toFixed(4)}`);
const last = D.N - 1;
console.log(`Latest (${D.dates[last]}): Legacy σ=${(sigOld[last]*100).toFixed(2)}% tgtβ=${old5.tgtArr[last].toFixed(3)}× | Exact σ=${(sigNew[last]*100).toFixed(2)}% tgtβ=${new5.tgtArr[last].toFixed(3)}× (Δβ=${(new5.tgtArr[last]-old5.tgtArr[last]).toFixed(3)}×)`);

console.log("\n=== 3. 5 HISTORICAL CRISIS DE-LEVERAGING SPEED REPLAY ===");
console.log("Crisis           | Legacy Ret/MDD/minβ  | ≤1.0×/≤0.75× | Exact  Ret/MDD/minβ  | ≤1.0×/≤0.75× | Δd(≤0.75×)");
for (const [name, sd, ed] of CRISES) {
  const co = crisisStats(D, old5, sd, ed), cn = crisisStats(D, new5, sd, ed);
  const fmtD = x => x === null ? "未達" : `${x}d`;
  const dd75 = (co.d75 !== null && cn.d75 !== null) ? `${cn.d75 - co.d75 >= 0 ? "+" : ""}${cn.d75 - co.d75}d` : "N/A";
  console.log(`${name.padEnd(16)} | ${(co.ret*100).toFixed(1).padStart(5)}%/${(co.mdd*100).toFixed(1).padStart(5)}%/${co.minB.toFixed(2)}× | ${fmtD(co.d10).padStart(5)}/${fmtD(co.d75).padStart(5)} | ${(cn.ret*100).toFixed(1).padStart(5)}%/${(cn.mdd*100).toFixed(1).padStart(5)}%/${cn.minB.toFixed(2)}× | ${fmtD(cn.d10).padStart(5)}/${fmtD(cn.d75).padStart(5)} | ${dd75}`);
}

// 4. 3-way Parity Check: gas/BetaMonitor.gs vs index.html vs exact Node engine
const gasSrc = fs.readFileSync(path.join(__dirname, "..", "gas", "BetaMonitor.gs"), "utf8");
const idxSrc = fs.readFileSync(path.join(__dirname, "..", "index.html"), "utf8");
const csvText = fs.readFileSync(path.join(__dirname, "..", "data", "ndx_leveraged.csv"), "utf8");
const ctx = { Logger: { log() {} } };
vm.createContext(ctx);
vm.runInContext(gasSrc, ctx);
const gasKf = vm.runInContext("KF_CONST", ctx);
// Pass CSV minus last row so GAS end-of-file signal (i=N-1) matches sigNew[N-1] (t-1 for last date)
const csvMinus1 = csvText.trim().split(/\r?\n/).slice(0, -1).join("\n");
const gasRes = vm.runInContext("computeMarketSignalsFromCsv_", ctx)(csvMinus1);
const gasDiff = Math.abs(gasRes.sigma_kf_sb - sigNew[D.N - 1]);
const idxMatches = [...idxSrc.matchAll(/KF_R_10\s*=\s*([0-9.]+)/g)].map(m => Number(m[1]));
console.log(`\n=== 4. 3-WAY PARITY ASSERTION ===`);
console.log(`gas/BetaMonitor.gs R_10=${gasKf.R_10} | gas σ=${(gasRes.sigma_kf_sb*100).toFixed(6)}% vs exact σ=${(sigNew[D.N-1]*100).toFixed(6)}% | absDiff=${gasDiff.toExponential(3)}`);
console.log(`index.html KF_R_10 occurrences: [${idxMatches.join(", ")}]`);
if (!isFinite(gasDiff) || Math.abs(gasKf.R_10 - R_EXACT) > 1e-15 || gasDiff > 1e-12 || idxMatches.length !== 2 || idxMatches.some(v => Math.abs(v - R_EXACT) > 1e-15)) {
  throw new Error("PARITY ASSERTION FAILED");
}
console.log("=> 3-WAY PARITY: PASS (0.000% drift across GAS, index.html & exact Node engine)");
