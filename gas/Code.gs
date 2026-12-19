/**
 * NDX Dynamic Volatility & Multi-Rule Beta Monitor (Google Apps Script)
 *
 * Security & Architecture (per ARCHITECTURE_SPEC.md):
 *  - ZERO hardcoded tokens, spreadsheet IDs, LINE IDs, or personal emails.
 *  - Reads all secrets strictly via PropertiesService.getScriptProperties().
 *  - Fetches t-1 market data from GitHub raw CSV (never scrapes Yahoo Finance).
 *  - Supports multi-rule per-account alerts via `Config` tab (e.g. "beta_drift,rate_kelly_kf").
 *  - Persists filter state & trading-day/stale-data guards in `State` tab.
 *  - Exposes minimal read-only Widget JSON via `doGet(e)` (NO asset values or share counts).
 */

// ╔══════════════════════════════════════════════════════════════════════╗
//   FROZEN CONSTANTS (0.000% parity with index.html & benchmark_strategies.py)
// ╚══════════════════════════════════════════════════════════════════════╝
const MARKET_CSV_URL = "https://raw.githubusercontent.com/petahung/monte_carlo_sim/main/data/ndx_leveraged.csv";

const KF_CONST = Object.freeze({
  BIAS_10: -0.05760323520651889, // 0.5 * (digamma(4.5) - ln(4.5))
  R_10:     0.12436255151734016, // 0.5 * trigamma(4.5)
  PHI:      0.98,
  Q_BASE:   0.0005,
  Q_MULT:   25.0,
  SB_MULT:  1.113,
  X_BAR:    Math.log(0.22),
  P_INIT:   0.05,
  SQRT_252: Math.sqrt(252)
});

const STALE_CALENDAR_DAYS = 5; // Flag data_stale if latest CSV date is older than 5 calendar days

const ACCOUNT_PROP_MAP = Object.freeze({
  Peta:   { lineIdKey: "PetaLineID",   archiveSheetKey: "PetaSheetID" },
  Sylvia: { lineIdKey: "SylviaLineID", archiveSheetKey: "SylviaSheetID" },
  Mom:    { lineIdKey: "MomLineID",    archiveSheetKey: "MomSheetID" }
});

const DEFAULT_CONFIG_ROWS = [
  // Account, Enabled, Rules, mu, kelly_k, spread, l_max, deadband, mm_c, sr_target, lo_vol_target, lo_l_max, NotifyPetaOnAlert
  ["Peta",   true, "beta_drift,rate_kelly_kf", 0.16, 0.50, 0.0075, 1.60, 0.15, 0.055, 0.65, 0.20, 1.20, false],
  ["Sylvia", true, "beta_drift",               0.16, 0.50, 0.0075, 1.60, 0.15, 0.055, 0.65, 0.20, 1.20, true],
  ["Mom",    true, "beta_drift",               0.16, 0.50, 0.0075, 1.60, 0.15, 0.055, 0.65, 0.20, 1.20, true]
];

const RULE_LABELS = Object.freeze({
  beta_drift:      "Beta Drift (靜態上下限)",
  rate_kelly_kf:   "★ Rate-Kelly 同β (KF×1.113)",
  rate_kelly_dual: "Rate-Kelly 原版 (Dual-HV)",
  mm_kf:           "Moreira-Muir 1/σ² (KF×1.113)",
  rate_lo_065:     "Rate-Lo 防禦 (SR=0.65)",
  lo_20_12:        "Lo Dual 防禦 (20%/1.2×)"
});

// ╔══════════════════════════════════════════════════════════════════════╗
//   PROPERTIES & SPREADSHEET HELPERS
// ╚══════════════════════════════════════════════════════════════════════╝
function getProp_(key, required) {
  const val = PropertiesService.getScriptProperties().getProperty(key);
  if (required && (!val || !String(val).trim())) {
    throw new Error("Missing required Script Property: " + key);
  }
  return val ? String(val).trim() : "";
}

function getMainSS_() {
  return SpreadsheetApp.openById(getProp_("MainSheetID", true));
}

function ensureConfigSheet_(ss) {
  let sh = ss.getSheetByName("Config");
  if (!sh) {
    sh = ss.insertSheet("Config");
    const headers = [
      "Account", "Enabled", "Rules", "mu", "kelly_k", "spread",
      "l_max", "deadband", "mm_c", "sr_target", "lo_vol_target", "lo_l_max", "NotifyPetaOnAlert"
    ];
    sh.getRange(1, 1, 1, headers.length).setValues([headers]).setFontWeight("bold");
    sh.getRange(2, 1, DEFAULT_CONFIG_ROWS.length, headers.length).setValues(DEFAULT_CONFIG_ROWS);
    sh.setFrozenRows(1);
    Logger.log("Info: Auto-created `Config` sheet with default multi-rule rows.");
  }
  return sh;
}

function loadAccountConfigs_(ss) {
  const sh = ensureConfigSheet_(ss);
  const values = sh.getDataRange().getValues();
  const configs = {};
  for (let i = 1; i < values.length; i++) {
    const row = values[i];
    const name = String(row[0] || "").trim();
    if (!name) continue;
    const rawRules = String(row[2] || "beta_drift");
    const rules = rawRules
      .split(/[,;+|]/)
      .map(s => s.trim().toLowerCase())
      .filter(Boolean);
    configs[name] = {
      account: name,
      enabled: row[1] === true || String(row[1]).toUpperCase() === "TRUE",
      rules: rules.length ? rules : ["beta_drift"],
      mu: numOr_(row[3], 0.16),
      kellyK: numOr_(row[4], 0.50),
      spread: numOr_(row[5], 0.0075),
      lMax: numOr_(row[6], 1.60),
      deadband: numOr_(row[7], 0.15),
      mmC: numOr_(row[8], 0.055),
      srTarget: numOr_(row[9], 0.65),
      loVolTarget: numOr_(row[10], 0.20),
      loLMax: numOr_(row[11], 1.20),
      notifyPetaOnAlert: row[12] === true || String(row[12]).toUpperCase() === "TRUE"
    };
  }
  return configs;
}

function ensureStateSheet_(ss) {
  let sh = ss.getSheetByName("State");
  if (!sh) {
    sh = ss.insertSheet("State");
    sh.getRange(1, 1, 1, 3).setValues([["Key", "Value", "UpdatedAt"]]).setFontWeight("bold");
    sh.setFrozenRows(1);
    Logger.log("Info: Auto-created `State` sheet.");
  }
  return sh;
}

function readStateMap_(ss) {
  const sh = ensureStateSheet_(ss);
  const data = sh.getDataRange().getValues();
  const map = {};
  for (let i = 1; i < data.length; i++) {
    const k = String(data[i][0] || "").trim();
    if (k) map[k] = data[i][1];
  }
  return map;
}

function writeStateMap_(ss, stateObj) {
  const sh = ensureStateSheet_(ss);
  const nowStr = Utilities.formatDate(new Date(), Session.getScriptTimeZone(), "yyyy-MM-dd HH:mm:ss");
  const keys = Object.keys(stateObj);
  const rows = keys.map(k => [k, stateObj[k], nowStr]);
  if (sh.getLastRow() > 1) {
    sh.getRange(2, 1, sh.getLastRow() - 1, 3).clearContent();
  }
  if (rows.length) {
    sh.getRange(2, 1, rows.length, 3).setValues(rows);
  }
}

function numOr_(v, fallback) {
  const n = Number(v);
  return isFinite(n) && v !== "" && v !== null ? n : fallback;
}

// ╔══════════════════════════════════════════════════════════════════════╗
//   CORE QUANT ENGINE (Pure JS — 0.000% parity with index.html & Python)
// ╚══════════════════════════════════════════════════════════════════════╝

/**
 * Parse GitHub `data/ndx_leveraged.csv` and compute strictly causal end-of-file
 * signals (usable for the next trading session t, given data through t-1).
 *
 * Note: Running the exact O(N) single-pass filter over ~10,000 rows takes <25ms
 * in V8 and guarantees zero state drift vs. index.html and benchmark_strategies.py.
 */
function computeMarketSignalsFromCsv_(csvText) {
  const lines = csvText.trim().split(/\r?\n/);
  if (lines.length < 130) {
    throw new Error("ndx_leveraged.csv has insufficient rows: " + lines.length);
  }
  const hdr = lines[0].split(",").map(s => s.trim());
  const iDate = hdr.indexOf("Date");
  const iRet  = hdr.indexOf("NDX_DailyReturn");
  const iRf   = hdr.indexOf("RF_Annual_Pct");
  if (iDate < 0 || iRet < 0 || iRf < 0) {
    throw new Error("Missing required columns in ndx_leveraged.csv");
  }

  const N = lines.length - 1;
  const ndxR = new Float64Array(N);
  let lastDate = "";
  let lastRfAnn = 0.04;

  for (let i = 0; i < N; i++) {
    const cols = lines[i + 1].split(",");
    if (cols.length <= Math.max(iDate, iRet, iRf)) continue;
    lastDate = cols[iDate].trim();
    const r = parseFloat(cols[iRet]) / 100.0;
    ndxR[i] = isFinite(r) ? r : 0.0;
    const rf = parseFloat(cols[iRf]) / 100.0;
    if (isFinite(rf)) lastRfAnn = rf;
  }

  // Exact single-pass rolling sums + KF-Smooth↑(10d) × 1.113
  // Loop runs through index i = N (representing next trading day using [0 .. N-1]).
  let sum10 = 0, sumSq10 = 0;
  let sum21 = 0, sumSq21 = 0;
  let sum125 = 0, sumSq125 = 0;
  let kfX = KF_CONST.X_BAR;
  let kfP = KF_CONST.P_INIT;
  let sigmaKfSb = Math.exp(kfX + 0.5 * kfP) * KF_CONST.SB_MULT;
  let hv21 = 0.20, hv125 = 0.20;
  let lastInnovCrisis = false;

  for (let i = 0; i <= N; i++) {
    if (i >= 21) {
      const m21 = sum21 / 21;
      hv21 = Math.sqrt(Math.max(0, (sumSq21 - 21 * m21 * m21) / 20)) * KF_CONST.SQRT_252;
    }
    if (i >= 125) {
      const m125 = sum125 / 125;
      hv125 = Math.sqrt(Math.max(0, (sumSq125 - 125 * m125 * m125) / 124)) * KF_CONST.SQRT_252;
    }
    if (i >= 10) {
      const m10 = sum10 / 10;
      const hv10 = Math.max(0.02, Math.sqrt(Math.max(0, (sumSq10 - 10 * m10 * m10) / 9)) * KF_CONST.SQRT_252);
      const z = Math.log(hv10) - KF_CONST.BIAS_10;
      const xPred = KF_CONST.X_BAR + KF_CONST.PHI * (kfX - KF_CONST.X_BAR);
      let pPred = KF_CONST.PHI * KF_CONST.PHI * kfP + KF_CONST.Q_BASE;
      const innov = z - xPred;
      let S = pPred + KF_CONST.R_10;
      lastInnovCrisis = innov > 2.0 * Math.sqrt(S);
      if (lastInnovCrisis) {
        pPred = KF_CONST.PHI * KF_CONST.PHI * kfP + KF_CONST.Q_BASE * KF_CONST.Q_MULT;
        S = pPred + KF_CONST.R_10;
      }
      const K = pPred / S;
      kfX = xPred + K * innov;
      kfP = (1.0 - K) * pPred;
      sigmaKfSb = Math.max(0.04, Math.min(2.50, Math.exp(kfX + 0.5 * kfP))) * KF_CONST.SB_MULT;
    }

    if (i < N) {
      const r = ndxR[i];
      sum10 += r; sumSq10 += r * r;
      if (i >= 10) { const o = ndxR[i - 10]; sum10 -= o; sumSq10 -= o * o; }
      sum21 += r; sumSq21 += r * r;
      if (i >= 21) { const o = ndxR[i - 21]; sum21 -= o; sumSq21 -= o * o; }
      sum125 += r; sumSq125 += r * r;
      if (i >= 125) { const o = ndxR[i - 125]; sum125 -= o; sumSq125 -= o * o; }
    }
  }

  const sigmaDual = Math.max(hv21, hv125, 0.04);
  return {
    date: lastDate,
    rows: N,
    rf_ann: lastRfAnn,
    hv21: hv21,
    hv125: hv125,
    sigma_dual: sigmaDual,
    sigma_kf_sb: sigmaKfSb,
    kf_x_hat: kfX,
    kf_p: kfP,
    crisis_accel: lastInnovCrisis
  };
}

/**
 * Compute target Beta for a single dynamic rule given t-1 market state and account config.
 */
function computeRuleTargetBeta_(rule, state, cfg) {
  const sigDual = Math.max(state.sigma_dual || 0.20, 0.04);
  const sigKf   = Math.max(state.sigma_kf_sb || sigDual, 0.04);
  const rf      = isFinite(state.rf_ann) ? state.rf_ann : 0.04;
  const lMax    = cfg.lMax != null ? cfg.lMax : 1.60;

  if (rule === "rate_kelly_kf" || rule === "rate_kelly_dual") {
    const sig = rule === "rate_kelly_kf" ? sigKf : sigDual;
    const v = sig * sig;
    const wCash = Math.max(0, cfg.kellyK * (cfg.mu - rf) / v);
    const wLev  = Math.max(0, cfg.kellyK * (cfg.mu - (rf + cfg.spread)) / v);
    const w = wCash <= 1.0 ? wCash : (wLev > 1.0 ? wLev : 1.0);
    return Math.max(0, Math.min(lMax, w));
  }
  if (rule === "mm_kf") {
    return Math.max(0, Math.min(lMax, cfg.mmC / (sigKf * sigKf)));
  }
  if (rule === "rate_lo_065") {
    const denom = cfg.srTarget * sigDual;
    const wCash = Math.max(0, (cfg.mu - rf) / denom);
    const wLev  = Math.max(0, (cfg.mu - (rf + cfg.spread)) / denom);
    const w = wCash <= 1.0 ? wCash : (wLev > 1.0 ? wLev : 1.0);
    return Math.max(0, Math.min(lMax, w));
  }
  if (rule === "lo_20_12") {
    const cap = cfg.loLMax != null ? cfg.loLMax : 1.20;
    return Math.max(0, Math.min(cap, cfg.loVolTarget / sigDual));
  }
  return null;
}

/**
 * Convert target Beta w in [0, 2] into [1x, 2x, Cash] ratio strings for readable alerts.
 */
function formatBetaAlloc_(w) {
  const c = Math.max(0, Math.min(2.0, w));
  if (c <= 1.0) {
    return "1x " + Math.round(c * 100) + "% / 現金 " + Math.round((1 - c) * 100) + "%";
  }
  return "1x " + Math.round((2 - c) * 100) + "% / 2x " + Math.round((c - 1) * 100) + "%";
}

/**
 * Evaluate ALL configured rules for an account (supports multi-rule alerting).
 */
function evaluateAccountRules_(actualBeta, lowerLimit, upperLimit, state, cfg) {
  const results = [];
  let anyTriggered = false;
  let primaryTargetBeta = null;

  for (let i = 0; i < cfg.rules.length; i++) {
    const rule = cfg.rules[i];
    if (rule === "beta_drift") {
      const over  = isFinite(upperLimit) && actualBeta > upperLimit;
      const under = isFinite(lowerLimit) && actualBeta < lowerLimit;
      const trig  = over || under;
      if (trig) anyTriggered = true;
      results.push({
        rule: rule,
        label: RULE_LABELS[rule] || rule,
        triggered: trig,
        direction: over ? "減碼" : (under ? "加碼" : "維持"),
        lower: lowerLimit,
        upper: upperLimit
      });
    } else {
      const tgt = computeRuleTargetBeta_(rule, state, cfg);
      if (tgt === null) continue;
      if (primaryTargetBeta === null) primaryTargetBeta = tgt;
      const diff = tgt - actualBeta;
      const trig = Math.abs(diff) >= cfg.deadband;
      if (trig) anyTriggered = true;
      results.push({
        rule: rule,
        label: RULE_LABELS[rule] || rule,
        triggered: trig,
        direction: diff > 0 ? "加碼" : "減碼",
        target_beta: Number(tgt.toFixed(3)),
        diff: Number(diff.toFixed(3)),
        deadband: cfg.deadband,
        alloc_hint: formatBetaAlloc_(tgt)
      });
    }
  }

  return {
    anyTriggered: anyTriggered,
    primaryTargetBeta: primaryTargetBeta,
    rules: results
  };
}

function isDataStale_(csvDateStr, nowDate) {
  if (!csvDateStr) return true;
  const parts = String(csvDateStr).split("-");
  if (parts.length !== 3) return true;
  const csvMs = Date.UTC(Number(parts[0]), Number(parts[1]) - 1, Number(parts[2]));
  const ref = nowDate || new Date();
  const ageDays = (ref.getTime() - csvMs) / (1000 * 60 * 60 * 24);
  return ageDays > STALE_CALENDAR_DAYS;
}

// ╔══════════════════════════════════════════════════════════════════════╗
//   MARKET DATA SYNC & STATE PERSISTENCE
// ╚══════════════════════════════════════════════════════════════════════╝
function fetchAndPersistMarketState_(ss) {
  const res = UrlFetchApp.fetch(MARKET_CSV_URL, { muteHttpExceptions: true });
  if (res.getResponseCode() !== 200) {
    throw new Error("Failed to fetch GitHub CSV: HTTP " + res.getResponseCode());
  }
  const prevState = readStateMap_(ss);
  const sig = computeMarketSignalsFromCsv_(res.getContentText());
  const stale = isDataStale_(sig.date, new Date());
  const isNewTradingDay = String(prevState.last_date || "") !== sig.date;

  // Precompute default Top 5 reference targets for State & Widget
  const defCfg = {
    mu: 0.16, kellyK: 0.50, spread: 0.0075, lMax: 1.60,
    deadband: 0.15, mmC: 0.055, srTarget: 0.65, loVolTarget: 0.20, loLMax: 1.20
  };
  const top1Beta = computeRuleTargetBeta_("rate_kelly_kf", sig, defCfg);
  const top2Beta = computeRuleTargetBeta_("rate_kelly_dual", sig, defCfg);
  const top3Beta = computeRuleTargetBeta_("mm_kf", sig, defCfg);
  const top4Beta = computeRuleTargetBeta_("rate_lo_065", sig, defCfg);
  const top5Beta = computeRuleTargetBeta_("lo_20_12", sig, defCfg);

  writeStateMap_(ss, {
    last_date: sig.date,
    data_stale: stale,
    rf_ann: Number(sig.rf_ann.toFixed(6)),
    hv21: Number(sig.hv21.toFixed(6)),
    hv125: Number(sig.hv125.toFixed(6)),
    sigma_dual: Number(sig.sigma_dual.toFixed(6)),
    sigma_kf_sb: Number(sig.sigma_kf_sb.toFixed(6)),
    kf_x_hat: Number(sig.kf_x_hat.toFixed(6)),
    kf_p: Number(sig.kf_p.toFixed(6)),
    crisis_accel: sig.crisis_accel,
    target_rate_kelly_kf: Number(top1Beta.toFixed(3)),
    target_rate_kelly_dual: Number(top2Beta.toFixed(3)),
    target_mm_kf: Number(top3Beta.toFixed(3)),
    target_rate_lo_065: Number(top4Beta.toFixed(3)),
    target_lo_20_12: Number(top5Beta.toFixed(3))
  });

  return {
    signal: sig,
    stale: stale,
    isNewTradingDay: isNewTradingDay,
    targets: {
      rate_kelly_kf: top1Beta,
      rate_kelly_dual: top2Beta,
      mm_kf: top3Beta,
      rate_lo_065: top4Beta,
      lo_20_12: top5Beta
    }
  };
}

/**
 * Manual trigger helper: refresh market state in `State` tab without sending alerts.
 */
function refreshMarketState() {
  const ss = getMainSS_();
  const out = fetchAndPersistMarketState_(ss);
  Logger.log("Refreshed State: " + JSON.stringify(out));
  return out;
}

// ╔══════════════════════════════════════════════════════════════════════╗
//   STOCKERX DRIVE SYNC SCAFFOLD (Option B — awaiting sanitized CSV sample)
// ╚══════════════════════════════════════════════════════════════════════╝
function syncPortfolioFromDrive_() {
  const folderId = getProp_("StockerXFolderID", false);
  if (!folderId) {
    Logger.log("Info: StockerXFolderID not set; skipping Drive portfolio sync.");
    return { synced: false, reason: "NO_FOLDER_ID" };
  }
  const props = PropertiesService.getScriptProperties();
  const lastFileId = props.getProperty("LastProcessedFileID") || "";
  const folder = DriveApp.getFolderById(folderId);
  const files = folder.getFiles();

  let newestFile = null;
  let newestMs = 0;
  while (files.hasNext()) {
    const f = files.next();
    if (!/\.csv$/i.test(f.getName())) continue;
    const ms = f.getLastUpdated().getTime();
    if (ms > newestMs) {
      newestMs = ms;
      newestFile = f;
    }
  }
  if (!newestFile) {
    Logger.log("Info: No CSV files in StockerXFolderID.");
    return { synced: false, reason: "NO_CSV" };
  }
  if (newestFile.getId() === lastFileId) {
    Logger.log("Info: Latest StockerX CSV already processed (" + newestFile.getName() + ").");
    return { synced: false, reason: "ALREADY_PROCESSED" };
  }

  // Strip UTF-8 BOM safely and validate CSV structure; do NOT overwrite Portfolio until schema is mapped
  const rawText = newestFile.getBlob().getDataAsString("UTF-8").replace(/^\uFEFF/, "");
  const rows = Utilities.parseCsv(rawText);
  if (!rows || rows.length < 2) {
    Logger.log("Warn: StockerX CSV appears empty; Portfolio left untouched.");
    return { synced: false, reason: "EMPTY_CSV" };
  }
  Logger.log("Info: Detected new StockerX CSV `" + newestFile.getName() + "` (" + rows.length + " rows). Parser awaiting finalized column mapping.");
  return { synced: false, reason: "PARSER_PENDING_SCHEMA", fileId: newestFile.getId(), rows: rows.length };
}

// ╔══════════════════════════════════════════════════════════════════════╗
//   MULTI-RULE BETA CHECK & NOTIFICATIONS (LINE + Email)
// ╚══════════════════════════════════════════════════════════════════════╝
function checkBetaAndNotify(Name, marketCtx, acctConfigs) {
  const ss = getMainSS_();
  const configs = acctConfigs || loadAccountConfigs_(ss);
  const cfg = configs[Name] || {
    account: Name, enabled: true, rules: ["beta_drift"],
    mu: 0.16, kellyK: 0.50, spread: 0.0075, lMax: 1.60,
    deadband: 0.15, mmC: 0.055, srTarget: 0.65, loVolTarget: 0.20, loLMax: 1.20,
    notifyPetaOnAlert: Name !== "Peta"
  };
  if (!cfg.enabled) {
    Logger.log("Info: Account " + Name + " disabled in Config; skipping.");
    return;
  }

  const sheet = ss.getSheetByName(Name);
  if (!sheet) {
    Logger.log("Warn: Sheet not found for account: " + Name);
    return;
  }

  const actualBeta = sheet.getRange("CurrentBeta").getValue();
  const upperLimit = sheet.getRange("BetaUpperBound").getValue();
  const lowerLimit = sheet.getRange("BetaLowerBound").getValue();
  if (typeof actualBeta !== "number" || !isFinite(actualBeta)) {
    Logger.log("Warn: CurrentBeta is not a finite number for " + Name);
    return;
  }

  const ctx = marketCtx || fetchAndPersistMarketState_(ss);
  const evalRes = evaluateAccountRules_(actualBeta, lowerLimit, upperLimit, ctx.signal, cfg);

  if (!evalRes.anyTriggered) {
    Logger.log("Info: checkBetaAndNotify(" + Name + ") — all rules within band.");
    return;
  }

  // Build ONE consolidated alert listing every triggered rule
  const triggered = evalRes.rules.filter(r => r.triggered);
  const lines = [
    "Hi, " + Name + "! 👋",
    "⚠️ 觸發再平衡警報（" + triggered.length + "/" + evalRes.rules.length + " 項規則）",
    "📊 目前 Beta：" + actualBeta.toFixed(3) + "（數據日 " + ctx.signal.date + "）"
  ];

  for (let i = 0; i < triggered.length; i++) {
    const r = triggered[i];
    if (r.rule === "beta_drift") {
      const icon = r.direction === "加碼" ? "📉" : "📈";
      lines.push(icon + " [" + r.label + "] 超出 " + r.lower + " ~ " + r.upper + " → 建議" + r.direction);
    } else {
      const icon = r.direction === "加碼" ? "📉" : "📈";
      lines.push(
        icon + " [" + r.label + "] 目標 " + r.target_beta.toFixed(2) +
        "（差 " + (r.diff >= 0 ? "+" : "") + r.diff.toFixed(2) + " ≥ δ " + r.deadband.toFixed(2) + "）" +
        " → 建議" + r.direction + "（" + r.alloc_hint + "）"
      );
    }
  }

  if (ctx.stale) {
    lines.push("⏳ 注意：GitHub 市場數據已逾 " + STALE_CALENDAR_DAYS + " 日未更新，請確認 Actions 狀態。");
  }

  const msg = lines.join("\n");
  const propInfo = ACCOUNT_PROP_MAP[Name];
  const userLineId = propInfo ? getProp_(propInfo.lineIdKey, false) : "";
  const petaLineId = getProp_("PetaLineID", false);

  if (userLineId) {
    sendLineMessage(userLineId, msg);
  }
  if (Name !== "Peta" && cfg.notifyPetaOnAlert && petaLineId && petaLineId !== userLineId) {
    sendLineMessage(petaLineId, msg);
  }

  const emailRecipient = getProp_("AlertEmail", false);
  if (emailRecipient) {
    const subject = "⚠️ Beta 再平衡警報：" + Name + " (" + actualBeta.toFixed(2) + " · " + triggered.map(r => r.rule).join("+") + ")";
    MailApp.sendEmail(emailRecipient, subject, msg);
  } else {
    Logger.log("Info: AlertEmail Script Property not set; skipped Email alert.");
  }

  Logger.log("Info: checkBetaAndNotify(" + Name + ") sent alert for: " + triggered.map(r => r.rule).join(", "));
}

function checkEveryBeta(marketCtx) {
  const ss = getMainSS_();
  const petaLineId = getProp_("PetaLineID", true);

  const petaSheet   = ss.getSheetByName("Peta");
  const sylviaSheet = ss.getSheetByName("Sylvia");
  const momSheet    = ss.getSheetByName("Mom");

  const PetaBeta   = petaSheet.getRange("CurrentBeta").getValue();
  const SylviaBeta = sylviaSheet.getRange("CurrentBeta").getValue();
  const MomBeta    = momSheet.getRange("CurrentBeta").getValue();

  const rawTime = momSheet.getRange("sheetTime").getValue();
  const dt = rawTime instanceof Date ? rawTime : new Date(rawTime || new Date());
  const timezone = Session.getScriptTimeZone();
  const formattedDate = Utilities.formatDate(dt, timezone, "yyyy年MM月dd日");
  const weekdays = ["星期日", "星期一", "星期二", "星期三", "星期四", "星期五", "星期六"];
  const fullDate = formattedDate + "（" + weekdays[dt.getDay()] + "）";

  if (typeof PetaBeta === "number" && typeof SylviaBeta === "number" && typeof MomBeta === "number") {
    const lines = [
      fullDate,
      "🥇\tPeta's Beta：" + PetaBeta.toFixed(3),
      "🥈\tSylvia's Beta：" + SylviaBeta.toFixed(3),
      "🥉\tMom's Beta：" + MomBeta.toFixed(3)
    ];

    if (marketCtx && marketCtx.signal) {
      const s = marketCtx.signal;
      lines.push("──────────");
      lines.push("📡 NDX (" + s.date + ") σ_KF " + (s.sigma_kf_sb * 100).toFixed(1) + "% · Dual " + (s.sigma_dual * 100).toFixed(1) + "% · ^IRX " + (s.rf_ann * 100).toFixed(2) + "%");
      lines.push("🎯 Top1 Rate-Kelly KF 目標：" + marketCtx.targets.rate_kelly_kf.toFixed(2) + "×（" + formatBetaAlloc_(marketCtx.targets.rate_kelly_kf) + "）");
      if (marketCtx.stale) {
        lines.push("⚠️ 市場數據逾 " + STALE_CALENDAR_DAYS + " 日未更新！");
      }
    }

    sendLineMessage(petaLineId, lines.join("\n"));
    logBetaToSheet([formattedDate, PetaBeta.toFixed(3), SylviaBeta.toFixed(3), MomBeta.toFixed(3)]);
  }
  Logger.log("Info: checkEveryBeta() finished.");
}

function logBetaToSheet(rowValues) {
  const logSheetId = getProp_("LogBetaSheetID", true);
  const sheet = SpreadsheetApp.openById(logSheetId).getSheetByName("Beta log");
  sheet.appendRow(rowValues);
}

/**
 * Main daily time-driven trigger entry point.
 */
function periodicCheckBeta() {
  const today = new Date();
  const day = today.getDay();
  if (day === 0 || day === 6) {
    Logger.log("今天是假日，不執行。");
    return;
  }

  Logger.log("今天是平日，執行每日監控任務...");
  const ss = getMainSS_();

  // 1. Optional StockerX Drive sync (safe no-op if StockerXFolderID not configured)
  syncPortfolioFromDrive_();

  // 2. Fetch t-1 market signals from GitHub & persist State
  const marketCtx = fetchAndPersistMarketState_(ss);
  const configs = loadAccountConfigs_(ss);

  // 3. Daily summary to Peta
  checkEveryBeta(marketCtx);

  // 4. Trading-day guard: if US market was closed (same CSV date) and not stale, log note
  if (!marketCtx.isNewTradingDay) {
    Logger.log("Info: GitHub CSV date unchanged (" + marketCtx.signal.date + ", US holiday or pre-update). Still evaluating live sheet Betas.");
  }

  // 5. Evaluate each configured account's rules (supports multi-rule alerting)
  const accounts = Object.keys(configs);
  for (let i = 0; i < accounts.length; i++) {
    checkBetaAndNotify(accounts[i], marketCtx, configs);
  }
}

// ╔══════════════════════════════════════════════════════════════════════╗
//   READ-ONLY WIDGET ENDPOINT (doGet) — Minimal JSON, Zero Asset/Share PII
// ╚══════════════════════════════════════════════════════════════════════╝
function doGet(e) {
  const expectedToken = getProp_("WidgetToken", false);
  const providedToken = (e && e.parameter && e.parameter.token) ? String(e.parameter.token) : "";
  if (expectedToken && providedToken !== expectedToken) {
    return jsonResponse_({ error: "unauthorized" });
  }

  try {
    const ss = getMainSS_();
    const account = (e && e.parameter && e.parameter.account) ? String(e.parameter.account).trim() : "Peta";
    const configs = loadAccountConfigs_(ss);
    const cfg = configs[account];
    if (!cfg) {
      return jsonResponse_({ error: "unknown_account" });
    }

    const st = readStateMap_(ss);
    const state = {
      date: String(st.last_date || ""),
      rf_ann: numOr_(st.rf_ann, 0.04),
      sigma_dual: numOr_(st.sigma_dual, 0.20),
      sigma_kf_sb: numOr_(st.sigma_kf_sb, 0.22)
    };
    const stale = st.data_stale === true || String(st.data_stale).toUpperCase() === "TRUE" || isDataStale_(state.date, new Date());

    const sh = ss.getSheetByName(account);
    const actualBeta = sh ? Number(sh.getRange("CurrentBeta").getValue()) : NaN;
    const lowerLimit = sh ? Number(sh.getRange("BetaLowerBound").getValue()) : NaN;
    const upperLimit = sh ? Number(sh.getRange("BetaUpperBound").getValue()) : NaN;

    const evalRes = evaluateAccountRules_(actualBeta, lowerLimit, upperLimit, state, cfg);
    const payload = {
      date: state.date,
      account: account,
      target_beta: evalRes.primaryTargetBeta !== null ? Number(evalRes.primaryTargetBeta.toFixed(3)) : null,
      actual_beta: isFinite(actualBeta) ? Number(actualBeta.toFixed(3)) : null,
      rebalance: evalRes.anyTriggered,
      data_stale: stale,
      rules: evalRes.rules
    };
    return jsonResponse_(payload);
  } catch (err) {
    Logger.log("doGet error: " + err.toString());
    return jsonResponse_({ error: "internal_error" });
  }
}

function jsonResponse_(obj) {
  return ContentService
    .createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}

// ╔══════════════════════════════════════════════════════════════════════╗
//   ARCHIVE SNAPSHOT HELPER (Preserved from original deployed .gs)
// ╚══════════════════════════════════════════════════════════════════════╝
function copySheetToAnotherSpreadsheet() {
  const sourceSS = SpreadsheetApp.getActiveSpreadsheet();
  const sourceSheet = sourceSS.getActiveSheet();
  const name = sourceSheet.getName();

  const propInfo = ACCOUNT_PROP_MAP[name];
  if (!propInfo) {
    SpreadsheetApp.getActive().toast("目前分頁「" + name + "」未設定對應的備份試算表 ID。", "略過");
    return;
  }
  const targetSpreadsheetId = getProp_(propInfo.archiveSheetKey, true);

  const today = new Date();
  const baseName = Utilities.formatDate(today, Session.getScriptTimeZone(), "yyyyMMdd");
  let newSheetName = baseName;

  const targetSS = SpreadsheetApp.openById(targetSpreadsheetId);
  let counter = 1;
  while (targetSS.getSheetByName(newSheetName)) {
    newSheetName = baseName + " (" + counter + ")";
    counter++;
  }

  const newSheet = targetSS.insertSheet(newSheetName);
  targetSS.setActiveSheet(newSheet);
  targetSS.moveActiveSheet(1);

  const range = sourceSheet.getDataRange();
  const numRows = range.getNumRows();
  const numCols = range.getNumColumns();
  const dstRange = newSheet.getRange(1, 1, numRows, numCols);
  dstRange.setValues(range.getValues());
  dstRange.setBackgrounds(range.getBackgrounds());
  dstRange.setFontWeights(range.getFontWeights());
  dstRange.setFontColors(range.getFontColors());
  dstRange.setFontFamilies(range.getFontFamilies());
  dstRange.setFontSizes(range.getFontSizes());
  dstRange.setHorizontalAlignments(range.getHorizontalAlignments());
  dstRange.setVerticalAlignments(range.getVerticalAlignments());
  dstRange.setWraps(range.getWraps());

  for (let col = 1; col <= numCols; col++) {
    newSheet.setColumnWidth(col, sourceSheet.getColumnWidth(col));
  }
  for (let row = 1; row <= numRows; row++) {
    newSheet.setRowHeight(row, sourceSheet.getRowHeight(row));
  }

  SpreadsheetApp.getActive().toast("已成功複製至分頁：" + newSheetName, "完成");
}

// ╔══════════════════════════════════════════════════════════════════════╗
//   LINE MESSAGING API & DIAGNOSTICS
// ╚══════════════════════════════════════════════════════════════════════╝
function sendLineMessage(userId, message) {
  const LINE_API_URL = "https://api.line.me/v2/bot/message/push";
  const accessToken = getProp_("LineAccessToken", true);
  const toUserId = String(userId || "").trim();
  if (!toUserId) {
    Logger.log("Warn: Empty LINE userId; skipping push.");
    return { success: false, code: "EMPTY_USER_ID", body: "" };
  }

  const payload = {
    to: toUserId,
    messages: [{ type: "text", text: message }]
  };

  const options = {
    method: "post",
    contentType: "application/json",
    headers: { Authorization: "Bearer " + accessToken },
    payload: JSON.stringify(payload),
    muteHttpExceptions: true
  };

  try {
    const response = UrlFetchApp.fetch(LINE_API_URL, options);
    const resCode = response.getResponseCode();
    const resText = response.getContentText();
    Logger.log("LINE HTTP " + resCode + ": " + resText);
    return { success: resCode === 200, code: resCode, body: resText };
  } catch (e) {
    Logger.log("LINE fetch error: " + e.toString());
    return { success: false, code: "GAS_FETCH_ERROR", body: e.toString() };
  }
}

function testConnection() {
  const res = UrlFetchApp.fetch(MARKET_CSV_URL, { muteHttpExceptions: true });
  Logger.log("GitHub CSV 連線測試，狀態碼: " + res.getResponseCode() + "，位元組: " + res.getContentText().length);
}

function dbg_sendLineMessage() {
  const testId = getProp_("PetaLineID", true);
  const testMsg = "🚀 GAS 測試發送\n時間：" + Utilities.formatDate(new Date(), Session.getScriptTimeZone(), "yyyy-MM-dd HH:mm:ss");
  const result = sendLineMessage(testId, testMsg);
  Logger.log(result.success ? "✅ LINE 發送成功" : "❌ LINE 發送失敗: " + result.code + " " + result.body);
  checkBetaAndNotify("Peta");
}
