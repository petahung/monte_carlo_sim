/**
 * NDX Dynamic Volatility & Multi-Rule Beta Monitor (Google Apps Script)
 *
 * Security & Architecture (per ARCHITECTURE_SPEC.md):
 *  - ZERO hardcoded tokens, spreadsheet IDs, LINE IDs, emails, or personal names.
 *  - Reads all secrets strictly via PropertiesService.getScriptProperties().
 *  - Fully config-driven via `Config` tab (Account tab name, Script Property keys, multi-rule alerts).
 *  - Fetches t-1 market data from GitHub raw CSV (never scrapes Yahoo Finance).
 *  - Persists filter state & trading-day/stale-data guards in `State` tab.
 *  - Exposes minimal read-only Widget JSON via `doGet(e)` (NO asset values or share counts).
 */

// ╔══════════════════════════════════════════════════════════════════════╗
//   FROZEN CONSTANTS (0.000% parity with index.html & benchmark_strategies.py)
// ╚══════════════════════════════════════════════════════════════════════╝
const MARKET_CSV_URL           = "https://raw.githubusercontent.com/petahung/monte_carlo_sim/main/data/ndx_leveraged.csv";
const VXN_CSV_URL              = "https://raw.githubusercontent.com/petahung/monte_carlo_sim/main/data/vxn_history.csv";
const STRATEGY_HEALTH_JSON_URL = "https://raw.githubusercontent.com/petahung/monte_carlo_sim/main/data/strategy_health_latest.json";

const KF_CONST = Object.freeze({
  BIAS_10: -0.05760323520651889, // 0.5 * (digamma(4.5) - ln(4.5))
  R_10:     0.06218127575867008, // 0.25 * trigamma(4.5) — exact Var[ln(HV10)]
  PHI:      0.98,
  Q_BASE:   0.0005,
  Q_MULT:   25.0,
  SB_MULT:  1.0,                 // Unadjusted ex-ante KF-Smooth↑ (1.113 is evaluation-only same-Beta diagnostic)
  X_BAR:    Math.log(0.22),
  P_INIT:   0.05,
  SQRT_252: Math.sqrt(252)
});

const STALE_CALENDAR_DAYS = 5; // Flag data_stale if latest CSV date is older than 5 calendar days

// Generic default template rows for auto-creating the `Config` tab.
// Script Property keys default to `<Account>LineID` and `<Account>SheetID` automatically.
// Users customize Account names & `NotifyAlso` (comma-separated ACCm to CC on alerts) directly in Google Sheets!
const CONFIG_HEADERS = [
  "Account", "Enabled", "IsPrimary", "NotifyAlso", "Rules",
  "mu", "kelly_k", "spread", "l_max", "deadband", "mm_c", "sr_target",
  "lo_vol_target", "lo_l_max", "RebalAssets", "DefBuyAssets", "ExcludeAssets", "MinTradeNtd"
];

const DEFAULT_CONFIG_ROWS = [
  // Account, Enabled, IsPrimary, NotifyAlso, Rules, mu, kelly_k, spread, l_max, deadband, mm_c, sr_target, lo_vol_target, lo_l_max, RebalAssets, DefBuyAssets, ExcludeAssets, MinTradeNtd
  ["Acct1", true,  true,  "",      "beta_drift,rate_kelly_kf", 0.16, 0.50, 0.0075, 1.60, 0.15, 0.055, 0.65, 0.20, 1.20, "", "", "", 0],
  ["Acct2", true,  false, "Acct1", "beta_drift",               0.16, 0.50, 0.0075, 1.60, 0.15, 0.055, 0.65, 0.20, 1.20, "", "", "", 0],
  ["Acct3", true,  false, "Acct1", "beta_drift",               0.16, 0.50, 0.0075, 1.60, 0.15, 0.055, 0.65, 0.20, 1.20, "", "", "", 0]
];

const RULE_LABELS = Object.freeze({
  beta_drift:      "Beta Drift (靜態上下限)",
  rate_kelly_kf:   "★ Rate-Kelly (KF-Smooth↑)",
  rate_kelly_dual: "Rate-Kelly 原版 (Dual-HV)",
  mm_kf:           "Moreira-Muir 1/σ² (KF-Smooth↑)",
  rate_lo_065:     "Rate-Lo 防禦 (SR=0.65)",
  lo_20_12:        "Lo Dual 防禦 (20%/1.2×)"
});

const KNOWN_RULES = Object.freeze(Object.keys(RULE_LABELS));
const NOTIFY_RATE_LIMIT_SEC = 600; // Minimum 10 minutes between actual notify executions
const WEBHOOK_RATE_LIMIT_SEC = 60; // Minimum 60 seconds between heavy LINE Webhook trigger commands

// ╔══════════════════════════════════════════════════════════════════════╗
//   PROPERTIES & SPREADSHEET HELPERS
// ╚══════════════════════════════════════════════════════════════════════╝
function getProp_(key, required) {
  if (!key) {
    if (required) throw new Error("Missing required Script Property key name");
    return "";
  }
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
    sh.getRange(1, 1, 1, CONFIG_HEADERS.length).setValues([CONFIG_HEADERS]).setFontWeight("bold");
    sh.getRange(2, 1, DEFAULT_CONFIG_ROWS.length, CONFIG_HEADERS.length).setValues(DEFAULT_CONFIG_ROWS);
    sh.setFrozenRows(1);
    Logger.log("Info: Auto-created `Config` sheet with generic template rows. Edit Account / NotifyAlso in Sheets.");
  }
  return sh;
}

function parseBoolCell_(val) {
  return val === true || String(val || "").trim().toUpperCase() === "TRUE";
}

/**
 * Pure parser for the `Config` sheet 2D grid (header-driven for seamless migration).
 * - Automatically derives `<Account>LineID` and `<Account>SheetID` from Column A (`Account`),
 *   while still honoring optional legacy `LineIdProp` / `ArchiveSheetProp` columns if non-empty.
 * - Supports `NotifyAlso` (single `ACCm` or comma-separated `ACCm1,ACCm2`) and remains
 *   backward-compatible with legacy boolean `NotifyPrimaryOnAlert`.
 * - Supports optional `RebalAssets` allowlist for multi-asset rebalance share estimation.
 */
function parseAccountConfigsFromValues_(values) {
  const list = [];
  const byName = {};
  let primary = null;
  if (!values || values.length < 2) {
    return { list: list, byName: byName, primary: primary };
  }

  const headerRow = values[0];
  const colIdx = {};
  for (let c = 0; c < headerRow.length; c++) {
    const norm = String(headerRow[c] || "")
      .trim()
      .toLowerCase()
      .split(/[（(]/)[0]
      .trim()
      .replace(/[^a-z0-9_]/g, "");
    if (norm && colIdx[norm] === undefined) {
      colIdx[norm] = c;
    }
  }

  function cell_(row, keys, fallback) {
    for (let k = 0; k < keys.length; k++) {
      const idx = colIdx[keys[k]];
      if (idx !== undefined && idx < row.length) return row[idx];
    }
    return fallback;
  }

  const hasNotifyAlsoCol =
    colIdx["notifyalso"] !== undefined ||
    colIdx["ccaccount"] !== undefined ||
    colIdx["notifycc"] !== undefined;

  for (let i = 1; i < values.length; i++) {
    const row = values[i];
    const name = String(cell_(row, ["account"], row[0]) || "").trim();
    if (!name) continue;

    const customLineProp = String(cell_(row, ["lineidprop"], "") || "").trim();
    const customArchiveProp = String(cell_(row, ["archivesheetprop"], "") || "").trim();

    const rawNotifyAlso = cell_(row, ["notifyalso", "ccaccount", "notifycc"], "");
    const notifyAlsoStr = rawNotifyAlso === false ? "" : String(rawNotifyAlso || "").trim();
    const notifyAlso = (!notifyAlsoStr || /^(false|none|-)$/i.test(notifyAlsoStr))
      ? []
      : notifyAlsoStr.split(/[,;+|]/).map(s => s.trim()).filter(Boolean);

    const rawRules = String(cell_(row, ["rules"], "beta_drift") || "beta_drift");
    const rules = rawRules
      .split(/[,;+|]/)
      .map(s => s.trim().toLowerCase())
      .filter(Boolean);

    const parseAssetList_ = (raw) => raw
      ? raw.split(/[,:;+|/\s]+/).map(s => s.trim().toUpperCase()).filter(Boolean)
      : [];
    const rawRebalAssets = String(cell_(row, ["rebalassets", "rebal_assets"], "") || "").trim();
    const rebalAssets = parseAssetList_(rawRebalAssets);
    const rawDefBuyAssets = String(cell_(row, ["defbuyassets", "def_buy_assets"], "") || "").trim();
    const defBuyAssets = parseAssetList_(rawDefBuyAssets);
    const rawExcludeAssets = String(cell_(row, ["excludeassets", "exclude_assets"], "") || "").trim();
    const excludeAssets = parseAssetList_(rawExcludeAssets);
    const minTradeNtd = Math.max(0, numOr_(cell_(row, ["mintradentd", "min_trade_ntd"], 0), 0));

    const cfg = {
      account: name,
      enabled: parseBoolCell_(cell_(row, ["enabled"], true)),
      isPrimary: parseBoolCell_(cell_(row, ["isprimary"], false)),
      lineIdProp: customLineProp || (name + "LineID"),
      archiveSheetProp: customArchiveProp || (name + "SheetID"),
      notifyAlso: notifyAlso,
      hasNotifyAlsoCol: hasNotifyAlsoCol,
      notifyPrimaryOnAlert: parseBoolCell_(cell_(row, ["notifyprimaryonalert"], false)),
      rules: rules.length ? rules : ["beta_drift"],
      mu: numOr_(cell_(row, ["mu"], 0.16), 0.16),
      kellyK: numOr_(cell_(row, ["kelly_k", "kellyk"], 0.50), 0.50),
      spread: numOr_(cell_(row, ["spread"], 0.0075), 0.0075),
      lMax: numOr_(cell_(row, ["l_max", "lmax"], 1.60), 1.60),
      deadband: numOr_(cell_(row, ["deadband"], 0.15), 0.15),
      mmC: numOr_(cell_(row, ["mm_c", "mmc"], 0.055), 0.055),
      srTarget: numOr_(cell_(row, ["sr_target", "srtarget"], 0.65), 0.65),
      loVolTarget: numOr_(cell_(row, ["lo_vol_target", "lovoltarget"], 0.20), 0.20),
      loLMax: numOr_(cell_(row, ["lo_l_max", "lolmax"], 1.20), 1.20),
      rebalAssets: rebalAssets,
      defBuyAssets: defBuyAssets,
      excludeAssets: excludeAssets,
      minTradeNtd: minTradeNtd
    };
    list.push(cfg);
    byName[name] = cfg;
    if (cfg.isPrimary && !primary) primary = cfg;
  }
  if (!primary && list.length) primary = list[0];
  return { list: list, byName: byName, primary: primary };
}

function loadAccountConfigs_(ss) {
  const sh = ensureConfigSheet_(ss);
  return parseAccountConfigsFromValues_(sh.getDataRange().getValues());
}

/**
 * Resolve unique LINE recipients for an account's alert:
 *  1) ACCn itself (`cfg.lineIdProp`, defaulting to `<ACCn>LineID`)
 *  2) Each specified ACCm in `cfg.notifyAlso` (`<ACCm>LineID`, or its custom `lineIdProp`)
 *  3) Legacy fallback: if `NotifyAlso` column is absent and `NotifyPrimaryOnAlert` is TRUE, CC primary
 * Deduplicates by resolved LINE user ID so no user receives duplicate pushes.
 */
function resolveAlertRecipients_(cfg, bundle, propReader) {
  const readProp = propReader || function (k) { return getProp_(k, false); };
  const candidateAccounts = [cfg.account];

  if (cfg.notifyAlso && cfg.notifyAlso.length) {
    for (let i = 0; i < cfg.notifyAlso.length; i++) {
      candidateAccounts.push(cfg.notifyAlso[i]);
    }
  } else if (!cfg.hasNotifyAlsoCol && cfg.notifyPrimaryOnAlert && !cfg.isPrimary && bundle && bundle.primary) {
    candidateAccounts.push(bundle.primary.account);
  }

  const recipients = [];
  const seenLineIds = {};
  for (let i = 0; i < candidateAccounts.length; i++) {
    const targetAcct = String(candidateAccounts[i] || "").trim();
    if (!targetAcct) continue;
    const targetCfg = (bundle && bundle.byName) ? bundle.byName[targetAcct] : null;
    const propKey = targetCfg ? targetCfg.lineIdProp : (targetAcct + "LineID");
    const lineId = String(readProp(propKey) || "").trim();
    if (lineId && !seenLineIds[lineId]) {
      seenLineIds[lineId] = true;
      recipients.push({ account: targetAcct, propKey: propKey, lineId: lineId });
    }
  }
  return recipients;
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

function mergeStateMap_(ss, updates) {
  const cur = readStateMap_(ss);
  const merged = Object.assign({}, cur, updates || {});
  writeStateMap_(ss, merged);
  return merged;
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

function formatBetaAlloc_(w) {
  const c = Math.max(0, Math.min(2.0, w));
  if (c <= 1.0) {
    return "1x " + Math.round(c * 100) + "% / 現金 " + Math.round((1 - c) * 100) + "%";
  }
  return "1x " + Math.round((2 - c) * 100) + "% / 2x " + Math.round((c - 1) * 100) + "%";
}

function isFiniteNumber_(v) {
  return typeof v === "number" && isFinite(v);
}

/**
 * Shared rule priority selector (B5):
 *   1) blended
 *   2) first unweighted dynamic rule (not beta_drift / config_error)
 *   3) beta_drift edge
 */
function selectPrimaryRule_(rulesList) {
  if (!rulesList || !rulesList.length) return null;
  for (let i = 0; i < rulesList.length; i++) {
    const r = rulesList[i];
    if (r.rule === "blended" && isFiniteNumber_(r.target_beta)) return r;
  }
  for (let i = 0; i < rulesList.length; i++) {
    const r = rulesList[i];
    if (r.rule !== "beta_drift" && r.rule !== "config_error" && isFiniteNumber_(r.target_beta)) {
      return r;
    }
  }
  for (let i = 0; i < rulesList.length; i++) {
    const r = rulesList[i];
    if (r.rule === "beta_drift" && isFiniteNumber_(r.target_beta)) return r;
  }
  return null;
}

/**
 * Parse a rule token list with strict fail-closed validation (B1, B2, B6):
 *  - Known rule whitelist: KNOWN_RULES
 *  - Any token containing `:` or `=` MUST match `^([a-z0-9_]+)\s*[:=]\s*([0-9]+(?:\.[0-9]+)?)(%?)$`
 *    with weight > 0; malformed or <= 0 weights emit a config error (never downgraded to unweighted).
 *  - Duplicate rule names emit a config error.
 * Returns `{ entries, errors }`.
 */
function parseRuleEntries_(rulesList) {
  const isEmptyInput = rulesList === null || rulesList === undefined ||
    (Array.isArray(rulesList) && rulesList.length === 0) ||
    (!Array.isArray(rulesList) && !String(rulesList).trim());
  if (isEmptyInput) {
    return {
      entries: [{ rule: "beta_drift", weight: null, hasWeight: false }],
      errors: []
    };
  }

  const raw = Array.isArray(rulesList)
    ? rulesList
    : String(rulesList).split(/[,;+|]/);
  const entries = [];
  const errors = [];
  const seenRules = {};

  for (let i = 0; i < raw.length; i++) {
    const token = String(raw[i] || "").trim().toLowerCase();
    if (!token) continue;

    if (token.indexOf(":") >= 0 || token.indexOf("=") >= 0) {
      const m = token.match(/^([a-z0-9_]+)\s*[:=]\s*([0-9]+(?:\.[0-9]+)?)(%?)$/);
      if (!m) {
        errors.push({ token: token, reason: "invalid_weight_format" });
        continue;
      }
      const ruleName = m[1];
      let w = parseFloat(m[2]);
      if (m[3] === "%") w = w / 100.0;
      if (!isFinite(w) || w <= 0) {
        errors.push({ token: token, reason: "non_positive_weight" });
        continue;
      }
      if (KNOWN_RULES.indexOf(ruleName) < 0) {
        errors.push({ token: token, reason: "unknown_rule" });
        continue;
      }
      if (seenRules[ruleName]) {
        errors.push({ token: token, reason: "duplicate_rule" });
        continue;
      }
      seenRules[ruleName] = true;
      entries.push({ rule: ruleName, weight: w, hasWeight: true });
    } else {
      if (KNOWN_RULES.indexOf(token) < 0) {
        errors.push({ token: token, reason: "unknown_rule" });
        continue;
      }
      if (seenRules[token]) {
        errors.push({ token: token, reason: "duplicate_rule" });
        continue;
      }
      seenRules[token] = true;
      entries.push({ rule: token, weight: null, hasWeight: false });
    }
  }

  if (errors.length === 0 && entries.length === 0) {
    entries.push({ rule: "beta_drift", weight: null, hasWeight: false });
  }
  return { entries: entries, errors: errors };
}

/**
 * Evaluate ALL configured rules for an account (B1-B6 fail-closed).
 *  - Any parse error, unknown rule, malformed/<=0 weight, duplicate rule, or missing
 *    beta_drift bounds (for weighted beta_drift) fails closed: primaryTargetBeta=null,
 *    anyTriggered=false, single `config_error` entry in `rules`.
 *  - Weighted entries are normalized to sum=1, combined into `blended`, and capped to
 *    `[0, cfg.lMax]` with `capped` & `raw_target_beta` recorded for audit.
 *  - `beta_drift` inside a blend acts as a static midpoint anchor `(lower + upper) / 2`
 *    (explicitly labeled `beta_drift中點`; missing either bound is a config_error).
 *  - Primary rule priority (shared with pickRebalanceRule_):
 *    `blended > first unweighted dynamic > beta_drift edge`.
 */
function evaluateAccountRules_(actualBeta, lowerLimit, upperLimit, state, cfg) {
  const parsed = parseRuleEntries_(cfg.rules);
  const configErrors = parsed.errors.slice();
  const entries = parsed.entries;

  const results = [];
  let anyTriggered = false;
  let firstUnweightedDyn = null;
  let betaDriftEdgeVal = null;
  let blendedTargetVal = null;

  const blendRaw = [];

  for (let i = 0; i < entries.length; i++) {
    const entry = entries[i];
    const rule = entry.rule;

    if (entry.hasWeight) {
      let compTarget = null;
      if (rule === "beta_drift") {
        if (isFiniteNumber_(lowerLimit) && isFiniteNumber_(upperLimit) && lowerLimit <= upperLimit) {
          compTarget = 0.5 * (lowerLimit + upperLimit);
        } else {
          configErrors.push({ token: "beta_drift", reason: "missing_beta_bounds" });
          continue;
        }
      } else {
        compTarget = computeRuleTargetBeta_(rule, state, cfg);
      }
      if (compTarget !== null && isFiniteNumber_(compTarget)) {
        blendRaw.push({ rule: rule, rawWeight: entry.weight, target: compTarget });
      } else {
        configErrors.push({ token: rule, reason: "target_unavailable" });
      }
      continue;
    }

    if (rule === "beta_drift") {
      const over  = isFiniteNumber_(upperLimit) && actualBeta > upperLimit;
      const under = isFiniteNumber_(lowerLimit) && actualBeta < lowerLimit;
      const trig  = over || under;
      if (trig) anyTriggered = true;
      const edgeRaw = over ? upperLimit : (under ? lowerLimit : null);
      const edgeTarget = edgeRaw !== null ? Number(edgeRaw.toFixed(3)) : null;
      if (edgeRaw !== null && betaDriftEdgeVal === null) {
        betaDriftEdgeVal = edgeRaw;
      }
      results.push({
        rule: rule,
        label: RULE_LABELS[rule] || rule,
        triggered: trig,
        direction: over ? "減碼" : (under ? "加碼" : "維持"),
        target_beta: edgeTarget,
        lower: lowerLimit,
        upper: upperLimit
      });
    } else {
      const tgt = computeRuleTargetBeta_(rule, state, cfg);
      if (tgt === null || !isFiniteNumber_(tgt)) continue;
      if (firstUnweightedDyn === null) {
        firstUnweightedDyn = { rule: rule, target: tgt };
      }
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

  if (configErrors.length > 0) {
    return {
      anyTriggered: false,
      primaryTargetBeta: null,
      primaryRule: null,
      hasConfigError: true,
      configErrors: configErrors,
      rules: [{
        rule: "config_error",
        label: "⚠️ Rules 設定錯誤",
        triggered: false,
        errors: configErrors,
        message: configErrors.map(e => e.token + " (" + e.reason + ")").join("; ")
      }]
    };
  }

  if (blendRaw.length > 0) {
    let wSum = 0;
    for (let i = 0; i < blendRaw.length; i++) wSum += blendRaw[i].rawWeight;
    if (wSum > 0) {
      let rawBlendedTarget = 0;
      const components = [];
      const labelParts = [];
      for (let i = 0; i < blendRaw.length; i++) {
        const normW = blendRaw[i].rawWeight / wSum;
        rawBlendedTarget += normW * blendRaw[i].target;
        components.push({
          rule: blendRaw[i].rule,
          weight: Number(normW.toFixed(4)),
          target_beta: Number(blendRaw[i].target.toFixed(3))
        });
        const displayName = blendRaw[i].rule === "beta_drift" ? "beta_drift中點" : blendRaw[i].rule;
        labelParts.push(Math.round(normW * 100) + "% " + displayName);
      }
      const lMaxCap = isFiniteNumber_(cfg.lMax) ? cfg.lMax : 1.60;
      const cappedTarget = Math.max(0, Math.min(lMaxCap, rawBlendedTarget));
      const isCapped = Math.abs(cappedTarget - rawBlendedTarget) > 1e-12;
      blendedTargetVal = cappedTarget;

      const diff = cappedTarget - actualBeta;
      const trig = Math.abs(diff) >= cfg.deadband;
      if (trig) anyTriggered = true;
      results.push({
        rule: "blended",
        label: "🔀 混合目標（" + labelParts.join(" + ") + "）",
        triggered: trig,
        direction: diff > 0 ? "加碼" : "減碼",
        target_beta: Number(cappedTarget.toFixed(3)),
        raw_target_beta: Number(rawBlendedTarget.toFixed(3)),
        capped: isCapped,
        diff: Number(diff.toFixed(3)),
        deadband: cfg.deadband,
        alloc_hint: formatBetaAlloc_(cappedTarget),
        components: components
      });
    }
  }

  let primaryTargetBeta = null;
  let primaryRule = null;
  if (blendedTargetVal !== null) {
    primaryTargetBeta = blendedTargetVal;
    primaryRule = "blended";
  } else if (firstUnweightedDyn !== null) {
    primaryTargetBeta = firstUnweightedDyn.target;
    primaryRule = firstUnweightedDyn.rule;
  } else if (betaDriftEdgeVal !== null) {
    primaryTargetBeta = betaDriftEdgeVal;
    primaryRule = "beta_drift";
  }

  return {
    anyTriggered: anyTriggered,
    primaryTargetBeta: primaryTargetBeta,
    primaryRule: primaryRule,
    hasConfigError: false,
    configErrors: [],
    rules: results
  };
}

/**
 * Normalize a date cell value (ISO string, slash date, or JS Date object from
 * Google Sheets `getValues()`) into a canonical `YYYY-MM-DD` string.
 */
function normalizeDateYmd_(val) {
  if (val === null || val === undefined || val === "") return "";
  if (val instanceof Date || (typeof val === "object" && typeof val.getTime === "function")) {
    if (isNaN(val.getTime())) return "";
    if (typeof Utilities !== "undefined" && typeof Session !== "undefined") {
      return Utilities.formatDate(val, Session.getScriptTimeZone(), "yyyy-MM-dd");
    }
    const y = val.getFullYear();
    const m = String(val.getMonth() + 1).padStart(2, "0");
    const d = String(val.getDate()).padStart(2, "0");
    return y + "-" + m + "-" + d;
  }
  const s = String(val).trim();
  const iso = s.match(/^(\d{4})[-/](\d{1,2})[-/](\d{1,2})/);
  if (iso) {
    return iso[1] + "-" + iso[2].padStart(2, "0") + "-" + iso[3].padStart(2, "0");
  }
  return s;
}

function isDataStale_(csvDateStr, nowDate) {
  const norm = normalizeDateYmd_(csvDateStr);
  if (!norm) return true;
  const parts = norm.split("-");
  if (parts.length !== 3) return true;
  const csvMs = Date.UTC(Number(parts[0]), Number(parts[1]) - 1, Number(parts[2]));
  if (!isFinite(csvMs)) return true;
  const ref = nowDate || new Date();
  const ageDays = (ref.getTime() - csvMs) / (1000 * 60 * 60 * 24);
  return ageDays > STALE_CALENDAR_DAYS;
}

// ╔══════════════════════════════════════════════════════════════════════╗
//   MARKET DATA SYNC & STATE PERSISTENCE
// ╚══════════════════════════════════════════════════════════════════════╝
function parseLatestVxnFromCsv_(csvText) {
  if (!csvText) return { date: "", vxn: null };
  const lines = String(csvText).replace(/^\uFEFF/, "").trim().split(/\r?\n/);
  if (lines.length < 2) return { date: "", vxn: null };
  const hdr = lines[0].split(",").map(s => s.trim());
  const iDate = hdr.indexOf("Date");
  const iVxn = hdr.indexOf("VXN_Close");
  if (iDate < 0 || iVxn < 0) return { date: "", vxn: null };
  for (let i = lines.length - 1; i >= 1; i--) {
    const cols = lines[i].split(",");
    if (cols.length <= Math.max(iDate, iVxn)) continue;
    const d = cols[iDate].trim();
    const v = parseFloat(cols[iVxn]);
    if (d && isFinite(v) && v > 0) {
      return { date: d, vxn: v / 100.0 };
    }
  }
  return { date: "", vxn: null };
}

function formatVxnLagWarning_(sig) {
  if (!sig || typeof sig.vxn !== "number" || !isFinite(sig.vxn) || !(sig.vxn > 0) ||
      typeof sig.sigma_kf_sb !== "number" || !isFinite(sig.sigma_kf_sb) || !(sig.sigma_kf_sb > 0)) {
    return "";
  }
  const diff = sig.vxn - sig.sigma_kf_sb;
  const ratio = sig.vxn / sig.sigma_kf_sb;
  if (diff >= 0.05 || ratio >= 1.25) {
    const vxnPct = (sig.vxn * 100).toFixed(1);
    const kfPct = (sig.sigma_kf_sb * 100).toFixed(1);
    const dTag = sig.vxn_date ? (" · VXN日 " + sig.vxn_date) : "";
    return "⚠️ 波動率滯後警戒：VXN " + vxnPct + "% 顯著高於 σ_KF " + kfPct + "%（+" + (diff * 100).toFixed(1) + "pp" + dTag + "），留意急跌去槓桿滯後風險";
  }
  return "";
}

function fetchAndPersistMarketState_(ss) {
  const res = UrlFetchApp.fetch(MARKET_CSV_URL, { muteHttpExceptions: true });
  if (res.getResponseCode() !== 200) {
    throw new Error("Failed to fetch GitHub CSV: HTTP " + res.getResponseCode());
  }
  const prevState = readStateMap_(ss);
  const sig = computeMarketSignalsFromCsv_(res.getContentText());

  let vxnInfo = { date: "", vxn: null };
  try {
    const vxnRes = UrlFetchApp.fetch(VXN_CSV_URL, { muteHttpExceptions: true });
    if (vxnRes.getResponseCode() === 200) {
      vxnInfo = parseLatestVxnFromCsv_(vxnRes.getContentText());
    }
  } catch (vxnErr) {
    Logger.log("Warn: VXN CSV fetch failed (non-fatal): " + vxnErr.toString());
  }
  sig.vxn = vxnInfo.vxn;
  sig.vxn_date = vxnInfo.date;

  const stale = isDataStale_(sig.date, new Date());
  const isNewTradingDay = normalizeDateYmd_(prevState.last_date) !== sig.date;

  const defCfg = {
    mu: 0.16, kellyK: 0.50, spread: 0.0075, lMax: 1.60,
    deadband: 0.15, mmC: 0.055, srTarget: 0.65, loVolTarget: 0.20, loLMax: 1.20
  };
  const top1Beta = computeRuleTargetBeta_("rate_kelly_kf", sig, defCfg);
  const top2Beta = computeRuleTargetBeta_("rate_kelly_dual", sig, defCfg);
  const top3Beta = computeRuleTargetBeta_("mm_kf", sig, defCfg);
  const top4Beta = computeRuleTargetBeta_("rate_lo_065", sig, defCfg);
  const top5Beta = computeRuleTargetBeta_("lo_20_12", sig, defCfg);

  writeStateMap_(ss, Object.assign({}, prevState, {
    last_date: sig.date,
    data_stale: stale,
    rf_ann: Number(sig.rf_ann.toFixed(6)),
    hv21: Number(sig.hv21.toFixed(6)),
    hv125: Number(sig.hv125.toFixed(6)),
    sigma_dual: Number(sig.sigma_dual.toFixed(6)),
    sigma_kf_sb: Number(sig.sigma_kf_sb.toFixed(6)),
    vxn: (typeof sig.vxn === "number" && isFinite(sig.vxn) && sig.vxn > 0) ? Number(sig.vxn.toFixed(6)) : "",
    vxn_date: sig.vxn_date || "",
    kf_x_hat: Number(sig.kf_x_hat.toFixed(6)),
    kf_p: Number(sig.kf_p.toFixed(6)),
    crisis_accel: sig.crisis_accel,
    target_rate_kelly_kf: Number(top1Beta.toFixed(3)),
    target_rate_kelly_dual: Number(top2Beta.toFixed(3)),
    target_mm_kf: Number(top3Beta.toFixed(3)),
    target_rate_lo_065: Number(top4Beta.toFixed(3)),
    target_lo_20_12: Number(top5Beta.toFixed(3))
  }));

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

function refreshMarketState() {
  const ss = getMainSS_();
  const out = fetchAndPersistMarketState_(ss);
  Logger.log("Refreshed State: " + JSON.stringify(out));
  return out;
}

// ╔══════════════════════════════════════════════════════════════════════╗
//   STOCKERX DRIVE SYNC & ALLOCATION SHEET TRANSLATOR (Option B)
// ╚══════════════════════════════════════════════════════════════════════╝
const KNOWN_ASSET_BETA = Object.freeze({
  TQQQ: 3.0, UPRO: 3.0, SOXL: 3.0,
  QLD: 2.0, SSO: 2.0, "00670L": 2.0, "00631L": 2.0, "00675L": 2.0, "00685L": 2.0,
  "00720B": 0.5, "00751B": 0.5,
  "00687B": 0.2, "00679B": 0.2,
  "00697B": 0.1,
  "00719B": 0.0, "00694B": 0.0, "00864B": 0.0, "00865B": 0.0, "00859B": 0.0,
  STRC: 0.0
});

const STABLECOIN_SYMBOLS = Object.freeze({
  USDC: true, USDT: true, BUSD: true, DAI: true, TUSD: true, FDUSD: true
});

// ╔══════════════════════════════════════════════════════════════════════╗
//   CUSTOM MENU: DETECT & APPLY LATEST STOCKERX POSITIONS TO MAIN SHEET
// ╚══════════════════════════════════════════════════════════════════════╝
function onOpen() {
  SpreadsheetApp.getUi()
    .createMenu("StockerX")
    .addItem("檢查並帶入最新倉位", "promptAndSyncStockerXPositions")
    .addToUi();
}

/**
 * Check if any account in `StockerXFolderID` / `StockerXOutputSheetID` has a newer CSV
 * than `LastAppliedFileID_<Account>`:
 *  1) Automatically runs `syncPortfolioFromDrive_()` first (no need to open GAS Editor).
 *  2) Prompts via `ui.alert()` with pending account list.
 *  3) Updates only matching holding share counts (Col G) in the Main sheet while preserving
 *     formulas, formatting, and manual Cash/Loan rows.
 */
function promptAndSyncStockerXPositions() {
  const ui = SpreadsheetApp.getUi();
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const mainId = getProp_("MainSheetID", false);
  if (mainId && ss.getId() !== mainId) {
    ui.alert("請在主控試算表（資產配置工具）內執行此操作。");
    return;
  }

  const bundle = loadAccountConfigs_(ss);
  // Step 1: Automatically translate any newer Drive StockerX CSV first
  let autoTranslateFailed = false;
  try {
    syncPortfolioFromDrive_(ss, bundle);
  } catch (syncErr) {
    autoTranslateFailed = true;
    Logger.log("Warn: Auto StockerX Drive translation failed: " + syncErr.toString());
  }

  const outId = getProp_("StockerXOutputSheetID", false);
  if (!outId) {
    ui.alert("找不到 Script Property：StockerXOutputSheetID，請確認已設定 StockerXFolderID 並放入 CSV。");
    return;
  }

  const props = PropertiesService.getScriptProperties();
  const pendingAccounts = [];

  for (let i = 0; i < bundle.list.length; i++) {
    const acct = bundle.list[i].account;
    const translatedId = props.getProperty("LastTranslatedFileID_" + acct) || "";
    const appliedId = props.getProperty("LastAppliedFileID_" + acct) || "";
    if (translatedId && translatedId !== appliedId) {
      pendingAccounts.push({ account: acct, fileId: translatedId });
    }
  }

  if (!pendingAccounts.length) {
    ui.alert(
      autoTranslateFailed
        ? "⚠️ 自動轉譯 Drive CSV 未成功（請檢查 GAS 執行紀錄）；既有轉譯紀錄中沒有待同步倉位。"
        : "目前已是最新倉位，Drive 中沒有偵測到新的 StockerX CSV。"
    );
    return;
  }

  const acctNames = pendingAccounts.map(p => p.account).join("、");
  const warnPrefix = autoTranslateFailed
    ? "⚠️ 注意：本次自動轉譯 Drive CSV 未成功，以下僅顯示既有待同步項目。\n\n"
    : "";
  const resp = ui.alert(
    "偵測到新版 StockerX 倉位",
    warnPrefix + "以下帳戶有尚未帶入的新版倉位：\n" + acctNames + "\n\n是否將這些帳戶的「當前股數（G 欄）」同步至本表？（原表公式、格式與手動現金/負債將完整保留）",
    ui.ButtonSet.YES_NO
  );
  if (resp !== ui.Button.YES) return;

  const applied = applyPendingStockerXPositions_(ss, bundle, "", true);
  ui.alert("同步完成", formatPositionSyncSummary_(applied), ui.ButtonSet.OK);
}

/**
 * Shared headless StockerX position sync (used by both Sheets menu & LINE Webhook `同步倉位`).
 * - Optionally runs `syncPortfolioFromDrive_()` first unless `skipTranslate` is true.
 *   (Note: `syncPortfolioFromDrive_()` refreshes the shared Drive output sheet across accounts,
 *    while `targetAccount` restricts Main-sheet writes and reply output to the requested account.)
 * - Updates only Col G matching tickers for accounts with `LastTranslatedFileID_<Acct> !== LastAppliedFileID_<Acct>`.
 * - Flushes spreadsheet and reads back recalculated `CurrentBeta`.
 */
function applyPendingStockerXPositions_(ss, bundle, targetAccount, skipTranslate) {
  if (!skipTranslate) {
    syncPortfolioFromDrive_(ss, bundle);
  }
  const outId = getProp_("StockerXOutputSheetID", false);
  if (!outId) {
    return { ok: false, error: "NO_OUTPUT_SHEET", results: [] };
  }

  const props = PropertiesService.getScriptProperties();
  const pending = [];
  for (let i = 0; i < bundle.list.length; i++) {
    const acct = bundle.list[i].account;
    if (targetAccount && acct !== targetAccount) continue;
    const translatedId = props.getProperty("LastTranslatedFileID_" + acct) || "";
    const appliedId = props.getProperty("LastAppliedFileID_" + acct) || "";
    if (translatedId && translatedId !== appliedId) {
      pending.push({ account: acct, fileId: translatedId });
    }
  }

  if (!pending.length) {
    return { ok: true, results: [] };
  }

  const outSS = SpreadsheetApp.openById(outId);
  const results = [];

  for (let i = 0; i < pending.length; i++) {
    const acct = pending[i].account;
    const dstSh = ss.getSheetByName(acct);
    const srcSh = outSS.getSheetByName(acct);
    if (!dstSh || !srcSh) {
      results.push({ account: acct, skipped: true, reason: "找不到對應分頁", updated: 0, changes: [], missingInMain: [], duplicateInMain: [], newBeta: null });
      continue;
    }

    const res = syncSharesOnly_(srcSh, dstSh);
    props.setProperty("LastAppliedFileID_" + acct, pending[i].fileId);
    results.push({
      account: acct,
      skipped: false,
      updated: res.updated,
      changes: res.changes || [],
      missingInMain: res.missingInMain || [],
      duplicateInMain: res.duplicateInMain || [],
      newBeta: null
    });
  }

  SpreadsheetApp.flush();
  for (let i = 0; i < results.length; i++) {
    if (results[i].skipped) continue;
    const sh = ss.getSheetByName(results[i].account);
    const b = numOr_(readTabNamedValue_(ss, sh, results[i].account, "CurrentBeta"), NaN);
    results[i].newBeta = isFinite(b) ? Number(b.toFixed(3)) : null;
  }

  return { ok: true, results: results };
}

/**
 * Pure Traditional Chinese formatter for StockerX position sync results
 * (shared by Sheets `ui.alert` and LINE Webhook `同步倉位` Reply).
 */
function formatPositionSyncSummary_(syncRes) {
  if (!syncRes || !syncRes.ok) {
    if (syncRes && syncRes.error === "NO_OUTPUT_SHEET") {
      return "⚠️ 尚未設定 StockerXFolderID / StockerXOutputSheetID，無法執行倉位同步。";
    }
    return "⚠️ 倉位同步失敗，請稍後再試。";
  }
  const list = Array.isArray(syncRes.results) ? syncRes.results : [];
  if (!list.length) {
    return "✅ 所有帳戶皆已同步至最新 StockerX CSV，無需更新。";
  }

  const lines = ["🔄 StockerX 倉位同步結果"];
  let anyChanged = false;
  for (let i = 0; i < list.length; i++) {
    const r = list[i];
    if (r.skipped) {
      lines.push("• " + r.account + "：略過（" + (r.reason || "異常") + "）");
      continue;
    }
    const betaPart = (r.newBeta !== null && isFinite(r.newBeta)) ? ("｜新 Beta " + r.newBeta.toFixed(3)) : "";
    lines.push("• " + r.account + "：更新 " + r.updated + " 檔" + betaPart);
    if (r.changes && r.changes.length) {
      anyChanged = true;
      const shown = r.changes.slice(0, 6);
      for (let j = 0; j < shown.length; j++) {
        const ch = shown[j];
        lines.push("  - " + ch.code + "：" + formatInt_(ch.oldShares) + " → " + formatInt_(ch.newShares));
      }
      if (r.changes.length > 6) {
        lines.push("  - …等共 " + r.changes.length + " 檔變動");
      }
    }
    if (r.duplicateInMain && r.duplicateInMain.length) {
      lines.push("  ⚠️ 偵測到重複代碼（僅更新首列，請清理重複列）：" + r.duplicateInMain.join(", "));
    }
    if (r.missingInMain && r.missingInMain.length) {
      lines.push("  ⚠️ 原表尚無代碼（請手動新增）：" + r.missingInMain.join(", "));
    }
  }
  if (anyChanged) {
    lines.push("💡 若有買賣交割，請確認手動現金/負債列是否同步更新。");
  }
  return lines.join("\n");
}

/**
 * Pure share-update planner with duplicate-ticker guard:
 * - Updates only the FIRST matching row for each non-manual ticker.
 * - Flags any duplicate tickers in `duplicateInMain` without writing to subsequent rows.
 */
function computeShareSyncUpdates_(srcMap, dstCodes, dstShares) {
  const nextShares = dstShares.map(row => [row[0]]);
  const matched = {};
  const seenCodes = {};
  const dupMap = {};
  const changes = [];
  let updated = 0;

  for (let i = 0; i < dstCodes.length; i++) {
    const code = String(dstCodes[i][0] || "").trim().toUpperCase();
    if (!code || /^(CASH_|LOAN_)/i.test(code)) continue;
    if (seenCodes[code]) {
      dupMap[code] = true;
      continue;
    }
    seenCodes[code] = true;
    if (Object.prototype.hasOwnProperty.call(srcMap, code)) {
      matched[code] = true;
      const oldSh = sxNum_(nextShares[i][0]);
      const newSh = srcMap[code];
      if (oldSh !== newSh) {
        nextShares[i][0] = newSh;
        changes.push({ code: code, oldShares: oldSh, newShares: newSh });
        updated++;
      }
    }
  }

  const missingInMain = Object.keys(srcMap).filter(sym => !matched[sym] && Math.abs(srcMap[sym]) > 1e-8);
  const duplicateInMain = Object.keys(dupMap);
  return {
    updated: updated,
    nextShares: nextShares,
    changes: changes,
    missingInMain: missingInMain,
    duplicateInMain: duplicateInMain
  };
}

/**
 * Pure cell-level updater: matches ticker in Col A (row 6+) and writes
 * only non-manual holding share counts into Col G (first occurrence only).
 */
function syncSharesOnly_(srcSh, dstSh) {
  const srcVals = srcSh.getDataRange().getValues();
  const srcMap = {};

  // Parse holdings from StockerX output sheet (Header at row 5, data starts row 6)
  for (let r = 5; r < srcVals.length; r++) {
    const code = String(srcVals[r][0] || "").trim().toUpperCase();
    const oLabel = srcVals[r].length > 14 ? String(srcVals[r][14] || "").trim() : "";
    if (!code) {
      if (oLabel === "Beta" || oLabel === "Beta閾值" || oLabel === "超出閾值") break;
      continue;
    }
    if (/^(CASH_|LOAN_)/i.test(code)) continue;
    srcMap[code] = sxNum_(srcVals[r][6]);
  }

  const dstLastRow = dstSh.getLastRow();
  if (dstLastRow < 6) return { updated: 0, changes: [], missingInMain: Object.keys(srcMap), duplicateInMain: [] };

  const dstCodes = dstSh.getRange(6, 1, dstLastRow - 5, 1).getValues();
  const dstSharesRange = dstSh.getRange(6, 7, dstLastRow - 5, 1);
  const dstShares = dstSharesRange.getValues();
  const plan = computeShareSyncUpdates_(srcMap, dstCodes, dstShares);

  if (plan.updated > 0) {
    dstSharesRange.setValues(plan.nextShares);
  }

  return {
    updated: plan.updated,
    changes: plan.changes,
    missingInMain: plan.missingInMain,
    duplicateInMain: plan.duplicateInMain
  };
}

// Manual Cash & Off-Brokerage Financing/Leverage rows (preserved across CSV re-syncs)
const MANUAL_EQUITY_ROWS = Object.freeze([
  { code: "CASH_NTD",      label: "台幣現金定存 (手動)",       cur: "NTD", cat: "現金" },
  { code: "CASH_USD",      label: "美金現金定存 (手動)",       cur: "USD", cat: "現金" },
  { code: "LOAN_MORTGAGE", label: "房貸 / 增貸 (手動填負數)",  cur: "NTD", cat: "場外負債" },
  { code: "LOAN_PERSONAL", label: "信貸 (手動填負數)",         cur: "NTD", cat: "場外負債" },
  { code: "LOAN_PLEDGE",   label: "股票質押借款 (手動填負數)", cur: "NTD", cat: "場外負債" }
]);

const MANUAL_CRYPTO_ROWS = Object.freeze([
  { code: "CASH_USD",    label: "交易所閒置 USD / 穩定幣 (手動)",  cur: "USD", cat: "現金" },
  { code: "LOAN_CRYPTO", label: "加密借貸 / 場外融資 (手動填負數)", cur: "USD", cat: "場外負債" }
]);

function sxNum_(v) {
  if (v === null || v === undefined) return 0;
  const s = String(v).trim();
  if (!s || /^n\/a$/i.test(s) || /^null$/i.test(s)) return 0;
  const n = parseFloat(s.replace(/,/g, ""));
  return isFinite(n) ? n : 0;
}

function normStockerXSym_(rawSym) {
  const s = String(rawSym || "").trim();
  if (/\.TWO$/i.test(s)) return { sym: s.slice(0, -4), twFlag: "TWO" };
  if (/\.TW$/i.test(s))  return { sym: s.slice(0, -3), twFlag: "TW" };
  return { sym: s, twFlag: "" };
}

function isCryptoAsset_(rawSym, district) {
  const u = String(rawSym || "").trim().toUpperCase();
  return String(district || "").trim().toUpperCase() === "CRYPTO" || /-USD$/i.test(u) || /-USDT$/i.test(u);
}

function classifyNonCryptoAsset_(cleanSym, district, cur, lev) {
  const u = String(cleanSym || "").toUpperCase();
  const d = String(district || "").toUpperCase();
  const known = KNOWN_ASSET_BETA[u];
  if (d === "OTHERS") return { cat: "其他", beta: 0.0, order: 5 };
  if (/^00\d+B$/i.test(u)) return { cat: "債券", beta: known != null ? known : 0.2, order: 3 };
  if (d === "TW" || cur === "NTD") return { cat: "台股", beta: known != null ? known : Math.max(1.0, lev), order: 4 };
  if (d === "US" || cur === "USD") return { cat: "美股", beta: known != null ? known : Math.max(1.0, lev), order: 1 };
  return { cat: "其他", beta: known != null ? known : Math.max(1.0, lev), order: 5 };
}

/**
 * Pure-JS StockerX CSV transaction-log aggregator (supports ragged 10/14/15-col rows
 * and all 7 StockerX types: Buy, Sell, DividendShare, DividendCash, Cash, CashConvert, Fee).
 * Splits active holdings into `equityHoldings` (Crypto excluded) and `cryptoHoldings`.
 * Throws on missing required headers so callers fail closed without overwriting sheets.
 */
function parseStockerXRows_(rows, accountName) {
  if (!rows || rows.length < 2) {
    throw new Error("StockerX CSV is empty (rows < 2)");
  }
  const hdr = rows[0].map(c => String(c || "").trim());
  const col = name => hdr.indexOf(name);
  const iDate = col("Trade Date");
  const iSym  = col("Stock Symbol");
  const iName = col("Stock Name");
  const iType = col("Type");
  const iDist = col("District");
  const iCur  = col("Currency Type");
  const iPx   = col("Price");
  const iSh   = col("Number Of Shares");
  const iFee  = col("Fee");
  const iFCur = col("From Cash Currency Type");
  const iFAmt = col("From Cash");
  const iTCur = col("To Cash Currency Type");
  const iTAmt = col("To Cash");
  const iLev  = col("Leverage");

  if (iDate < 0 || iSym < 0 || iType < 0 || iCur < 0 || iPx < 0 || iSh < 0) {
    throw new Error("StockerX CSV missing required columns: " + hdr.join(", "));
  }

  const getCell = (row, idx) => (idx >= 0 && idx < row.length) ? String(row[idx] || "").trim() : "";
  const holdings = {};
  const cash = {};
  const addCash = (cur, delta) => {
    if (!cur || /^n\/a$/i.test(cur) || !isFinite(delta)) return;
    cash[cur] = (cash[cur] || 0) + delta;
  };

  let txCount = 0;
  let lastTradeDate = "";

  for (let i = 1; i < rows.length; i++) {
    const row = rows[i];
    if (!row || row.length < 4) continue;
    const type = getCell(row, iType);
    if (!type) continue;
    txCount++;

    const tradeDate = getCell(row, iDate);
    if (tradeDate) lastTradeDate = tradeDate;
    const sym  = getCell(row, iSym);
    const name = getCell(row, iName);
    const dist = getCell(row, iDist);
    const cur  = getCell(row, iCur);
    const px   = sxNum_(getCell(row, iPx));
    const sh   = sxNum_(getCell(row, iSh));
    const fee  = Math.abs(sxNum_(getCell(row, iFee)));
    const lev  = Math.max(1.0, sxNum_(getCell(row, iLev)) || 1.0);

    if (type === "Buy") {
      if (!sym || /^n\/a$/i.test(sym) || sh <= 0) continue;
      if (!holdings[sym]) {
        holdings[sym] = { symbol: sym, name: name || sym, district: dist, currency: cur, shares: 0, cost: 0, lastPx: px, leverage: lev, lastDate: tradeDate };
      }
      const h = holdings[sym];
      h.shares += sh;
      h.cost += px * sh + fee;
      if (px > 0) h.lastPx = px;
      if (name) h.name = name;
      if (dist && !/^n\/a$/i.test(dist)) h.district = dist;
      if (cur && !/^n\/a$/i.test(cur)) h.currency = cur;
      h.leverage = lev;
      h.lastDate = tradeDate;
      addCash(cur, -((px * sh) / lev + fee));
    } else if (type === "Sell") {
      if (!sym || /^n\/a$/i.test(sym) || sh <= 0) continue;
      if (!holdings[sym]) {
        holdings[sym] = { symbol: sym, name: name || sym, district: dist, currency: cur, shares: 0, cost: 0, lastPx: px, leverage: lev, lastDate: tradeDate };
      }
      const h = holdings[sym];
      const prevSh = h.shares;
      if (prevSh > 1e-8) {
        const sellRatio = Math.min(1.0, sh / prevSh);
        h.cost = Math.max(0, h.cost * (1.0 - sellRatio));
      }
      h.shares -= sh;
      if (px > 0) h.lastPx = px;
      if (Math.abs(h.shares) < 1e-8) {
        h.shares = 0;
        h.cost = 0;
      }
      h.lastDate = tradeDate;
      addCash(cur, (px * sh) / lev - fee);
    } else if (type === "DividendShare") {
      if (!sym || /^n\/a$/i.test(sym) || sh <= 0) continue;
      if (!holdings[sym]) {
        holdings[sym] = { symbol: sym, name: name || sym, district: dist, currency: cur, shares: 0, cost: 0, lastPx: 0, leverage: 1.0, lastDate: tradeDate };
      }
      holdings[sym].shares += sh;
      holdings[sym].lastDate = tradeDate;
    } else if (type === "DividendCash" || type === "Cash") {
      addCash(cur, px - fee);
    } else if (type === "Fee") {
      addCash(cur, -Math.abs(px));
    } else if (type === "CashConvert") {
      const fCur = getCell(row, iFCur);
      const fAmt = Math.abs(sxNum_(getCell(row, iFAmt)));
      const tCur = getCell(row, iTCur);
      const tAmt = Math.abs(sxNum_(getCell(row, iTAmt)));
      addCash(fCur, -fAmt);
      addCash(tCur, tAmt);
    }
  }

  const activeRaw = Object.keys(holdings)
    .map(k => holdings[k])
    .filter(h => Math.abs(h.shares) > 1e-8);

  const activeHoldings = activeRaw
    .map(h => ({
      symbol: h.symbol,
      name: h.name,
      district: h.district,
      currency: h.currency,
      shares: Number(h.shares.toFixed(6)),
      leverage: Number(h.leverage.toFixed(2)),
      lastPx: Number(h.lastPx.toFixed(4)),
      avgCost: h.shares > 1e-8 ? Number((h.cost / h.shares).toFixed(4)) : 0,
      lastDate: h.lastDate
    }))
    .sort((a, b) => a.symbol.localeCompare(b.symbol));

  const equityHoldings = [];
  const cryptoHoldings = [];
  for (let i = 0; i < activeHoldings.length; i++) {
    const h = activeHoldings[i];
    const curNorm = String(h.currency || "").toUpperCase() === "TWD" ? "NTD" : String(h.currency || "USD").toUpperCase();
    if (isCryptoAsset_(h.symbol, h.district)) {
      const base = h.symbol.toUpperCase().replace(/-USDT$/i, "").replace(/-USD$/i, "");
      const isStable = !!STABLECOIN_SYMBOLS[base];
      cryptoHoldings.push({
        account: accountName || "",
        sym: base,
        rawSym: h.symbol,
        name: accountName ? (h.name + " (" + accountName + ")") : h.name,
        district: "CRYPTO",
        cur: "USD",
        shares: h.shares,
        lastPx: isStable ? 1.0 : h.lastPx,
        isStable: isStable,
        beta: isStable ? 0.0 : h.leverage,
        cat: isStable ? "穩定幣" : "加密貨幣",
        order: isStable ? 2 : 1
      });
    } else {
      const nrm = normStockerXSym_(h.symbol);
      const cls = classifyNonCryptoAsset_(nrm.sym, h.district, curNorm, h.leverage);
      equityHoldings.push({
        sym: nrm.sym,
        twFlag: nrm.twFlag,
        name: h.name,
        district: h.district,
        cur: curNorm,
        shares: h.shares,
        lastPx: h.lastPx,
        beta: cls.beta,
        cat: cls.cat,
        order: cls.order
      });
    }
  }
  equityHoldings.sort((a, b) => (a.order - b.order) || (b.beta - a.beta) || a.sym.localeCompare(b.sym));
  cryptoHoldings.sort((a, b) => (a.order - b.order) || (b.beta - a.beta) || a.sym.localeCompare(b.sym));

  const cashRounded = {};
  Object.keys(cash).sort().forEach(c => {
    cashRounded[c] = Number(cash[c].toFixed(2));
  });

  return {
    holdings: activeHoldings,
    equityHoldings: equityHoldings,
    cryptoHoldings: cryptoHoldings,
    cash: cashRounded,
    txCount: txCount,
    lastTradeDate: lastTradeDate
  };
}

/**
 * Pure-JS translator: converts parsed StockerX holdings + manual Cash/Off-brokerage
 * Loan rows into the 18-column `A1:R` allocation sheet grid matching 資產配置工具.
 * Preserves existing manual cash/loan balances, custom betas, target ratios & bounds.
 */
function buildAllocationTabGrid_(tabName, items, manualRows, opts) {
  const o = opts || {};
  const isCryptoTab = !!o.isCryptoTab;
  const mRows = manualRows || (isCryptoTab ? MANUAL_CRYPTO_ROWS : MANUAL_EQUITY_ROWS);
  const primaryTab = o.primaryTab || tabName;
  const isPrimaryFx = tabName === primaryTab;
  const sourceLabel = o.sourceLabel || "StockerX CSV (Crypto分頁+手動現金/負債)";
  const preservedManual = o.preservedManual || {};
  const preservedHoldings = o.preservedHoldings || {};
  const bndLo = (o.preservedBounds && isFinite(o.preservedBounds.lower)) ? o.preservedBounds.lower : (isCryptoTab ? 0.8 : 1.0);
  const bndHi = (o.preservedBounds && isFinite(o.preservedBounds.upper)) ? o.preservedBounds.upper : (isCryptoTab ? 1.45 : 1.4);

  const nItems = items.length + mRows.length;
  const lastRow = 5 + nItems;
  const totRow = lastRow + 1;
  const betaRow = lastRow + 2;
  const bndRow = lastRow + 3;
  const manualStart = 6 + items.length;

  const fallbackFx = (isFinite(o.fallbackFx) && Number(o.fallbackFx) > 0) ? Number(Number(o.fallbackFx).toFixed(4)) : 32.0;
  const fxFormula = isPrimaryFx
    ? '=IFERROR(GOOGLEFINANCE("currency:usdtwd"),' + fallbackFx + ')'
    : "='" + primaryTab.replace(/'/g, "''") + "'!B3";

  const grid = [
    ["日期", "=IF(WEEKDAY(TODAY())=2,TODAY()-3,IF(WEEKDAY(TODAY())=1,TODAY()-2,TODAY()-1))",
     "", "", "", "", "", "資料來源", sourceLabel, "", "", "", "", "", "", "", "", ""],
    ["投入金額", 0, "(NTD)", "", "", "", "", "", "", "", "", "", "", "", "", "", "", ""],
    ["匯率", fxFormula, "(USD to NTD)", "", "", "", "", "", "", "", "", "", "", "", "", "", "", ""],
    ["", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", ""],
    ["代碼", "名稱", "目標比例", "當前比例", "收盤價格", "幣別", "當前股數",
     "原幣價值", "台幣價值", "買入股數", "買入價值", "最終原幣", "最終價值",
     "視覺化", "曝險倍數", "類別", "當前曝險", "最終曝險"]
  ];

  let r = 6;
  for (let i = 0; i < items.length; i++) {
    const h = items[i];
    const sym = String(h.sym);
    const symCell = (/^0\d+$/.test(sym)) ? ('="' + sym + '"') : sym;
    let pxFormula;
    if (isCryptoTab) {
      pxFormula = h.isStable ? 1 : ('=IFERROR(GOOGLEFINANCE("CURRENCY:"&A' + r + '&"USD"),' + h.lastPx + ')');
    } else if (String(h.district || "").toUpperCase() === "OTHERS") {
      pxFormula = h.lastPx;
    } else if (h.twFlag === "TW" || h.twFlag === "TWO" || h.cur === "NTD") {
      pxFormula = '=IFERROR(GOOGLEFINANCE("TPE:"&A' + r + ',"price"),IFERROR(GOOGLEFINANCE("TPEX:"&A' + r + ',"price"),' + h.lastPx + '))';
    } else {
      pxFormula = '=IFERROR(GOOGLEFINANCE(A' + r + ',"price"),' + h.lastPx + ')';
    }

    const prevH = preservedHoldings[sym];
    const targetCell = (prevH && prevH.targetRaw !== "" && prevH.targetRaw !== undefined) ? prevH.targetRaw : ("=D" + r);
    const betaVal = (prevH && isFinite(prevH.beta)) ? prevH.beta : h.beta;

    grid.push([
      symCell, h.name, targetCell, "=I" + r + "/$I$" + totRow, pxFormula, h.cur, h.shares,
      "=E" + r + "*G" + r, '=IF(F' + r + '="NTD",1,$B$3)*H' + r,
      '=IFERROR(ROUND((C' + r + '*($B$2+$I$' + totRow + ')-I' + r + ')/(E' + r + '*IF(F' + r + '="NTD",1,$B$3))),0)',
      '=E' + r + '*J' + r + '*IF(F' + r + '="NTD",1,$B$3)', "=H" + r + "+J" + r + "*E" + r, "=K" + r + "+I" + r,
      '=SPARKLINE(MAX(0,M' + r + '),{"charttype","bar";"max",MAX($M$6:$M$' + lastRow + ')})',
      betaVal, h.cat, "=O" + r + "*I" + r, "=M" + r + "*O" + r
    ]);
    r++;
  }

  for (let i = 0; i < mRows.length; i++) {
    const m = mRows[i];
    const prev = preservedManual[m.code];
    const savedAmt = (prev && isFinite(prev.shares)) ? prev.shares : 0;
    const savedTarget = (prev && prev.targetRaw !== "" && prev.targetRaw !== undefined) ? prev.targetRaw : ("=D" + r);
    grid.push([
      m.code, m.label, savedTarget, "=I" + r + "/$I$" + totRow, 1, m.cur, savedAmt,
      "=E" + r + "*G" + r, '=IF(F' + r + '="NTD",1,$B$3)*H' + r,
      '=IFERROR(ROUND((C' + r + '*($B$2+$I$' + totRow + ')-I' + r + ')/(E' + r + '*IF(F' + r + '="NTD",1,$B$3))),0)',
      '=E' + r + '*J' + r + '*IF(F' + r + '="NTD",1,$B$3)', "=H" + r + "+J" + r + "*E" + r, "=K" + r + "+I" + r,
      '=SPARKLINE(MAX(0,M' + r + '),{"charttype","bar";"max",MAX($M$6:$M$' + lastRow + ')})',
      0, m.cat, "=O" + r + "*I" + r, "=M" + r + "*O" + r
    ]);
    r++;
  }

  grid.push([
    "", "", "=SUM(C6:C" + lastRow + ")", "=SUM(D6:D" + lastRow + ")", "", "", "",
    "淨資產(含負債)", "=SUM(I6:I" + lastRow + ")", "總變動", "=SUM(K6:K" + lastRow + ")",
    "", "", "", "", "", "=SUM(Q6:Q" + lastRow + ")", "=SUM(R6:R" + lastRow + ")"
  ]);
  grid.push([
    "", "", "", "", "", "", "",
    "調整總資產", "=I" + totRow + "+K" + totRow, "餘額", "=$B$2-K" + totRow,
    "", "", "", "Beta", "", "=Q" + totRow + "/$I$" + totRow, "=R" + totRow + "/$I$" + betaRow
  ]);
  grid.push([
    "", "", "", "", "", "", "", "", "", "", "", "", "", "",
    "Beta閾值", "", bndLo, bndHi
  ]);
  grid.push([
    "", "", "", "", "", "", "", "", "", "", "", "", "", "",
    "超出閾值", "", "=Q" + betaRow + "<Q" + bndRow, "=Q" + betaRow + ">R" + bndRow
  ]);

  return {
    grid: grid,
    meta: {
      lastRow: lastRow, totRow: totRow, betaRow: betaRow, bndRow: bndRow,
      manualStart: manualStart, manualEnd: lastRow
    }
  };
}

/**
 * Snapshot existing manual Cash/Loan amounts, custom Betas, target ratios & Beta bounds
 * from an existing translated tab before overwriting so manual entries are never lost.
 */
function readPreservedTabState_(sh) {
  const preservedManual = {};
  const preservedHoldings = {};
  let preservedBounds = null;
  let preservedFx = null;
  if (!sh || sh.getLastRow() < 6) {
    return { preservedManual: preservedManual, preservedHoldings: preservedHoldings, preservedBounds: preservedBounds, preservedFx: preservedFx };
  }
  const nRows = sh.getLastRow();
  const nCols = Math.min(18, sh.getLastColumn());
  const vals = sh.getRange(1, 1, nRows, nCols).getValues();
  const forms = sh.getRange(1, 1, nRows, nCols).getFormulas();

  if (nRows >= 3 && nCols >= 2) {
    const fxVal = Number(vals[2][1]);
    if (typeof vals[2][1] === "number" && isFinite(fxVal) && fxVal > 10 && fxVal < 100) {
      preservedFx = fxVal;
    } else {
      const fxMatch = String(forms[2][1] || "").match(/IFERROR\s*\(\s*GOOGLEFINANCE\s*\([^)]+\)\s*,\s*([0-9]+(?:\.[0-9]+)?)\s*\)/i);
      if (fxMatch) {
        const parsedFx = Number(fxMatch[1]);
        if (isFinite(parsedFx) && parsedFx > 10 && parsedFx < 100) preservedFx = parsedFx;
      }
    }
  }

  for (let r = 5; r < vals.length; r++) {
    const code = String(vals[r][0] || "").trim();
    const oLabel = nCols >= 15 ? String(vals[r][14] || "").trim() : "";
    if (oLabel === "Beta閾值" && nCols >= 18) {
      const lo = Number(vals[r][16]), hi = Number(vals[r][17]);
      if (isFinite(lo) && isFinite(hi)) preservedBounds = { lower: lo, upper: hi };
      continue;
    }
    if (!code) continue;
    const targetF = forms[r][2];
    const targetV = vals[r][2];
    // Preserve custom target ratio only if it isn't the default auto-tracking "=D<row>"
    const isDefaultTarget = /^=D\d+$/i.test(String(targetF || "").trim());
    const targetRaw = isDefaultTarget ? "" : (targetF || (typeof targetV === "number" ? targetV : ""));
    const sharesVal = Number(vals[r][6]);
    const betaVal = nCols >= 15 ? Number(vals[r][14]) : NaN;

    if (/^(CASH_|LOAN_)/i.test(code)) {
      preservedManual[code] = { shares: isFinite(sharesVal) ? sharesVal : 0, targetRaw: targetRaw };
    } else {
      preservedHoldings[code] = { beta: isFinite(betaVal) ? betaVal : NaN, targetRaw: targetRaw };
    }
  }
  return { preservedManual: preservedManual, preservedHoldings: preservedHoldings, preservedBounds: preservedBounds, preservedFx: preservedFx };
}

function writeAndFormatAllocationTab_(ss, tabName, built, isPrimary) {
  let sh = ss.getSheetByName(tabName);
  if (!sh) sh = ss.insertSheet(tabName);

  const grid = built.grid;
  const m = built.meta;
  const clearRows = Math.max(sh.getLastRow(), grid.length + 5, 35);
  sh.getRange(1, 1, clearRows, 18).clearContent().setBackground("#ffffff").setFontWeight("normal").setFontColor("#000000");
  sh.getRange(1, 1, grid.length, 18).setValues(grid);
  sh.setFrozenRows(5);

  sh.getRange(5, 1, 1, 18).setBackground("#1f3b5e").setFontColor("#ffffff").setFontWeight("bold").setHorizontalAlignment("center");
  if (m.manualEnd >= m.manualStart) {
    sh.getRange(m.manualStart, 7, m.manualEnd - m.manualStart + 1, 1).setBackground("#fff7d9");
  }
  sh.getRange(m.totRow, 1, 2, 18).setBackground("#e8f2fc").setFontWeight("bold");
  sh.getRange(1, 2).setNumberFormat("yyyy-MM-dd");
  sh.getRange(6, 3, m.totRow - 5, 2).setNumberFormat("0.0%");
  sh.getRange(6, 8, m.totRow - 5, 6).setNumberFormat("#,##0");
  sh.getRange(6, 17, m.totRow - 5, 2).setNumberFormat("#,##0");
  sh.getRange(m.betaRow, 17, 2, 2).setNumberFormat("0.00");
  sh.autoResizeColumns(1, 18);

  const prefix = isPrimary ? "" : (tabName + "_");
  ss.setNamedRange(prefix + "sheetTime", sh.getRange(1, 2));
  ss.setNamedRange(prefix + "CurrentBeta", sh.getRange(m.betaRow, 17));
  ss.setNamedRange(prefix + "BetaLowerBound", sh.getRange(m.bndRow, 17));
  ss.setNamedRange(prefix + "BetaUpperBound", sh.getRange(m.bndRow, 18));
}

function getOrCreateStockerXOutputSS_(folderId) {
  const props = PropertiesService.getScriptProperties();
  const existingId = (props.getProperty("StockerXOutputSheetID") || "").trim();
  if (existingId) {
    try {
      return SpreadsheetApp.openById(existingId);
    } catch (e) {
      Logger.log("Warn: Could not open StockerXOutputSheetID (" + existingId + "), creating new sheet: " + e);
    }
  }
  const dateTag = Utilities.formatDate(new Date(), Session.getScriptTimeZone(), "yyyy-MM-dd");
  const outSS = SpreadsheetApp.create("StockerX 解析資產配置表 (" + dateTag + ")");
  outSS.setSpreadsheetLocale("zh_TW");
  outSS.setSpreadsheetTimeZone(Session.getScriptTimeZone());
  // Move newly created spreadsheet directly into StockerXFolderID so shared permissions apply
  const file = DriveApp.getFileById(outSS.getId());
  DriveApp.getFolderById(folderId).addFile(file);
  try { DriveApp.getRootFolder().removeFile(file); } catch (_) {}
  props.setProperty("StockerXOutputSheetID", outSS.getId());
  Logger.log("Info: Created StockerX output sheet in Drive folder (" + outSS.getUrl() + ")");
  return outSS;
}

function findNewestStockerXFiles_(folderId, bundle) {
  const folder = DriveApp.getFolderById(folderId);
  const filesIter = folder.getFiles();
  const newestByAcct = {};
  while (filesIter.hasNext()) {
    const f = filesIter.next();
    const fname = f.getName();
    if (!/\.csv$/i.test(fname)) continue;
    const ms = f.getLastUpdated().getTime();
    for (let i = 0; i < bundle.list.length; i++) {
      const acct = bundle.list[i].account;
      const re = new RegExp("^" + acct.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "[-_.]", "i");
      if (re.test(fname)) {
        if (!newestByAcct[acct] || ms > newestByAcct[acct].ms) {
          newestByAcct[acct] = { file: f, ms: ms };
        }
      }
    }
  }
  return newestByAcct;
}

/**
 * Full Parsing + Translation pipeline: reads StockerX CSVs from `StockerXFolderID`,
 * outputs/updates a dedicated allocation spreadsheet (`StockerXOutputSheetID`) in Drive
 * with Crypto separated into a dedicated `Crypto` tab and manual Cash/Off-brokerage Loan
 * rows preserved. Never overwrites manual tabs in `MainSheetID`.
 */
function buildStockerXAllocationSheet(forceRebuild) {
  const folderId = getProp_("StockerXFolderID", true);
  const mainSS = getMainSS_();
  const bundle = loadAccountConfigs_(mainSS);
  const props = PropertiesService.getScriptProperties();
  const newestByAcct = findNewestStockerXFiles_(folderId, bundle);
  const accts = Object.keys(newestByAcct);
  if (!accts.length) {
    Logger.log("Info: No matching `<Account>-*.csv` files in StockerXFolderID.");
    return { updated: false, reason: "NO_MATCHING_CSV" };
  }

  // Check if any account has a new CSV (unless forceRebuild is true)
  const changed = [];
  for (let i = 0; i < accts.length; i++) {
    const acct = accts[i];
    const prevId = props.getProperty("LastTranslatedFileID_" + acct) || "";
    if (forceRebuild || newestByAcct[acct].file.getId() !== prevId) {
      changed.push(acct);
    }
  }
  if (!changed.length) {
    Logger.log("Info: All StockerX CSVs already translated into output sheet.");
    return { updated: false, reason: "ALREADY_UP_TO_DATE" };
  }

  const outSS = getOrCreateStockerXOutputSS_(folderId);
  const primaryTab = bundle.primary ? bundle.primary.account : accts[0];
  const allCrypto = [];
  const results = [];

  for (let i = 0; i < accts.length; i++) {
    const acct = accts[i];
    const f = newestByAcct[acct].file;
    try {
      const rawText = f.getBlob().getDataAsString("UTF-8").replace(/^\uFEFF/, "");
      const parsed = parseStockerXRows_(Utilities.parseCsv(rawText), acct);
      for (let j = 0; j < parsed.cryptoHoldings.length; j++) {
        allCrypto.push(parsed.cryptoHoldings[j]);
      }
      const prev = readPreservedTabState_(outSS.getSheetByName(acct));
      const built = buildAllocationTabGrid_(acct, parsed.equityHoldings, MANUAL_EQUITY_ROWS, {
        isCryptoTab: false,
        primaryTab: primaryTab,
        sourceLabel: "StockerX: " + f.getName() + " (Crypto分頁+手動現金/負債)",
        preservedManual: prev.preservedManual,
        preservedHoldings: prev.preservedHoldings,
        preservedBounds: prev.preservedBounds,
        fallbackFx: prev.preservedFx
      });
      writeAndFormatAllocationTab_(outSS, acct, built, acct === primaryTab);
      props.setProperty("LastTranslatedFileID_" + acct, f.getId());
      results.push({ account: acct, file: f.getName(), equity: parsed.equityHoldings.length, crypto: parsed.cryptoHoldings.length });
    } catch (err) {
      Logger.log("Error translating StockerX CSV `" + f.getName() + "` for " + acct + ": " + err.toString());
      results.push({ account: acct, file: f.getName(), error: err.toString() });
      if (bundle.primary) {
        const pid = getProp_(bundle.primary.lineIdProp, false);
        if (pid) {
          sendLineMessage(pid, "⚠️ StockerX 轉譯試算表失敗（" + acct + " / " + f.getName() + "），既有分頁未覆寫：\n" + err.toString());
        }
      }
    }
  }

  if (allCrypto.length) {
    allCrypto.sort((a, b) => (a.order - b.order) || (b.beta - a.beta) || a.sym.localeCompare(b.sym));
    const prevC = readPreservedTabState_(outSS.getSheetByName("Crypto"));
    const builtC = buildAllocationTabGrid_("Crypto", allCrypto, MANUAL_CRYPTO_ROWS, {
      isCryptoTab: true,
      primaryTab: primaryTab,
      sourceLabel: "StockerX Crypto 獨立分頁 (手動現金/借貸)",
      preservedManual: prevC.preservedManual,
      preservedHoldings: prevC.preservedHoldings,
      preservedBounds: prevC.preservedBounds
    });
    writeAndFormatAllocationTab_(outSS, "Crypto", builtC, false);
  }

  // Remove default placeholder Sheet1 if present and other tabs exist
  const defSh = outSS.getSheetByName("工作表1") || outSS.getSheetByName("Sheet1");
  if (defSh && outSS.getSheets().length > 1) {
    outSS.deleteSheet(defSh);
  }

  Logger.log("Info: buildStockerXAllocationSheet complete -> " + outSS.getUrl() + " | " + JSON.stringify(results));
  return { updated: true, url: outSS.getUrl(), details: results };
}

function syncPortfolioFromDrive_(ss, cfgBundle) {
  const folderId = getProp_("StockerXFolderID", false);
  if (!folderId) {
    Logger.log("Info: StockerXFolderID not set; skipping Drive StockerX translation.");
    return { synced: false, reason: "NO_FOLDER_ID" };
  }
  return buildStockerXAllocationSheet(false);
}

function syncPortfolioNow() {
  return buildStockerXAllocationSheet(true);
}

// ╔══════════════════════════════════════════════════════════════════════╗
//   MULTI-ASSET REBALANCE SHARE ESTIMATOR (Pure JS — CI Unit-Testable)
// ╚══════════════════════════════════════════════════════════════════════╝
function formatInt_(n) {
  const rounded = Math.round(Number(n) || 0);
  const neg = rounded < 0 ? "-" : "";
  return neg + String(Math.abs(rounded)).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}

/**
 * Pick the single rule to drive suggested share counts (B5 unified priority):
 * 1) blended
 * 2) First triggered unweighted dynamic rule (e.g. rate_kelly_kf)
 * 3) beta_drift edge
 */
function pickRebalanceRule_(triggeredRules) {
  return selectPrimaryRule_(triggeredRules);
}

/**
 * Extract FX rate, Net Equity (NTD), Cash (NTD), and per-holding valuations/betas
 * from an allocation sheet's 2D values array (supports both original and translated layouts).
 */
function extractPortfolioSnapshotFromValues_(values, actualBetaFallback) {
  if (!values || values.length < 6) {
    return null;
  }

  // Locate header row (contains "代碼" and "收盤價格" or "當前股數")
  let hdrRow = -1;
  let colMap = { code: 0, name: 1, price: 4, cur: 5, shares: 6, valNtd: 8, beta: 14, cat: 15 };
  const maxScan = Math.min(12, values.length);
  for (let r = 0; r < maxScan; r++) {
    const row = values[r] || [];
    const idxCode = row.findIndex(c => String(c || "").trim() === "代碼");
    const idxPx   = row.findIndex(c => String(c || "").trim() === "收盤價格");
    const idxSh   = row.findIndex(c => String(c || "").trim() === "當前股數");
    if (idxCode >= 0 && (idxPx >= 0 || idxSh >= 0)) {
      hdrRow = r;
      const findCol = (label, def) => {
        const idx = row.findIndex(c => String(c || "").trim() === label);
        return idx >= 0 ? idx : def;
      };
      colMap = {
        code: idxCode,
        name: findCol("名稱", 1),
        price: idxPx >= 0 ? idxPx : 4,
        cur: findCol("幣別", 5),
        shares: idxSh >= 0 ? idxSh : 6,
        valNtd: findCol("台幣價值", 8),
        beta: findCol("曝險倍數", 14),
        cat: findCol("類別", 15)
      };
      break;
    }
  }
  if (hdrRow < 0) {
    hdrRow = 4; // Standard Row 5 fallback
  }

  // Locate FX rate (USD to NTD) above header row
  let fxRate = 32.0;
  for (let r = 0; r < hdrRow; r++) {
    const row = values[r] || [];
    if (String(row[0] || "").trim().indexOf("匯率") >= 0) {
      const fx = sxNum_(row[1]);
      if (fx > 0) fxRate = fx;
      break;
    }
  }

  const holdings = [];
  let sumValNtd = 0;
  let sumExpNtd = 0;
  let cashNtd = 0;
  let sheetNetEquityNtd = NaN;

  for (let r = hdrRow + 1; r < values.length; r++) {
    const row = values[r] || [];
    const codeRaw = String(row[colMap.code] || "").trim();
    const oLabel = row.length > colMap.beta ? String(row[colMap.beta] || "").trim() : "";
    const hLabel = row.length > 7 ? String(row[7] || "").trim() : "";

    if (!codeRaw) {
      if (hLabel && (hLabel.indexOf("淨資產") >= 0 || hLabel.indexOf("總計") >= 0 || hLabel.indexOf("總資產") >= 0)) {
        const totV = sxNum_(row[colMap.valNtd]);
        if (totV > 0 && !isFinite(sheetNetEquityNtd)) sheetNetEquityNtd = totV;
      }
      if (oLabel === "Beta" || oLabel === "Beta閾值" || oLabel === "超出閾值") break;
      continue;
    }

    const sym = codeRaw.toUpperCase();
    const name = String(row[colMap.name] || sym).trim();
    const curRaw = String(row[colMap.cur] || "NTD").trim().toUpperCase();
    const cur = curRaw === "TWD" ? "NTD" : curRaw;
    const priceOrig = sxNum_(row[colMap.price]);
    const shares = sxNum_(row[colMap.shares]);
    const priceNtd = cur === "NTD" ? priceOrig : priceOrig * fxRate;
    const rawValCell = row[colMap.valNtd];
    const hasValCell = rawValCell !== "" && rawValCell !== null && rawValCell !== undefined && isFinite(Number(rawValCell));
    const valueNtd = hasValCell ? Number(rawValCell) : (priceNtd * shares);
    const beta = sxNum_(row[colMap.beta]);
    const cat = String(row[colMap.cat] || "").trim();

    const isCash = /^CASH_/i.test(sym) || cat === "現金";
    const isLoan = /^LOAN_/i.test(sym) || cat === "場外負債" || valueNtd < 0;

    sumValNtd += valueNtd;
    sumExpNtd += valueNtd * beta;
    if (isCash) cashNtd += valueNtd;

    holdings.push({
      symbol: sym,
      name: name,
      currency: cur,
      priceOrig: priceOrig,
      priceNtd: priceNtd,
      shares: shares,
      valueNtd: valueNtd,
      beta: beta,
      category: cat,
      isCash: isCash,
      isLoan: isLoan
    });
  }

  const netEquityNtd = (isFinite(sheetNetEquityNtd) && sheetNetEquityNtd > 0) ? sheetNetEquityNtd : sumValNtd;
  const actualBeta = (typeof actualBetaFallback === "number" && isFinite(actualBetaFallback))
    ? actualBetaFallback
    : (netEquityNtd > 0 ? (sumExpNtd / netEquityNtd) : NaN);

  return {
    fxRate: fxRate,
    netEquityNtd: netEquityNtd,
    cashNtd: cashNtd,
    actualBeta: actualBeta,
    holdings: holdings
  };
}

/**
 * Multi-asset self-financing rebalance trade solver.
 * Shifts exposure across Beta tiers (Leveraged >1.2x, Core 0.8-1.2x, Defensive <0.8x)
 * proportionally by current market value (equal-weighted if a buy tier currently holds 0),
 * falling back to Cash only when self-financing swaps cannot close the remaining Beta gap.
 */
function computeRebalanceTradePlan_(snapshot, targetBeta, opts) {
  const o = opts || {};
  if (!snapshot || !(snapshot.netEquityNtd > 0) || !isFinite(targetBeta) || !isFinite(snapshot.actualBeta)) {
    return { ok: false, reason: "INVALID_SNAPSHOT" };
  }

  const netEquity = snapshot.netEquityNtd;
  const actualBeta = snapshot.actualBeta;
  const deltaBeta = targetBeta - actualBeta;
  const deltaExpTarget = deltaBeta * netEquity;
  const epsExp = netEquity * 0.005; // Stop once within 0.005 Beta of target

  if (Math.abs(deltaExpTarget) < epsExp) {
    return {
      ok: true,
      targetBeta: targetBeta,
      actualBeta: actualBeta,
      estimatedBeta: actualBeta,
      netEquityNtd: netEquity,
      cashNtd: snapshot.cashNtd || 0,
      cashDeltaNtd: 0,
      cashDeltaByCurrency: {},
      extraCashNeededNtd: 0,
      extraCashByCurrency: {},
      trades: []
    };
  }

  const toSet_ = (arr) => {
    const s = {};
    if (arr && arr.length) {
      for (let i = 0; i < arr.length; i++) {
        const k = String(arr[i] || "").trim().toUpperCase();
        if (k) s[k] = true;
      }
    }
    return s;
  };
  const allowList = (o.rebalAssets && o.rebalAssets.length)
    ? o.rebalAssets.map(s => String(s || "").trim().toUpperCase()).filter(Boolean)
    : [];
  const allowSet = toSet_(allowList);
  const excludeSet = toSet_(o.excludeAssets);
  const defBuySet = toSet_(o.defBuyAssets);
  const hasDefBuyList = Object.keys(defBuySet).length > 0;
  const minTradeNtd = Math.max(0, Number(o.minTradeNtd) || 0);
  const twLotSize = (o.twLotSize != null && isFinite(Number(o.twLotSize)) && Number(o.twLotSize) >= 1)
    ? Math.floor(Number(o.twLotSize))
    : 1000;
  const floorToLot_ = (sh, lot) => (lot > 1 ? Math.floor(sh / lot) * lot : Math.floor(sh));
  const roundToLot_ = (sh, lot) => (lot > 1 ? Math.round(sh / lot) * lot : Math.round(sh));

  const cashByCur = {};
  const pool = [];
  const bySym = {};
  for (let i = 0; i < snapshot.holdings.length; i++) {
    const h = snapshot.holdings[i];
    const hCur = String(h.currency || "NTD").trim().toUpperCase();
    if (h.isCash) {
      cashByCur[hCur] = (cashByCur[hCur] || 0) + (isFinite(h.valueNtd) ? h.valueNtd : 0);
      continue;
    }
    if (h.isLoan) continue;
    if (excludeSet[h.symbol]) continue;
    if (!(h.priceNtd > 0) || !isFinite(h.beta) || h.beta < 0) continue;

    const isIlliquidOrMisclassified =
      h.category === "其他" ||
      h.category === "加密貨幣" ||
      /crypto/i.test(h.category || "") ||
      hCur === "CRYPTO";

    if (allowList.length) {
      if (!allowSet[h.symbol]) continue;
    } else if (isIlliquidOrMisclassified) {
      continue;
    }

    const initSh = Math.max(0, h.shares);
    if (initSh <= 0 && !defBuySet[h.symbol] && !allowSet[h.symbol]) continue;
    if (bySym[h.symbol]) continue;

    const lotSize = (hCur === "NTD" || hCur === "TWD") ? twLotSize : 1;
    const item = {
      symbol: h.symbol,
      name: h.name,
      currency: hCur,
      lotSize: lotSize,
      priceOrig: h.priceOrig,
      priceNtd: h.priceNtd,
      initShares: initSh,
      remShares: initSh,
      deltaShares: 0,
      beta: h.beta,
      isDefBuy: !!defBuySet[h.symbol]
    };
    pool.push(item);
    bySym[item.symbol] = item;
  }

  if (!pool.length) {
    return { ok: false, reason: "NO_TRADABLE_ASSETS" };
  }

  // Group assets into currency-segregated pools
  const curPoolsMap = {};
  const curValMap = {};
  for (let i = 0; i < pool.length; i++) {
    const a = pool[i];
    if (!curPoolsMap[a.currency]) {
      curPoolsMap[a.currency] = [];
      curValMap[a.currency] = 0;
    }
    curPoolsMap[a.currency].push(a);
    curValMap[a.currency] += a.initShares * a.priceNtd;
  }
  const currencies = Object.keys(curPoolsMap).sort((a, b) => curValMap[b] - curValMap[a]);
  const availCashByCur = {};
  for (let i = 0; i < currencies.length; i++) {
    const cur = currencies[i];
    availCashByCur[cur] = Math.max(0, cashByCur[cur] || 0);
  }

  let remExp = deltaExpTarget;

  const weightList = (list, useHoldingsOnly) => {
    const eligible = useHoldingsOnly
      ? list.filter(a => floorToLot_(a.remShares, a.lotSize) * a.priceNtd > 0)
      : list;
    if (!eligible.length) return [];
    let totV = 0;
    for (let i = 0; i < eligible.length; i++) {
      const effSh = useHoldingsOnly
        ? floorToLot_(eligible[i].remShares, eligible[i].lotSize)
        : eligible[i].remShares;
      totV += effSh * eligible[i].priceNtd;
    }
    return eligible.map(a => {
      const effSh = useHoldingsOnly ? floorToLot_(a.remShares, a.lotSize) : a.remShares;
      return {
        asset: a,
        w: totV > 0 ? (effSh * a.priceNtd) / totV : (1 / eligible.length)
      };
    });
  };

  const executeSwap = (cur, sellTier, buyTier) => {
    if (Math.abs(remExp) < epsExp) return;
    const sellers = weightList(sellTier, true);
    const buyers = weightList(buyTier, false);
    if (!sellers.length || !buyers.length) return;

    let betaSell = 0, totalSellVal = 0;
    for (let i = 0; i < sellers.length; i++) {
      const sAsset = sellers[i].asset;
      betaSell += sellers[i].w * sAsset.beta;
      totalSellVal += floorToLot_(sAsset.remShares, sAsset.lotSize) * sAsset.priceNtd;
    }
    let betaBuy = 0;
    for (let i = 0; i < buyers.length; i++) {
      betaBuy += buyers[i].w * buyers[i].asset.beta;
    }

    const betaDiff = betaBuy - betaSell;
    if (remExp < 0 && betaDiff >= -1e-6) return;
    if (remExp > 0 && betaDiff <= 1e-6) return;

    const swapVal = Math.min(Math.abs(remExp) / Math.abs(betaDiff), totalSellVal);
    if (swapVal <= 0) return;

    let actualSoldNtd = 0;
    let actualExpDelta = 0;
    for (let i = 0; i < sellers.length; i++) {
      const a = sellers[i].asset;
      const maxSell = floorToLot_(a.remShares, a.lotSize);
      const sh = Math.min(maxSell, roundToLot_((swapVal * sellers[i].w) / a.priceNtd, a.lotSize));
      if (sh > 0) {
        a.remShares -= sh;
        a.deltaShares -= sh;
        const amt = sh * a.priceNtd;
        actualSoldNtd += amt;
        actualExpDelta -= amt * a.beta;
      }
    }
    if (actualSoldNtd <= 0) return;

    // Floor buy leg to lotSize so a self-financing swap NEVER spends more than actualSoldNtd
    let actualBoughtNtd = 0;
    for (let i = 0; i < buyers.length; i++) {
      const a = buyers[i].asset;
      const sh = floorToLot_((actualSoldNtd * buyers[i].w) / a.priceNtd, a.lotSize);
      if (sh > 0) {
        a.remShares += sh;
        a.deltaShares += sh;
        const amt = sh * a.priceNtd;
        actualBoughtNtd += amt;
        actualExpDelta += amt * a.beta;
      }
    }
    availCashByCur[cur] = (availCashByCur[cur] || 0) + (actualSoldNtd - actualBoughtNtd);

    remExp -= actualExpDelta;
  };

  const executeCashLeg = (cur, tier) => {
    if (Math.abs(remExp) < epsExp) return;
    const active = tier.filter(a => a.beta > 0.05);
    if (!active.length) return;

    if (remExp < 0) {
      const sellers = weightList(active, true);
      if (!sellers.length) return;
      let betaAvg = 0, totalVal = 0;
      for (let i = 0; i < sellers.length; i++) {
        const sAsset = sellers[i].asset;
        betaAvg += sellers[i].w * sAsset.beta;
        totalVal += floorToLot_(sAsset.remShares, sAsset.lotSize) * sAsset.priceNtd;
      }
      if (betaAvg <= 1e-6) return;
      const sellVal = Math.min(Math.abs(remExp) / betaAvg, totalVal);
      let actualSoldNtd = 0;
      let actualExpDelta = 0;
      for (let i = 0; i < sellers.length; i++) {
        const a = sellers[i].asset;
        const maxSell = floorToLot_(a.remShares, a.lotSize);
        const sh = Math.min(maxSell, roundToLot_((sellVal * sellers[i].w) / a.priceNtd, a.lotSize));
        if (sh > 0) {
          a.remShares -= sh;
          a.deltaShares -= sh;
          const amt = sh * a.priceNtd;
          actualSoldNtd += amt;
          actualExpDelta -= amt * a.beta;
        }
      }
      availCashByCur[cur] = (availCashByCur[cur] || 0) + actualSoldNtd;
      remExp -= actualExpDelta;
    } else {
      const curCash = Math.max(0, availCashByCur[cur] || 0);
      if (curCash <= 0) return;
      const buyers = weightList(active, false);
      if (!buyers.length) return;
      let betaAvg = 0;
      for (let i = 0; i < buyers.length; i++) betaAvg += buyers[i].w * buyers[i].asset.beta;
      if (betaAvg <= 1e-6) return;
      const buyVal = Math.min(remExp / betaAvg, curCash);
      let actualBoughtNtd = 0;
      let actualExpDelta = 0;
      for (let i = 0; i < buyers.length; i++) {
        const a = buyers[i].asset;
        const sh = floorToLot_((buyVal * buyers[i].w) / a.priceNtd, a.lotSize);
        if (sh > 0) {
          a.remShares += sh;
          a.deltaShares += sh;
          const amt = sh * a.priceNtd;
          actualBoughtNtd += amt;
          actualExpDelta += amt * a.beta;
        }
      }
      availCashByCur[cur] = Math.max(0, curCash - actualBoughtNtd);
      remExp -= actualExpDelta;
    }
  };

  for (let c = 0; c < currencies.length; c++) {
    if (Math.abs(remExp) < epsExp) break;
    const cur = currencies[c];
    const cPool = curPoolsMap[cur];
    const levTier  = cPool.filter(a => a.beta > 1.2);
    const coreTier = cPool.filter(a => a.beta >= 0.8 && a.beta <= 1.2);
    const defTier  = cPool.filter(a => a.beta >= 0 && a.beta < 0.8);
    const defBuyExplicit = defTier.filter(a => a.isDefBuy);
    const defBuyTargets = hasDefBuyList ? defBuyExplicit : defTier;

    if (remExp < 0) {
      // P0 Guardrail: NEVER sell 2x/3x (levTier) to buy 1x (coreTier).
      // Reduce Beta: Lev -> Defensive (if any) or Cash; Core -> Defensive or Cash.
      if (defBuyTargets.length) {
        executeSwap(cur, levTier, defBuyTargets);
        executeSwap(cur, coreTier, defBuyTargets);
      }
      executeCashLeg(cur, levTier);
      executeCashLeg(cur, coreTier);
      executeCashLeg(cur, defTier);
    } else {
      // Increase Beta within same currency pool
      if (targetBeta <= 1.0 && coreTier.length) {
        executeSwap(cur, defTier, coreTier);
        executeCashLeg(cur, coreTier);
      }
      executeSwap(cur, coreTier, levTier);
      executeSwap(cur, defTier, levTier);
      executeSwap(cur, defTier, coreTier);
      executeCashLeg(cur, levTier);
      executeCashLeg(cur, coreTier);
      executeCashLeg(cur, defTier);
    }
  }

  // Apply minTradeNtd filter on effective share deltas
  const effDeltas = pool.map(a => {
    if (a.deltaShares === 0) return 0;
    const amtNtd = Math.abs(a.deltaShares) * a.priceNtd;
    return (minTradeNtd > 0 && amtNtd < minTradeNtd) ? 0 : a.deltaShares;
  });

  // Hard no-deficit invariant guard per currency (covers post-minTradeNtd asymmetry & rounding)
  for (let c = 0; c < currencies.length; c++) {
    const cur = currencies[c];
    const availCur = Math.max(0, cashByCur[cur] || 0);
    let netCash = 0;
    const buyIdxs = [];
    for (let i = 0; i < pool.length; i++) {
      if (pool[i].currency !== cur || effDeltas[i] === 0) continue;
      netCash -= effDeltas[i] * pool[i].priceNtd;
      if (effDeltas[i] > 0) buyIdxs.push(i);
    }
    while (netCash < -availCur - 1e-6 && buyIdxs.length) {
      let bestPos = -1;
      let bestAmt = -1;
      for (let j = 0; j < buyIdxs.length; j++) {
        const idx = buyIdxs[j];
        if (effDeltas[idx] <= 0) continue;
        const amt = effDeltas[idx] * pool[idx].priceNtd;
        if (amt > bestAmt) {
          bestAmt = amt;
          bestPos = idx;
        }
      }
      if (bestPos < 0) break;
      const a = pool[bestPos];
      const step = Math.min(effDeltas[bestPos], a.lotSize);
      effDeltas[bestPos] -= step;
      netCash += step * a.priceNtd;
      if (minTradeNtd > 0 && effDeltas[bestPos] > 0 && effDeltas[bestPos] * a.priceNtd < minTradeNtd) {
        netCash += effDeltas[bestPos] * a.priceNtd;
        effDeltas[bestPos] = 0;
      }
    }
  }

  let totalActualExpDelta = 0;
  let cashDeltaNtd = 0;
  const cashDeltaByCurrency = {};
  const trades = [];
  for (let i = 0; i < pool.length; i++) {
    const a = pool[i];
    const dSh = effDeltas[i];
    if (dSh === 0) continue;
    const amtNtd = Math.abs(dSh) * a.priceNtd;

    const signedAmtNtd = dSh * a.priceNtd;
    totalActualExpDelta += signedAmtNtd * a.beta;
    cashDeltaNtd -= signedAmtNtd;
    cashDeltaByCurrency[a.currency] = (cashDeltaByCurrency[a.currency] || 0) - signedAmtNtd;

    trades.push({
      symbol: a.symbol,
      name: a.name,
      action: dSh > 0 ? "買入" : "賣出",
      shares: Math.abs(dSh),
      currency: a.currency,
      priceOrig: a.priceOrig,
      priceNtd: a.priceNtd,
      amountNtd: Math.round(amtNtd),
      beta: a.beta
    });
  }

  // Sort: Sells first (largest NTD first), then Buys (largest NTD first)
  trades.sort((a, b) => {
    if (a.action !== b.action) return a.action === "賣出" ? -1 : 1;
    return b.amountNtd - a.amountNtd;
  });

  const estimatedBeta = actualBeta + (totalActualExpDelta / netEquity);
  const availCash = Math.max(0, snapshot.cashNtd || 0);
  const extraCashNeededNtd = cashDeltaNtd < -availCash ? Math.round(-cashDeltaNtd - availCash) : 0;

  const extraCashByCurrency = {};
  const deltaCurKeys = Object.keys(cashDeltaByCurrency);
  for (let i = 0; i < deltaCurKeys.length; i++) {
    const k = deltaCurKeys[i];
    cashDeltaByCurrency[k] = Math.round(cashDeltaByCurrency[k]);
    const availCur = Math.max(0, cashByCur[k] || 0);
    if (cashDeltaByCurrency[k] < -availCur) {
      extraCashByCurrency[k] = Math.round(-cashDeltaByCurrency[k] - availCur);
    }
  }

  return {
    ok: true,
    targetBeta: targetBeta,
    actualBeta: actualBeta,
    estimatedBeta: Number(estimatedBeta.toFixed(3)),
    netEquityNtd: Math.round(netEquity),
    cashNtd: Math.round(snapshot.cashNtd || 0),
    cashDeltaNtd: Math.round(cashDeltaNtd),
    cashDeltaByCurrency: cashDeltaByCurrency,
    extraCashNeededNtd: extraCashNeededNtd,
    extraCashByCurrency: extraCashByCurrency,
    trades: trades
  };
}

function truncateAltText_(text, maxLen) {
  const limit = maxLen || 400;
  const s = String(text || "").replace(/\s+/g, " ").trim();
  if (!s) return "資產配置通知";
  return s.length <= limit ? s : (s.slice(0, limit - 1) + "…");
}

function formatPlanCashSummary_(plan) {
  let headline;
  let extraNeeded = false;
  if (Math.abs(plan.cashDeltaNtd) < 1000) {
    headline = "自融資置換（零頭差約 NT$" + formatInt_(Math.abs(plan.cashDeltaNtd)) + "）";
  } else if (plan.cashDeltaNtd > 0) {
    headline = "釋出現金約 NT$" + formatInt_(plan.cashDeltaNtd);
  } else {
    headline = "需用現金約 NT$" + formatInt_(-plan.cashDeltaNtd);
    if (plan.extraCashNeededNtd > 1000) {
      extraNeeded = true;
      headline += "（⚠️ 超出帳上現金約 NT$" + formatInt_(plan.extraCashNeededNtd) + "）";
    }
  }

  let currencyLine = "";
  const curKeys = plan.cashDeltaByCurrency ? Object.keys(plan.cashDeltaByCurrency) : [];
  if (curKeys.length > 1) {
    const poolParts = curKeys.map(k => {
      const d = plan.cashDeltaByCurrency[k];
      return k + " " + (d >= 0 ? "+" : "-") + "NT$" + formatInt_(Math.abs(d));
    });
    currencyLine = "分幣別：" + poolParts.join(" / ");
  }

  let deficitLine = "";
  const extraCurKeys = plan.extraCashByCurrency
    ? Object.keys(plan.extraCashByCurrency).filter(k => plan.extraCashByCurrency[k] > 1000)
    : [];
  if (extraCurKeys.length) {
    deficitLine = "⚠️ 單幣別現金缺口：" + extraCurKeys.map(k => k + " NT$" + formatInt_(plan.extraCashByCurrency[k])).join("、");
  }

  return {
    headline: headline,
    extraNeeded: extraNeeded,
    currencyLine: currencyLine,
    deficitLine: deficitLine
  };
}

function formatRebalancePlanLines_(plan, ruleObj) {
  if (!plan || !plan.ok || !plan.trades || !plan.trades.length) return [];
  const lines = [
    "",
    "📐 建議調倉股數（目標 β " + plan.targetBeta.toFixed(2) + "）"
  ];
  for (let i = 0; i < plan.trades.length; i++) {
    const t = plan.trades[i];
    const badge = t.action === "賣出" ? "🔴" : "🟢";
    lines.push(
      badge + " " + t.action + " " + t.symbol + " · " + formatInt_(t.shares) + " 股" +
      "（約 NT$" + formatInt_(t.amountNtd) + "｜" + t.currency + "）"
    );
  }
  const cashInfo = formatPlanCashSummary_(plan);
  lines.push("• 預估調倉後 Beta：" + plan.estimatedBeta.toFixed(3));
  lines.push("• 資金影響：" + cashInfo.headline);
  if (cashInfo.currencyLine) lines.push("  " + cashInfo.currencyLine);
  if (cashInfo.deficitLine) lines.push("  " + cashInfo.deficitLine);
  return lines;
}

function buildRebalanceAlertText_(params) {
  const triggered = params.triggered || [];
  const totalRules = params.totalRulesCount || triggered.length;
  const primary = params.primaryRule || triggered[0] || null;
  const dirLabel = primary && primary.direction ? ("建議" + primary.direction) : "觸發再平衡";
  const lines = [
    "⚠️ " + params.accountName + " 再平衡警報（" + dirLabel + "｜" + triggered.length + "/" + totalRules + " 項）",
    "持倉日：" + params.sheetDateStr + "｜市場日：" + params.marketDateStr,
    "目前 Beta：" + params.actualBeta.toFixed(3) + (primary && isFiniteNumber_(primary.target_beta) ? (" → 目標 " + primary.target_beta.toFixed(2)) : "")
  ];

  for (let i = 0; i < triggered.length; i++) {
    const r = triggered[i];
    const icon = r.direction === "加碼" ? "🟢" : "🔴";
    if (r.rule === "beta_drift") {
      lines.push(icon + " " + r.label + "：超出 " + r.lower + " ~ " + r.upper + " → 建議" + r.direction);
    } else {
      const capNote = r.capped ? "（已 cap 至 Lmax）" : "";
      lines.push(
        icon + " " + r.label +
        "\n  目標 " + r.target_beta.toFixed(2) + capNote +
        "（差 " + (r.diff >= 0 ? "+" : "") + r.diff.toFixed(2) + " ≥ δ " + r.deadband.toFixed(2) + "）" +
        "\n  配置：" + r.alloc_hint
      );
    }
  }

  if (params.plan && params.plan.ok && params.plan.trades && params.plan.trades.length) {
    const planLines = formatRebalancePlanLines_(params.plan, primary);
    for (let i = 0; i < planLines.length; i++) lines.push(planLines[i]);
  }

  if (params.vxnWarn) lines.push("", params.vxnWarn);
  if (params.stale) {
    const days = params.staleCalendarDays || STALE_CALENDAR_DAYS;
    lines.push("", "⏳ 注意：GitHub 市場數據已逾 " + days + " 日未更新，請確認 Actions 狀態。");
  }
  return lines.join("\n");
}

function buildRebalanceAlertFlex_(params) {
  const triggered = params.triggered || [];
  const totalRules = params.totalRulesCount || triggered.length;
  const primary = params.primaryRule || triggered[0] || null;

  const isBuy = primary && primary.direction === "加碼";
  const isSell = primary && primary.direction === "減碼";
  const themeBg = isSell ? "#B91C1C" : (isBuy ? "#047857" : "#B45309");
  const themeAccent = isSell ? "#DC2626" : (isBuy ? "#059669" : "#D97706");
  const themeSubText = isSell ? "#FECACA" : (isBuy ? "#A7F3D0" : "#FDE68A");
  const dirText = primary && primary.direction ? ("建議" + primary.direction) : "觸發再平衡";

  const hasTarget = primary && isFiniteNumber_(primary.target_beta);
  const targetDisplay = hasTarget
    ? primary.target_beta.toFixed(2)
    : (primary && isFiniteNumber_(primary.lower) && isFiniteNumber_(primary.upper)
      ? (primary.lower + "~" + primary.upper)
      : "—");
  const diffDisplay = (primary && isFiniteNumber_(primary.diff))
    ? ((primary.diff >= 0 ? "+" : "") + primary.diff.toFixed(2))
    : dirText;

  const altSummary = "⚠️ " + params.accountName + " 再平衡警報：目前 " + params.actualBeta.toFixed(3) +
    (hasTarget ? (" → 目標 " + primary.target_beta.toFixed(2)) : "") +
    "（" + dirText + "）";

  const bodyContents = [];

  // 1. Current Beta -> Target Beta Hero Strip
  bodyContents.push({
    type: "box",
    layout: "horizontal",
    backgroundColor: "#F8FAFC",
    cornerRadius: "10px",
    paddingAll: "12px",
    alignItems: "center",
    contents: [
      {
        type: "box",
        layout: "vertical",
        flex: 4,
        contents: [
          { type: "text", text: "目前 Beta", size: "xxs", color: "#64748B" },
          { type: "text", text: params.actualBeta.toFixed(3), size: "xl", weight: "bold", color: "#0F172A", margin: "xs" }
        ]
      },
      {
        type: "box",
        layout: "vertical",
        flex: 3,
        alignItems: "center",
        contents: [
          { type: "text", text: "→", size: "lg", color: "#94A3B8", align: "center" },
          { type: "text", text: diffDisplay, size: "xs", weight: "bold", color: themeAccent, align: "center" }
        ]
      },
      {
        type: "box",
        layout: "vertical",
        flex: 4,
        alignItems: "flex-end",
        contents: [
          { type: "text", text: hasTarget ? "目標 Beta" : "目標區間", size: "xxs", color: "#64748B", align: "end" },
          { type: "text", text: targetDisplay, size: hasTarget ? "xl" : "md", weight: "bold", color: themeAccent, align: "end", margin: "xs" }
        ]
      }
    ]
  });

  // 2. Triggered Rule Details
  const ruleItems = [];
  for (let i = 0; i < triggered.length; i++) {
    const r = triggered[i];
    const rColor = r.direction === "加碼" ? "#047857" : "#B91C1C";
    const detailLines = [];
    if (r.rule === "beta_drift") {
      detailLines.push({
        type: "text",
        text: "超出區間 " + r.lower + " ~ " + r.upper + " → 建議" + r.direction,
        size: "xs",
        color: "#475569",
        wrap: true,
        margin: "xs"
      });
    } else {
      const capNote = r.capped ? " · 已 cap 至 Lmax" : "";
      detailLines.push({
        type: "text",
        text: "目標 " + r.target_beta.toFixed(2) + "（差 " + (r.diff >= 0 ? "+" : "") + r.diff.toFixed(2) + " ≥ δ " + r.deadband.toFixed(2) + "）" + capNote,
        size: "xs",
        color: "#475569",
        wrap: true,
        margin: "xs"
      });
      if (r.alloc_hint) {
        detailLines.push({
          type: "text",
          text: "配置參考：" + r.alloc_hint,
          size: "xs",
          color: rColor,
          weight: "bold",
          wrap: true,
          margin: "xs"
        });
      }
    }
    ruleItems.push({
      type: "box",
      layout: "vertical",
      margin: i === 0 ? "none" : "sm",
      paddingAll: "10px",
      backgroundColor: "#FFFFFF",
      borderColor: "#E2E8F0",
      borderWidth: "1px",
      cornerRadius: "8px",
      contents: [
        { type: "text", text: String(r.label || r.rule), size: "xs", weight: "bold", color: "#1E293B", wrap: true }
      ].concat(detailLines)
    });
  }
  if (ruleItems.length) {
    bodyContents.push({
      type: "box",
      layout: "vertical",
      margin: "md",
      contents: ruleItems
    });
  }

  // 3. Suggested Trade Share Plan
  const plan = params.plan;
  if (plan && plan.ok && plan.trades && plan.trades.length) {
    bodyContents.push({ type: "separator", margin: "lg", color: "#E2E8F0" });
    bodyContents.push({
      type: "box",
      layout: "horizontal",
      margin: "md",
      alignItems: "center",
      contents: [
        { type: "text", text: "📐 建議調倉股數", size: "sm", weight: "bold", color: "#0F172A", flex: 6 },
        { type: "text", text: "目標 β " + plan.targetBeta.toFixed(2), size: "xs", color: "#64748B", align: "end", flex: 4 }
      ]
    });

    const tradeRows = [];
    for (let i = 0; i < plan.trades.length; i++) {
      const t = plan.trades[i];
      const isSellTrade = t.action === "賣出";
      const badgeBg = isSellTrade ? "#FEE2E2" : "#D1FAE5";
      const badgeFg = isSellTrade ? "#B91C1C" : "#047857";
      tradeRows.push({
        type: "box",
        layout: "horizontal",
        margin: i === 0 ? "sm" : "md",
        alignItems: "center",
        contents: [
          {
            type: "box",
            layout: "horizontal",
            flex: 5,
            spacing: "sm",
            alignItems: "center",
            contents: [
              {
                type: "box",
                layout: "vertical",
                flex: 0,
                backgroundColor: badgeBg,
                cornerRadius: "4px",
                paddingTop: "2px",
                paddingBottom: "2px",
                paddingStart: "6px",
                paddingEnd: "6px",
                contents: [
                  { type: "text", text: t.action, size: "xxs", weight: "bold", color: badgeFg }
                ]
              },
              {
                type: "box",
                layout: "vertical",
                flex: 1,
                contents: [
                  { type: "text", text: String(t.symbol), size: "sm", weight: "bold", color: "#0F172A" },
                  { type: "text", text: String(t.currency), size: "xxs", color: "#94A3B8" }
                ]
              }
            ]
          },
          {
            type: "box",
            layout: "vertical",
            flex: 5,
            alignItems: "flex-end",
            contents: [
              { type: "text", text: formatInt_(t.shares) + " 股", size: "sm", weight: "bold", color: "#0F172A", align: "end" },
              { type: "text", text: "約 NT$" + formatInt_(t.amountNtd), size: "xs", color: "#64748B", align: "end" }
            ]
          }
        ]
      });
    }
    bodyContents.push({
      type: "box",
      layout: "vertical",
      margin: "xs",
      contents: tradeRows
    });

    const cashInfo = formatPlanCashSummary_(plan);
    const summaryRows = [
      {
        type: "box",
        layout: "horizontal",
        contents: [
          { type: "text", text: "預估調倉後 Beta", size: "xs", color: "#475569", flex: 5 },
          { type: "text", text: plan.estimatedBeta.toFixed(3), size: "sm", weight: "bold", color: "#0F172A", align: "end", flex: 5 }
        ]
      },
      {
        type: "box",
        layout: "horizontal",
        margin: "xs",
        contents: [
          { type: "text", text: "資金影響", size: "xs", color: "#475569", flex: 3 },
          { type: "text", text: cashInfo.headline, size: "xs", color: cashInfo.extraNeeded ? "#B91C1C" : "#334155", align: "end", wrap: true, flex: 7 }
        ]
      }
    ];
    if (cashInfo.currencyLine) {
      summaryRows.push({
        type: "text",
        text: cashInfo.currencyLine,
        size: "xxs",
        color: "#64748B",
        wrap: true,
        margin: "xs"
      });
    }
    if (cashInfo.deficitLine) {
      summaryRows.push({
        type: "text",
        text: cashInfo.deficitLine,
        size: "xs",
        color: "#B91C1C",
        weight: "bold",
        wrap: true,
        margin: "xs"
      });
    }
    bodyContents.push({
      type: "box",
      layout: "vertical",
      margin: "md",
      backgroundColor: "#F1F5F9",
      cornerRadius: "8px",
      paddingAll: "10px",
      contents: summaryRows
    });
  }

  // 4. Optional Warnings (VXN Lag / Stale)
  const warnTexts = [];
  if (params.vxnWarn) warnTexts.push(params.vxnWarn);
  if (params.stale) {
    const days = params.staleCalendarDays || STALE_CALENDAR_DAYS;
    warnTexts.push("⏳ GitHub 市場數據已逾 " + days + " 日未更新，請確認 Actions 狀態。");
  }
  if (warnTexts.length) {
    bodyContents.push({
      type: "box",
      layout: "vertical",
      margin: "md",
      backgroundColor: "#FEF3C7",
      cornerRadius: "8px",
      paddingAll: "10px",
      spacing: "xs",
      contents: warnTexts.map(w => ({
        type: "text",
        text: w,
        size: "xs",
        color: "#92400E",
        wrap: true
      }))
    });
  }

  return {
    type: "flex",
    altText: truncateAltText_(altSummary, 400),
    contents: {
      type: "bubble",
      size: "mega",
      header: {
        type: "box",
        layout: "vertical",
        backgroundColor: themeBg,
        paddingAll: "16px",
        contents: [
          {
            type: "box",
            layout: "horizontal",
            contents: [
              { type: "text", text: "⚠️ 再平衡警報", size: "xs", weight: "bold", color: themeSubText, flex: 6 },
              { type: "text", text: triggered.length + "/" + totalRules + " 項觸發", size: "xs", color: themeSubText, align: "end", flex: 4 }
            ]
          },
          {
            type: "text",
            text: params.accountName + " · " + dirText,
            size: "lg",
            weight: "bold",
            color: "#FFFFFF",
            margin: "xs",
            wrap: true
          },
          {
            type: "text",
            text: "持倉 " + params.sheetDateStr + "  ·  市場 " + params.marketDateStr,
            size: "xxs",
            color: themeSubText,
            margin: "xs"
          }
        ]
      },
      body: {
        type: "box",
        layout: "vertical",
        paddingAll: "16px",
        contents: bodyContents
      }
    }
  };
}

const OVERVIEW_OTHER_TARGETS = Object.freeze([
  { key: "rate_kelly_dual", label: "Rate-Kelly (Dual-HV)" },
  { key: "mm_kf",           label: "Moreira-Muir (KF)" },
  { key: "rate_lo_065",     label: "Rate-Lo (SR=0.65)" },
  { key: "lo_20_12",        label: "Lo Dual (20%/1.2×)" }
]);

const HEALTH_STATUS_META = Object.freeze({
  GREEN:  { icon: "🟢", label: "GREEN",  zh: "健康",     bg: "#ECFDF5", text: "#065F46", headerBg: "#065F46" },
  YELLOW: { icon: "🟡", label: "YELLOW", zh: "觀察",     bg: "#FEF3C7", text: "#92400E", headerBg: "#B45309" },
  RED:    { icon: "🔴", label: "RED",    zh: "啟動審查", bg: "#FEE2E2", text: "#991B1B", headerBg: "#991B1B" }
});

const HEALTH_TRIGGER_LABELS = Object.freeze({
  P1_QLIKE_DEGRADE:     "P1 波動預測退化 (5Y KF QLIKE > Full + 0.08)",
  P2_VOL_REGIME_INVERT: "P2 高波動優勢反轉 (Vol-Regime ΔSharpe < 0)",
  P3_SAME_BETA_LAG:     "P3 同β歸因落後 (ΔSharpe < -0.05 且 ΔMDD < -3pp)"
});

function parseStrategyHealthJson_(rawText) {
  if (!rawText || typeof rawText !== "string") return null;
  try {
    const obj = JSON.parse(rawText);
    if (!obj || typeof obj !== "object") return null;
    const status = String(obj.status || "").trim().toUpperCase();
    const asOfDate = String(obj.as_of_date || "").trim();
    if (!HEALTH_STATUS_META[status] || !/^\d{4}-\d{2}-\d{2}$/.test(asOfDate)) return null;
    return {
      schema_version: Number(obj.schema_version) || 1,
      run_date_utc: String(obj.run_date_utc || ""),
      as_of_date: asOfDate,
      status: status,
      prev_status: String(obj.prev_status || "NONE").trim().toUpperCase(),
      status_changed: Boolean(obj.status_changed),
      triggers_5y: Array.isArray(obj.triggers_5y) ? obj.triggers_5y.map(String).filter(Boolean) : [],
      rolling_5y: (obj.rolling_5y && typeof obj.rolling_5y === "object") ? obj.rolling_5y : {},
      rolling_10y: (obj.rolling_10y && typeof obj.rolling_10y === "object") ? obj.rolling_10y : {}
    };
  } catch (e) {
    return null;
  }
}

function fetchStrategyHealth_() {
  try {
    const res = UrlFetchApp.fetch(STRATEGY_HEALTH_JSON_URL, { muteHttpExceptions: true });
    if (res.getResponseCode() !== 200) {
      Logger.log("Warn: strategy health JSON HTTP " + res.getResponseCode() + "; skipping.");
      return null;
    }
    const parsed = parseStrategyHealthJson_(res.getContentText());
    if (!parsed) {
      Logger.log("Warn: strategy health JSON malformed; skipping.");
    }
    return parsed;
  } catch (e) {
    Logger.log("Warn: strategy health fetch failed: " + e.toString());
    return null;
  }
}

function getHealthStatusMeta_(status) {
  const key = String(status || "").trim().toUpperCase();
  return HEALTH_STATUS_META[key] || HEALTH_STATUS_META.GREEN;
}

function formatHealthSummaryLine_(health) {
  if (!health || !health.status || !health.as_of_date) return "";
  const meta = getHealthStatusMeta_(health.status);
  const trigCount = Array.isArray(health.triggers_5y) ? health.triggers_5y.length : 0;
  const suffix = trigCount > 0 ? (" · " + trigCount + "項觸發") : "";
  return "🩺 策略健康度：" + meta.icon + " " + meta.label + "（" + health.as_of_date + suffix + "）";
}

function computeStrategyHealthNotifyKey_(health) {
  if (!health || !health.as_of_date || !health.status) return "";
  const status = String(health.status).trim().toUpperCase();
  if (!HEALTH_STATUS_META[status]) return "";
  const trigs = Array.isArray(health.triggers_5y)
    ? health.triggers_5y.map(String).filter(Boolean).sort().join(",")
    : "";
  return health.as_of_date + "|" + status + (trigs ? ("|" + trigs) : "");
}

function shouldNotifyStrategyHealth_(health, lastNotifiedKey) {
  const key = computeStrategyHealthNotifyKey_(health);
  if (!key) return { notify: false, key: "", reason: "invalid_health" };
  const prev = String(lastNotifiedKey || "").trim();
  if (prev === key) {
    return { notify: false, key: key, reason: "already_notified" };
  }
  return { notify: true, key: key, reason: prev ? "updated_or_changed" : "initial_report" };
}

const VOL_SEVERITY_LEVELS = Object.freeze([
  Object.freeze({ key: "low",      label: "低波", maxPct: 20,       bar: "#2563EB", mute: "#BFDBFE", bg: "#DBEAFE", text: "#1D4ED8" }),
  Object.freeze({ key: "normal",   label: "常態", maxPct: 30,       bar: "#16A34A", mute: "#BBF7D0", bg: "#DCFCE7", text: "#15803D" }),
  Object.freeze({ key: "elevated", label: "偏高", maxPct: 40,       bar: "#EA580C", mute: "#FED7AA", bg: "#FFEDD5", text: "#C2410C" }),
  Object.freeze({ key: "high",     label: "高波", maxPct: 55,       bar: "#DC2626", mute: "#FECACA", bg: "#FEE2E2", text: "#B91C1C" }),
  Object.freeze({ key: "extreme",  label: "極端", maxPct: Infinity, bar: "#991B1B", mute: "#FCA5A5", bg: "#FECACA", text: "#7F1D1D" })
]);

function classifyVolSeverity_(sigma) {
  if (typeof sigma !== "number" || !isFinite(sigma) || sigma < 0) return null;
  const pct = sigma * 100;
  for (let i = 0; i < VOL_SEVERITY_LEVELS.length; i++) {
    if (pct < VOL_SEVERITY_LEVELS[i].maxPct) {
      return Object.assign({ index: i, pct: pct }, VOL_SEVERITY_LEVELS[i]);
    }
  }
  const last = VOL_SEVERITY_LEVELS[VOL_SEVERITY_LEVELS.length - 1];
  return Object.assign({ index: VOL_SEVERITY_LEVELS.length - 1, pct: pct }, last);
}

function buildVolPillBadge_(sev) {
  if (!sev) return null;
  return {
    type: "box",
    layout: "vertical",
    flex: 0,
    backgroundColor: sev.bg,
    cornerRadius: "4px",
    paddingTop: "1px",
    paddingBottom: "1px",
    paddingStart: "5px",
    paddingEnd: "5px",
    contents: [
      { type: "text", text: sev.label, size: "xxs", weight: "bold", color: sev.text }
    ]
  };
}

function buildVolSeverityStrip_(sigma, titleLabel) {
  const sev = classifyVolSeverity_(sigma);
  if (!sev) return null;
  const labelPrefix = titleLabel || "σ_KF";
  const barRow = VOL_SEVERITY_LEVELS.map((lvl, idx) => {
    const isActive = idx === sev.index;
    return {
      type: "box",
      layout: "vertical",
      flex: 1,
      alignItems: "center",
      contents: [
        {
          type: "box",
          layout: "vertical",
          height: isActive ? "12px" : "8px",
          width: "100%",
          backgroundColor: isActive ? lvl.bar : lvl.mute,
          cornerRadius: "4px",
          contents: [
            { type: "text", text: " ", size: "xxs", color: isActive ? lvl.bar : lvl.mute }
          ]
        },
        {
          type: "text",
          text: isActive ? ("▲ " + lvl.label) : lvl.label,
          size: "xxs",
          weight: isActive ? "bold" : "regular",
          color: isActive ? lvl.text : "#94A3B8",
          align: "center",
          margin: "xs"
        }
      ]
    };
  });

  return {
    type: "box",
    layout: "vertical",
    margin: "sm",
    paddingAll: "10px",
    backgroundColor: "#FFFFFF",
    borderColor: "#E2E8F0",
    borderWidth: "1px",
    cornerRadius: "8px",
    contents: [
      {
        type: "box",
        layout: "horizontal",
        alignItems: "center",
        contents: [
          { type: "text", text: "波動嚴重度（" + labelPrefix + "）", size: "xxs", color: "#64748B", flex: 6 },
          {
            type: "box",
            layout: "horizontal",
            flex: 4,
            justifyContent: "flex-end",
            alignItems: "center",
            spacing: "xs",
            contents: [
              buildVolPillBadge_(sev),
              { type: "text", text: sev.pct.toFixed(1) + "%", size: "xxs", weight: "bold", color: sev.text, align: "end" }
            ]
          }
        ]
      },
      {
        type: "box",
        layout: "horizontal",
        margin: "sm",
        spacing: "xs",
        alignItems: "center",
        contents: barRow
      }
    ]
  };
}

function buildDailyOverviewText_(params) {
  const medals = ["🥇", "🥈", "🥉", "🔹"];
  const betas = params.betas || [];
  const lines = ["🗓 持倉日期：" + params.shortDate + "（" + params.weekdayShort + "）"];
  for (let i = 0; i < betas.length; i++) {
    const icon = medals[Math.min(i, medals.length - 1)];
    lines.push(icon + " " + betas[i].account + "：" + betas[i].beta.toFixed(3));
  }
  const marketCtx = params.marketCtx;
  if (marketCtx && marketCtx.signal) {
    const s = marketCtx.signal;
    const kfSev = classifyVolSeverity_(s.sigma_kf_sb);
    const vxnSev = (isFinite(s.vxn) && s.vxn > 0) ? classifyVolSeverity_(s.vxn) : null;
    const vxnPart = (isFinite(s.vxn) && s.vxn > 0)
      ? ("｜VXN " + (s.vxn * 100).toFixed(1) + "%" + (vxnSev ? " [" + vxnSev.label + "]" : "") + (s.vxn_date && s.vxn_date !== s.date ? "(" + s.vxn_date + ")" : ""))
      : "";
    lines.push("");
    lines.push("📡 市場日：" + s.date);
    if (kfSev) {
      lines.push("• 波動等級：" + kfSev.label + "（σ_KF " + kfSev.pct.toFixed(1) + "%）");
    }
    lines.push("• σ_KF " + (s.sigma_kf_sb * 100).toFixed(1) + "%" + vxnPart);
    lines.push("• Dual " + (s.sigma_dual * 100).toFixed(1) + "%｜^IRX " + (s.rf_ann * 100).toFixed(2) + "%");
    const targets = marketCtx.targets || {};
    if (isFinite(targets.rate_kelly_kf)) {
      lines.push("🎯 Top1 目標：" + targets.rate_kelly_kf.toFixed(2) + "×（" + formatBetaAlloc_(targets.rate_kelly_kf) + "）");
    }
    for (let i = 0; i < OVERVIEW_OTHER_TARGETS.length; i++) {
      const item = OVERVIEW_OTHER_TARGETS[i];
      const val = targets[item.key];
      if (typeof val === "number" && isFinite(val)) {
        lines.push("• " + item.label + "：" + val.toFixed(2) + "×");
      }
    }
    if (params.vxnWarn) lines.push(params.vxnWarn);
    if (marketCtx.stale) {
      const days = params.staleCalendarDays || STALE_CALENDAR_DAYS;
      lines.push("⚠️ 市場數據逾 " + days + " 日未更新！");
    }
  }
  const healthLine = formatHealthSummaryLine_(params.strategyHealth);
  if (healthLine) {
    lines.push("");
    lines.push(healthLine);
  }
  return lines.join("\n");
}

function buildDailyOverviewFlex_(params) {
  const medals = ["🥇", "🥈", "🥉", "🔹"];
  const betas = params.betas || [];
  const marketCtx = params.marketCtx;

  const altParts = betas.map(b => b.account + " " + b.beta.toFixed(3));
  let altSummary = "📊 每日配置（" + params.shortDate + "）：" + altParts.join(" / ");
  if (marketCtx && marketCtx.targets && isFinite(marketCtx.targets.rate_kelly_kf)) {
    altSummary += "｜Top1 " + marketCtx.targets.rate_kelly_kf.toFixed(2) + "×";
  }

  const bodyContents = [];

  // 1. Account Beta Rows
  const acctRows = betas.map((b, i) => ({
    type: "box",
    layout: "horizontal",
    margin: i === 0 ? "none" : "sm",
    alignItems: "center",
    contents: [
      {
        type: "text",
        text: medals[Math.min(i, medals.length - 1)] + " " + b.account,
        size: "sm",
        weight: "bold",
        color: "#334155",
        flex: 6
      },
      {
        type: "text",
        text: b.beta.toFixed(3),
        size: "md",
        weight: "bold",
        color: "#0F172A",
        align: "end",
        flex: 4
      }
    ]
  }));
  if (acctRows.length) {
    bodyContents.push({
      type: "box",
      layout: "vertical",
      contents: acctRows
    });
  }

  // 2. Market Metrics & Top1 Target
  if (marketCtx && marketCtx.signal) {
    const s = marketCtx.signal;
    const hasVxn = isFinite(s.vxn) && s.vxn > 0;
    const vxnVal = hasVxn ? ((s.vxn * 100).toFixed(1) + "%") : "—";
    const vxnLabel = (hasVxn && s.vxn_date && s.vxn_date !== s.date) ? ("VXN (" + s.vxn_date + ")") : "VXN";

    bodyContents.push({ type: "separator", margin: "lg", color: "#E2E8F0" });
    bodyContents.push({
      type: "box",
      layout: "horizontal",
      margin: "md",
      alignItems: "center",
      contents: [
        { type: "text", text: "📡 市場指標", size: "xs", weight: "bold", color: "#475569", flex: 5 },
        { type: "text", text: "市場日 " + s.date, size: "xs", color: "#64748B", align: "end", flex: 5 }
      ]
    });

    const kfSev = classifyVolSeverity_(s.sigma_kf_sb);
    const vxnSev = hasVxn ? classifyVolSeverity_(s.vxn) : null;
    const dualSev = classifyVolSeverity_(s.sigma_dual);

    const volStrip = buildVolSeverityStrip_(s.sigma_kf_sb, "σ_KF");
    if (volStrip) bodyContents.push(volStrip);

    const metricCell_ = (label, val, sev) => {
      const valueRowContents = [
        { type: "text", text: val, size: "sm", weight: "bold", color: "#0F172A", flex: 0 }
      ];
      const badge = buildVolPillBadge_(sev);
      if (badge) valueRowContents.push(badge);
      return {
        type: "box",
        layout: "vertical",
        flex: 1,
        contents: [
          { type: "text", text: label, size: "xxs", color: "#64748B" },
          {
            type: "box",
            layout: "horizontal",
            margin: "xs",
            spacing: "xs",
            alignItems: "center",
            contents: valueRowContents
          }
        ]
      };
    };

    bodyContents.push({
      type: "box",
      layout: "vertical",
      margin: "sm",
      backgroundColor: "#F8FAFC",
      cornerRadius: "8px",
      paddingAll: "10px",
      spacing: "sm",
      contents: [
        {
          type: "box",
          layout: "horizontal",
          contents: [
            metricCell_("σ_KF", (s.sigma_kf_sb * 100).toFixed(1) + "%", kfSev),
            metricCell_(vxnLabel, vxnVal, vxnSev)
          ]
        },
        {
          type: "box",
          layout: "horizontal",
          contents: [
            metricCell_("Dual-HV", (s.sigma_dual * 100).toFixed(1) + "%", dualSev),
            metricCell_("^IRX 無風險利率", (s.rf_ann * 100).toFixed(2) + "%", null)
          ]
        }
      ]
    });

    const targets = marketCtx.targets || {};
    const targetBoxContents = [];
    if (typeof targets.rate_kelly_kf === "number" && isFinite(targets.rate_kelly_kf)) {
      const tgtBeta = targets.rate_kelly_kf;
      targetBoxContents.push(
        { type: "text", text: "🎯 Top1 Rate-Kelly KF 目標", size: "xs", weight: "bold", color: "#1D4ED8" },
        {
          type: "box",
          layout: "horizontal",
          margin: "xs",
          alignItems: "center",
          contents: [
            { type: "text", text: tgtBeta.toFixed(2) + "×", size: "xl", weight: "bold", color: "#1E3A8A", flex: 4 },
            { type: "text", text: formatBetaAlloc_(tgtBeta), size: "xs", color: "#2563EB", align: "end", wrap: true, flex: 6 }
          ]
        }
      );
    }

    const otherTargetRows = [];
    for (let i = 0; i < OVERVIEW_OTHER_TARGETS.length; i++) {
      const item = OVERVIEW_OTHER_TARGETS[i];
      const val = targets[item.key];
      if (typeof val !== "number" || !isFinite(val)) continue;
      otherTargetRows.push({
        type: "box",
        layout: "horizontal",
        alignItems: "center",
        contents: [
          { type: "text", text: item.label, size: "xs", color: "#334155", flex: 7 },
          { type: "text", text: val.toFixed(2) + "×", size: "xs", weight: "bold", color: "#1E3A8A", align: "end", flex: 3 }
        ]
      });
    }
    if (otherTargetRows.length) {
      if (targetBoxContents.length) {
        targetBoxContents.push({ type: "separator", margin: "sm", color: "#BFDBFE" });
      } else {
        targetBoxContents.push({ type: "text", text: "🎯 各策略目標 Beta", size: "xs", weight: "bold", color: "#1D4ED8" });
      }
      targetBoxContents.push({
        type: "box",
        layout: "vertical",
        margin: "sm",
        spacing: "xs",
        contents: otherTargetRows
      });
    }

    if (targetBoxContents.length) {
      bodyContents.push({
        type: "box",
        layout: "vertical",
        margin: "md",
        backgroundColor: "#EFF6FF",
        cornerRadius: "8px",
        paddingAll: "12px",
        contents: targetBoxContents
      });
    }

    const warnTexts = [];
    if (params.vxnWarn) warnTexts.push(params.vxnWarn);
    if (marketCtx.stale) {
      const days = params.staleCalendarDays || STALE_CALENDAR_DAYS;
      warnTexts.push("⚠️ 市場數據已逾 " + days + " 日未更新！");
    }
    if (warnTexts.length) {
      bodyContents.push({
        type: "box",
        layout: "vertical",
        margin: "md",
        backgroundColor: "#FEF3C7",
        cornerRadius: "8px",
        paddingAll: "10px",
        spacing: "xs",
        contents: warnTexts.map(w => ({
          type: "text",
          text: w,
          size: "xs",
          color: "#92400E",
          wrap: true
        }))
      });
    }
  }

  if (params.strategyHealth && params.strategyHealth.status && params.strategyHealth.as_of_date) {
    const h = params.strategyHealth;
    const hMeta = getHealthStatusMeta_(h.status);
    const trigCount = Array.isArray(h.triggers_5y) ? h.triggers_5y.length : 0;
    const suffix = trigCount > 0 ? (" · " + trigCount + "項觸發") : "";
    bodyContents.push({
      type: "box",
      layout: "horizontal",
      margin: "md",
      backgroundColor: hMeta.bg,
      cornerRadius: "8px",
      paddingAll: "10px",
      alignItems: "center",
      contents: [
        { type: "text", text: "🩺 策略健康度", size: "xs", weight: "bold", color: hMeta.text, flex: 4 },
        {
          type: "text",
          text: hMeta.icon + " " + hMeta.label + " (" + h.as_of_date + suffix + ")",
          size: "xs",
          weight: "bold",
          color: hMeta.text,
          align: "end",
          flex: 6
        }
      ]
    });
  }

  if (!bodyContents.length) {
    bodyContents.push({
      type: "text",
      text: "目前無可顯示的持倉或市場資料。",
      size: "xs",
      color: "#64748B",
      wrap: true
    });
  }

  return {
    type: "flex",
    altText: truncateAltText_(altSummary, 400),
    contents: {
      type: "bubble",
      size: "mega",
      header: {
        type: "box",
        layout: "vertical",
        backgroundColor: "#1E293B",
        paddingAll: "16px",
        contents: [
          { type: "text", text: "DAILY PORTFOLIO BETA", size: "xxs", weight: "bold", color: "#94A3B8" },
          { type: "text", text: "每日資產配置總覽", size: "lg", weight: "bold", color: "#FFFFFF", margin: "xs" },
          { type: "text", text: "🗓 持倉日 " + params.shortDate + "（" + params.weekdayShort + "）", size: "xs", color: "#CBD5E1", margin: "xs" }
        ]
      },
      body: {
        type: "box",
        layout: "vertical",
        paddingAll: "16px",
        contents: bodyContents
      }
    }
  };
}

function fmtSigned_(val, digits, suffix) {
  if (typeof val !== "number" || !isFinite(val)) return "—";
  return (val >= 0 ? "+" : "") + val.toFixed(digits) + (suffix || "");
}

function fmtNum_(val, digits, suffix) {
  if (typeof val !== "number" || !isFinite(val)) return "—";
  return val.toFixed(digits) + (suffix || "");
}

function getHealthGovernanceNote_(status) {
  const s = String(status || "").trim().toUpperCase();
  if (s === "RED") {
    return "⚠️ 已連續 2 季觸發 ≥2 項，請啟動 Phase 1–4 審查並評估退守 μ-free S3a Lo 20%/1.2×（系統絕不自動改動參數）。";
  }
  if (s === "YELLOW") {
    return "👀 觀察狀態：請持續追蹤下一季檢核結果（系統絕不自動改動參數）。";
  }
  return "✅ 三支柱均在健康門檻內，維持現行策略運作。";
}

function buildStrategyHealthText_(health) {
  const meta = getHealthStatusMeta_(health.status);
  const w5 = health.rolling_5y || {};
  const triggers = Array.isArray(health.triggers_5y) ? health.triggers_5y : [];
  const lines = [
    "🩺 季度策略健康度診斷（NDX）",
    "狀態：" + meta.icon + " " + meta.label + "（" + meta.zh + "）｜基準日：" + health.as_of_date
  ];
  if (health.prev_status && health.prev_status !== "NONE" && health.status_changed) {
    lines.push("狀態變動：" + health.prev_status + " → " + health.status);
  }
  if (triggers.length > 0) {
    lines.push("");
    lines.push("🚨 5Y 觸發項目：");
    for (let i = 0; i < triggers.length; i++) {
      lines.push("• " + (HEALTH_TRIGGER_LABELS[triggers[i]] || triggers[i]));
    }
  } else {
    lines.push("觸發項目：無");
  }
  lines.push("");
  lines.push("📊 Rolling 5Y 三支柱診斷：");
  lines.push("• P1 KF QLIKE：" + fmtNum_(w5.kf_qlike, 4) + "（全樣本 " + fmtNum_(w5.kf_qlike_full, 4) + "）");
  lines.push("• P2 Vol-Regime ΔSharpe：" + fmtSigned_(w5.vol_regime_dsharpe, 3) + "（低 " + fmtNum_(w5.vol_low_sharpe, 2) + " vs 高 " + fmtNum_(w5.vol_high_sharpe, 2) + "）");
  lines.push("• P3 S2b vs 同β靜態：ΔSharpe " + fmtSigned_(w5.s2b_vs_static_dsharpe_5bp, 3) + "（20bp " + fmtSigned_(w5.s2b_vs_static_dsharpe_20bp, 3) + "）｜ΔMDD " + fmtSigned_(w5.s2b_vs_static_dmdd_pp, 1, "pp"));
  lines.push("• 波動率叢聚參考：ACF|r|5 " + fmtNum_(w5.acf_abs_r_lag5, 2) + "｜HV10→RV10 R² " + fmtNum_(w5.hv10_rv10_r2_nonov, 2) + "（SD " + fmtNum_(w5.hv10_sd_pp, 1, "pp") + "）");
  lines.push("");
  lines.push(getHealthGovernanceNote_(health.status));
  return lines.join("\n");
}

function buildStrategyHealthFlex_(health) {
  const meta = getHealthStatusMeta_(health.status);
  const w5 = health.rolling_5y || {};
  const triggers = Array.isArray(health.triggers_5y) ? health.triggers_5y : [];
  const altText = "🩺 策略健康度 " + meta.icon + " " + meta.label + "（" + health.as_of_date + "）" +
    (triggers.length ? ("｜" + triggers.length + "項觸發") : "｜健康");

  const bodyContents = [];

  if (triggers.length > 0) {
    bodyContents.push({
      type: "box",
      layout: "vertical",
      backgroundColor: meta.bg,
      cornerRadius: "8px",
      paddingAll: "10px",
      spacing: "xs",
      contents: [
        { type: "text", text: "🚨 5Y 觸發項目（" + triggers.length + " 項）", size: "xs", weight: "bold", color: meta.text }
      ].concat(triggers.map(t => ({
        type: "text",
        text: "• " + (HEALTH_TRIGGER_LABELS[t] || t),
        size: "xs",
        color: meta.text,
        wrap: true
      })))
    });
  }

  const metricRow_ = (label, val) => ({
    type: "box",
    layout: "horizontal",
    alignItems: "center",
    contents: [
      { type: "text", text: label, size: "xs", color: "#475569", flex: 5 },
      { type: "text", text: val, size: "xs", weight: "bold", color: "#0F172A", align: "end", flex: 5, wrap: true }
    ]
  });

  bodyContents.push({
    type: "box",
    layout: "vertical",
    margin: triggers.length > 0 ? "md" : "none",
    backgroundColor: "#F8FAFC",
    cornerRadius: "8px",
    paddingAll: "12px",
    spacing: "sm",
    contents: [
      { type: "text", text: "📊 Rolling 5Y 三支柱診斷", size: "xs", weight: "bold", color: "#1E293B" },
      { type: "separator", color: "#E2E8F0" },
      metricRow_("P1 KF QLIKE (5Y/全)", fmtNum_(w5.kf_qlike, 4) + " / " + fmtNum_(w5.kf_qlike_full, 4)),
      metricRow_("P2 Vol-Regime ΔSh", fmtSigned_(w5.vol_regime_dsharpe, 3) + " (" + fmtNum_(w5.vol_low_sharpe, 2) + "/" + fmtNum_(w5.vol_high_sharpe, 2) + ")"),
      metricRow_("P3 S2b vs 同β ΔSh", fmtSigned_(w5.s2b_vs_static_dsharpe_5bp, 3) + " (20bp " + fmtSigned_(w5.s2b_vs_static_dsharpe_20bp, 3) + ")"),
      metricRow_("P3 S2b vs 同β ΔMDD", fmtSigned_(w5.s2b_vs_static_dmdd_pp, 1, "pp") + " (" + fmtNum_(w5.s2b_mdd_pct, 1, "%") + ")"),
      { type: "separator", color: "#E2E8F0" },
      metricRow_("叢聚參考 ACF|r|5 / R²", fmtNum_(w5.acf_abs_r_lag5, 2) + " / " + fmtNum_(w5.hv10_rv10_r2_nonov, 2) + " (SD " + fmtNum_(w5.hv10_sd_pp, 1, "pp") + ")")
    ]
  });

  bodyContents.push({
    type: "box",
    layout: "vertical",
    margin: "md",
    backgroundColor: meta.bg,
    cornerRadius: "8px",
    paddingAll: "10px",
    contents: [
      { type: "text", text: getHealthGovernanceNote_(health.status), size: "xs", color: meta.text, wrap: true }
    ]
  });

  const subHeader = "狀態：" + meta.icon + " " + meta.label + "（" + meta.zh + "）｜基準日 " + health.as_of_date;
  return {
    type: "flex",
    altText: truncateAltText_(altText, 400),
    contents: {
      type: "bubble",
      size: "mega",
      header: {
        type: "box",
        layout: "vertical",
        backgroundColor: meta.headerBg,
        paddingAll: "16px",
        contents: [
          { type: "text", text: "QUARTERLY STRATEGY HEALTH", size: "xxs", weight: "bold", color: "#E2E8F0" },
          { type: "text", text: "季度策略健康度診斷", size: "lg", weight: "bold", color: "#FFFFFF", margin: "xs" },
          { type: "text", text: subHeader, size: "xs", color: "#F8FAFC", margin: "xs" }
        ]
      },
      body: {
        type: "box",
        layout: "vertical",
        paddingAll: "16px",
        contents: bodyContents
      }
    }
  };
}

function checkAndNotifyStrategyHealth_(health, primaryLineId) {
  if (!health || !primaryLineId) {
    return { notified: false, reason: "missing_input" };
  }
  const props = PropertiesService.getScriptProperties();
  const lastKey = props.getProperty("LastHealthNotifiedKey") || "";
  const decision = shouldNotifyStrategyHealth_(health, lastKey);
  if (!decision.notify) {
    return { notified: false, reason: decision.reason, key: decision.key };
  }
  const text = buildStrategyHealthText_(health);
  const flex = buildStrategyHealthFlex_(health);
  const res = sendLineMessage(primaryLineId, flex, text);
  if (res && res.success) {
    props.setProperty("LastHealthNotifiedKey", decision.key);
    Logger.log("Info: Strategy health LINE notification sent (" + decision.key + ").");
    return { notified: true, reason: decision.reason, key: decision.key };
  }
  Logger.log("Warn: Strategy health LINE notification failed; will retry on next run.");
  return { notified: false, reason: "send_failed", key: decision.key };
}

// ╔══════════════════════════════════════════════════════════════════════╗
//   MULTI-RULE BETA CHECK & NOTIFICATIONS (LINE + Email)
// ╚══════════════════════════════════════════════════════════════════════╝
/**
 * Read a named cell cleanly on either original sheet-scoped Named Ranges (`CurrentBeta`)
 * or GAS-translated prefixed Named Ranges (`<Account>_CurrentBeta`).
 */
function readTabNamedValue_(ss, sh, tabName, baseName) {
  if (!sh) return null;
  try {
    const prefixed = ss.getRangeByName(tabName + "_" + baseName);
    if (prefixed && prefixed.getSheet().getName() === tabName) {
      return prefixed.getValue();
    }
  } catch (_) {}
  try {
    return sh.getRange(baseName).getValue();
  } catch (_) {}
  return null;
}

/**
 * Pure scanner over a 2D sheet values grid (rows 1..N, cols A..R) to pinpoint
 * which FX cell (B3) or holding row (E: price, I: NTD value, Q: exposure) caused #N/A.
 */
function findNaSourcesFromValues_(values) {
  const rootHits = [];
  const downstreamHits = [];
  if (!values || !values.length) return rootHits;

  const isErrStr_ = (v) => {
    const s = String(v === null || v === undefined ? "" : v).trim();
    return /^#(N\/A|ERROR!|VALUE!|REF!|NAME\?|DIV\/0!|NUM!|NULL!)$/i.test(s) || /^Loading\.\.\.$/i.test(s);
  };

  if (values.length >= 3 && values[2].length >= 2 && isErrStr_(values[2][1])) {
    rootHits.push("B3 匯率 (" + String(values[2][1]).trim() + ")");
  }

  for (let r = 5; r < values.length; r++) {
    const row = values[r];
    if (!row || !row.length) continue;
    const code = String(row[0] || "").trim();
    if (!code) continue; // skip summary/blank rows (totRow, betaRow, etc.)

    const pxVal = row.length > 4 ? row[4] : "";
    const ntdVal = row.length > 8 ? row[8] : "";
    const expVal = row.length > 16 ? row[16] : "";
    const rowNum = r + 1;

    if (isErrStr_(pxVal)) {
      rootHits.push(code + " (第" + rowNum + "列 E欄=" + String(pxVal).trim() + ")");
    } else if (isErrStr_(ntdVal)) {
      downstreamHits.push(code + " (第" + rowNum + "列 I欄=" + String(ntdVal).trim() + ")");
    } else if (isErrStr_(expVal)) {
      downstreamHits.push(code + " (第" + rowNum + "列 Q欄=" + String(expVal).trim() + ")");
    }
  }
  return rootHits.length ? rootHits : downstreamHits;
}

function diagnoseSheetNaSources_(sh) {
  if (!sh) return [];
  try {
    const nRows = Math.min(sh.getLastRow(), 150);
    const nCols = Math.min(18, sh.getLastColumn());
    if (nRows < 3 || nCols < 5) return [];
    const vals = sh.getRange(1, 1, nRows, nCols).getValues();
    return findNaSourcesFromValues_(vals);
  } catch (e) {
    Logger.log("Warn: diagnoseSheetNaSources_ failed: " + e);
    return [];
  }
}

/**
 * Deterministic short hash for config_error deduplication (B1).
 */
function computeConfigErrorHash_(errors) {
  const canonical = (errors || [])
    .map(e => String(e.token || "") + ":" + String(e.reason || ""))
    .sort()
    .join("|");
  let h = 2166136261;
  for (let i = 0; i < canonical.length; i++) {
    h ^= canonical.charCodeAt(i);
    h = Math.imul(h, 16777619) >>> 0;
  }
  return h.toString(16);
}

/**
 * Dedupe config_error alerts per account per date+error_hash (B1).
 */
function shouldSendConfigErrorAlert_(stateMap, accountName, errHash, dateStr) {
  const map = stateMap || {};
  const hashKey = "config_error_hash_" + accountName;
  const dateKey = "config_error_date_" + accountName;
  return !(String(map[hashKey] || "") === String(errHash) && String(map[dateKey] || "") === String(dateStr));
}

/**
 * Pure structured status classifier for an account evaluation (N3).
 */
function classifyAccountEvalStatus_(cfg, actualBeta, evalRes) {
  const acct = cfg && cfg.account ? cfg.account : "";
  if (!cfg || !cfg.enabled) {
    return { account: acct, status: "disabled", triggered_rules: [] };
  }
  if (!isFiniteNumber_(actualBeta)) {
    return { account: acct, status: "beta_unavailable", triggered_rules: [] };
  }
  if (!evalRes) {
    return { account: acct, status: "beta_unavailable", triggered_rules: [] };
  }
  if (evalRes.hasConfigError) {
    return { account: acct, status: "config_error", triggered_rules: [] };
  }
  if (!evalRes.anyTriggered) {
    return { account: acct, status: "within_band", triggered_rules: [] };
  }
  const triggeredNames = (evalRes.rules || []).filter(r => r.triggered).map(r => r.rule);
  return { account: acct, status: "alert_sent", triggered_rules: triggeredNames };
}

/**
 * Assemble doGet(action=notify) response with ok consistent with results status (N3).
 */
function buildNotifyResponse_(dateStr, account, results) {
  const list = Array.isArray(results) ? results : [];
  const hasErr = list.some(r => r.status === "beta_unavailable" || r.status === "config_error");
  return {
    ok: !hasErr,
    action: "notify",
    date: dateStr || "",
    account: account || "all",
    results: list
  };
}

function checkBetaAndNotify(accountName, marketCtx, cfgBundle) {
  const ss = getMainSS_();
  const bundle = cfgBundle || loadAccountConfigs_(ss);
  const cfg = bundle.byName[accountName];
  if (!cfg || !cfg.enabled) {
    Logger.log("Info: Account `" + accountName + "` not found or disabled in Config; skipping.");
    return { account: accountName, status: "disabled", triggered_rules: [] };
  }

  const sheet = ss.getSheetByName(accountName);
  if (!sheet) {
    Logger.log("Warn: Sheet not found for account: " + accountName);
    return { account: accountName, status: "beta_unavailable", triggered_rules: [] };
  }

  let actualBeta = readTabNamedValue_(ss, sheet, accountName, "CurrentBeta");
  for (let retry = 0; retry < 2 && (typeof actualBeta !== "number" || !isFinite(actualBeta)); retry++) {
    Logger.log("Info: CurrentBeta not finite for " + accountName + " (retry " + (retry + 1) + "/2); flushing and waiting 3s...");
    Utilities.sleep(3000);
    SpreadsheetApp.flush();
    actualBeta = readTabNamedValue_(ss, sheet, accountName, "CurrentBeta");
  }
  const upperLimit = readTabNamedValue_(ss, sheet, accountName, "BetaUpperBound");
  const lowerLimit = readTabNamedValue_(ss, sheet, accountName, "BetaLowerBound");
  const ctx = marketCtx || fetchAndPersistMarketState_(ss);
  if (typeof actualBeta !== "number" || !isFinite(actualBeta)) {
    const rawStr = (actualBeta === null || actualBeta === undefined || actualBeta === "") ? "空白" : String(actualBeta);
    const naSources = diagnoseSheetNaSources_(sheet);
    Logger.log("Warn: CurrentBeta is not a finite number for " + accountName + " (raw=" + rawStr + ", sources=" + naSources.join("; ") + ")");
    const warnLines = [
      "Hi, " + accountName + "! ⚠️",
      "試算表「" + accountName + "」的 CurrentBeta 目前異常（讀值：" + rawStr + "），本次無法判斷是否觸發再平衡。"
    ];
    if (naSources.length) {
      const shown = naSources.slice(0, 5).join("、");
      const suffix = naSources.length > 5 ? "…等共 " + naSources.length + " 筆" : "";
      warnLines.push("🔍 異常來源：" + shown + suffix);
    } else {
      warnLines.push("💡 常見原因：GOOGLEFINANCE 暫時回傳 #N/A 污染了總計列，請檢查該分頁報價公式或稍後重跑。");
    }
    if (ctx && ctx.signal && ctx.targets && isFinite(ctx.targets.rate_kelly_kf)) {
      warnLines.push("🎯 參考：今日 Top1 Rate-Kelly KF 目標 Beta 為 " + ctx.targets.rate_kelly_kf.toFixed(2) + "×（數據日 " + ctx.signal.date + "）");
    }
    const warnMsg = warnLines.join("\n");
    const userLineId = getProp_(cfg.lineIdProp, false);
    const primaryLineId = bundle.primary ? getProp_(bundle.primary.lineIdProp, false) : "";
    if (userLineId) sendLineMessage(userLineId, warnMsg);
    if (!cfg.isPrimary && cfg.notifyPrimaryOnAlert && primaryLineId && primaryLineId !== userLineId) {
      sendLineMessage(primaryLineId, warnMsg);
    }
    const emailRecipient = getProp_("AlertEmail", false);
    if (emailRecipient) {
      MailApp.sendEmail(emailRecipient, "⚠️ Beta 監控異常：" + accountName + " (CurrentBeta=" + rawStr + ")", warnMsg);
    }
    return { account: accountName, status: "beta_unavailable", triggered_rules: [] };
  }

  const evalRes = evaluateAccountRules_(actualBeta, lowerLimit, upperLimit, ctx.signal, cfg);

  if (evalRes.hasConfigError) {
    const errHash = computeConfigErrorHash_(evalRes.configErrors);
    const todayStr = Utilities.formatDate(new Date(), Session.getScriptTimeZone(), "yyyy-MM-dd");
    const stMap = readStateMap_(ss);
    const errDetail = evalRes.rules[0] ? evalRes.rules[0].message : "unknown_config_error";
    Logger.log("Error: Rules config_error for " + accountName + ": " + errDetail);
    if (shouldSendConfigErrorAlert_(stMap, accountName, errHash, todayStr)) {
      const errMsg = [
        "Hi, " + accountName + "! ⚠️",
        "Config 分頁的 Rules 設定有誤（fail-closed，本次不產生目標 Beta）：",
        "🔍 錯誤項目：" + errDetail,
        "💡 請修正 Config 分頁的 Rules 欄位（支援：" + KNOWN_RULES.join(", ") + "；權重須 > 0 且不可重複）。"
      ].join("\n");
      const recipients = resolveAlertRecipients_(cfg, bundle);
      for (let i = 0; i < recipients.length; i++) {
        sendLineMessage(recipients[i].lineId, errMsg);
      }
      const emailRecipient = getProp_("AlertEmail", false);
      if (emailRecipient) {
        MailApp.sendEmail(emailRecipient, "⚠️ Rules 設定錯誤：" + accountName, errMsg);
      }
      const stateUpdate = {};
      stateUpdate["config_error_hash_" + accountName] = errHash;
      stateUpdate["config_error_date_" + accountName] = todayStr;
      mergeStateMap_(ss, stateUpdate);
    } else {
      Logger.log("Info: Suppressed duplicate config_error alert for " + accountName + " (" + todayStr + ", hash=" + errHash + ").");
    }
    return { account: accountName, status: "config_error", triggered_rules: [] };
  }

  if (!evalRes.anyTriggered) {
    Logger.log("Info: checkBetaAndNotify(" + accountName + ") — all rules within band.");
    return { account: accountName, status: "within_band", triggered_rules: [] };
  }

  const triggered = evalRes.rules.filter(r => r.triggered);
  const rawSheetTime = readTabNamedValue_(ss, sheet, accountName, "sheetTime");
  let sheetDateStr = "未知";
  if (rawSheetTime) {
    const sdt = rawSheetTime instanceof Date ? rawSheetTime : new Date(rawSheetTime);
    if (!isNaN(sdt.getTime())) {
      sheetDateStr = Utilities.formatDate(sdt, Session.getScriptTimeZone(), "yyyy-MM-dd");
    }
  }
  // Compute multi-asset suggested trade shares for the primary triggered rule (private alert only)
  const primaryRule = pickRebalanceRule_(triggered);
  let plan = null;
  if (primaryRule) {
    try {
      const sheetValues = sheet.getDataRange().getValues();
      const snapshot = extractPortfolioSnapshotFromValues_(sheetValues, actualBeta);
      plan = computeRebalanceTradePlan_(snapshot, primaryRule.target_beta, {
        rebalAssets: cfg.rebalAssets,
        defBuyAssets: cfg.defBuyAssets,
        excludeAssets: cfg.excludeAssets,
        minTradeNtd: cfg.minTradeNtd
      });
    } catch (planErr) {
      Logger.log("Warn: Rebalance share calculation skipped for " + accountName + ": " + planErr.toString());
    }
  }

  const vxnWarnAlert = formatVxnLagWarning_(ctx.signal);
  const alertParams = {
    accountName: accountName,
    actualBeta: actualBeta,
    sheetDateStr: sheetDateStr,
    marketDateStr: ctx.signal.date,
    triggered: triggered,
    totalRulesCount: evalRes.rules.length,
    primaryRule: primaryRule,
    plan: plan,
    vxnWarn: vxnWarnAlert,
    stale: Boolean(ctx.stale),
    staleCalendarDays: STALE_CALENDAR_DAYS
  };

  const msg = buildRebalanceAlertText_(alertParams);
  const flexMsg = buildRebalanceAlertFlex_(alertParams);
  const recipients = resolveAlertRecipients_(cfg, bundle);
  for (let i = 0; i < recipients.length; i++) {
    sendLineMessage(recipients[i].lineId, flexMsg, msg);
  }

  const emailRecipient = getProp_("AlertEmail", false);
  if (emailRecipient) {
    const subject = "⚠️ Beta 再平衡警報：" + accountName + " (" + actualBeta.toFixed(2) + " · " + triggered.map(r => r.rule).join("+") + ")";
    MailApp.sendEmail(emailRecipient, subject, msg);
  } else {
    Logger.log("Info: AlertEmail Script Property not set; skipped Email alert.");
  }

  Logger.log(
    "Info: checkBetaAndNotify(" + accountName + ") sent alert to [" +
    recipients.map(r => r.account).join(", ") + "] for: " + triggered.map(r => r.rule).join(", ")
  );
  return { account: accountName, status: "alert_sent", triggered_rules: triggered.map(r => r.rule) };
}

function checkEveryBeta(marketCtx, cfgBundle, strategyHealthArg) {
  const ss = getMainSS_();
  const bundle = cfgBundle || loadAccountConfigs_(ss);
  const enabledAccts = bundle.list.filter(c => c.enabled);
  if (!enabledAccts.length || !bundle.primary) {
    return { account: "all", status: "disabled", triggered_rules: [] };
  }

  const primaryLineId = getProp_(bundle.primary.lineIdProp, true);
  const betas = [];
  let rawTime = null;

  for (let i = 0; i < enabledAccts.length; i++) {
    const acct = enabledAccts[i].account;
    const sh = ss.getSheetByName(acct);
    if (!sh) return { account: acct, status: "beta_unavailable", triggered_rules: [] };
    const b = readTabNamedValue_(ss, sh, acct, "CurrentBeta");
    if (typeof b !== "number" || !isFinite(b)) {
      return { account: acct, status: "beta_unavailable", triggered_rules: [] };
    }
    betas.push({ account: acct, beta: b });
    const t = readTabNamedValue_(ss, sh, acct, "sheetTime");
    if (t) rawTime = t;
  }

  const dt = rawTime instanceof Date ? rawTime : new Date(rawTime || new Date());
  const timezone = Session.getScriptTimeZone();
  const formattedDate = Utilities.formatDate(dt, timezone, "yyyy年MM月dd日");
  const shortDate = Utilities.formatDate(dt, timezone, "yyyy-MM-dd");
  const weekdaysShort = ["週日", "週一", "週二", "週三", "週四", "週五", "週六"];
  const weekdayShort = weekdaysShort[dt.getDay()];
  const vxnWarnDaily = (marketCtx && marketCtx.signal) ? formatVxnLagWarning_(marketCtx.signal) : "";
  const strategyHealth = (strategyHealthArg !== undefined) ? strategyHealthArg : fetchStrategyHealth_();

  const overviewParams = {
    shortDate: shortDate,
    weekdayShort: weekdayShort,
    betas: betas,
    marketCtx: marketCtx,
    vxnWarn: vxnWarnDaily,
    staleCalendarDays: STALE_CALENDAR_DAYS,
    strategyHealth: strategyHealth
  };

  const overviewText = buildDailyOverviewText_(overviewParams);
  const overviewFlex = buildDailyOverviewFlex_(overviewParams);
  sendLineMessage(primaryLineId, overviewFlex, overviewText);
  logBetaToSheet([formattedDate].concat(betas.map(x => x.beta.toFixed(3))));
  try {
    checkAndNotifyStrategyHealth_(strategyHealth, primaryLineId);
  } catch (healthErr) {
    Logger.log("Warn: checkAndNotifyStrategyHealth_ skipped: " + healthErr.toString());
  }
  Logger.log("Info: checkEveryBeta() finished.");
  return { account: "all", status: "alert_sent", triggered_rules: [] };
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
  const bundle = loadAccountConfigs_(ss);
  syncPortfolioFromDrive_(ss, bundle);

  const marketCtx = fetchAndPersistMarketState_(ss);

  checkEveryBeta(marketCtx, bundle);

  if (!marketCtx.isNewTradingDay) {
    Logger.log("Info: GitHub CSV date unchanged (" + marketCtx.signal.date + ", US holiday or pre-update).");
  }

  for (let i = 0; i < bundle.list.length; i++) {
    checkBetaAndNotify(bundle.list[i].account, marketCtx, bundle);
  }
}

// ╔══════════════════════════════════════════════════════════════════════╗
//   READ-ONLY WIDGET & NOTIFY ENDPOINT (doGet) — Minimal JSON, Zero PII
// ╚══════════════════════════════════════════════════════════════════════╝

/**
 * Constant-time string comparison for token checks (N4).
 */
function constantTimeEqual_(a, b) {
  const sa = String(a === null || a === undefined ? "" : a);
  const sb = String(b === null || b === undefined ? "" : b);
  if (sa.length === 0 || sa.length !== sb.length) return false;
  let diff = 0;
  for (let i = 0; i < sa.length; i++) {
    diff |= (sa.charCodeAt(i) ^ sb.charCodeAt(i));
  }
  return diff === 0;
}

/**
 * Pure authorization check separating read-only WidgetToken from NotifyToken (N4).
 *  - action === "notify": requires non-empty NotifyToken AND exact match (fail-closed).
 *  - read-only widget: if WidgetToken is configured, requires exact match.
 */
function authorizeDoGet_(action, providedToken, widgetToken, notifyToken) {
  const act = String(action || "").trim().toLowerCase();
  if (act === "notify") {
    if (!notifyToken || !constantTimeEqual_(providedToken, notifyToken)) {
      return { authorized: false, error: "unauthorized" };
    }
    return { authorized: true };
  }
  if (widgetToken && !constantTimeEqual_(providedToken, widgetToken)) {
    return { authorized: false, error: "unauthorized" };
  }
  return { authorized: true };
}

/**
 * Pure guard check for doGet(action=notify) (N2):
 *  - stale_data is NEVER bypassed by force.
 *  - weekend_guard (Sat=6 / Sun=0) blocks unless force=true.
 *  - no_new_trading_day skips (ok:true) unless force=true.
 */
function evaluateNotifyGuards_(dayOfWeek, marketCtx, force) {
  const marketDate = (marketCtx && marketCtx.signal && marketCtx.signal.date) ? String(marketCtx.signal.date) : "";
  if (marketCtx && marketCtx.stale === true) {
    return { allow: false, response: { ok: false, error: "stale_data", date: marketDate } };
  }
  if ((dayOfWeek === 0 || dayOfWeek === 6) && !force) {
    return { allow: false, response: { ok: false, error: "weekend_guard" } };
  }
  if (marketCtx && marketCtx.isNewTradingDay === false && !force) {
    return { allow: false, response: { ok: true, action: "notify", skipped: "no_new_trading_day", date: marketDate } };
  }
  return { allow: true };
}

/**
 * Pure same-day deduplication & 10-minute rate limit for doGet(action=notify) (N1):
 *  - Same market day without force -> deduped:true (ok:true).
 *  - Within NOTIFY_RATE_LIMIT_SEC (600s) of last_notify_at -> rate_limited (even with force).
 */
function evaluateNotifyThrottle_(stateMap, marketDate, nowMs, force) {
  const map = stateMap || {};
  const lastDate = normalizeDateYmd_(map.last_notify_date);
  const lastAt = String(map.last_notify_at || "");
  if (!force && marketDate && lastDate === normalizeDateYmd_(marketDate)) {
    return { allow: false, response: { ok: true, action: "notify", deduped: true, date: String(marketDate) } };
  }
  if (lastAt) {
    const lastMs = Date.parse(lastAt);
    if (isFinite(lastMs)) {
      const elapsedSec = (nowMs - lastMs) / 1000;
      if (elapsedSec >= 0 && elapsedSec < NOTIFY_RATE_LIMIT_SEC) {
        return {
          allow: false,
          response: {
            ok: false,
            error: "rate_limited",
            retry_after_sec: Math.ceil(NOTIFY_RATE_LIMIT_SEC - elapsedSec)
          }
        };
      }
    }
  }
  return { allow: true };
}

function doGet(e) {
  const widgetToken = getProp_("WidgetToken", false);
  const notifyToken = getProp_("NotifyToken", false);
  const providedToken = (e && e.parameter && e.parameter.token) ? String(e.parameter.token) : "";
  const action = (e && e.parameter && e.parameter.action) ? String(e.parameter.action).trim().toLowerCase() : "";
  const auth = authorizeDoGet_(action, providedToken, widgetToken, notifyToken);
  if (!auth.authorized) {
    return jsonResponse_({ ok: false, error: auth.error });
  }

  try {
    const ss = getMainSS_();
    const bundle = loadAccountConfigs_(ss);
    if (action === "notify") {
      const lock = LockService.getScriptLock();
      if (!lock.tryLock(0)) {
        return jsonResponse_({ ok: false, error: "busy" });
      }
      try {
        const force = (e && e.parameter && String(e.parameter.force || "").trim() === "1");
        const prevState = readStateMap_(ss);
        const marketCtx = fetchAndPersistMarketState_(ss);
        const marketDate = marketCtx.signal ? marketCtx.signal.date : "";
        const now = new Date();
        const isoDay = Number(Utilities.formatDate(now, Session.getScriptTimeZone(), "u"));
        const dayOfWeek = isoDay === 7 ? 0 : isoDay; // 0=Sun..6=Sat

        // Stale & weekend guards run before throttle; dedupe/rate-limit runs before no_new_trading_day
        if (marketCtx.stale === true) {
          return jsonResponse_({ ok: false, error: "stale_data", date: marketDate });
        }
        if ((dayOfWeek === 0 || dayOfWeek === 6) && !force) {
          return jsonResponse_({ ok: false, error: "weekend_guard" });
        }
        const throttle = evaluateNotifyThrottle_(prevState, marketDate, now.getTime(), force);
        if (!throttle.allow) {
          return jsonResponse_(throttle.response);
        }
        const guard = evaluateNotifyGuards_(dayOfWeek, marketCtx, force);
        if (!guard.allow) {
          return jsonResponse_(guard.response);
        }

        const reqAcct = (e && e.parameter && e.parameter.account) ? String(e.parameter.account).trim() : "";
        const results = [];
        if (reqAcct) {
          if (!bundle.byName[reqAcct]) {
            return jsonResponse_({ ok: false, error: "unknown_account" });
          }
          results.push(checkBetaAndNotify(reqAcct, marketCtx, bundle));
        } else {
          results.push(checkEveryBeta(marketCtx, bundle));
        }

        const resp = buildNotifyResponse_(marketDate, reqAcct || "all", results);
        const stateUpdate = { last_notify_at: now.toISOString() };
        if (resp.ok && marketDate) {
          stateUpdate.last_notify_date = marketDate;
        }
        mergeStateMap_(ss, stateUpdate);
        return jsonResponse_(resp);
      } finally {
        lock.releaseLock();
      }
    }

    const defaultAcct = bundle.primary ? bundle.primary.account : "Acct1";
    const account = (e && e.parameter && e.parameter.account) ? String(e.parameter.account).trim() : defaultAcct;
    const cfg = bundle.byName[account];
    if (!cfg) {
      return jsonResponse_({ error: "unknown_account" });
    }

    const st = readStateMap_(ss);
    const state = {
      date: normalizeDateYmd_(st.last_date),
      rf_ann: numOr_(st.rf_ann, 0.04),
      sigma_dual: numOr_(st.sigma_dual, 0.20),
      sigma_kf_sb: numOr_(st.sigma_kf_sb, 0.22)
    };
    const stale = st.data_stale === true || String(st.data_stale).toUpperCase() === "TRUE" || isDataStale_(state.date, new Date());

    const sh = ss.getSheetByName(account);
    const actualBeta = numOr_(readTabNamedValue_(ss, sh, account, "CurrentBeta"), NaN);
    const lowerLimit = numOr_(readTabNamedValue_(ss, sh, account, "BetaLowerBound"), NaN);
    const upperLimit = numOr_(readTabNamedValue_(ss, sh, account, "BetaUpperBound"), NaN);

    const evalRes = evaluateAccountRules_(actualBeta, lowerLimit, upperLimit, state, cfg);
    const payload = {
      date: state.date,
      account: account,
      target_beta: evalRes.primaryTargetBeta !== null ? Number(evalRes.primaryTargetBeta.toFixed(3)) : null,
      primary_rule: evalRes.primaryRule,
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
//   LINE OFFICIAL ACCOUNT WEBHOOK (doPost) — Whitelisted Rich Menu & Chat
// ╚══════════════════════════════════════════════════════════════════════╝

/**
 * Resolve incoming LINE Webhook sender against Config-registered `<Account>LineID`
 * Script Properties using constant-time comparison. Unrecognized senders are
 * strictly rejected (fail-closed) so strangers adding the OA are silently ignored.
 */
function resolveLineWebhookSender_(userId, bundle, propReader) {
  const uid = String(userId || "").trim();
  if (!uid || !bundle || !Array.isArray(bundle.list)) {
    return { authorized: false };
  }
  const readProp = propReader || function (k) { return getProp_(k, false); };
  let matched = null;
  for (let i = 0; i < bundle.list.length; i++) {
    const cfg = bundle.list[i];
    const expected = String(readProp(cfg.lineIdProp) || "").trim();
    if (expected && constantTimeEqual_(uid, expected)) {
      if (!matched || cfg.isPrimary) {
        matched = cfg;
      }
    }
  }
  if (!matched) {
    return { authorized: false };
  }
  return {
    authorized: true,
    account: matched.account,
    isPrimary: Boolean(matched.isPrimary),
    userId: uid
  };
}

/**
 * Pure parser for LINE Rich Menu / chat commands.
 * Access boundary:
 *  - Primary account: `overview`, `check_account` (self or any configured account), `status`, `help`.
 *  - Non-primary whitelisted account: `check_account` (own account only), `status`, `help`.
 *  - Unrecognized text: `{ type: "ignored" }` (never spams casual chat).
 */
function parseLineWebhookCommand_(rawText, sender, bundle) {
  if (!sender || !sender.authorized) {
    return { type: "ignored" };
  }
  const text = String(rawText || "").trim();
  if (!text) return { type: "ignored" };
  const lower = text.toLowerCase();

  if (lower === "說明" || lower === "指令" || lower === "help" || lower === "/help" || lower === "?") {
    return { type: "help" };
  }
  if (lower === "狀態" || lower === "status" || lower === "/status" || lower === "市場狀態" || lower === "目前狀態") {
    return { type: "status", account: sender.account };
  }
  if (
    lower === "今日總覽" || lower === "總覽" || lower === "每日總覽" ||
    lower === "overview" || lower === "/overview" || lower === "check_all"
  ) {
    if (sender.isPrimary) {
      return { type: "overview" };
    }
    return { type: "check_account", account: sender.account };
  }

  // Sync StockerX positions: "同步倉位", "同步", "sync", "/sync", "sync_positions"
  if (
    lower === "同步倉位" || lower === "同步" || lower === "更新倉位" ||
    lower === "sync" || lower === "/sync" || lower === "sync_positions"
  ) {
    return { type: "sync_positions", account: sender.isPrimary ? "" : sender.account };
  }

  // Sync specific account: "同步 Acct1", "同步Acct1", "同步倉位 Acct1", "sync Acct1"
  const sm = text.match(/^(?:同步倉位|更新倉位|同步|sync_positions|\/?sync)\s*[:：]?\s*(.+)$/i);
  if (sm && sm[1]) {
    const reqRaw = String(sm[1]).trim().toLowerCase();
    const list = (bundle && Array.isArray(bundle.list)) ? bundle.list : [];
    let matchedAcct = null;
    for (let i = 0; i < list.length; i++) {
      if (String(list[i].account || "").trim().toLowerCase() === reqRaw) {
        matchedAcct = list[i].account;
        break;
      }
    }
    if (!matchedAcct) {
      return { type: "ignored" };
    }
    if (!sender.isPrimary && matchedAcct !== sender.account) {
      return { type: "forbidden", account: matchedAcct };
    }
    return { type: "sync_positions", account: matchedAcct };
  }

  // Exact check self
  if (lower === "檢查" || lower === "check" || lower === "/check" || lower === "再平衡檢查") {
    return { type: "check_account", account: sender.account };
  }

  // Check specific account: "檢查 Acct1", "檢查Acct1", "check Acct1", "check_account:Acct1"
  const m = text.match(/^(?:檢查|check_account|\/?check)\s*[:：]?\s*(.+)$/i);
  if (m && m[1]) {
    const reqRaw = String(m[1]).trim().toLowerCase();
    const list = (bundle && Array.isArray(bundle.list)) ? bundle.list : [];
    let matchedAcct = null;
    for (let i = 0; i < list.length; i++) {
      if (String(list[i].account || "").trim().toLowerCase() === reqRaw) {
        matchedAcct = list[i].account;
        break;
      }
    }
    if (!matchedAcct) {
      return { type: "ignored" };
    }
    if (!sender.isPrimary && matchedAcct !== sender.account) {
      return { type: "forbidden", account: matchedAcct };
    }
    return { type: "check_account", account: matchedAcct };
  }

  return { type: "ignored" };
}

/**
 * Pure 60-second cooldown for heavy LINE Webhook trigger commands (`overview` / `check_account` / `sync_positions`).
 */
function evaluateWebhookThrottle_(stateMap, nowMs) {
  const map = stateMap || {};
  const lastAt = String(map.last_webhook_at || "");
  if (lastAt) {
    const lastMs = Date.parse(lastAt);
    if (isFinite(lastMs)) {
      const elapsedSec = (nowMs - lastMs) / 1000;
      if (elapsedSec >= 0 && elapsedSec < WEBHOOK_RATE_LIMIT_SEC) {
        return {
          allow: false,
          retry_after_sec: Math.ceil(WEBHOOK_RATE_LIMIT_SEC - elapsedSec)
        };
      }
    }
  }
  return { allow: true, retry_after_sec: 0 };
}

function formatWebhookStatusText_(account, actualBeta, evalRes, state, stale) {
  const betaStr = isFinite(actualBeta) ? actualBeta.toFixed(3) : "異常";
  const tgtStr = (evalRes && evalRes.primaryTargetBeta !== null && isFinite(evalRes.primaryTargetBeta))
    ? (evalRes.primaryTargetBeta.toFixed(2) + "×")
    : "—";
  const statusIcon = (evalRes && evalRes.hasConfigError)
    ? "⚠️ Config 設定錯誤"
    : (evalRes && evalRes.anyTriggered ? "🟠 已達再平衡門檻" : "✅ 在死區內（無需再平衡）");
  const lines = [
    "📊 " + account + " 即時狀態",
    "• 目前 Beta：" + betaStr + "｜目標：" + tgtStr,
    "• 判定：" + statusIcon
  ];
  if (state) {
    const kfPct = isFinite(state.sigma_kf_sb) ? (state.sigma_kf_sb * 100).toFixed(1) + "%" : "—";
    const dualPct = isFinite(state.sigma_dual) ? (state.sigma_dual * 100).toFixed(1) + "%" : "—";
    const rfPct = isFinite(state.rf_ann) ? (state.rf_ann * 100).toFixed(2) + "%" : "—";
    lines.push("• 市場日：" + (state.date || "—") + (stale ? " ⚠️過期" : ""));
    lines.push("• σ_KF " + kfPct + " · Dual " + dualPct + " · ^IRX " + rfPct);
  }
  return lines.join("\n");
}

function formatWebhookHelpText_(sender, bundle) {
  const lines = [
    "🤖 Beta 監控可用指令（可設為圖文選單「文字」按鈕）：",
    "• 狀態 — 秒查目前 Beta、目標與市場指標（不發推播）",
    "• 檢查 — 立即更新市場並檢查自身帳戶再平衡",
    "• 同步倉位 — 自動轉譯 Drive 最新 StockerX CSV 並帶入股數"
  ];
  if (sender && sender.isPrimary) {
    lines.push("• 今日總覽 — 立即更新市場並發送全帳戶每日總覽卡片");
    const accts = (bundle && Array.isArray(bundle.list))
      ? bundle.list.map(c => c.account).filter(Boolean)
      : [];
    if (accts.length) {
      lines.push("• 檢查 <帳戶> / 同步 <帳戶> — 指定帳戶（" + accts.join(" / ") + "）");
    }
  }
  return lines.join("\n");
}

function sanitizeWebhookLogCell_(rawVal) {
  const s = String(rawVal === null || rawVal === undefined ? "" : rawVal).slice(0, 200);
  return /^[=+\-@]/.test(s) ? ("'" + s) : s;
}

/**
 * Pure row builder for optional LINE Webhook audit log (`WebhookLogSheetID`).
 * Columns: [Timestamp, userId, AccountOrUnauthorized, EventType, MessageOrData, CommandType]
 */
function buildWebhookLogRow_(timestamp, userId, sender, evType, rawText, cmdType) {
  return [
    timestamp,
    sanitizeWebhookLogCell_(userId),
    (sender && sender.authorized) ? String(sender.account || "") : "UNAUTHORIZED",
    sanitizeWebhookLogCell_(evType || ""),
    sanitizeWebhookLogCell_(rawText || ""),
    sanitizeWebhookLogCell_(cmdType || "")
  ];
}

/**
 * Opt-in audit logger for LINE Webhook events.
 * Default OFF: returns immediately with zero overhead when `WebhookLogSheetID` is unset.
 * Never throws or logs secret IDs so it can never disrupt `doPost()`.
 */
function appendWebhookAuditLog_(userId, sender, evType, rawText, cmdType) {
  const logSheetId = getProp_("WebhookLogSheetID", false);
  if (!logSheetId) return false;
  try {
    const logSS = SpreadsheetApp.openById(logSheetId);
    const logSh = logSS.getSheetByName("Line") || logSS.getActiveSheet();
    logSh.appendRow(buildWebhookLogRow_(new Date(), userId, sender, evType, rawText, cmdType));
    return true;
  } catch (logErr) {
    Logger.log("Warn: Webhook audit log write failed: " + logErr.toString());
    return false;
  }
}

/**
 * LINE Messaging API Webhook entry point.
 * - Always returns HTTP 200 `{ ok: true }` (required by LINE Webhook verify ping).
 * - Strictly ignores events from non-whitelisted LINE userIds.
 * - Supports Rich Menu "文字" (`message.text`) and "Postback" (`postback.data`) actions.
 * - Optional opt-in audit log when `WebhookLogSheetID` Script Property is configured (default OFF).
 */
function doPost(e) {
  try {
    const rawBody = (e && e.postData && e.postData.contents) ? String(e.postData.contents) : "";
    if (!rawBody) {
      return jsonResponse_({ ok: true });
    }
    let body;
    try {
      body = JSON.parse(rawBody);
    } catch (_parseErr) {
      return jsonResponse_({ ok: true });
    }
    const events = (body && Array.isArray(body.events)) ? body.events : [];
    if (!events.length) {
      return jsonResponse_({ ok: true });
    }

    const ss = getMainSS_();
    const bundle = loadAccountConfigs_(ss);

    for (let i = 0; i < events.length; i++) {
      const ev = events[i];
      if (!ev || !ev.source || !ev.source.userId) continue;

      let rawText = "";
      let supportedEvent = false;
      if (ev.type === "message" && ev.message && ev.message.type === "text") {
        rawText = String(ev.message.text || "");
        supportedEvent = true;
      } else if (ev.type === "postback" && ev.postback && ev.postback.data) {
        rawText = String(ev.postback.data || "");
        supportedEvent = true;
      }

      const sender = resolveLineWebhookSender_(ev.source.userId, bundle);
      const cmd = (sender.authorized && supportedEvent)
        ? parseLineWebhookCommand_(rawText, sender, bundle)
        : { type: sender.authorized ? "ignored" : "unauthorized" };

      appendWebhookAuditLog_(ev.source.userId, sender, ev.type, rawText, cmd.type);

      if (!sender.authorized || !supportedEvent) {
        // Silent fail-closed for non-whitelisted users or non-text/postback events
        continue;
      }
      if (cmd.type === "ignored") continue;

      const replyToken = ev.replyToken ? String(ev.replyToken) : "";

      if (cmd.type === "forbidden") {
        if (replyToken) {
          replyLineMessage_(replyToken, "⚠️ 僅限查詢本人帳戶。");
        }
        continue;
      }

      if (cmd.type === "help") {
        if (replyToken) {
          replyLineMessage_(replyToken, formatWebhookHelpText_(sender, bundle));
        }
        continue;
      }

      if (cmd.type === "status") {
        const cfg = bundle.byName[cmd.account];
        if (!cfg) continue;
        const st = readStateMap_(ss);
        const state = {
          date: normalizeDateYmd_(st.last_date),
          rf_ann: numOr_(st.rf_ann, 0.04),
          sigma_dual: numOr_(st.sigma_dual, 0.20),
          sigma_kf_sb: numOr_(st.sigma_kf_sb, 0.22)
        };
        const stale = st.data_stale === true || String(st.data_stale).toUpperCase() === "TRUE" || isDataStale_(state.date, new Date());
        const sh = ss.getSheetByName(cmd.account);
        const actualBeta = numOr_(readTabNamedValue_(ss, sh, cmd.account, "CurrentBeta"), NaN);
        const lowerLimit = numOr_(readTabNamedValue_(ss, sh, cmd.account, "BetaLowerBound"), NaN);
        const upperLimit = numOr_(readTabNamedValue_(ss, sh, cmd.account, "BetaUpperBound"), NaN);
        const evalRes = evaluateAccountRules_(actualBeta, lowerLimit, upperLimit, state, cfg);
        const statusText = formatWebhookStatusText_(cmd.account, actualBeta, evalRes, state, stale);
        if (replyToken) {
          replyLineMessage_(replyToken, statusText);
        }
        continue;
      }

      if (cmd.type === "sync_positions") {
        const lock = LockService.getScriptLock();
        if (!lock.tryLock(0)) {
          if (replyToken) {
            replyLineMessage_(replyToken, "⏳ 系統正在執行前一次任務，請稍候幾秒再試。");
          }
          continue;
        }
        try {
          const now = new Date();
          const prevState = readStateMap_(ss);
          const throttle = evaluateWebhookThrottle_(prevState, now.getTime());
          if (!throttle.allow) {
            if (replyToken) {
              replyLineMessage_(replyToken, "⏳ 觸發冷卻中，請於 " + throttle.retry_after_sec + " 秒後再試（或輸入「狀態」即時查詢）。");
            }
            continue;
          }
          const syncRes = applyPendingStockerXPositions_(ss, bundle, cmd.account, false);
          mergeStateMap_(ss, { last_webhook_at: now.toISOString() });
          if (replyToken) {
            replyLineMessage_(replyToken, formatPositionSyncSummary_(syncRes));
          }
        } catch (syncErr) {
          Logger.log("doPost sync_positions error: " + syncErr.toString());
          if (replyToken) {
            replyLineMessage_(replyToken, "⚠️ 倉位同步失敗，請稍後再試或檢查 GAS 執行紀錄。");
          }
        } finally {
          lock.releaseLock();
        }
        continue;
      }

      if (cmd.type === "overview" || cmd.type === "check_account") {
        const lock = LockService.getScriptLock();
        if (!lock.tryLock(0)) {
          if (replyToken) {
            replyLineMessage_(replyToken, "⏳ 系統正在執行前一次檢查，請稍候幾秒再試。");
          }
          continue;
        }
        try {
          const now = new Date();
          const prevState = readStateMap_(ss);
          const throttle = evaluateWebhookThrottle_(prevState, now.getTime());
          if (!throttle.allow) {
            if (replyToken) {
              replyLineMessage_(replyToken, "⏳ 觸發冷卻中，請於 " + throttle.retry_after_sec + " 秒後再試（或輸入「狀態」即時查詢）。");
            }
            continue;
          }

          const marketCtx = fetchAndPersistMarketState_(ss);
          if (marketCtx.stale === true) {
            if (replyToken) {
              replyLineMessage_(replyToken, "⚠️ 市場數據已過期（最後日期：" + (marketCtx.signal ? marketCtx.signal.date : "未知") + "），暫停發送再平衡通知。");
            }
            continue;
          }

          if (cmd.type === "overview") {
            checkEveryBeta(marketCtx, bundle);
          } else {
            const res = checkBetaAndNotify(cmd.account, marketCtx, bundle);
            if (res && res.status === "within_band" && replyToken) {
              const cfg = bundle.byName[cmd.account];
              const sh = ss.getSheetByName(cmd.account);
              const actualBeta = numOr_(readTabNamedValue_(ss, sh, cmd.account, "CurrentBeta"), NaN);
              const lowerLimit = numOr_(readTabNamedValue_(ss, sh, cmd.account, "BetaLowerBound"), NaN);
              const upperLimit = numOr_(readTabNamedValue_(ss, sh, cmd.account, "BetaUpperBound"), NaN);
              const evalRes = evaluateAccountRules_(actualBeta, lowerLimit, upperLimit, marketCtx.signal, cfg);
              replyLineMessage_(replyToken, formatWebhookStatusText_(cmd.account, actualBeta, evalRes, marketCtx.signal, false));
            }
          }
          mergeStateMap_(ss, { last_webhook_at: now.toISOString() });
        } finally {
          lock.releaseLock();
        }
      }
    }
    return jsonResponse_({ ok: true });
  } catch (err) {
    Logger.log("doPost error: " + err.toString());
    return jsonResponse_({ ok: true });
  }
}

// ╔══════════════════════════════════════════════════════════════════════╗
//   ARCHIVE SNAPSHOT HELPER (Config-driven, preserved from original .gs)
// ╚══════════════════════════════════════════════════════════════════════╝
function copySheetToAnotherSpreadsheet() {
  const sourceSS = SpreadsheetApp.getActiveSpreadsheet();
  const sourceSheet = sourceSS.getActiveSheet();
  const name = sourceSheet.getName();

  const bundle = loadAccountConfigs_(sourceSS);
  const cfg = bundle.byName[name];
  if (!cfg) {
    SpreadsheetApp.getActive().toast("目前分頁「" + name + "」未於 Config 登錄。", "略過");
    return;
  }
  const targetSpreadsheetId = getProp_(cfg.archiveSheetProp, false);
  if (!targetSpreadsheetId) {
    SpreadsheetApp.getActive().toast("指令碼屬性尚未設定「" + cfg.archiveSheetProp + "」，略過備份。", "略過");
    return;
  }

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
function buildLinePushPayload_(toUserId, message) {
  const msgObj = (message && typeof message === "object" && typeof message.type === "string")
    ? message
    : { type: "text", text: String(message || "") };
  return {
    to: toUserId,
    messages: [msgObj]
  };
}

function sendLineMessage(userId, message, fallbackText) {
  const LINE_API_URL = "https://api.line.me/v2/bot/message/push";
  const accessToken = getProp_("LineAccessToken", true);
  const toUserId = String(userId || "").trim();
  if (!toUserId) {
    Logger.log("Warn: Empty LINE userId; skipping push.");
    return { success: false, code: "EMPTY_USER_ID", body: "" };
  }

  const isFlex = Boolean(message && typeof message === "object" && message.type === "flex");
  const postPayload_ = (msgInput) => {
    const payload = buildLinePushPayload_(toUserId, msgInput);
    const options = {
      method: "post",
      contentType: "application/json",
      headers: { Authorization: "Bearer " + accessToken },
      payload: JSON.stringify(payload),
      muteHttpExceptions: true
    };
    const response = UrlFetchApp.fetch(LINE_API_URL, options);
    const resCode = response.getResponseCode();
    const resText = response.getContentText();
    Logger.log("LINE HTTP " + resCode + ": " + resText);
    return { success: resCode === 200, code: resCode, body: resText };
  };

  try {
    const res = postPayload_(message);
    if (!res.success && isFlex && fallbackText && (res.code === 400 || res.code >= 500)) {
      Logger.log("Warn: LINE Flex push failed (HTTP " + res.code + "); falling back to plain text.");
      return postPayload_(String(fallbackText));
    }
    return res;
  } catch (e) {
    Logger.log("LINE fetch error: " + e.toString());
    if (isFlex && fallbackText) {
      try {
        Logger.log("Warn: Retrying LINE push with plain-text fallback after fetch error.");
        return postPayload_(String(fallbackText));
      } catch (fallbackErr) {
        Logger.log("LINE fallback fetch error: " + fallbackErr.toString());
        return { success: false, code: "GAS_FETCH_ERROR", body: fallbackErr.toString() };
      }
    }
    return { success: false, code: "GAS_FETCH_ERROR", body: e.toString() };
  }
}

function buildLineReplyPayload_(replyToken, message) {
  const msgObj = (message && typeof message === "object" && typeof message.type === "string")
    ? message
    : { type: "text", text: String(message || "") };
  return {
    replyToken: String(replyToken || "").trim(),
    messages: [msgObj]
  };
}

function replyLineMessage_(replyToken, message, fallbackText) {
  const LINE_REPLY_URL = "https://api.line.me/v2/bot/message/reply";
  const token = String(replyToken || "").trim();
  if (!token) {
    return { success: false, code: "EMPTY_REPLY_TOKEN", body: "" };
  }
  const accessToken = getProp_("LineAccessToken", true);
  const isFlex = Boolean(message && typeof message === "object" && message.type === "flex");
  const postReply_ = (msgInput) => {
    const payload = buildLineReplyPayload_(token, msgInput);
    const options = {
      method: "post",
      contentType: "application/json",
      headers: { Authorization: "Bearer " + accessToken },
      payload: JSON.stringify(payload),
      muteHttpExceptions: true
    };
    const response = UrlFetchApp.fetch(LINE_REPLY_URL, options);
    const resCode = response.getResponseCode();
    const resText = response.getContentText();
    Logger.log("LINE Reply HTTP " + resCode + ": " + resText);
    return { success: resCode === 200, code: resCode, body: resText };
  };

  try {
    const res = postReply_(message);
    if (!res.success && isFlex && fallbackText && (res.code === 400 || res.code >= 500)) {
      return postReply_(String(fallbackText));
    }
    return res;
  } catch (e) {
    Logger.log("LINE reply error: " + e.toString());
    return { success: false, code: "GAS_FETCH_ERROR", body: e.toString() };
  }
}

function testConnection() {
  const res = UrlFetchApp.fetch(MARKET_CSV_URL, { muteHttpExceptions: true });
  Logger.log("GitHub CSV 連線測試，狀態碼: " + res.getResponseCode() + "，位元組: " + res.getContentText().length);
}

function dbg_sendLineMessage() {
  const ss = getMainSS_();
  const bundle = loadAccountConfigs_(ss);
  if (!bundle.primary) throw new Error("No accounts configured in Config sheet.");
  const testId = getProp_(bundle.primary.lineIdProp, true);
  const testMsg = "🚀 GAS 測試發送\n時間：" + Utilities.formatDate(new Date(), Session.getScriptTimeZone(), "yyyy-MM-dd HH:mm:ss");
  const result = sendLineMessage(testId, testMsg);
  Logger.log(result.success ? "✅ LINE 發送成功" : "❌ LINE 發送失敗: " + result.code + " " + result.body);
  checkBetaAndNotify(bundle.primary.account);
}
