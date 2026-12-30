"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { loadGasContext } = require("./helpers/extract");

function makeSnapshot(holdings, netEquityNtd, actualBeta, cashNtd = 100000) {
  return {
    fxRate: 30.0,
    netEquityNtd,
    cashNtd,
    actualBeta,
    holdings,
  };
}

test("T8-1: NTD self-financing swap rounds both sell and buy legs to 1,000-share lots", () => {
  const { ctx } = loadGasContext();
  const snap = makeSnapshot(
    [
      { symbol: "ETF2X_A", name: "ETF2X_A", currency: "NTD", priceOrig: 120, priceNtd: 120, shares: 15000, valueNtd: 1800000, beta: 2.0, category: "台股", isCash: false, isLoan: false },
      { symbol: "ETF2X_B", name: "ETF2X_B", currency: "NTD", priceOrig: 85, priceNtd: 85, shares: 12000, valueNtd: 1020000, beta: 2.0, category: "台股", isCash: false, isLoan: false },
      { symbol: "BOND_DEF", name: "BOND_DEF", currency: "NTD", priceOrig: 45, priceNtd: 45, shares: 20000, valueNtd: 900000, beta: 0.0, category: "債券", isCash: false, isLoan: false },
      { symbol: "CASH_NTD", name: "台幣現金", currency: "NTD", priceOrig: 1, priceNtd: 1, shares: 280000, valueNtd: 280000, beta: 0.0, category: "現金", isCash: true, isLoan: false },
    ],
    4000000,
    1.41,
    280000
  );

  const plan = ctx.computeRebalanceTradePlan_(snap, 1.15, { defBuyAssets: ["BOND_DEF"] });
  assert.equal(plan.ok, true);
  assert.ok(plan.trades.length >= 2, "Expected sell and buy trades");
  for (const t of plan.trades) {
    assert.equal(t.currency, "NTD");
    assert.equal(t.shares % 1000, 0, `NTD trade ${t.symbol} shares (${t.shares}) must be a multiple of 1,000`);
    assert.ok(t.shares >= 1000, `NTD trade ${t.symbol} must be at least 1,000 shares`);
  }
  assert.ok(Math.abs(plan.estimatedBeta - 1.15) < 0.05, `estimatedBeta ${plan.estimatedBeta} should be near 1.15`);
});

test("T8-2: NTD sub-lot holdings (<1,000 shares) are never sold and do not distort sell weights", () => {
  const { ctx } = loadGasContext();
  const snap = makeSnapshot(
    [
      { symbol: "ETF2X_ODD", name: "ETF2X_ODD", currency: "NTD", priceOrig: 200, priceNtd: 200, shares: 800, valueNtd: 160000, beta: 2.0, category: "台股", isCash: false, isLoan: false },
      { symbol: "ETF2X_FULL", name: "ETF2X_FULL", currency: "NTD", priceOrig: 100, priceNtd: 100, shares: 10000, valueNtd: 1000000, beta: 2.0, category: "台股", isCash: false, isLoan: false },
      { symbol: "CASH_NTD", name: "台幣現金", currency: "NTD", priceOrig: 1, priceNtd: 1, shares: 840000, valueNtd: 840000, beta: 0.0, category: "現金", isCash: true, isLoan: false },
    ],
    2000000,
    1.16,
    840000
  );

  const plan = ctx.computeRebalanceTradePlan_(snap, 0.86, {});
  assert.equal(plan.ok, true);
  assert.equal(plan.trades.some((t) => t.symbol === "ETF2X_ODD"), false, "Sub-lot holding must not be sold");
  const fullTrade = plan.trades.find((t) => t.symbol === "ETF2X_FULL");
  assert.ok(fullTrade, "Full-lot holding should absorb the entire sell leg");
  assert.equal(fullTrade.action, "賣出");
  assert.equal(fullTrade.shares, 3000, "Expected 3,000 shares sold (deltaExp = -600,000 / (100 * 2))");
});

test("T8-3: NTD holding with odd remainder caps sell at floor-to-1,000 shares", () => {
  const { ctx } = loadGasContext();
  const snap = makeSnapshot(
    [
      { symbol: "ETF2X_PART", name: "ETF2X_PART", currency: "NTD", priceOrig: 100, priceNtd: 100, shares: 2500, valueNtd: 250000, beta: 2.0, category: "台股", isCash: false, isLoan: false },
      { symbol: "CASH_NTD", name: "台幣現金", currency: "NTD", priceOrig: 1, priceNtd: 1, shares: 750000, valueNtd: 750000, beta: 0.0, category: "現金", isCash: true, isLoan: false },
    ],
    1000000,
    0.50,
    750000
  );

  const plan = ctx.computeRebalanceTradePlan_(snap, 0.0, {});
  assert.equal(plan.ok, true);
  assert.equal(plan.trades.length, 1);
  assert.equal(plan.trades[0].symbol, "ETF2X_PART");
  assert.equal(plan.trades[0].action, "賣出");
  assert.equal(plan.trades[0].shares, 2000, "Must cap sell at 2,000 shares, leaving 500 odd shares untouched");
});

test("T8-4: NTD buy cash leg rounds to 1,000-share lots while USD assets keep 1-share precision", () => {
  const { ctx } = loadGasContext();
  // Pure NTD buy-up via cash leg
  const ntdSnap = makeSnapshot(
    [
      { symbol: "ETF1X", name: "ETF1X", currency: "NTD", priceOrig: 60, priceNtd: 60, shares: 10000, valueNtd: 600000, beta: 1.0, category: "台股", isCash: false, isLoan: false },
      { symbol: "CASH_NTD", name: "台幣現金", currency: "NTD", priceOrig: 1, priceNtd: 1, shares: 400000, valueNtd: 400000, beta: 0.0, category: "現金", isCash: true, isLoan: false },
    ],
    1000000,
    0.60,
    400000
  );
  const ntdBuy = ctx.computeRebalanceTradePlan_(ntdSnap, 0.85, {});
  assert.equal(ntdBuy.ok, true);
  assert.equal(ntdBuy.trades.length, 1);
  assert.equal(ntdBuy.trades[0].action, "買入");
  assert.equal(ntdBuy.trades[0].shares % 1000, 0);
  assert.equal(ntdBuy.trades[0].shares, 4000, "250,000 / 60 = 4,166.7 -> rounds to 4,000 shares");

  // Pure USD buy-up retains 1-share precision
  const usdSnap = makeSnapshot(
    [
      { symbol: "US1X", name: "US1X", currency: "USD", priceOrig: 100, priceNtd: 3000, shares: 200, valueNtd: 600000, beta: 1.0, category: "美股", isCash: false, isLoan: false },
      { symbol: "CASH_USD", name: "美金現金", currency: "USD", priceOrig: 1, priceNtd: 30, shares: 13333, valueNtd: 400000, beta: 0.0, category: "現金", isCash: true, isLoan: false },
    ],
    1000000,
    0.60,
    400000
  );
  const usdBuy = ctx.computeRebalanceTradePlan_(usdSnap, 0.85, {});
  assert.equal(usdBuy.ok, true);
  assert.equal(usdBuy.trades.length, 1);
  assert.equal(usdBuy.trades[0].currency, "USD");
  assert.equal(usdBuy.trades[0].shares, 83, "250,000 / 3,000 = 83.33 -> 83 shares (1-share precision)");
});

test("T8-5: NTD self-financing swap with zero cash floors buy lot and never creates cash deficit", () => {
  const { ctx } = loadGasContext();
  // Price 48 NTD on BOND_DEF: selling 10,000 shares @ 100 = 1,000,000 NTD.
  // 1,000,000 / 48 = 20,833.3 -> roundToLot_ would buy 21,000 (1,008,000 NTD -> 8,000 deficit!).
  // floorToLot_ must buy 20,000 (960,000 NTD -> +40,000 cash surplus, zero deficit).
  const snap = makeSnapshot(
    [
      { symbol: "ETF2X_A", name: "ETF2X_A", currency: "NTD", priceOrig: 100, priceNtd: 100, shares: 50000, valueNtd: 5000000, beta: 2.0, category: "台股", isCash: false, isLoan: false },
      { symbol: "BOND_DEF", name: "BOND_DEF", currency: "NTD", priceOrig: 48, priceNtd: 48, shares: 50000, valueNtd: 2400000, beta: 0.0, category: "債券", isCash: false, isLoan: false },
    ],
    7400000,
    1.351,
    0
  );

  const plan = ctx.computeRebalanceTradePlan_(snap, 1.08, { defBuyAssets: ["BOND_DEF"] });
  assert.equal(plan.ok, true);
  assert.equal(plan.extraCashNeededNtd, 0, "Self-financing swap must never require extra cash");
  assert.equal(Object.keys(plan.extraCashByCurrency).length, 0, "Per-currency cash deficit must be empty");
  assert.ok(plan.cashDeltaNtd >= 0, `Expected non-negative cashDeltaNtd with 0 cash, got ${plan.cashDeltaNtd}`);
  const buyTrade = plan.trades.find((t) => t.action === "買入");
  assert.ok(buyTrade && buyTrade.shares % 1000 === 0, "Buy leg must be a 1,000-share lot multiple");
});

test("T8-6: Cash-leg buy-up caps spending to available per-currency cash with zero deficit", () => {
  const { ctx } = loadGasContext();
  // Target Beta 1.50 requires 500,000 NTD buy, but only 150,000 NTD cash exists (price 60 -> max 2,000 shares = 120,000 NTD).
  const snap = makeSnapshot(
    [
      { symbol: "ETF1X", name: "ETF1X", currency: "NTD", priceOrig: 60, priceNtd: 60, shares: 15000, valueNtd: 900000, beta: 1.0, category: "台股", isCash: false, isLoan: false },
      { symbol: "CASH_NTD", name: "台幣現金", currency: "NTD", priceOrig: 1, priceNtd: 1, shares: 150000, valueNtd: 150000, beta: 0.0, category: "現金", isCash: true, isLoan: false },
    ],
    1050000,
    0.857,
    150000
  );

  const plan = ctx.computeRebalanceTradePlan_(snap, 1.35, {});
  assert.equal(plan.ok, true);
  assert.equal(plan.extraCashNeededNtd, 0);
  assert.equal(Object.keys(plan.extraCashByCurrency).length, 0);
  assert.ok(plan.cashDeltaNtd >= -150000, `cashDeltaNtd ${plan.cashDeltaNtd} must not exceed available cash 150,000`);
  const buyTrade = plan.trades.find((t) => t.action === "買入");
  assert.ok(buyTrade, "Should still buy affordable lots");
  assert.equal(buyTrade.shares, 2000, "150,000 / 60 = 2,500 -> floorToLot_ = 2,000 shares (120,000 NTD)");
});

test("T8-7: Post-minTradeNtd filter trims paired buy leg so dropped small sells never cause cash deficit", () => {
  const { ctx } = loadGasContext();
  // Two sell legs where the smaller leg gets dropped by minTradeNtd=300,000;
  // zero cash on hand -> final guard must trim BOND_DEF buy lots so net cash >= 0.
  const snap = makeSnapshot(
    [
      { symbol: "ETF2X_BIG", name: "ETF2X_BIG", currency: "NTD", priceOrig: 100, priceNtd: 100, shares: 40000, valueNtd: 4000000, beta: 2.0, category: "台股", isCash: false, isLoan: false },
      { symbol: "ETF2X_SML", name: "ETF2X_SML", currency: "NTD", priceOrig: 50, priceNtd: 50, shares: 10000, valueNtd: 500000, beta: 2.0, category: "台股", isCash: false, isLoan: false },
      { symbol: "BOND_DEF", name: "BOND_DEF", currency: "NTD", priceOrig: 50, priceNtd: 50, shares: 10000, valueNtd: 500000, beta: 0.0, category: "債券", isCash: false, isLoan: false },
    ],
    5000000,
    1.80,
    0
  );

  const plan = ctx.computeRebalanceTradePlan_(snap, 1.40, { defBuyAssets: ["BOND_DEF"], minTradeNtd: 300000 });
  assert.equal(plan.ok, true);
  assert.equal(plan.extraCashNeededNtd, 0);
  assert.equal(Object.keys(plan.extraCashByCurrency).length, 0);
  assert.ok(plan.cashDeltaNtd >= 0, `Expected cashDeltaNtd >= 0 with 0 cash, got ${plan.cashDeltaNtd}`);
});

