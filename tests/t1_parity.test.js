"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const { loadNdxFixture, extractIndexConstants, loadGasContext } = require("./helpers/extract");

const R_EXACT = 0.06218127575867008;
const BIAS_EXACT = -0.05760323520651889;
const PHI = 0.98;
const Q_BASE = 0.0005;
const Q_MULT = 25.0;
const X_BAR = Math.log(0.22);
const P_INIT = 0.05;
const SQRT_252 = Math.sqrt(252);

function computeRefSignals(r1) {
  const N = r1.length;
  let x = X_BAR;
  let P = P_INIT;
  let sigmaKf = Math.exp(x + 0.5 * P);
  let hv21 = 0.20;
  let hv125 = 0.20;

  for (let i = 0; i <= N; i++) {
    if (i >= 21) {
      let s = 0;
      let ss = 0;
      for (let k = i - 21; k < i; k++) s += r1[k];
      const m = s / 21;
      for (let k = i - 21; k < i; k++) {
        const d = r1[k] - m;
        ss += d * d;
      }
      hv21 = Math.sqrt(Math.max(0, ss / 20)) * SQRT_252;
    }
    if (i >= 125) {
      let s = 0;
      let ss = 0;
      for (let k = i - 125; k < i; k++) s += r1[k];
      const m = s / 125;
      for (let k = i - 125; k < i; k++) {
        const d = r1[k] - m;
        ss += d * d;
      }
      hv125 = Math.sqrt(Math.max(0, ss / 124)) * SQRT_252;
    }
    if (i >= 10) {
      let s = 0;
      let ss = 0;
      for (let k = i - 10; k < i; k++) s += r1[k];
      const m = s / 10;
      for (let k = i - 10; k < i; k++) {
        const d = r1[k] - m;
        ss += d * d;
      }
      const hv10 = Math.max(0.02, Math.sqrt(Math.max(0, ss / 9)) * SQRT_252);
      const z = Math.log(hv10) - BIAS_EXACT;
      const xPred = X_BAR + PHI * (x - X_BAR);
      let pPred = PHI * PHI * P + Q_BASE;
      const e = z - xPred;
      let S = pPred + R_EXACT;
      if (e > 2.0 * Math.sqrt(S)) {
        pPred = PHI * PHI * P + Q_BASE * Q_MULT;
        S = pPred + R_EXACT;
      }
      const K = pPred / S;
      x = xPred + K * e;
      P = (1 - K) * pPred;
      sigmaKf = Math.max(0.04, Math.min(2.50, Math.exp(x + 0.5 * P)));
    }
  }
  return { sigmaKf, sigmaDual: Math.max(hv21, hv125, 0.04) };
}

function stripComments(src) {
  return src.replace(/\/\*[\s\S]*?\*\//g, "").replace(/^\s*\/\/.*$/gm, "").replace(/(?<!:)\/\/.*$/gm, "");
}

test("T1.1: index.html KF_R_10 and KF_BIAS_10 exact parity", () => {
  const { r10Matches, bias10Matches } = extractIndexConstants();
  assert.equal(r10Matches.length, 2, "Expected exactly 2 KF_R_10 definitions in index.html");
  for (const val of r10Matches) {
    assert.ok(Math.abs(val - R_EXACT) <= 1e-15, `KF_R_10 drift: ${val}`);
  }
  assert.equal(bias10Matches.length, 2, "Expected exactly 2 KF_BIAS_10 definitions in index.html");
  for (const val of bias10Matches) {
    assert.ok(Math.abs(val - BIAS_EXACT) <= 1e-15, `KF_BIAS_10 drift: ${val}`);
  }
});

test("T1.2: gas/BetaMonitor.gs KF_CONST and frozen-fixture sigma parity", () => {
  const fixture = loadNdxFixture();
  assert.ok(fixture.N >= 500, `Expected >= 500 fixture rows, got ${fixture.N}`);

  const { ctx } = loadGasContext();
  const kfConst = vm.runInContext("KF_CONST", ctx);

  assert.ok(Math.abs(kfConst.R_10 - R_EXACT) <= 1e-15, `GAS R_10 drift: ${kfConst.R_10}`);
  assert.ok(Math.abs(kfConst.BIAS_10 - BIAS_EXACT) <= 1e-15, `GAS BIAS_10 drift: ${kfConst.BIAS_10}`);
  assert.equal(kfConst.PHI, PHI);
  assert.equal(kfConst.Q_BASE, Q_BASE);
  assert.equal(kfConst.Q_MULT, Q_MULT);
  assert.equal(kfConst.SB_MULT, 1.0, "Live SB_MULT must remain unadjusted 1.0");
  assert.ok(Math.abs(kfConst.X_BAR - X_BAR) <= 1e-15);
  assert.equal(kfConst.P_INIT, P_INIT);

  const gasSig = ctx.computeMarketSignalsFromCsv_(fixture.raw);
  const refSig = computeRefSignals(fixture.r1);

  assert.equal(gasSig.date, fixture.dates[fixture.N - 1]);
  assert.ok(
    Math.abs(gasSig.sigma_kf_sb - refSig.sigmaKf) < 1e-12,
    `sigma_kf_sb mismatch: GAS=${gasSig.sigma_kf_sb} vs ref=${refSig.sigmaKf}`
  );
  assert.ok(
    Math.abs(gasSig.sigma_dual - refSig.sigmaDual) < 1e-12,
    `sigma_dual mismatch: GAS=${gasSig.sigma_dual} vs ref=${refSig.sigmaDual}`
  );
});

test("T1.3: No ex-post 1.11x Same-Beta scalar in live production code", () => {
  const { html } = extractIndexConstants();
  const { code: gasCode } = loadGasContext();

  const scriptBlocks = [...html.matchAll(/<script\b[^>]*>([\s\S]*?)<\/script>/gi)]
    .map((m) => stripComments(m[1]).replace(/^\d{4}-\d{2}-\d{2},.*$/gm, ""))
    .join("\n");

  const leakedInIndex = scriptBlocks.match(/(?<![\d.])1\.11[0-9]*(?![\d])/g);
  assert.equal(leakedInIndex, null, `Found forbidden 1.11x scalar in index.html scripts: ${leakedInIndex}`);

  const gasNoComments = stripComments(gasCode);
  const leakedInGas = gasNoComments.match(/(?<![\d.])1\.11[0-9]*(?![\d])/g);
  assert.equal(leakedInGas, null, `Found forbidden 1.11x scalar in gas/BetaMonitor.gs: ${leakedInGas}`);
});
