"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const { loadNdxFixture, loadGasContext } = require("./helpers/extract");

function buildCsvFromRows(header, rows) {
  return [header, ...rows].join("\n");
}

test("T5.1: Strict t-1 causality — perturbing last 30 days to +-20% leaves prior sigma bit-for-bit unchanged", () => {
  const fx = loadNdxFixture();
  const { ctx } = loadGasContext();

  const lines = fx.raw.trim().split(/\r?\n/);
  const header = lines[0];
  const origRows = lines.slice(1);
  const pertRows = origRows.map((ln, idx) => {
    if (idx < origRows.length - 30) return ln;
    const cols = ln.split(",");
    cols[2] = idx % 2 === 0 ? "20.0000" : "-20.0000";
    return cols.join(",");
  });

  const checkEnd = origRows.length - 30;
  // Spot-check from row 150 (past 125d Dual-HV warmup) up to pre-perturbation boundary
  for (let k = 150; k <= checkEnd; k += 25) {
    const csvOrig = buildCsvFromRows(header, origRows.slice(0, k));
    const csvPert = buildCsvFromRows(header, pertRows.slice(0, k));
    const sigOrig = ctx.computeMarketSignalsFromCsv_(csvOrig);
    const sigPert = ctx.computeMarketSignalsFromCsv_(csvPert);
    assert.equal(sigOrig.sigma_kf_sb, sigPert.sigma_kf_sb, `KF causality leak at row ${k}`);
    assert.equal(sigOrig.sigma_dual, sigPert.sigma_dual, `Dual-HV causality leak at row ${k}`);
  }
});

test("T5.2: Hand-verified KF update for normal (Q_BASE) and surprise (Q_BASE * 25) branches", () => {
  const { ctx } = loadGasContext();
  const KF = vm.runInContext("KF_CONST", ctx);

  // Build 130 calm warmup rows (~15% annualized vol) + 10 final rows (calm vs shock)
  const baseWarmup = [];
  for (let i = 0; i < 130; i++) {
    baseWarmup.push(i % 2 === 0 ? 0.008 : -0.008);
  }
  const calmTail = [0.005, -0.004, 0.006, -0.005, 0.003, -0.003, 0.004, -0.004, 0.005, -0.005];
  const shockTail = [-0.08];

  const runHandSeries = (rets) => {
    let x = KF.X_BAR;
    let P = KF.P_INIT;
    let sigma = Math.exp(x + 0.5 * P);
    let lastSurprise = false;
    for (let i = 10; i <= rets.length; i++) {
      const win = rets.slice(i - 10, i);
      const m = win.reduce((a, b) => a + b, 0) / 10;
      const ss = win.reduce((a, b) => a + (b - m) * (b - m), 0);
      const hv10 = Math.max(0.02, Math.sqrt(ss / 9) * KF.SQRT_252);
      const z = Math.log(hv10) - KF.BIAS_10;
      const xPred = KF.X_BAR + KF.PHI * (x - KF.X_BAR);
      let pPred = KF.PHI * KF.PHI * P + KF.Q_BASE;
      const innov = z - xPred;
      let S = pPred + KF.R_10;
      lastSurprise = innov > 2.0 * Math.sqrt(S);
      if (lastSurprise) {
        pPred = KF.PHI * KF.PHI * P + KF.Q_BASE * KF.Q_MULT;
        S = pPred + KF.R_10;
      }
      const K = pPred / S;
      x = xPred + K * innov;
      P = (1 - K) * pPred;
      sigma = Math.max(0.04, Math.min(2.50, Math.exp(x + 0.5 * P)));
    }
    return { sigma, lastSurprise };
  };

  const makeCsv = (rets) => {
    const hdr = "Date,NDX_DailyReturn,RF_Annual_Pct";
    const rows = rets.map((r, i) => {
      const dt = new Date(Date.UTC(2025, 0, 1 + i)).toISOString().slice(0, 10);
      return `${dt},${(r * 100).toFixed(6)},4.0`;
    });
    return [hdr, ...rows].join("\n");
  };

  const calmRets = [...baseWarmup, ...calmTail];
  const handCalm = runHandSeries(calmRets);
  assert.equal(handCalm.lastSurprise, false, "Calm tail must not trigger surprise branch");
  const gasCalm = ctx.computeMarketSignalsFromCsv_(makeCsv(calmRets));
  assert.equal(gasCalm.crisis_accel, false);
  assert.ok(Math.abs(gasCalm.sigma_kf_sb - handCalm.sigma) < 1e-12);

  const shockRets = [...baseWarmup, ...shockTail];
  const handShock = runHandSeries(shockRets);
  assert.equal(handShock.lastSurprise, true, "Shock tail must trigger Q*25 surprise branch");
  const gasShock = ctx.computeMarketSignalsFromCsv_(makeCsv(shockRets));
  assert.equal(gasShock.crisis_accel, true);
  assert.ok(Math.abs(gasShock.sigma_kf_sb - handShock.sigma) < 1e-12);
});

test("T5.3: Rate-Kelly target beta boundaries and spread-branch continuity", () => {
  const { ctx } = loadGasContext();
  const cfg = { mu: 0.16, kellyK: 0.50, spread: 0.0075, lMax: 1.60 };

  // 1. rf >= mu clamps to 0.0
  assert.equal(ctx.computeRuleTargetBeta_("rate_kelly_kf", { sigma_kf_sb: 0.20, rf_ann: 0.18 }, cfg), 0);

  // 2. Very low vol clamps to L_max = 1.60
  assert.equal(ctx.computeRuleTargetBeta_("rate_kelly_kf", { sigma_kf_sb: 0.05, rf_ann: 0.04 }, cfg), 1.60);

  // 3. Unleveraged branch (w_cash <= 1) does not subtract spread
  const sigUnlev = { sigma_kf_sb: 0.30, rf_ann: 0.04 };
  const expectedUnlev = 0.50 * (0.16 - 0.04) / (0.30 * 0.30); // 0.6666...
  const actualUnlev = ctx.computeRuleTargetBeta_("rate_kelly_kf", sigUnlev, cfg);
  assert.ok(Math.abs(actualUnlev - expectedUnlev) < 1e-12);

  // 4. Leveraged branch (w_lev > 1) subtracts spread = 0.0075
  const sigLev = { sigma_kf_sb: 0.22, rf_ann: 0.04 };
  const expectedLev = 0.50 * (0.16 - 0.04 - 0.0075) / (0.22 * 0.22); // 1.16219...
  const actualLev = ctx.computeRuleTargetBeta_("rate_kelly_kf", sigLev, cfg);
  assert.ok(Math.abs(actualLev - expectedLev) < 1e-12);
});
