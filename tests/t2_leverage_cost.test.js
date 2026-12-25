"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { loadNdxFixture } = require("./helpers/extract");

const ER_BY_LEV = {
  2: 0.0095, // QLD 0.95%/yr
  3: 0.0088, // TQQQ 0.88%/yr
};

function syntheticLeveragedReturn(L, r, rfAnn, erAnn, spreadAnn = 0) {
  const raw = L * r - (L - 1) * (rfAnn + spreadAnn) / 252 - erAnn / 252;
  return Math.max(-1.0, raw);
}

test("T2.1: Leveraged ETF daily return formula across L in {2,3}, r in {-5%,0,+5%}, rf in {0%,4.3%}", () => {
  const levs = [2, 3];
  const rets = [-0.05, 0.0, 0.05];
  const rfs = [0.0, 0.043];

  for (const L of levs) {
    const er = ER_BY_LEV[L];
    for (const r of rets) {
      for (const rf of rfs) {
        const expected = L * r - (L - 1) * rf / 252 - er / 252;
        const actual = syntheticLeveragedReturn(L, r, rf, er);
        assert.ok(
          Math.abs(actual - expected) < 1e-15,
          `Mismatch for L=${L}, r=${r}, rf=${rf}: ${actual} vs ${expected}`
        );
      }
    }
  }
});

test("T2.2: -34% single-day crash floors 3x ETF at -100% (non-negative NAV)", () => {
  const r3 = syntheticLeveragedReturn(3, -0.34, 0.043, ER_BY_LEV[3]);
  assert.equal(r3, -1.0, "3x ETF at r=-34% must floor at -100%");
  const navAfter = Math.max(0, 100 * (1 + r3));
  assert.equal(navAfter, 0);

  const r2 = syntheticLeveragedReturn(2, -0.34, 0.043, ER_BY_LEV[2]);
  assert.ok(r2 > -1.0 && r2 < -0.68, `2x ETF at r=-34% should be ~-68% minus carry, got ${r2}`);
});

test("T2.3: Frozen fixture NDX2L_Adj_DailyReturn and NDX3L_Adj_DailyReturn match formula", () => {
  const fx = loadNdxFixture();
  for (let i = 0; i < fx.N; i++) {
    const exp2 = syntheticLeveragedReturn(2, fx.r1[i], fx.rfA[i], ER_BY_LEV[2]);
    const exp3 = syntheticLeveragedReturn(3, fx.r1[i], fx.rfA[i], ER_BY_LEV[3]);
    assert.ok(
      Math.abs(fx.r2[i] - exp2) <= 1e-4,
      `Row ${i} (${fx.dates[i]}) 2x mismatch: ${fx.r2[i]} vs ${exp2}`
    );
    assert.ok(
      Math.abs(fx.r3[i] - exp3) <= 1e-4,
      `Row ${i} (${fx.dates[i]}) 3x mismatch: ${fx.r3[i]} vs ${exp3}`
    );
  }
});
