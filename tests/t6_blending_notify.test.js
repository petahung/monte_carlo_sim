"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { loadGasContext } = require("./helpers/extract");

// Frozen state fixture (2026-12-24 actual values per PR #90/#91 patch spec)
const FROZEN_STATE = Object.freeze({
  date: "2026-12-24",
  sigma_kf_sb: 0.331,
  sigma_dual: 0.2868,
  rf_ann: 0.0433,
});

const BASE_CFG = Object.freeze({
  account: "Acct1",
  enabled: true,
  mu: 0.16,
  kellyK: 0.50,
  spread: 0.0075,
  lMax: 1.60,
  deadband: 0.15,
  mmC: 0.055,
  srTarget: 0.65,
  loVolTarget: 0.20,
  loLMax: 1.20,
});

function makeCfg(rules, overrides = {}) {
  return Object.assign({}, BASE_CFG, { rules }, overrides);
}

test("T6-1: Normal weighted blending (rate_kelly_kf:0.6,lo_20_12:0.4)", () => {
  const { ctx } = loadGasContext();
  const cfg = makeCfg("rate_kelly_kf:0.6,lo_20_12:0.4");
  const res = ctx.evaluateAccountRules_(1.0, 0.8, 1.4, FROZEN_STATE, cfg);

  const expectedRk = (0.16 - 0.0433) / (2 * 0.331 * 0.331); // ≈ 0.532578
  const expectedLo = Math.min(1.2, 0.20 / 0.2868);          // ≈ 0.697350
  const expectedBlend = 0.6 * expectedRk + 0.4 * expectedLo; // ≈ 0.598487

  assert.equal(res.hasConfigError, false);
  assert.equal(res.anyTriggered, true);
  assert.equal(res.primaryRule, "blended");
  assert.ok(Math.abs(res.primaryTargetBeta - expectedBlend) < 1e-6, `got ${res.primaryTargetBeta} vs ${expectedBlend}`);
  assert.equal(res.rules.length, 1);
  assert.equal(res.rules[0].rule, "blended");
  assert.equal(res.rules[0].triggered, true);
  assert.equal(res.rules[0].capped, false);
  assert.equal(res.rules[0].target_beta, Number(expectedBlend.toFixed(3)));
  assert.equal(res.rules[0].raw_target_beta, Number(expectedBlend.toFixed(3)));
});

test("T6-2: B1 misspelled rule produces config_error and fail-closed null target", () => {
  const { ctx } = loadGasContext();
  const cfg = makeCfg("rate_kelly_kff:0.6,lo_20_12:0.4");
  const res = ctx.evaluateAccountRules_(1.0, 0.8, 1.4, FROZEN_STATE, cfg);

  assert.equal(res.hasConfigError, true);
  assert.equal(res.primaryTargetBeta, null);
  assert.equal(res.anyTriggered, false);
  assert.equal(res.rules.length, 1);
  assert.equal(res.rules[0].rule, "config_error");
  assert.equal(res.rules[0].triggered, false);
  assert.equal(res.rules.some((r) => r.rule === "blended"), false);
  assert.ok(res.rules[0].errors.some((e) => e.token.includes("rate_kelly_kff") && e.reason === "unknown_rule"));
});

test("T6-3: B2 zero weight produces config_error (must not fall back to unweighted)", () => {
  const { ctx } = loadGasContext();
  const cfg = makeCfg("rate_kelly_kf:0");
  const res = ctx.evaluateAccountRules_(1.0, 0.8, 1.4, FROZEN_STATE, cfg);

  assert.equal(res.hasConfigError, true);
  assert.equal(res.primaryTargetBeta, null);
  assert.equal(res.anyTriggered, false);
  assert.equal(res.rules.length, 1);
  assert.equal(res.rules[0].rule, "config_error");
  assert.equal(res.rules.some((r) => r.rule === "rate_kelly_kf"), false);
});

test("T6-4: B2 malformed weights (:abc, :, :-0.5) all produce config_error", () => {
  const { ctx } = loadGasContext();
  for (const badRules of ["rate_kelly_kf:abc", "rate_kelly_kf:", "rate_kelly_kf:-0.5"]) {
    const res = ctx.evaluateAccountRules_(1.0, 0.8, 1.4, FROZEN_STATE, makeCfg(badRules));
    assert.equal(res.hasConfigError, true, `Expected config_error for ${badRules}`);
    assert.equal(res.primaryTargetBeta, null, `Expected null target for ${badRules}`);
    assert.equal(res.anyTriggered, false, `Expected anyTriggered=false for ${badRules}`);
    assert.equal(res.rules[0].rule, "config_error", `Expected config_error rule for ${badRules}`);
  }
});

test("T6-5: B3 blended target is capped to cfg.lMax with capped=true and raw_target_beta", () => {
  const { ctx } = loadGasContext();
  const cfg = makeCfg("beta_drift:1.0", { lMax: 1.60 });
  const res = ctx.evaluateAccountRules_(1.0, 1.8, 2.0, FROZEN_STATE, cfg);

  assert.equal(res.hasConfigError, false);
  assert.equal(res.rules.length, 1);
  const b = res.rules[0];
  assert.equal(b.rule, "blended");
  assert.equal(b.target_beta, 1.6);
  assert.equal(b.raw_target_beta, 1.9);
  assert.equal(b.capped, true);
  assert.equal(res.primaryTargetBeta, 1.6);
  assert.ok(b.label.includes("beta_drift中點"), `Expected B4(a) midpoint label, got: ${b.label}`);
});

test("T6-6: B4 missing both or single beta bounds in blend produces config_error", () => {
  const { ctx } = loadGasContext();
  const cfg = makeCfg("rate_kelly_kf:0.6,beta_drift:0.4");

  for (const [lo, hi] of [[NaN, NaN], [null, null], [1.0, NaN], [NaN, 1.4], [1.0, null], [null, 1.4]]) {
    const res = ctx.evaluateAccountRules_(1.0, lo, hi, FROZEN_STATE, cfg);
    assert.equal(res.hasConfigError, true, `Expected config_error for bounds (${lo}, ${hi})`);
    assert.equal(res.primaryTargetBeta, null);
    assert.equal(res.anyTriggered, false);
    assert.equal(res.rules[0].rule, "config_error");
  }
});

test("T6-7: B5 priority order — blended > unweighted dynamic > beta_drift edge", () => {
  const { ctx } = loadGasContext();
  const cfg = makeCfg("mm_kf,rate_kelly_kf:0.6,lo_20_12:0.4");
  const res = ctx.evaluateAccountRules_(1.0, 0.8, 1.4, FROZEN_STATE, cfg);

  const blendedRule = res.rules.find((r) => r.rule === "blended");
  assert.ok(blendedRule, "Expected blended rule in results");
  assert.equal(res.primaryRule, "blended");
  assert.ok(Math.abs(res.primaryTargetBeta - blendedRule.target_beta) < 0.001);

  const picked = ctx.pickRebalanceRule_(res.rules.filter((r) => r.triggered));
  assert.ok(picked, "Expected pickRebalanceRule_ to select a rule");
  assert.equal(picked.rule, "blended");
});

test("T6-8: B6 duplicate rule token produces config_error", () => {
  const { ctx } = loadGasContext();
  const cfg = makeCfg("rate_kelly_kf:0.3,rate_kelly_kf:0.3");
  const res = ctx.evaluateAccountRules_(1.0, 0.8, 1.4, FROZEN_STATE, cfg);

  assert.equal(res.hasConfigError, true);
  assert.equal(res.primaryTargetBeta, null);
  assert.equal(res.anyTriggered, false);
  assert.equal(res.rules[0].rule, "config_error");
  assert.ok(res.rules[0].errors.some((e) => e.reason === "duplicate_rule"));
});

test("T6-9: Backward compatibility with default Config (beta_drift,rate_kelly_kf)", () => {
  const { ctx } = loadGasContext();
  const cfg = makeCfg("beta_drift,rate_kelly_kf");
  const res = ctx.evaluateAccountRules_(1.0, 0.8, 1.4, FROZEN_STATE, cfg);

  // Golden values for 2026-12-24 frozen state:
  // rate_kelly_kf = 0.5 * (0.16 - 0.0433) / (0.331^2) = 0.5325800239136189 -> 0.533
  assert.equal(res.anyTriggered, true);
  assert.ok(Math.abs(res.primaryTargetBeta - 0.5325800239136189) < 1e-12);
  assert.equal(res.primaryRule, "rate_kelly_kf");
  assert.equal(res.rules.length, 2);
  assert.deepEqual(JSON.parse(JSON.stringify(res.rules[0])), {
    rule: "beta_drift",
    label: "Beta Drift (靜態上下限)",
    triggered: false,
    direction: "維持",
    target_beta: null,
    lower: 0.8,
    upper: 1.4,
  });
  assert.deepEqual(JSON.parse(JSON.stringify(res.rules[1])), {
    rule: "rate_kelly_kf",
    label: "★ Rate-Kelly (KF-Smooth↑)",
    triggered: true,
    direction: "減碼",
    target_beta: 0.533,
    diff: -0.467,
    deadband: 0.15,
    alloc_hint: "1x 53% / 現金 47%",
  });
});

test("T6-10: Percentage weights (60%/40%) match decimal weights (0.6/0.4)", () => {
  const { ctx } = loadGasContext();
  const decRes = ctx.evaluateAccountRules_(1.0, 0.8, 1.4, FROZEN_STATE, makeCfg("rate_kelly_kf:0.6,lo_20_12:0.4"));
  const pctRes = ctx.evaluateAccountRules_(1.0, 0.8, 1.4, FROZEN_STATE, makeCfg("rate_kelly_kf:60%,lo_20_12:40%"));

  assert.ok(Math.abs(pctRes.primaryTargetBeta - decRes.primaryTargetBeta) < 1e-12);
  assert.equal(pctRes.rules[0].target_beta, decRes.rules[0].target_beta);
});

test("T6-11: N2 notify guards (weekend_guard, no_new_trading_day, stale_data even with force)", () => {
  const { ctx } = loadGasContext();
  const freshCtx = { signal: { date: "2026-12-24" }, stale: false, isNewTradingDay: true };
  const sameDayCtx = { signal: { date: "2026-12-24" }, stale: false, isNewTradingDay: false };
  const staleCtx = { signal: { date: "2026-12-10" }, stale: true, isNewTradingDay: true };

  // Saturday (dayOfWeek=6), no force -> weekend_guard
  const sat = ctx.evaluateNotifyGuards_(6, freshCtx, false);
  assert.equal(sat.allow, false);
  assert.equal(sat.response.ok, false);
  assert.equal(sat.response.error, "weekend_guard");

  // Weekday (dayOfWeek=1), isNewTradingDay=false, no force -> skipped
  const noNew = ctx.evaluateNotifyGuards_(1, sameDayCtx, false);
  assert.equal(noNew.allow, false);
  assert.equal(noNew.response.ok, true);
  assert.equal(noNew.response.action, "notify");
  assert.equal(noNew.response.skipped, "no_new_trading_day");
  assert.equal(noNew.response.date, "2026-12-24");

  // Stale data even with force=true -> stale_data
  const staleForce = ctx.evaluateNotifyGuards_(1, staleCtx, true);
  assert.equal(staleForce.allow, false);
  assert.equal(staleForce.response.ok, false);
  assert.equal(staleForce.response.error, "stale_data");
  assert.equal(staleForce.response.date, "2026-12-10");
});

test("T6-12: N1 notify dedupe (same market day) and 10-min rate limit (even with force)", () => {
  const { ctx } = loadGasContext();
  const baseMs = Date.parse("2026-12-24T12:00:00Z");
  const stateMap = {
    last_notify_at: "2026-12-24T11:55:00Z", // 5 min ago
    last_notify_date: "2026-12-24",
  };

  // Same market day, no force -> deduped
  const dedup = ctx.evaluateNotifyThrottle_(stateMap, "2026-12-24", baseMs, false);
  assert.equal(dedup.allow, false);
  assert.equal(dedup.response.ok, true);
  assert.equal(dedup.response.action, "notify");
  assert.equal(dedup.response.deduped, true);
  assert.equal(dedup.response.date, "2026-12-24");

  // Force=true but <10 min since last notify -> rate_limited
  const limited = ctx.evaluateNotifyThrottle_(stateMap, "2026-12-24", baseMs, true);
  assert.equal(limited.allow, false);
  assert.equal(limited.response.ok, false);
  assert.equal(limited.response.error, "rate_limited");
  assert.equal(limited.response.retry_after_sec, 300);

  // Force=true after >=10 min -> allowed
  const allowed = ctx.evaluateNotifyThrottle_(stateMap, "2026-12-24", baseMs + 6 * 60 * 1000, true);
  assert.equal(allowed.allow, true);
});

test("T6-13: N4 separate NotifyToken (unset NotifyToken or WidgetToken rejected for notify)", () => {
  const { ctx } = loadGasContext();

  // NotifyToken not set -> unauthorized
  const noNotifyToken = ctx.authorizeDoGet_("notify", "widget-secret", "widget-secret", "");
  assert.equal(noNotifyToken.authorized, false);
  assert.equal(noNotifyToken.error, "unauthorized");

  // WidgetToken passed to notify when NotifyToken is different -> unauthorized
  const wrongToken = ctx.authorizeDoGet_("notify", "widget-secret", "widget-secret", "notify-secret");
  assert.equal(wrongToken.authorized, false);
  assert.equal(wrongToken.error, "unauthorized");

  // Correct NotifyToken -> authorized
  const validNotify = ctx.authorizeDoGet_("notify", "notify-secret", "widget-secret", "notify-secret");
  assert.equal(validNotify.authorized, true);

  // Widget endpoint still uses WidgetToken
  const validWidget = ctx.authorizeDoGet_("", "widget-secret", "widget-secret", "notify-secret");
  assert.equal(validWidget.authorized, true);
});

test("T6-14: N3 structured status & ok consistency (disabled, within_band, config_error)", () => {
  const { ctx } = loadGasContext();

  const disabledStatus = ctx.classifyAccountEvalStatus_({ account: "Acct2", enabled: false }, 1.0, null);
  assert.deepEqual(JSON.parse(JSON.stringify(disabledStatus)), { account: "Acct2", status: "disabled", triggered_rules: [] });
  const disabledResp = ctx.buildNotifyResponse_("2026-12-24", "Acct2", [disabledStatus]);
  assert.equal(disabledResp.ok, true);
  assert.equal(disabledResp.results[0].status, "disabled");

  const withinEval = ctx.evaluateAccountRules_(0.55, 0.4, 0.8, FROZEN_STATE, makeCfg("beta_drift,rate_kelly_kf"));
  const withinStatus = ctx.classifyAccountEvalStatus_(makeCfg("beta_drift,rate_kelly_kf"), 0.55, withinEval);
  assert.deepEqual(JSON.parse(JSON.stringify(withinStatus)), { account: "Acct1", status: "within_band", triggered_rules: [] });
  const withinResp = ctx.buildNotifyResponse_("2026-12-24", "Acct1", [withinStatus]);
  assert.equal(withinResp.ok, true);
  assert.equal(withinResp.results[0].status, "within_band");

  const errEval = ctx.evaluateAccountRules_(1.0, 0.8, 1.4, FROZEN_STATE, makeCfg("rate_kelly_kf:0"));
  const errStatus = ctx.classifyAccountEvalStatus_(makeCfg("rate_kelly_kf:0"), 1.0, errEval);
  assert.equal(errStatus.status, "config_error");
  const errResp = ctx.buildNotifyResponse_("2026-12-24", "Acct1", [errStatus]);
  assert.equal(errResp.ok, false);
});
