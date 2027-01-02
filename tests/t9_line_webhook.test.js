"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { loadGasContext } = require("./helpers/extract");

const MOCK_BUNDLE = Object.freeze({
  list: [
    { account: "Acct1", enabled: true, isPrimary: true, lineIdProp: "Acct1LineID" },
    { account: "Acct2", enabled: true, isPrimary: false, lineIdProp: "Acct2LineID" },
    { account: "Acct3", enabled: true, isPrimary: false, lineIdProp: "Acct3LineID" },
  ],
  byName: {
    Acct1: { account: "Acct1", enabled: true, isPrimary: true, lineIdProp: "Acct1LineID" },
    Acct2: { account: "Acct2", enabled: true, isPrimary: false, lineIdProp: "Acct2LineID" },
    Acct3: { account: "Acct3", enabled: true, isPrimary: false, lineIdProp: "Acct3LineID" },
  },
  primary: { account: "Acct1", enabled: true, isPrimary: true, lineIdProp: "Acct1LineID" },
});

const MOCK_PROPS = Object.freeze({
  Acct1LineID: "U_PRIMARY_1111111111",
  Acct2LineID: "U_FAMILY_2222222222",
  Acct3LineID: "U_FAMILY_3333333333",
});

const propReader = (k) => MOCK_PROPS[k] || "";
const plain = (v) => JSON.parse(JSON.stringify(v));

test("T9-1: resolveLineWebhookSender_ authorizes whitelisted primary and non-primary users", () => {
  const { ctx } = loadGasContext();
  const s1 = ctx.resolveLineWebhookSender_("U_PRIMARY_1111111111", MOCK_BUNDLE, propReader);
  assert.equal(s1.authorized, true);
  assert.equal(s1.account, "Acct1");
  assert.equal(s1.isPrimary, true);

  const s2 = ctx.resolveLineWebhookSender_("U_FAMILY_2222222222", MOCK_BUNDLE, propReader);
  assert.equal(s2.authorized, true);
  assert.equal(s2.account, "Acct2");
  assert.equal(s2.isPrimary, false);
});

test("T9-2: resolveLineWebhookSender_ fails closed for strangers, empty, or partial matches", () => {
  const { ctx } = loadGasContext();
  for (const badId of ["", null, undefined, "U_STRANGER_9999999999", "U_PRIMARY_111111111", "U_PRIMARY_1111111111x"]) {
    const res = ctx.resolveLineWebhookSender_(badId, MOCK_BUNDLE, propReader);
    assert.equal(res.authorized, false, `expected unauthorized for ${String(badId)}`);
  }
});

test("T9-3: parseLineWebhookCommand_ handles Rich Menu text & postback commands for primary", () => {
  const { ctx } = loadGasContext();
  const primary = { authorized: true, account: "Acct1", isPrimary: true };

  assert.deepEqual(plain(ctx.parseLineWebhookCommand_("今日總覽", primary, MOCK_BUNDLE)), { type: "overview" });
  assert.deepEqual(plain(ctx.parseLineWebhookCommand_("overview", primary, MOCK_BUNDLE)), { type: "overview" });
  assert.deepEqual(plain(ctx.parseLineWebhookCommand_("檢查", primary, MOCK_BUNDLE)), { type: "check_account", account: "Acct1" });
  assert.deepEqual(plain(ctx.parseLineWebhookCommand_("檢查Acct2", primary, MOCK_BUNDLE)), { type: "check_account", account: "Acct2" });
  assert.deepEqual(plain(ctx.parseLineWebhookCommand_("檢查 acct3", primary, MOCK_BUNDLE)), { type: "check_account", account: "Acct3" });
  assert.deepEqual(plain(ctx.parseLineWebhookCommand_("check_account:Acct2", primary, MOCK_BUNDLE)), { type: "check_account", account: "Acct2" });
  assert.deepEqual(plain(ctx.parseLineWebhookCommand_("狀態", primary, MOCK_BUNDLE)), { type: "status", account: "Acct1" });
  assert.deepEqual(plain(ctx.parseLineWebhookCommand_("說明", primary, MOCK_BUNDLE)), { type: "help" });
  assert.deepEqual(plain(ctx.parseLineWebhookCommand_("你好隨便聊聊", primary, MOCK_BUNDLE)), { type: "ignored" });
});

test("T9-4: parseLineWebhookCommand_ enforces non-primary account access boundaries", () => {
  const { ctx } = loadGasContext();
  const fam = { authorized: true, account: "Acct2", isPrimary: false };

  // Non-primary asking for overview falls back to own account check (not full multi-account overview)
  assert.deepEqual(plain(ctx.parseLineWebhookCommand_("今日總覽", fam, MOCK_BUNDLE)), { type: "check_account", account: "Acct2" });
  assert.deepEqual(plain(ctx.parseLineWebhookCommand_("檢查", fam, MOCK_BUNDLE)), { type: "check_account", account: "Acct2" });
  assert.deepEqual(plain(ctx.parseLineWebhookCommand_("檢查Acct2", fam, MOCK_BUNDLE)), { type: "check_account", account: "Acct2" });
  assert.deepEqual(plain(ctx.parseLineWebhookCommand_("狀態", fam, MOCK_BUNDLE)), { type: "status", account: "Acct2" });

  // Non-primary requesting another account is forbidden
  assert.deepEqual(plain(ctx.parseLineWebhookCommand_("檢查Acct1", fam, MOCK_BUNDLE)), { type: "forbidden", account: "Acct1" });
  assert.deepEqual(plain(ctx.parseLineWebhookCommand_("檢查 Acct3", fam, MOCK_BUNDLE)), { type: "forbidden", account: "Acct3" });

  // Unauthorized sender is always ignored
  assert.deepEqual(plain(ctx.parseLineWebhookCommand_("今日總覽", { authorized: false }, MOCK_BUNDLE)), { type: "ignored" });
});

test("T9-5: evaluateWebhookThrottle_ enforces 60s cooldown and releases afterward", () => {
  const { ctx } = loadGasContext();
  const baseMs = Date.parse("2026-12-30T11:00:00.000Z");

  const rEmpty = ctx.evaluateWebhookThrottle_({}, baseMs);
  assert.equal(rEmpty.allow, true);

  const rBlocked = ctx.evaluateWebhookThrottle_({ last_webhook_at: "2026-12-30T10:59:25.000Z" }, baseMs);
  assert.equal(rBlocked.allow, false);
  assert.equal(rBlocked.retry_after_sec, 25);

  const rAllowed = ctx.evaluateWebhookThrottle_({ last_webhook_at: "2026-12-30T10:58:59.000Z" }, baseMs);
  assert.equal(rAllowed.allow, true);
});

test("T9-6: buildLineReplyPayload_ and formatWebhookStatusText_ produce valid output", () => {
  const { ctx } = loadGasContext();
  const payload = plain(ctx.buildLineReplyPayload_("tok_abc", "hello"));
  assert.deepEqual(payload, { replyToken: "tok_abc", messages: [{ type: "text", text: "hello" }] });

  const statusText = ctx.formatWebhookStatusText_(
    "Acct1",
    0.878,
    { primaryTargetBeta: 0.60, anyTriggered: false, hasConfigError: false },
    { date: "2026-12-29", sigma_kf_sb: 0.326, sigma_dual: 0.285, rf_ann: 0.0431 },
    false
  );
  assert.match(statusText, /Acct1 即時狀態/);
  assert.match(statusText, /0\.878/);
  assert.match(statusText, /0\.60×/);
  assert.match(statusText, /無需再平衡/);
});

test("T9-7: buildWebhookLogRow_ and sanitizeWebhookLogCell_ guard formula injection and tag unauthorized senders", () => {
  const { ctx } = loadGasContext();
  const ts = "2026-12-31T01:30:00Z";

  const authRow = plain(ctx.buildWebhookLogRow_(ts, "U_PRIMARY_1111111111", { authorized: true, account: "Acct1" }, "message", "今日總覽", "overview"));
  assert.deepEqual(authRow, [ts, "U_PRIMARY_1111111111", "Acct1", "message", "今日總覽", "overview"]);

  const unauthRow = plain(ctx.buildWebhookLogRow_(ts, "U_NEW_FAMILY_9999", { authorized: false }, "message", "=IMPORTXML(\"http://evil\")", "unauthorized"));
  assert.equal(unauthRow[2], "UNAUTHORIZED");
  assert.equal(unauthRow[4], "'=IMPORTXML(\"http://evil\")");
  assert.equal(unauthRow[5], "unauthorized");

  const longText = "A".repeat(250);
  assert.equal(ctx.sanitizeWebhookLogCell_(longText).length, 200);
});

test("T9-8: normalizeDateYmd_ handles Date objects from Google Sheets without false-positive stale", () => {
  const { ctx } = loadGasContext();
  const sheetDate = new Date(2026, 11, 30, 0, 0, 0); // local 2026-12-30
  assert.equal(ctx.normalizeDateYmd_(sheetDate), "2026-12-30");
  assert.equal(ctx.normalizeDateYmd_("2026/12/30"), "2026-12-30");
  assert.equal(ctx.normalizeDateYmd_("2026-12-30"), "2026-12-30");
  assert.equal(ctx.normalizeDateYmd_(""), "");

  // Must not false-positive stale when passed a fresh JS Date object
  assert.equal(ctx.isDataStale_(sheetDate, new Date("2026-12-31T08:00:00Z")), false);
  // Must still detect genuinely stale Date object (>5 days old)
  assert.equal(ctx.isDataStale_(new Date(2026, 11, 20, 0, 0, 0), new Date("2026-12-31T08:00:00Z")), true);

  // evaluateNotifyThrottle_ same-day dedupe works even if last_notify_date is a Date object
  const deduped = ctx.evaluateNotifyThrottle_({ last_notify_date: sheetDate }, "2026-12-30", Date.parse("2026-12-31T08:00:00Z"), false);
  assert.equal(deduped.allow, false);
  assert.equal(deduped.response.deduped, true);
});

test("T9-9: parseLineWebhookCommand_ handles 同步倉位 / sync with primary & non-primary boundaries", () => {
  const { ctx } = loadGasContext();
  const primary = { authorized: true, account: "Acct1", isPrimary: true };
  const fam = { authorized: true, account: "Acct2", isPrimary: false };

  assert.deepEqual(plain(ctx.parseLineWebhookCommand_("同步倉位", primary, MOCK_BUNDLE)), { type: "sync_positions", account: "" });
  assert.deepEqual(plain(ctx.parseLineWebhookCommand_("sync", primary, MOCK_BUNDLE)), { type: "sync_positions", account: "" });
  assert.deepEqual(plain(ctx.parseLineWebhookCommand_("同步Acct2", primary, MOCK_BUNDLE)), { type: "sync_positions", account: "Acct2" });

  // Non-primary syncs own account only, forbidden from syncing others
  assert.deepEqual(plain(ctx.parseLineWebhookCommand_("同步倉位", fam, MOCK_BUNDLE)), { type: "sync_positions", account: "Acct2" });
  assert.deepEqual(plain(ctx.parseLineWebhookCommand_("同步 Acct1", fam, MOCK_BUNDLE)), { type: "forbidden", account: "Acct1" });
});

test("T9-10: formatPositionSyncSummary_ formats share diffs, missing tickers, and no-op status", () => {
  const { ctx } = loadGasContext();
  assert.match(ctx.formatPositionSyncSummary_({ ok: true, results: [] }), /無需更新/);
  assert.match(ctx.formatPositionSyncSummary_({ ok: false, error: "NO_OUTPUT_SHEET" }), /StockerXFolderID/);

  const msg = ctx.formatPositionSyncSummary_({
    ok: true,
    results: [
      {
        account: "Acct1",
        skipped: false,
        updated: 2,
        newBeta: 1.000,
        changes: [
          { code: "ETF1", oldShares: 1000, newShares: 2000 },
          { code: "ETF2X", oldShares: 500, newShares: 300 },
        ],
        missingInMain: ["BOND1"],
      },
    ],
  });
  assert.match(msg, /Acct1：更新 2 檔｜新 Beta 1\.000/);
  assert.match(msg, /ETF1：1,000 → 2,000/);
  assert.match(msg, /原表尚無代碼.*BOND1/);
  assert.match(msg, /手動現金\/負債列/);
});

test("T9-11: computeShareSyncUpdates_ updates only first occurrence of duplicate tickers and warns", () => {
  const { ctx } = loadGasContext();
  const srcMap = { ETF1: 2000, BOND2: 5000, NEW1: 100 };
  const dstCodes = [["ETF1"], ["BOND2"], ["BOND2"], ["CASH_NTD"]];
  const dstShares = [[1000], [3000], [3000], [50000]];

  const plan = plain(ctx.computeShareSyncUpdates_(srcMap, dstCodes, dstShares));
  assert.equal(plan.updated, 2);
  assert.deepEqual(plan.nextShares, [[2000], [5000], [3000], [50000]]);
  assert.deepEqual(plan.duplicateInMain, ["BOND2"]);
  assert.deepEqual(plan.missingInMain, ["NEW1"]);
  assert.equal(plan.changes.length, 2);

  const summary = ctx.formatPositionSyncSummary_({
    ok: true,
    results: [
      {
        account: "Acct1",
        skipped: false,
        updated: plan.updated,
        newBeta: 1.0,
        changes: plan.changes,
        missingInMain: plan.missingInMain,
        duplicateInMain: plan.duplicateInMain,
      },
    ],
  });
  assert.match(summary, /偵測到重複代碼.*BOND2/);
});
