"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { loadGasContext } = require("./helpers/extract");

const HEX6_RE = /^#[0-9A-Fa-f]{6}$/;
const VALID_SIZES = new Set(["xxs", "xs", "sm", "md", "lg", "xl", "xxl", "3xl", "4xl", "5xl"]);
const VALID_LAYOUTS = new Set(["horizontal", "vertical", "baseline"]);

/**
 * Recursive validator enforcing LINE Messaging API Flex Message schema rules
 * so malformed nodes (empty text, invalid hex color, empty box, >400 altText)
 * are caught locally before deploying to GAS.
 */
function assertValidFlexMessage(msg) {
  assert.equal(msg.type, "flex");
  assert.equal(typeof msg.altText, "string");
  assert.ok(msg.altText.length > 0, "altText must be non-empty");
  assert.ok(msg.altText.length <= 400, `altText too long (${msg.altText.length} > 400)`);
  assert.ok(msg.contents && msg.contents.type === "bubble", "contents must be a bubble");

  const jsonBytes = Buffer.byteLength(JSON.stringify(msg), "utf8");
  assert.ok(jsonBytes < 50000, `Flex JSON exceeds LINE 50KB limit (${jsonBytes} bytes)`);

  function walk(node, path) {
    assert.ok(node && typeof node === "object", `${path}: node must be object`);
    if (node.type === "box") {
      assert.ok(VALID_LAYOUTS.has(node.layout), `${path}: invalid box layout ${node.layout}`);
      assert.ok(Array.isArray(node.contents) && node.contents.length > 0, `${path}: box contents must be non-empty`);
      for (const colorKey of ["backgroundColor", "borderColor"]) {
        if (node[colorKey] !== undefined) {
          assert.match(node[colorKey], HEX6_RE, `${path}.${colorKey}: invalid hex ${node[colorKey]}`);
        }
      }
      node.contents.forEach((child, idx) => walk(child, `${path}.contents[${idx}]`));
    } else if (node.type === "text") {
      assert.equal(typeof node.text, "string", `${path}: text must be string`);
      assert.ok(node.text.length > 0, `${path}: text must be non-empty`);
      if (node.size !== undefined) {
        assert.ok(VALID_SIZES.has(node.size), `${path}: invalid text size ${node.size}`);
      }
      if (node.color !== undefined) {
        assert.match(node.color, HEX6_RE, `${path}.color: invalid hex ${node.color}`);
      }
    } else if (node.type === "separator") {
      if (node.color !== undefined) {
        assert.match(node.color, HEX6_RE, `${path}.color: invalid hex ${node.color}`);
      }
    } else {
      assert.fail(`${path}: unexpected component type ${node.type}`);
    }
  }

  if (msg.contents.header) walk(msg.contents.header, "header");
  if (msg.contents.body) walk(msg.contents.body, "body");
  if (msg.contents.footer) walk(msg.contents.footer, "footer");
}

test("T7-1: Daily overview Flex & plain text pass LINE schema and contain all metrics", () => {
  const { ctx } = loadGasContext();
  const params = {
    shortDate: "2026-12-25",
    weekdayShort: "週五",
    betas: [
      { account: "Acct1", beta: 0.900 },
      { account: "Acct2", beta: 1.250 },
      { account: "Acct3", beta: 0.850 },
    ],
    marketCtx: {
      signal: {
        date: "2026-12-24",
        sigma_kf_sb: 0.300,
        sigma_dual: 0.250,
        rf_ann: 0.0400,
        vxn: 0.200,
        vxn_date: "2026-12-24",
      },
      targets: {
        rate_kelly_kf: 0.600,
        rate_kelly_dual: 0.750,
        mm_kf: 0.550,
        rate_lo_065: 0.650,
        lo_20_12: 0.700,
      },
      stale: false,
    },
    vxnWarn: "",
    staleCalendarDays: 5,
  };

  const flex = ctx.buildDailyOverviewFlex_(params);
  assertValidFlexMessage(flex);
  const serialized = JSON.stringify(flex);
  assert.ok(serialized.includes("Acct1"));
  assert.ok(serialized.includes("0.900"));
  assert.ok(serialized.includes("30.0%"));
  assert.ok(serialized.includes("20.0%"));
  assert.ok(serialized.includes("0.60×"));
  assert.ok(serialized.includes("Rate-Kelly (Dual-HV)"));
  assert.ok(serialized.includes("0.75×"));
  assert.ok(serialized.includes("Moreira-Muir (KF)"));
  assert.ok(serialized.includes("0.55×"));
  assert.ok(serialized.includes("Rate-Lo (SR=0.65)"));
  assert.ok(serialized.includes("0.65×"));
  assert.ok(serialized.includes("Lo Dual (20%/1.2×)"));
  assert.ok(serialized.includes("0.70×"));

  const text = ctx.buildDailyOverviewText_(params);
  assert.ok(text.includes("2026-12-25（週五）"));
  assert.ok(text.includes("Acct1：0.900"));
  assert.ok(text.includes("Top1 目標：0.60×"));
  assert.ok(text.includes("Rate-Kelly (Dual-HV)：0.75×"));
  assert.ok(text.includes("Moreira-Muir (KF)：0.55×"));
  assert.ok(text.includes("Rate-Lo (SR=0.65)：0.65×"));
  assert.ok(text.includes("Lo Dual (20%/1.2×)：0.70×"));
});

test("T7-2: Sell rebalance alert Flex & plain text (blended + multi-asset trades)", () => {
  const { ctx } = loadGasContext();
  const params = {
    accountName: "Acct1",
    actualBeta: 0.900,
    sheetDateStr: "2026-12-25",
    marketDateStr: "2026-12-24",
    triggered: [
      {
        rule: "blended",
        label: "🔀 混合目標（60% rate_kelly_kf + 40% lo_20_12）",
        direction: "減碼",
        target_beta: 0.600,
        diff: -0.30,
        deadband: 0.15,
        capped: false,
        alloc_hint: "1x 60% / 現金 40%",
      },
    ],
    totalRulesCount: 1,
    primaryRule: {
      rule: "blended",
      label: "🔀 混合目標（60% rate_kelly_kf + 40% lo_20_12）",
      direction: "減碼",
      target_beta: 0.600,
      diff: -0.30,
      deadband: 0.15,
      capped: false,
      alloc_hint: "1x 60% / 現金 40%",
    },
    plan: {
      ok: true,
      targetBeta: 0.600,
      actualBeta: 0.900,
      estimatedBeta: 0.601,
      cashDeltaNtd: 100,
      extraCashNeededNtd: 0,
      cashDeltaByCurrency: { NTD: 100 },
      extraCashByCurrency: {},
      trades: [
        { action: "賣出", symbol: "ETF2X", shares: 1000, currency: "NTD", amountNtd: 200000 },
        { action: "買入", symbol: "BOND1", shares: 2000, currency: "NTD", amountNtd: 199900 },
      ],
    },
    vxnWarn: "",
    stale: false,
    staleCalendarDays: 5,
  };

  const flex = ctx.buildRebalanceAlertFlex_(params);
  assertValidFlexMessage(flex);
  assert.equal(flex.contents.header.backgroundColor, "#B91C1C");
  assert.ok(flex.altText.includes("建議減碼"));
  const serialized = JSON.stringify(flex);
  assert.ok(serialized.includes("ETF2X"));
  assert.ok(serialized.includes("1,000 股"));
  assert.ok(serialized.includes("0.601"));

  const text = ctx.buildRebalanceAlertText_(params);
  assert.ok(text.includes("🔴 賣出 ETF2X"));
  assert.ok(text.includes("🟢 買入 BOND1"));
  assert.ok(text.includes("預估調倉後 Beta：0.601"));
});

test("T7-3: Buy rebalance alert with multi-currency deficit, VXN warning, and stale flag", () => {
  const { ctx } = loadGasContext();
  const rule = {
    rule: "rate_kelly_kf",
    label: "★ Rate-Kelly (KF-Smooth↑)",
    direction: "加碼",
    target_beta: 1.45,
    diff: 0.45,
    deadband: 0.15,
    capped: true,
    alloc_hint: "1x 55% / 2x 45%",
  };
  const params = {
    accountName: "Acct2",
    actualBeta: 1.0,
    sheetDateStr: "2026-12-25",
    marketDateStr: "2026-12-24",
    triggered: [rule],
    totalRulesCount: 2,
    primaryRule: rule,
    plan: {
      ok: true,
      targetBeta: 1.45,
      actualBeta: 1.0,
      estimatedBeta: 1.448,
      cashDeltaNtd: -500000,
      extraCashNeededNtd: 120000,
      cashDeltaByCurrency: { NTD: -300000, USD: -200000 },
      extraCashByCurrency: { USD: 120000 },
      trades: [
        { action: "買入", symbol: "QLD", shares: 150, currency: "USD", amountNtd: 500000 },
      ],
    },
    vxnWarn: "⚠️ VXN 警示：VXN 顯著高於 σ_KF",
    stale: true,
    staleCalendarDays: 5,
  };

  const flex = ctx.buildRebalanceAlertFlex_(params);
  assertValidFlexMessage(flex);
  assert.equal(flex.contents.header.backgroundColor, "#047857");
  const serialized = JSON.stringify(flex);
  assert.ok(serialized.includes("分幣別"));
  assert.ok(serialized.includes("單幣別現金缺口"));
  assert.ok(serialized.includes("VXN 警示"));
  assert.ok(serialized.includes("逾 5 日未更新"));
});

test("T7-4: Static beta_drift rule (no target_beta) renders valid Flex card", () => {
  const { ctx } = loadGasContext();
  const driftRule = {
    rule: "beta_drift",
    label: "Beta Drift (靜態上下限)",
    direction: "減碼",
    target_beta: null,
    lower: 0.8,
    upper: 1.4,
  };
  const flex = ctx.buildRebalanceAlertFlex_({
    accountName: "Acct3",
    actualBeta: 1.52,
    sheetDateStr: "2026-12-25",
    marketDateStr: "2026-12-24",
    triggered: [driftRule],
    totalRulesCount: 1,
    primaryRule: driftRule,
    plan: null,
    vxnWarn: "",
    stale: false,
  });
  assertValidFlexMessage(flex);
  const serialized = JSON.stringify(flex);
  assert.ok(serialized.includes("0.8~1.4"));
});

test("T7-5: sendLineMessage falls back to plain text when Flex push returns HTTP 400", () => {
  const { ctx } = loadGasContext();
  const calls = [];
  ctx.PropertiesService = {
    getScriptProperties: () => ({
      getProperty: (k) => (k === "LineAccessToken" ? "dummy-token" : ""),
    }),
  };
  ctx.Logger = { log: () => {} };
  ctx.UrlFetchApp = {
    fetch: (_url, opts) => {
      const body = JSON.parse(opts.payload);
      calls.push(body.messages[0].type);
      const isFlex = body.messages[0].type === "flex";
      return {
        getResponseCode: () => (isFlex ? 400 : 200),
        getContentText: () => (isFlex ? '{"message":"bad flex"}' : "{}"),
      };
    },
  };

  const flexObj = { type: "flex", altText: "summary", contents: { type: "bubble" } };
  const res = ctx.sendLineMessage("U12345", flexObj, "fallback plain text");
  assert.equal(res.success, true);
  assert.equal(res.code, 200);
  assert.deepEqual(calls, ["flex", "text"]);
});
