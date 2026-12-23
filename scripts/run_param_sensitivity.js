#!/usr/bin/env node
// Track A (Batches 1-3): strictly t-1 causal sensitivity suite; exact chi2 log-std moments; 5/20 bps dual gate.
const fs = require("fs"), path = require("path"), S252 = Math.sqrt(252);
const digamma = x => { let r = 0; while (x < 8) { r -= 1 / x; x++; } const i = 1 / x, j = i * i; return r + Math.log(x) - 0.5 * i - j * (1/12 - j * (1/120 - j * (1/252 - j/240))); };
const trigamma = x => { let r = 0; while (x < 8) { r += 1 / (x * x); x++; } const i = 1 / x, j = i * i; return r + i + 0.5 * j + j * i * (1/6 - j * (1/30 - j * (1/42 - j/30))); };
const chi2Mom = w => { const a = 0.5 * (w - 1); return { bias: 0.5 * (digamma(a) - Math.log(a)), R: 0.25 * trigamma(a) }; };
const M10 = chi2Mom(10); // bias=-0.057603235, R=0.062181276

function loadData() {
  const dir = path.join(__dirname, "..", "data");
  const rMap = (f, sc, lo, hi) => { const m = new Map(), p = path.join(dir, f); if (!fs.existsSync(p)) return m; for (const l of fs.readFileSync(p, "utf8").trim().split(/\r?\n/).slice(1)) { const [d, raw] = l.split(","), v = parseFloat(raw) / sc; if (d && isFinite(v) && v >= lo && v <= hi) m.set(d.trim(), v); } return m; };
  const vxnM = rMap("vxn_history.csv", 100, 0.01, 2.5), skwM = rMap("skew_history.csv", 1, 80, 250);
  const ls = fs.readFileSync(path.join(dir, "ndx_leveraged.csv"), "utf8").trim().split(/\r?\n/), h = ls[0].split(",").map(s => s.trim());
  const [iD, iC, iR, iF] = ["Date", "NDX_Close", "NDX_DailyReturn", "RF_Annual_Pct"].map(k => h.indexOf(k)), N = ls.length - 1;
  const dates = new Array(N), close = new Float64Array(N), ndxR = new Float64Array(N), rfArr = new Float64Array(N), vxnArr = new Float64Array(N), skew10 = new Float64Array(N).fill(NaN);
  let lRf = NaN, lCl = NaN, lSk = NaN, skewStartIdx = -1; const sBuf = [];
  for (let i = 0; i < N; i++) {
    const c = ls[i + 1].split(","), d = c[iD].trim(), cl = parseFloat(c[iC]), r = parseFloat(c[iR]) / 100, rf = parseFloat(c[iF]) / 100;
    if (isFinite(cl) && cl > 0) lCl = cl; if (isFinite(rf)) lRf = rf;
    if (!isFinite(lCl) || !isFinite(lRf)) throw new Error(`Invalid CSV row ${i + 1}`);
    dates[i] = d; close[i] = lCl; ndxR[i] = isFinite(r) ? r : 0; rfArr[i] = lRf; vxnArr[i] = vxnM.has(d) ? vxnM.get(d) : NaN;
    if (sBuf.length >= 10) { let s = 0; for (let k = sBuf.length - 10; k < sBuf.length; k++) s += sBuf[k]; skew10[i] = s / 10; if (skewStartIdx < 0) skewStartIdx = i; }
    if (skwM.has(d)) lSk = skwM.get(d); if (isFinite(lSk)) sBuf.push(lSk);
  }
  return { N, dates, close, ndxR, rfArr, vxnArr, skew10, skewStartIdx };
}
function laggedHv(r, w, down = false) {
  const N = r.length, out = new Float64Array(N).fill(0.2);
  for (let i = w; i < N; i++) {
    if (down) { let ss = 0; for (let k = i - w; k < i; k++) if (r[k] < 0) ss += r[k] * r[k]; out[i] = Math.max(0.03, Math.sqrt(ss / w) * S252 * Math.SQRT2); }
    else { let s = 0, ss = 0; for (let k = i - w; k < i; k++) s += r[k]; const m = s / w; for (let k = i - w; k < i; k++) { const d = r[k] - m; ss += d * d; } out[i] = Math.max(0.02, Math.sqrt(ss / (w - 1)) * S252); }
  }
  return out;
}
function buildKf(obs, { w = 10, effW = w, phi = 0.98, qBase = 0.0005, qMult = 25, sigmaBar = 0.22, expBar = false, sym = false, rObs = null, refKf = null } = {}) {
  const N = obs.length, out = new Float64Array(N), mom = chi2Mom(effW), R = rObs ?? mom.R;
  let x = Math.log(sigmaBar), P = 0.05, val = Math.exp(x + 0.5 * P), sZ = 0, nZ = 0, sRef = 0, sRaw = 0, nC = 0;
  for (let i = 0; i < N; i++) {
    if (i >= w) {
      const z = Math.log(Math.max(obs[i], 0.02)) - mom.bias, xb = (expBar && nZ >= 60) ? sZ / nZ : Math.log(sigmaBar), xP = xb + phi * (x - xb);
      let pP = phi * phi * P + qBase, e = z - xP, S = pP + R;
      if ((sym ? Math.abs(e) : e) > 2 * Math.sqrt(S)) { pP = phi * phi * P + qBase * qMult; S = pP + R; }
      const K = pP / S; x = xP + K * e; P = (1 - K) * pP; val = Math.max(0.04, Math.min(2.5, Math.exp(x + 0.5 * P))); sZ += z; nZ++;
      if (refKf) { const sc = (nC >= 60 && sRaw > 1e-6) ? Math.max(0.75, Math.min(1.35, sRef / sRaw)) : 1; out[i] = Math.max(0.04, Math.min(2.5, val * sc)); sRef += refKf[i]; sRaw += val; nC++; continue; }
    }
    out[i] = val;
  }
  return out;
}
const buildDual = (r, ws, wl) => { const a = laggedHv(r, ws), b = laggedHv(r, wl), o = new Float64Array(r.length); for (let i = 0; i < o.length; i++) o[i] = Math.max(a[i], b[i], 0.04); return o; };
const buildMa = (cl, w) => { const o = new Float64Array(cl.length); for (let i = w; i < cl.length; i++) { let s = 0; for (let k = i - w; k < i; k++) s += cl[k]; o[i] = s / w; } return o; };
const buildVxnH = (v, dual, d) => { const o = new Float64Array(v.length), a = 2 / (d + 1); let e = NaN; for (let i = 0; i < o.length; i++) { if (i >= 1 && isFinite(v[i - 1])) e = (d <= 1 || !isFinite(e)) ? v[i - 1] : a * v[i - 1] + (1 - a) * e; o[i] = isFinite(e) ? Math.max(e, dual[i]) : dual[i]; } return o; };
function buildSignals(D) {
  const { N, close, ndxR, rfArr, vxnArr } = D, hv5 = laggedHv(ndxR, 5), hv10 = laggedHv(ndxR, 10), dn10 = laggedHv(ndxR, 10, true);
  const sigDual = buildDual(ndxR, 21, 125), sigKf = buildKf(hv10), sigKfF = buildKf(hv5, { w: 5, qBase: 0.004, qMult: 10, sym: true });
  const sigDnKf = buildKf(dn10, { w: 10, effW: 6, refKf: sigKf }), sigVxnH = buildVxnH(vxnArr, sigDual, 5), ma200 = buildMa(close, 200);
  const sigEwma = new Float64Array(N), eqI = new Float64Array(N + 1), rfI = new Float64Array(N + 1); eqI[0] = 1; rfI[0] = 1; let em = 0, ev = (0.2 / S252) ** 2;
  for (let i = 0; i < N; i++) {
    sigEwma[i] = Math.max(0.04, Math.sqrt(Math.max(ev, 1e-12)) * S252);
    const r = ndxR[i], rfD = (i > 0 ? rfArr[i - 1] : rfArr[0]) / 252; eqI[i + 1] = eqI[i] * Math.max(1e-9, 1 + r); rfI[i + 1] = rfI[i] * Math.max(1e-9, 1 + rfD);
    em = (60/61) * em + (1/61) * r; ev = (60/61) * ev + (1/61) * (r - em) ** 2;
  }
  return { hv10, sigDual, sigKf, sigKfF, sigDnKf, sigVxnH, sigEwma, ma200, eqI, rfI };
}
const tsm = (s, i, h) => (i < h || (s.eqI[i] / s.eqI[i - h]) > (s.rfI[i] / s.rfI[i - h])) ? 1 : 0;
const mkStat = (eq, n, mdd, sE, sE2, sW, sTO, tr) => { const y = n / 252, cagr = Math.pow(eq, 1 / y) - 1, m = sE / n, sd = Math.sqrt(Math.max(1e-12, sE2 / n - m * m)); return { cagr, sharpe: (m / sd) * S252, calmar: cagr / Math.abs(mdd), mdd, avgBeta: sW / n, tradesPerYr: tr / y, turnover: sTO / y }; };
// Strictly t-1 linear-financing simulator (single tc deduction on eq; netR used for Sharpe only)
function simDyn(D, sI, eI, fn, dlt, bps, w0 = 1) {
  const { ndxR, rfArr } = D, c = bps / 1e4; let eq = 1, pk = 1, mdd = 0, w = w0, sW = 0, sTO = 0, tr = 0, n = 0, sE = 0, sE2 = 0;
  for (let i = sI; i < eI; i++) {
    const rf = rfArr[i - 1], tgt = fn(i, rf); let tc = 0;
    if (Math.abs(tgt - w) >= dlt) { const to = Math.abs(tgt - w); tc = to * c; eq *= (1 - tc); sTO += to; tr++; w = tgt; }
    const r = ndxR[i], rfD = rf / 252, pR = w * r - (w > 1 ? (w - 1) * (rf + 0.0075) / 252 : -(1 - w) * rfD);
    eq *= (1 + pR); const ex = (1 - tc) * (1 + pR) - 1 - rfD;
    if (eq > pk) pk = eq; if (eq / pk - 1 < mdd) mdd = eq / pk - 1; sE += ex; sE2 += ex * ex; sW += w; n++;
  }
  return mkStat(eq, n, mdd, sE, sE2, sW, sTO, tr);
}
// S1a B1.2 Beta Drift (2-leg notional cost on 1x<->2x swap)
function simDrift(D, sI, eI, thr, bps) {
  const { ndxR, rfArr } = D, c = bps / 1e4; let v1 = 0.8, v2 = 0.2, pk = 1, mdd = 0, sW = 0, sTO = 0, tr = 0, n = 0, sE = 0, sE2 = 0, cd = 0;
  for (let i = sI; i < eI; i++) {
    const rf = rfArr[i - 1], t0 = v1 + v2; let tc = 0;
    if (cd <= 0 && Math.abs((v1 + 2 * v2) / t0 - 1.2) >= thr) { const to2 = (Math.abs(t0 * 0.8 - v1) + Math.abs(t0 * 0.2 - v2)) / t0; tc = to2 * c; const net = t0 * (1 - tc); v1 = net * 0.8; v2 = net * 0.2; sTO += to2; tr++; cd = 5; } else if (cd > 0) cd--;
    const r = ndxR[i], r2 = 2 * r - (rf + 0.0075) / 252, pre = v1 + v2, ew = (v1 + 2 * v2) / pre;
    v1 = Math.max(0, v1 * (1 + r)); v2 = Math.max(0, v2 * (1 + r2)); const aft = v1 + v2, ex = (1 - tc) * (aft / pre) - 1 - rf / 252;
    if (aft > pk) pk = aft; if (aft / pk - 1 < mdd) mdd = aft / pk - 1; sE += ex; sE2 += ex * ex; sW += ew; n++;
  }
  return mkStat(v1 + v2, n, mdd, sE, sE2, sW, sTO, tr);
}
// S1b 433 Smart Rebalancing (annual 252d check)
function sim433(D, sI, eI, gP, dP, bps) {
  const { ndxR, rfArr } = D, c = bps / 1e4; let v1 = 0.4, v2 = 0.3, vc = 0.3, ys2 = 0.3, pk = 1, mdd = 0, sW = 0, sTO = 0, tr = 0, n = 0, sE = 0, sE2 = 0;
  for (let i = sI; i < eI; i++) {
    const rf = rfArr[i - 1]; let tc = 0;
    if (n > 0 && n % 252 === 0) { const tot = v1 + v2 + vc, d2 = v2 > ys2 ? -(v2 - ys2) * gP : (v2 < ys2 && vc > 0 ? Math.min(vc, tot * dP) : 0); if (Math.abs(d2) > 1e-6) { const to = Math.abs(d2) / tot; tc = to * c; v2 += d2; vc -= d2; v1 *= 1 - tc; v2 *= 1 - tc; vc *= 1 - tc; sTO += to; tr++; } ys2 = v2; }
    const r = ndxR[i], rfD = rf / 252, r2 = 2 * r - (rf + 0.0075) / 252, pre = v1 + v2 + vc, ew = (v1 + 2 * v2) / pre;
    v1 = Math.max(0, v1 * (1 + r)); v2 = Math.max(0, v2 * (1 + r2)); vc *= 1 + rfD; const aft = v1 + v2 + vc, ex = (1 - tc) * (aft / pre) - 1 - rfD;
    if (aft > pk) pk = aft; if (aft / pk - 1 < mdd) mdd = aft / pk - 1; sE += ex; sE2 += ex * ex; sW += ew; n++;
  }
  return mkStat(v1 + v2 + vc, n, mdd, sE, sE2, sW, sTO, tr);
}

const rk = (s, rf, mu, k = 0.5, L = 1.6) => { const v = s * s, wc = Math.max(0, k * (mu - rf) / v), wl = Math.max(0, k * (mu - rf - 0.0075) / v); return Math.max(0, Math.min(L, wc <= 1 ? wc : (wl > 1 ? wl : 1))); };
const rlo = (s, rf, mu, sr, L = 1.6) => { const d = sr * s, wc = Math.max(0, (mu - rf) / d), wl = Math.max(0, (mu - rf - 0.0075) / d); return Math.max(0, Math.min(L, wc <= 1 ? wc : (wl > 1 ? wl : 1))); };
const ev = (D, sI, eI, fn, d = 0.15) => [simDyn(D, sI, eI, fn, d, 5), simDyn(D, sI, eI, fn, d, 20)];
const f2 = (x, w = 8) => (x * 100).toFixed(2).padStart(w) + "%";

function pSweep(t, rows, dI, pmI, b2 = false) {
  console.log(`\n### ${t}\n` + (b2 ? "Delta | CAGR5/20 | Δ20bp | Sh5/20 | MDD | Tr/Y | TO%" : "Param | CAGR5/20 | Sh5/20 | Cal | MDD | β | TO%"));
  rows.forEach(([l, a, b], i) => {
    const m = i === dI ? "*" : " ";
    console.log(b2
      ? `${(m + l).padEnd(7)} | ${f2(a.cagr, 6)}/${f2(b.cagr, 6)} | ${((b.cagr - a.cagr) * 100).toFixed(2)}pp | ${a.sharpe.toFixed(3)}/${b.sharpe.toFixed(3)} | ${(a.mdd * 100).toFixed(1)}% | ${a.tradesPerYr.toFixed(1)} | ${(a.turnover * 100).toFixed(0)}%`
      : `${(m + l).padEnd(15)} | ${f2(a.cagr, 6)}/${f2(b.cagr, 6)} | ${a.sharpe.toFixed(3)}/${b.sharpe.toFixed(3)} | ${a.calmar.toFixed(3)} | ${(a.mdd * 100).toFixed(1)}% | ${a.avgBeta.toFixed(2)}× | ${(a.turnover * 100).toFixed(0)}%`);
  });
  const b5 = rows[dI][1], b20 = rows[dI][2];
  let s5 = 0, m5 = 0, s20 = 0, m20 = 0;
  for (const k of pmI) { const a = rows[k][1], b = rows[k][2]; s5 = Math.max(s5, b5.sharpe - a.sharpe); m5 = Math.max(m5, (b5.mdd - a.mdd) * 100); s20 = Math.max(s20, b20.sharpe - b.sharpe); m20 = Math.max(m20, (b20.mdd - b.mdd) * 100); }
  console.log(`=> Gate: 5bp(${s5.toFixed(3)},${m5.toFixed(1)}pp) 20bp(${s20.toFixed(3)},${m20.toFixed(1)}pp) -> ${s5 <= 0.05 && m5 <= 10 && s20 <= 0.05 && m20 <= 10 ? "PASS" : "FAIL"}`);
}

function runB1(D, S) {
  const s86 = D.dates.findIndex(d => d >= "1986-09-25"), s90 = D.skewStartIdx, s01 = D.dates.findIndex(d => d >= "2001-01-24"), E = D.N, U = [0.08, 0.1, 0.12, 0.14, 0.16, 0.2];
  for (const [t, w] of [["S0a 1×", 1], ["S0b 2×", 2]]) { const b = simDyn(D, s86, E, () => w, 99, 5, w); console.log(`[${t}] ${(b.cagr*100).toFixed(2)}% Sh=${b.sharpe.toFixed(3)} Cal=${b.calmar.toFixed(3)} MDD=${(b.mdd*100).toFixed(1)}%`); }
  const mb = i => (tsm(S, i, 21) + tsm(S, i, 63) + tsm(S, i, 252)) / 3;
  const maF = (ma, bm) => i => { const x = Math.min(1.6, 0.28 / S.sigDual[i]); return (ma[i] > 0 && D.close[i - 1] < ma[i]) ? x * bm : x; };
  pSweep("1. S2b RK-KF", U.map(u => [`μ=${u*100}%`, ...ev(D, s86, E, (i, r) => rk(S.sigKf[i], r, u))]), 4, [2, 3, 5]);
  pSweep("2. S2a RK-Dual", U.map(u => [`μ=${u*100}%`, ...ev(D, s86, E, (i, r) => rk(S.sigDual[i], r, u))]), 4, [2, 3, 5]);
  pSweep("3. S2m MM-KF ±25%", [0.035, 0.04125, 0.055, 0.06875, 0.075].map(c => [`c=${c}`, ...ev(D, s86, E, i => Math.min(1.6, c / S.sigKf[i] ** 2))]), 2, [1, 3]);
  pSweep("4a. S4 RateLo SR", [0.5, 0.65, 0.8].map(s => [`SR=${s.toFixed(2)}`, ...ev(D, s86, E, (i, r) => rlo(S.sigDual[i], r, 0.16, s))]), 1, [0, 2]);
  pSweep("4b. S4 RateLo μ", [0.1, 0.12, 0.16, 0.2].map(u => [`μ=${u*100}%`, ...ev(D, s86, E, (i, r) => rlo(S.sigDual[i], r, u, 0.65))]), 2, [1, 3]);
  pSweep("5a. S3a Lo1.2", [0.15, 0.2, 0.25, 0.3].map(v => [`σ=${v*100}%`, ...ev(D, s86, E, i => Math.min(1.2, v / S.sigDual[i]))]), 1, [0, 2]);
  pSweep("5b. S3a Lo1.6", [0.21, 0.28, 0.35].map(v => [`σ=${v*100}%`, ...ev(D, s86, E, i => Math.min(1.6, v / S.sigDual[i]))]), 1, [0, 2]);
  pSweep("5c. S3b LoKF", [0.21, 0.28, 0.35].map(v => [`σ=${v*100}%`, ...ev(D, s86, E, i => Math.min(1.6, v / S.sigKf[i]))]), 1, [0, 2]);
  pSweep("6a. S5a TSMOM σ", [0.18, 0.24, 0.3].map(v => [`σ=${v*100}%`, ...ev(D, s86, E, i => tsm(S, i, 252) * Math.min(1.6, v / S.sigEwma[i]))]), 1, [0, 2]);
  pSweep("6b. S5a TSMOM h", [126, 189, 252, 315].map(h => [`h=${h}d`, ...ev(D, s86, E, i => tsm(S, i, h) * Math.min(1.6, 0.24 / S.sigEwma[i]))]), 2, [1, 3]);
  pSweep("6c. S5b MultiTS", [0.18, 0.24, 0.3].map(v => [`σ=${v*100}%`, ...ev(D, s86, E, i => mb(i) * Math.min(1.6, v / S.sigKf[i]))]), 1, [0, 2]);
  pSweep("7a. S6a DownKF", [0.1, 0.12, 0.14, 0.16, 0.2].map(u => [`μ=${u*100}%`, ...ev(D, s86, E, (i, r) => rk(S.sigDnKf[i], r, u))]), 3, [1, 2, 4]);
  pSweep(`7b. S6b SKEW`, [125, 130, 140, 150, 160, 999].map(t => [t === 999 ? "∞" : `>${t}`, ...ev(D, s90, E, (i, r) => rk(S.sigKf[i], r, 0.16, 0.5, (isFinite(D.skew10[i]) && D.skew10[i] > t) ? 1 : 1.6))]), 2, [1, 3]);
  pSweep("8. MA200×Lo", [0, 0.25, 0.5, 0.75, 1].map(b => [`b=${b}`, ...ev(D, s86, E, maF(S.ma200, b))]), 2, [1, 3]);
  pSweep("9. VXN-EMA5", [0.1, 0.12, 0.16, 0.2].map(u => [`μ=${u*100}%`, ...ev(D, s01, E, (i, r) => rk(S.sigVxnH[i], r, u))]), 2, [1, 3]);
  pSweep("10. S1a Drift", [0.03, 0.05, 0.1, 0.15, 0.2].map(t => [`±${t}`, simDrift(D, s86, E, t, 5), simDrift(D, s86, E, t, 20)]), 1, [0, 2]);
  pSweep("11. S1b 433", [[0.2,0.02],[0.3,0.02],[0.4,0.02],[0.3,0.05],[0.3,0.1]].map(([g, d]) => [`${g*100}/${d*100}`, sim433(D, s86, E, g, d, 5), sim433(D, s86, E, g, d, 20)]), 1, [0, 2, 3]);
}

function runB2(D, S) {
  const s86 = D.dates.findIndex(d => d >= "1986-09-25"), s01 = D.dates.findIndex(d => d >= "2001-01-24"), E = D.N, ds = [0.05, 0.1, 0.15, 0.2, 0.25, 0.3];
  const mb = i => (tsm(S, i, 21) + tsm(S, i, 63) + tsm(S, i, 252)) / 3;
  const L = [
    ["1. S2b RK-KF", s86, (i, r) => rk(S.sigKf[i], r, 0.16)], ["2. S2b-F KF-Fast", s86, (i, r) => rk(S.sigKfF[i], r, 0.16)],
    ["3. S2a RK-Dual", s86, (i, r) => rk(S.sigDual[i], r, 0.16)], ["4. S2m MM-KF", s86, i => Math.min(1.6, 0.055 / S.sigKf[i] ** 2)],
    ["5. S4 RateLo", s86, (i, r) => rlo(S.sigDual[i], r, 0.16, 0.65)], ["6. S3a Lo1.2", s86, i => Math.min(1.2, 0.2 / S.sigDual[i])],
    ["7. S3a Lo1.6", s86, i => Math.min(1.6, 0.28 / S.sigDual[i])], ["8. VXN-EMA5", s01, (i, r) => rk(S.sigVxnH[i], r, 0.16)],
    ["9. S5a TSMOM", s86, i => tsm(S, i, 252) * Math.min(1.6, 0.24 / S.sigEwma[i])], ["10. S5b MultiTS", s86, i => mb(i) * Math.min(1.6, 0.24 / S.sigKf[i])],
    ["11. MA200×Lo", s86, i => { const b = Math.min(1.6, 0.28 / S.sigDual[i]); return (S.ma200[i] > 0 && D.close[i - 1] < S.ma200[i]) ? b * 0.5 : b; }],
  ];
  for (const [t, sI, fn] of L) pSweep(t, ds.map(d => [`δ=${d*100}%`, ...ev(D, sI, E, fn, d)]), 2, [1, 3], true);
}

function runB3(D, S) {
  const s86 = D.dates.findIndex(d => d >= "1986-09-25"), s01 = D.dates.findIndex(d => d >= "2001-01-24"), E = D.N;
  const eK = o => { const sk = buildKf(S.hv10, o); return ev(D, s86, E, (i, r) => rk(sk[i], r, 0.16)); };
  pSweep("1a. KF φ", [0.95, 0.97, 0.98, 0.99, 0.995].map(phi => [`φ=${phi}`, ...eK({ phi })]), 2, [1, 3]);
  pSweep("1b. KF Q", [0.0002, 0.00035, 0.0005, 0.00075, 0.001, 0.002].map(qBase => [`Q=${qBase}`, ...eK({ qBase })]), 2, [1, 3]);
  pSweep("1c. KF Qm", [1, 10, 15, 25, 40, 50].map(qMult => [`Qm=${qMult}×`, ...eK({ qMult })]), 3, [2, 4]);
  pSweep("1d. KF σ̄", [["15%",{sigmaBar:0.15}],["18%",{sigmaBar:0.18}],["22%",{sigmaBar:0.22}],["26%",{sigmaBar:0.26}],["30%",{sigmaBar:0.3}],["exp",{sigmaBar:0.22,expBar:true}]].map(([l, o]) => [l, ...eK(o)]), 2, [1, 3, 5]);
  pSweep("1e. KF R10", [["0.5×",{rObs:M10.R*0.5}],["exact",{rObs:M10.R}],["live2×",{rObs:M10.R*2}]].map(([l, o]) => [l, ...eK(o)]), 1, [0, 2]);
  pSweep("2. Dual-HV", [[10,63],[10,125],[10,250],[21,63],[21,125],[21,250],[30,63],[30,125],[30,250]].map(([s, l]) => { const d = buildDual(D.ndxR, s, l); return [`${s}/${l}`, ...ev(D, s86, E, (i, r) => rk(d[i], r, 0.16))]; }), 4, [1, 3, 5, 7]);
  pSweep("3. MA len", [100, 150, 200, 250].map(w => { const m = buildMa(D.close, w); return [`MA${w}`, ...ev(D, s86, E, i => { const b = Math.min(1.6, 0.28 / S.sigDual[i]); return (m[i] > 0 && D.close[i - 1] < m[i]) ? b * 0.5 : b; })]; }), 2, [1, 3]);
  pSweep("4. VXN-EMA", [1, 3, 5, 7, 10].map(d => { const v = buildVxnH(D.vxnArr, S.sigDual, d); return [`E${d}`, ...ev(D, s01, E, (i, r) => rk(v[i], r, 0.16))]; }), 2, [1, 3]);
}

const b = process.argv.includes("--batch") ? Number(process.argv[process.argv.indexOf("--batch") + 1]) : 1;
const D = loadData(), S = buildSignals(D);
if (b === 1) runB1(D, S); else if (b === 2) runB2(D, S); else if (b === 3) runB3(D, S); else { console.error("Use --batch 1|2|3"); process.exit(1); }
