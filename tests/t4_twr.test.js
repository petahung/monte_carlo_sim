"use strict";

/**
 * T4: Cash-Flow-Clean TWR & MWRR (= IRR) Verification
 * Note: Mirror-layer verification (複寫層驗證) — replicates index.html's
 * share-accounting TWR (nav = tv / shares, shares += cf / nav) and IRR solver
 * to lock mathematical cash-flow invariance without DOM/Worker dependencies.
 */

const test = require("node:test");
const assert = require("node:assert/strict");

function simulateTwrAndCashflows(dailyRets, initVal, cashflowsByDay) {
  let tv = initVal;
  let shares = Math.max(initVal, 1e-9);
  let nav = 1.0;
  const cfT = [0];
  const cfV = [-initVal];

  for (let d = 0; d < dailyRets.length; d++) {
    tv *= 1 + dailyRets[d];
    nav = tv / shares;

    const cf = cashflowsByDay.get(d) || 0;
    if (cf !== 0) {
      tv += cf;
      shares += cf / nav;
      cfT.push((d + 1) / 252);
      cfV.push(-cf);
    }
  }

  const years = dailyRets.length / 252;
  const twrCagr = Math.pow(nav, 1 / years) - 1;
  return { twrCagr, finalVal: tv, years, cfT, cfV };
}

function solveIrr(cfT, cfV, finalVal, years) {
  const npv = (r) => {
    let s = finalVal / Math.pow(1 + r, years);
    for (let i = 0; i < cfT.length; i++) {
      s += cfV[i] / Math.pow(1 + r, cfT[i]);
    }
    return s;
  };
  let lo = -0.95;
  let hi = 5.0;
  for (let iter = 0; iter < 100; iter++) {
    const mid = 0.5 * (lo + hi);
    if (npv(mid) > 0) lo = mid;
    else hi = mid;
  }
  return { irr: 0.5 * (lo + hi), npvAtIrr: npv(0.5 * (lo + hi)) };
}

test("T4.1: TWR CAGR with DCA + withdrawals + lump-sum matches zero-cashflow TWR within 1e-9", () => {
  const N = 1260; // 5 trading years
  const rets = new Float64Array(N);
  for (let d = 0; d < N; d++) {
    // Deterministic volatile path with a mid-sample drawdown and recovery
    const base = (d >= 400 && d < 520) ? -0.0025 : 0.0008;
    const osc = ((d % 5) - 2) * 0.006;
    rets[d] = base + osc;
  }

  const noCf = simulateTwrAndCashflows(rets, 100, new Map());

  const cfMap = new Map();
  for (let d = 0; d < N; d++) {
    let cf = 0;
    if ((d + 1) % 21 === 0) cf += 10;  // Monthly DCA
    if ((d + 1) % 63 === 0) cf -= 15;  // Quarterly withdrawal
    if (d === 500) cf += 50;           // One-off injection
    if (cf !== 0) cfMap.set(d, cf);
  }
  const withCf = simulateTwrAndCashflows(rets, 100, cfMap);

  assert.ok(
    Math.abs(withCf.twrCagr - noCf.twrCagr) < 1e-9,
    `TWR contaminated by cashflows: ${withCf.twrCagr} vs ${noCf.twrCagr}`
  );
  assert.notEqual(withCf.finalVal, noCf.finalVal, "Final portfolio value should differ with cashflows");
});

test("T4.2: MWRR equals exact IRR (NPV < 1e-9) and matches TWR when cashflows are zero", () => {
  const N = 504; // 2 years
  const rets = new Float64Array(N);
  for (let d = 0; d < N; d++) {
    rets[d] = d < 252 ? 0.001 : -0.0004; // Rally year 1, mild pullback year 2
  }

  // Zero external cashflows -> MWRR == TWR
  const base = simulateTwrAndCashflows(rets, 100, new Map());
  const baseIrr = solveIrr(base.cfT, base.cfV, base.finalVal, base.years);
  assert.ok(Math.abs(baseIrr.npvAtIrr) < 1e-9);
  assert.ok(
    Math.abs(baseIrr.irr - base.twrCagr) < 1e-9,
    `Zero-CF MWRR (${baseIrr.irr}) must equal TWR (${base.twrCagr})`
  );

  // Heavy top-of-cycle injection before year-2 pullback -> MWRR < TWR
  const topInject = new Map([[251, 500]]);
  const topRes = simulateTwrAndCashflows(rets, 100, topInject);
  const topIrr = solveIrr(topRes.cfT, topRes.cfV, topRes.finalVal, topRes.years);
  assert.ok(Math.abs(topIrr.npvAtIrr) < 1e-9);
  assert.ok(topIrr.irr < topRes.twrCagr, `Expected MWRR (${topIrr.irr}) < TWR (${topRes.twrCagr})`);
});
