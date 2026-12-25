"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { readRepoFile } = require("./helpers/extract");

// Mirrors index.html:4051-4055 isBankrupt(g, iLB, mLB)
function makeIsBankrupt(mgEn, initLiqEn) {
  return function isBankrupt(g, iLB, mLB) {
    return (
      (mgEn && g <= mLB) ||
      (initLiqEn && g <= iLB + mLB) ||
      (!mgEn && !initLiqEn && g <= 0)
    );
  };
}

// Mirrors index.html:4350-4366 exact margin-call liquidation solver
function solveMarginRepay(totalAssets, loan, liqLtv) {
  if (loan <= totalAssets * liqLtv) {
    return { triggered: false, repay: 0, postAssets: totalAssets, postLoan: loan };
  }
  const rTgt = liqLtv * 0.9;
  const repay = (1 - rTgt > 1e-9)
    ? Math.min((loan - totalAssets * rTgt) / (1 - rTgt), totalAssets, loan)
    : Math.min(totalAssets, loan);
  const postAssets = Math.max(0, totalAssets - repay);
  const postLoan = Math.max(0, loan - repay);
  return { triggered: true, repay, postAssets, postLoan, rTgt };
}

test("T3.1: index.html contains exact (loan - assets*rTgt)/(1 - rTgt) liquidation formula", () => {
  const html = readRepoFile("index.html");
  assert.ok(html.includes("const rTgt = mg.liqLtv * 0.9;"), "Missing mg.liqLtv * 0.9 target");
  assert.ok(html.includes("(marginLoanBal - totalAssets * rTgt) / (1 - rTgt)"), "Missing exact margin repay formula");
  assert.ok(html.includes("const rTgt = initDebt.liqLtv * 0.9;"), "Missing initDebt.liqLtv * 0.9 target");
  assert.ok(html.includes("(initLoanBal - totalAssets * rTgt) / (1 - rTgt)"), "Missing exact initDebt repay formula");
});

test("T3.2: Exact liquidation repay restores LTV to liqLtv * 0.9 within 1e-9", () => {
  const cases = [
    { assets: 100, loan: 75, liqLtv: 0.70 },
    { assets: 100, loan: 85, liqLtv: 0.70 },
    { assets: 250, loan: 190, liqLtv: 0.75 },
    { assets: 100, loan: 82, liqLtv: 0.80 },
  ];

  for (const c of cases) {
    const res = solveMarginRepay(c.assets, c.loan, c.liqLtv);
    assert.equal(res.triggered, true);
    assert.ok(res.postAssets > 0, "Expected partial liquidation to leave positive assets");
    const postLtv = res.postLoan / res.postAssets;
    assert.ok(
      Math.abs(postLtv - c.liqLtv * 0.9) < 1e-9,
      `Post-liquidation LTV mismatch: ${postLtv} vs ${c.liqLtv * 0.9}`
    );
  }

  // Underwater case: loan >= assets cannot be cured, wipes out assets
  const wipe = solveMarginRepay(100, 105, 0.70);
  assert.equal(wipe.postAssets, 0);
  assert.ok(wipe.postLoan > 0);
});

test("T3.3: isBankrupt truth table across mg.en and initDebt.liqEn", () => {
  // 1. Both disabled: bankrupt iff g <= 0
  const b00 = makeIsBankrupt(false, false);
  assert.equal(b00(0, 50, 0), true);
  assert.equal(b00(-1, 50, 0), true);
  assert.equal(b00(1, 50, 0), false);

  // 2. Margin enabled only: bankrupt iff g <= mLB
  const b10 = makeIsBankrupt(true, false);
  assert.equal(b10(40, 100, 40), true);
  assert.equal(b10(41, 100, 40), false);

  // 3. InitDebt liq enabled only: bankrupt iff g <= iLB + mLB
  const b01 = makeIsBankrupt(false, true);
  assert.equal(b01(140, 100, 40), true);
  assert.equal(b01(141, 100, 40), false);

  // 4. Both enabled: bankrupt if either triggers
  const b11 = makeIsBankrupt(true, true);
  assert.equal(b11(100, 60, 50), true);
  assert.equal(b11(111, 60, 50), false);
});
