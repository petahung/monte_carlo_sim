/**
 * ============================================================================
 * NDX 利率感知非對稱凱利 × 雙窗口波動率控管自動化訊號腳本 (Google Apps Script / V8)
 * ============================================================================
 * 對應專案：petahung/monte_carlo_sim
 * 預設策略：融資利差非對稱 Rate-Kelly (Asymmetric Rate-Kelly)
 *          ＋ 自動抓 ^IRX 即時利率 ＋ 雙窗口波動率 max(HV21, HV125) ＋ δ=15% 死區
 *
 * 39.5 年 NDX 實證表現 (1987–2026，利差 0.75%/yr，單邊滑價 5 bps)：
 *   - RATE_KELLY_ASYM (μ0=16%, Half-Kelly, L_max=1.60, δ=15%)：
 *     CAGR 15.70%｜Sharpe 0.640｜Calmar 0.428｜MDD -36.7%｜年均交易 ~9.9 次
 *     （相較固定常數 Moreira–Muir 1/σ²：CAGR、Sharpe、Calmar、MDD 四項同步升級）
 *   - 亦可透過 CONFIG.STRATEGY_MODE 一鍵切換為 'LO_DUAL' 或 'MM_INV_VAR'。
 *
 * 數據來源鏈（自動容錯）：
 *   1. NDX/QQQ 130 日報酬：GitHub Pages / Raw (`data/ndx_leveraged.csv`) → Google Sheet `Price_Feed`
 *   2. ^IRX 3個月美債即時利率：Yahoo Finance `^IRX` → GitHub `data/irx_history.csv` → Google Sheet `Price_Feed`
 *   3. VXN / VIX / VIX3M（選配）：Google Sheet `Price_Feed` → Yahoo Finance API
 *
 * 快速部署步驟：
 *   1. 建立一份新的 Google Sheet，點選「擴充功能 → Apps Script」。
 *   2. 將本檔案全部程式碼貼入 Code.gs 並儲存。
 *   3. 執行一次 `setupSheets()` 建立 Portfolio / Price_Feed / Signal_Log 分頁。
 *   4. 在 `Portfolio` 分頁填入您目前持有的 QQQ 股數、QLD 股數與現金/SGOV 餘額。
 *   5. 執行一次 `runDailyRebalanceSignal()` 測試訊號計算與紀錄寫入。
 *   6. 執行一次 `createDailyTrigger()` 設定每日美股收盤後自動執行 (台北時間 06:30)。
 * ============================================================================
 */

const CONFIG = {
  // ── 核心策略模式 ──────────────────────────────────────────────────────────
  // 'RATE_KELLY_ASYM': 融資利差非對稱 Rate-Kelly (預設：即時 ^IRX + 雙窗口 1/σ² + δ=15%)
  // 'MM_INV_VAR'     : 固定常數 Moreira–Muir 1/σ² (c / σ_eff²)
  // 'LO_DUAL'        : Andrew Lo 雙窗口波動率目標 (σ_target / σ_eff)
  STRATEGY_MODE: 'RATE_KELLY_ASYM',

  // ── 雙窗口波動率與死區設定 ─────────────────────────────────────────────────
  WINDOW_MODE: 'DUAL_MAX',       // 'DUAL_MAX' = max(HV21, HV125) | 'BASE_21D' = 僅用 HV21
  SHORT_WINDOW: 21,              // 短期滾動交易日數
  LONG_WINDOW: 125,              // 長期滾動交易日數
  NO_TRADE_BAND: 0.15,           // 交易死區閾值 δ = 15%（年均僅 ~9.9 次交易，保留急煞防禦力）

  // ── RATE_KELLY_ASYM 專屬參數 ──────────────────────────────────────────────
  MU_LONG_RUN: 0.16,             // 長期名目預期年化報酬先驗 μ0 (0.16 = 16%，不追蹤滾動均值避免追高殺低)
  KELLY_FRACTION: 0.50,          // 分數凱利倍數 (0.50 = Half-Kelly)
  BORROW_SPREAD: 0.0075,         // 槓桿融資利差 (0.0075 = 0.75%/yr，高於 1.0× 時自動扣除)
  L_MAX: 1.60,                   // 槓桿上限 (1.60 = 最多 40% QQQ + 60% QLD；1.50 = 50/50；1.20 = 80/20；1.00 = 無槓桿)
  DEFAULT_RF_ANNUAL: 0.0425,     // 所有 ^IRX 來源皆失敗時的保守備援年利率 (4.25%)

  // ── 其他模式備用參數（切換 STRATEGY_MODE 時使用）────────────────────────────
  MM_CONST_C: 0.065,             // MM_INV_VAR 模式的常數 c
  LO_SIGMA_TARGET: 0.28,         // LO_DUAL 模式的目標波動率 (防禦版可設 0.20 + L_MAX=1.20)

  // ── VXN 高波動減速濾網（預設關閉以對齊純 Rate-Kelly 回測；可改 true 啟用）──
  ENABLE_VXN_OVERLAY: false,
  VXN_WARN_THRESHOLD: 30.0,      // VXN > 30：取消槓桿上限 (<= 1.0) 並乘上防禦係數
  VXN_WARN_MULTIPLIER: 0.85,
  VXN_PANIC_THRESHOLD: 40.0,     // VXN > 40：強制風險上限 <= 0.60
  VXN_PANIC_CAP: 0.60,

  // ── 數據來源設定 ──────────────────────────────────────────────────────────
  DATA_SOURCE: 'AUTO',           // 'AUTO' | 'GITHUB' | 'SHEET'
  GITHUB_PAGES_NDX_URL: 'https://petahung.github.io/monte_carlo_sim/data/ndx_leveraged.csv',
  GITHUB_RAW_NDX_URL: 'https://raw.githubusercontent.com/petahung/monte_carlo_sim/main/data/ndx_leveraged.csv',
  GITHUB_PAGES_IRX_URL: 'https://petahung.github.io/monte_carlo_sim/data/irx_history.csv',
  GITHUB_RAW_IRX_URL: 'https://raw.githubusercontent.com/petahung/monte_carlo_sim/main/data/irx_history.csv',
  MAX_STALE_CALENDAR_DAYS: 7,    // 若 GitHub CSV 最新日期落後超過 7 天，自動切換備援來源

  // ── Google Sheet 分頁名稱 ─────────────────────────────────────────────────
  SHEET_PORTFOLIO: 'Portfolio',
  SHEET_PRICE_FEED: 'Price_Feed',
  SHEET_SIGNAL_LOG: 'Signal_Log',

  // ── 通知設定 ──────────────────────────────────────────────────────────────
  EMAIL_TO: '',                  // 留空則自動寄給試算表擁有者
  EMAIL_SUBJECT_PREFIX: '[NDX Rate-Kelly 調倉訊號]',
  WEBHOOK_URL: '',               // 選填：Discord / Slack / 自建 Webhook URL
  WEBHOOK_FORMAT: 'DISCORD',     // 'DISCORD' | 'SLACK' | 'GENERIC'
  ALWAYS_NOTIFY: false,          // false = 僅突破 ±15% 死區時通知；true = 每日通知
  ALLOW_DUPLICATE_DATE_LOG: false,
};

// ─────────────────────────────────────────────────────────────────────────────
// 0. 試算表選單 & 一鍵初始化 / 排程設定
// ─────────────────────────────────────────────────────────────────────────────

function onOpen() {
  SpreadsheetApp.getUi()
    .createMenu('NDX 再平衡訊號')
    .addItem('1. 初始化工作表 (setupSheets)', 'setupSheets')
    .addItem('2. 立即計算今日訊號 (runDailyRebalanceSignal)', 'runDailyRebalanceSignal')
    .addItem('3. 建立每日自動排程 (06:30 台北時間)', 'createDailyTrigger')
    .addToUi();
}

function setupSheets() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();

  // 1) Portfolio 分頁
  let pf = ss.getSheetByName(CONFIG.SHEET_PORTFOLIO);
  if (!pf) {
    pf = ss.insertSheet(CONFIG.SHEET_PORTFOLIO);
    pf.getRange('A1:F6').setValues([
      ['資產代碼', '部位說明', '槓桿倍數', '目前股數 / 單位', '即時參考價 (USD)', '目前市值 (USD)'],
      ['QQQ', 'Invesco QQQ (1x NDX)', 1, 100, '=GOOGLEFINANCE("NASDAQ:QQQ","price")', '=D2*E2'],
      ['QLD', 'ProShares Ultra QQQ (2x)', 2, 0, '=GOOGLEFINANCE("NYSEARCA:QLD","price")', '=D3*E3'],
      ['CASH', '美元現金 / SGOV 貨幣市場', 0, 20000, 1, '=D4*E4'],
      ['TOTAL', '投資組合總淨值 (USD)', '', '', '', '=SUM(F2:F4)'],
      ['ACTUAL_BETA', '目前實際有效 Beta 曝險', '', '', '', '=IF(F5>0,(F2*C2+F3*C3)/F5,0)'],
    ]);
    pf.getRange('A1:F1').setFontWeight('bold').setBackground('#1e3a5f').setFontColor('#ffffff');
    pf.getRange('F2:F5').setNumberFormat('#,##0.00');
    pf.getRange('F6').setNumberFormat('0.00%').setFontWeight('bold');
    pf.autoResizeColumns(1, 6);
  }

  // 2) Price_Feed 分頁（IRX / VXN / VIX / VIX3M + QQQ 230日歷史備援）
  let feed = ss.getSheetByName(CONFIG.SHEET_PRICE_FEED);
  if (!feed) {
    feed = ss.insertSheet(CONFIG.SHEET_PRICE_FEED);
    feed.getRange('A1:B5').setValues([
      ['指標', '最新數值 (GOOGLEFINANCE)'],
      ['IRX', '=IFERROR(GOOGLEFINANCE("INDEXCBOE:IRX","price"),"")'],
      ['VXN', '=IFERROR(GOOGLEFINANCE("INDEXCBOE:VXN","price"),"")'],
      ['VIX', '=IFERROR(GOOGLEFINANCE("INDEXCBOE:VIX","price"),"")'],
      ['VIX3M', '=IFERROR(GOOGLEFINANCE("INDEXCBOE:VIX3M","price"),"")'],
    ]);
    feed.getRange('D1').setValue('QQQ 近 230 日歷史收盤價 (自動更新，覆蓋 >= 130 交易日)');
    feed.getRange('D2').setFormula('=GOOGLEFINANCE("NASDAQ:QQQ","close",TODAY()-230,TODAY())');
    feed.getRange('A1:B1').setFontWeight('bold').setBackground('#1e3a5f').setFontColor('#ffffff');
    feed.getRange('D1').setFontWeight('bold').setBackground('#1e3a5f').setFontColor('#ffffff');
    feed.autoResizeColumns(1, 5);
  }

  // 3) Signal_Log 分頁
  let log = ss.getSheetByName(CONFIG.SHEET_SIGNAL_LOG);
  if (!log) {
    log = ss.insertSheet(CONFIG.SHEET_SIGNAL_LOG);
    const headers = [
      '執行時間 (Local)',
      '資料交易日',
      '策略模式',
      '基準收盤價',
      'HV_21d',
      'HV_125d',
      '有效波動率 σ_eff',
      '^IRX 利率 (年化)',
      '^IRX 來源',
      'VXN',
      '目標 Beta (w_t)',
      '目前 Beta (w_act)',
      '偏離幅度 Δw',
      '觸發狀態',
      '目標 QQQ%',
      '目標 QLD%',
      '目標 Cash%',
      '調倉建議明細',
    ];
    log.getRange(1, 1, 1, headers.length).setValues([headers]);
    log.getRange(1, 1, 1, headers.length)
      .setFontWeight('bold')
      .setBackground('#1e3a5f')
      .setFontColor('#ffffff');
    log.setFrozenRows(1);
    log.autoResizeColumns(1, headers.length);
  }

  Logger.log('setupSheets() 完成：已建立/確認 Portfolio、Price_Feed、Signal_Log。');
}

function createDailyTrigger() {
  const fnName = 'runDailyRebalanceSignal';
  ScriptApp.getProjectTriggers().forEach((t) => {
    if (t.getHandlerFunction() === fnName) {
      ScriptApp.deleteTrigger(t);
    }
  });
  ScriptApp.newTrigger(fnName)
    .timeBased()
    .everyDays(1)
    .atHour(6)
    .nearMinute(30)
    .inTimezone('Asia/Taipei')
    .create();
  Logger.log('已建立每日自動排程：06:30 Asia/Taipei 執行 runDailyRebalanceSignal()');
}

// ─────────────────────────────────────────────────────────────────────────────
// 1. 數據抓取函式（NDX/QQQ 日報酬 + 即時 ^IRX 利率 + 選配 VXN/VIX）
// ─────────────────────────────────────────────────────────────────────────────

function fetchMarketReturnSeries() {
  const minReturnsNeeded = CONFIG.LONG_WINDOW + 5;

  if (CONFIG.DATA_SOURCE === 'AUTO' || CONFIG.DATA_SOURCE === 'GITHUB') {
    const urls = [CONFIG.GITHUB_PAGES_NDX_URL, CONFIG.GITHUB_RAW_NDX_URL];
    for (let i = 0; i < urls.length; i++) {
      try {
        const res = _fetchFromGithubNdxCsv(urls[i], minReturnsNeeded);
        if (res && res.returns.length >= CONFIG.LONG_WINDOW) {
          const staleDays = _calendarDaysSince(res.latestDate);
          if (CONFIG.DATA_SOURCE === 'GITHUB' || staleDays <= CONFIG.MAX_STALE_CALENDAR_DAYS) {
            return res;
          }
          Logger.log(`GitHub NDX CSV 過舊 (${staleDays} 天)，切換備援 Price_Feed...`);
        }
      } catch (e) {
        Logger.log(`讀取 ${urls[i]} 失敗: ${e.message}`);
      }
    }
  }
  return _fetchFromSheetPriceFeed(minReturnsNeeded);
}

function _fetchFromGithubNdxCsv(url, limitCount) {
  const resp = UrlFetchApp.fetch(url, { muteHttpExceptions: true });
  if (resp.getResponseCode() !== 200) throw new Error(`HTTP ${resp.getResponseCode()}`);
  const lines = resp.getContentText('UTF-8').trim().split(/\r?\n/);
  if (lines.length < CONFIG.LONG_WINDOW + 2) throw new Error('CSV 筆數不足');

  const headers = lines[0].split(',').map((h) => h.trim().replace(/^"|"$/g, ''));
  const iDate = headers.indexOf('Date');
  const iClose = headers.indexOf('NDX_Close');
  const iRet = headers.indexOf('NDX_DailyReturn');
  if (iDate < 0 || iClose < 0 || iRet < 0) throw new Error('CSV 缺少必要欄位');

  const tailLines = lines.slice(Math.max(1, lines.length - (limitCount + 10)));
  const rows = [];
  for (let i = 0; i < tailLines.length; i++) {
    const cols = tailLines[i].split(',');
    if (cols.length <= Math.max(iDate, iClose, iRet)) continue;
    const d = cols[iDate].trim();
    const close = parseFloat(cols[iClose]);
    const retPct = parseFloat(cols[iRet]);
    if (!d || isNaN(close) || isNaN(retPct)) continue;
    rows.push({ date: d, close, ret: retPct / 100.0 });
  }
  if (rows.length < CONFIG.LONG_WINDOW) throw new Error(`有效日報酬筆數不足 (${rows.length})`);

  const sliced = rows.slice(-limitCount);
  const last = sliced[sliced.length - 1];
  return {
    source: 'GitHub CSV (NDX)',
    latestDate: last.date,
    latestClose: last.close,
    returns: sliced.map((r) => r.ret),
  };
}

function _fetchFromSheetPriceFeed(limitCount) {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const sheet = ss.getSheetByName(CONFIG.SHEET_PRICE_FEED);
  if (!sheet) throw new Error('找不到 Price_Feed 分頁，請先執行 setupSheets()。');

  const lastRow = sheet.getLastRow();
  if (lastRow < 4) throw new Error('Price_Feed 分頁尚無足夠歷史收盤價。');

  const raw = sheet.getRange(3, 4, lastRow - 2, 2).getValues();
  const valid = [];
  for (let i = 0; i < raw.length; i++) {
    const dVal = raw[i][0];
    const pVal = parseFloat(raw[i][1]);
    if (!dVal || isNaN(pVal) || pVal <= 0) continue;
    const dStr =
      dVal instanceof Date
        ? Utilities.formatDate(dVal, 'America/New_York', 'yyyy-MM-dd')
        : String(dVal).slice(0, 10);
    valid.push({ date: dStr, close: pVal });
  }
  if (valid.length < CONFIG.LONG_WINDOW + 1) {
    throw new Error(`Price_Feed QQQ 筆數不足 (${valid.length})`);
  }

  const returns = [];
  for (let i = 1; i < valid.length; i++) {
    returns.push(valid[i].close / valid[i - 1].close - 1.0);
  }
  const trimmed = returns.slice(-limitCount);
  const last = valid[valid.length - 1];
  return {
    source: 'Google Sheet (QQQ)',
    latestDate: last.date,
    latestClose: last.close,
    returns: trimmed,
  };
}

/**
 * 將 ^IRX 報價正規化為小數年利率（例如 4.25 或 42.5 → 0.0425）。
 */
function normalizeIrxDecimal(rawVal) {
  const n = parseFloat(rawVal);
  if (isNaN(n) || n < -2 || n > 250) return null;
  const pct = n > 25 ? n / 10.0 : n;
  return Math.max(0.0, pct / 100.0);
}

/**
 * 讀取最新 ^IRX 13 週美債利率（三層自動容錯）：
 *   1) Yahoo Finance ^IRX 即時 API
 *   2) 本專案 GitHub `data/irx_history.csv`（每日由 GitHub Actions 自動更新）
 *   3) Google Sheet `Price_Feed` 儲存格 (`INDEXCBOE:IRX`)
 *   4) CONFIG.DEFAULT_RF_ANNUAL 保守備援
 * @returns {{rfAnnual: number, date: string, source: string}}
 */
function fetchLatestIrxRate() {
  // 1) Yahoo Finance 即時 ^IRX
  const yf = _fetchYahooLastCloseWithDate('^IRX');
  if (yf && yf.close !== null) {
    const dec = normalizeIrxDecimal(yf.close);
    if (dec !== null) {
      return { rfAnnual: dec, date: yf.date || '', source: 'Yahoo ^IRX (即時)' };
    }
  }

  // 2) 本專案 GitHub data/irx_history.csv
  const irxUrls = [CONFIG.GITHUB_PAGES_IRX_URL, CONFIG.GITHUB_RAW_IRX_URL];
  for (let i = 0; i < irxUrls.length; i++) {
    try {
      const resp = UrlFetchApp.fetch(irxUrls[i], { muteHttpExceptions: true });
      if (resp.getResponseCode() !== 200) continue;
      const lines = resp.getContentText('UTF-8').trim().split(/\r?\n/);
      if (lines.length < 2) continue;
      const headers = lines[0].split(',').map((h) => h.trim());
      const iDate = headers.indexOf('Date');
      const iPct = headers.indexOf('IRX_Annual_Pct');
      if (iDate < 0 || iPct < 0) continue;
      for (let r = lines.length - 1; r >= 1; r--) {
        const cols = lines[r].split(',');
        const dec = normalizeIrxDecimal(cols[iPct]);
        if (dec !== null) {
          return { rfAnnual: dec, date: cols[iDate].trim(), source: 'GitHub irx_history.csv' };
        }
      }
    } catch (e) {
      Logger.log(`讀取 ${irxUrls[i]} 失敗: ${e.message}`);
    }
  }

  // 3) Google Sheet Price_Feed (INDEXCBOE:IRX)
  try {
    const ss = SpreadsheetApp.getActiveSpreadsheet();
    const feed = ss.getSheetByName(CONFIG.SHEET_PRICE_FEED);
    if (feed) {
      const rows = feed.getRange('A2:B5').getValues();
      const irxRow = rows.find((r) => String(r[0]).trim().toUpperCase() === 'IRX');
      if (irxRow) {
        const dec = normalizeIrxDecimal(irxRow[1]);
        if (dec !== null) {
          return { rfAnnual: dec, date: '', source: 'Sheet GOOGLEFINANCE(IRX)' };
        }
      }
    }
  } catch (e) {
    Logger.log(`讀取 Sheet IRX 失敗: ${e.message}`);
  }

  return {
    rfAnnual: CONFIG.DEFAULT_RF_ANNUAL,
    date: '',
    source: 'CONFIG 預設值',
  };
}

function fetchLatestVolatilityIndices() {
  let vxn = null;
  let vix = null;
  let vix3m = null;

  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const feed = ss.getSheetByName(CONFIG.SHEET_PRICE_FEED);
  if (feed) {
    const rows = feed.getRange('A2:B5').getValues();
    const getByKey = (k) => {
      const row = rows.find((r) => String(r[0]).trim().toUpperCase() === k);
      if (!row) return null;
      const n = parseFloat(row[1]);
      return isNaN(n) || n <= 0 ? null : n;
    };
    vxn = getByKey('VXN');
    vix = getByKey('VIX');
    vix3m = getByKey('VIX3M');
  }

  if (vxn === null) vxn = _fetchYahooLastCloseWithDate('^VXN')?.close ?? null;
  if (vix === null) vix = _fetchYahooLastCloseWithDate('^VIX')?.close ?? null;
  if (vix3m === null) vix3m = _fetchYahooLastCloseWithDate('^VIX3M')?.close ?? null;

  return { vxn, vix, vix3m };
}

function _fetchYahooLastCloseWithDate(ticker) {
  try {
    const url = `https://query1.finance.yahoo.com/v8/finance/chart/${encodeURIComponent(ticker)}?range=5d&interval=1d`;
    const resp = UrlFetchApp.fetch(url, {
      muteHttpExceptions: true,
      headers: { 'User-Agent': 'Mozilla/5.0' },
    });
    if (resp.getResponseCode() !== 200) return null;
    const json = JSON.parse(resp.getContentText('UTF-8'));
    const res0 = json?.chart?.result?.[0];
    const closes = res0?.indicators?.quote?.[0]?.close || [];
    const ts = res0?.timestamp || [];
    for (let i = closes.length - 1; i >= 0; i--) {
      if (closes[i] !== null && !isNaN(closes[i])) {
        const dStr = ts[i]
          ? Utilities.formatDate(new Date(ts[i] * 1000), 'America/New_York', 'yyyy-MM-dd')
          : '';
        return { close: Number(closes[i]), date: dStr };
      }
    }
  } catch (e) {
    Logger.log(`Yahoo ${ticker} 抓取失敗: ${e.message}`);
  }
  return null;
}

// ─────────────────────────────────────────────────────────────────────────────
// 2. 雙窗口波動率與目標曝險訊號計算（Rate-Kelly / Moreira-Muir / Lo Dual）
// ─────────────────────────────────────────────────────────────────────────────

function computeAnnualizedVol(returns, window) {
  if (returns.length < window) {
    throw new Error(`報酬序列長度 ${returns.length} 小於計算窗口 ${window}`);
  }
  const slice = returns.slice(-window);
  let sum = 0;
  for (let i = 0; i < window; i++) sum += slice[i];
  const mean = sum / window;

  let sqSum = 0;
  for (let i = 0; i < window; i++) {
    const diff = slice[i] - mean;
    sqSum += diff * diff;
  }
  return Math.sqrt(sqSum / (window - 1)) * Math.sqrt(252);
}

/**
 * 計算目標有效 Beta 曝險 w_t 並轉換為無融資 QQQ / QLD / Cash 目標比例。
 */
function computeTargetAllocation(hv21, hv125, irxInfo, volIdx) {
  const sigmaRaw = CONFIG.WINDOW_MODE === 'DUAL_MAX' ? Math.max(hv21, hv125) : hv21;
  const sigmaEff = Math.max(sigmaRaw, 0.05);
  const varEff = sigmaEff * sigmaEff;
  const rfAnn = irxInfo.rfAnnual;

  let rawTarget = 0.0;
  if (CONFIG.STRATEGY_MODE === 'RATE_KELLY_ASYM') {
    // 融資利差非對稱 Rate-Kelly：
    //   w <= 1.0 用 (μ0 - rf) / σ²；超過 1.0× 改扣除融資利差 (μ0 - rf - spread) / σ²
    const wCash = Math.max(0.0, (CONFIG.KELLY_FRACTION * (CONFIG.MU_LONG_RUN - rfAnn)) / varEff);
    if (wCash <= 1.0) {
      rawTarget = wCash;
    } else {
      const wLev = (CONFIG.KELLY_FRACTION * (CONFIG.MU_LONG_RUN - rfAnn - CONFIG.BORROW_SPREAD)) / varEff;
      rawTarget = Math.max(1.0, wLev);
    }
  } else if (CONFIG.STRATEGY_MODE === 'MM_INV_VAR') {
    rawTarget = CONFIG.MM_CONST_C / varEff;
  } else {
    // LO_DUAL
    rawTarget = CONFIG.LO_SIGMA_TARGET / Math.max(sigmaRaw, 0.01);
  }

  let effLmax = CONFIG.L_MAX;
  let overlayNote = '正常';

  if (CONFIG.ENABLE_VXN_OVERLAY && volIdx.vxn !== null) {
    if (volIdx.vxn > CONFIG.VXN_PANIC_THRESHOLD) {
      effLmax = Math.min(effLmax, CONFIG.VXN_PANIC_CAP);
      overlayNote = `VXN 恐慌保護 (>${CONFIG.VXN_PANIC_THRESHOLD}，上限 ${(effLmax * 100).toFixed(0)}%)`;
    } else if (volIdx.vxn > CONFIG.VXN_WARN_THRESHOLD) {
      effLmax = Math.min(effLmax, 1.0);
      rawTarget *= CONFIG.VXN_WARN_MULTIPLIER;
      overlayNote = `VXN 高波動減速 (>${CONFIG.VXN_WARN_THRESHOLD}，禁槓桿×${CONFIG.VXN_WARN_MULTIPLIER})`;
    }
  }

  const targetBeta = Math.max(0.0, Math.min(effLmax, rawTarget));

  let targetQqqPct = 0;
  let targetQldPct = 0;
  let targetCashPct = 0;
  if (targetBeta <= 1.0) {
    targetQqqPct = targetBeta;
    targetQldPct = 0.0;
    targetCashPct = 1.0 - targetBeta;
  } else {
    targetQqqPct = Math.max(0.0, 2.0 - targetBeta);
    targetQldPct = Math.min(1.0, targetBeta - 1.0);
    targetCashPct = 0.0;
  }

  return {
    sigmaEff: sigmaRaw,
    targetBeta,
    targetQqqPct,
    targetQldPct,
    targetCashPct,
    overlayNote,
  };
}

function readCurrentPortfolio() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const pf = ss.getSheetByName(CONFIG.SHEET_PORTFOLIO);
  if (!pf) throw new Error('找不到 Portfolio 分頁，請先執行 setupSheets()。');

  const rows = pf.getRange('A2:F4').getValues();
  const findRow = (sym) =>
    rows.find((r) => String(r[0]).trim().toUpperCase() === sym) || [sym, '', 0, 0, 1, 0];

  const rQqq = findRow('QQQ');
  const rQld = findRow('QLD');
  const rCash = findRow('CASH');

  const qqqPrice = Number(rQqq[4]) || 0;
  const qldPrice = Number(rQld[4]) || 0;
  const qqqVal = Number(rQqq[5]) || (Number(rQqq[3]) || 0) * qqqPrice;
  const qldVal = Number(rQld[5]) || (Number(rQld[3]) || 0) * qldPrice;
  const cashVal = Number(rCash[5]) || Number(rCash[3]) || 0;

  const totalNav = qqqVal + qldVal + cashVal;
  const actualBeta = totalNav > 0 ? (qqqVal * 1.0 + qldVal * 2.0) / totalNav : 0.0;

  return { qqqPrice, qldPrice, qqqVal, qldVal, cashVal, totalNav, actualBeta };
}

function buildTradePlan(pf, alloc) {
  const tgtQqqVal = pf.totalNav * alloc.targetQqqPct;
  const tgtQldVal = pf.totalNav * alloc.targetQldPct;
  const tgtCashVal = pf.totalNav * alloc.targetCashPct;

  const dQqq = tgtQqqVal - pf.qqqVal;
  const dQld = tgtQldVal - pf.qldVal;
  const dCash = tgtCashVal - pf.cashVal;

  const fmtLeg = (name, deltaVal, price) => {
    const sign = deltaVal >= 0 ? '買進' : '賣出';
    const absVal = Math.abs(deltaVal);
    if (absVal < 1.0) return `${name}: 不動`;
    const sharesStr = price > 1 ? ` (約 ${(absVal / price).toFixed(2)} 股)` : '';
    return `${name} ${sign} $${absVal.toFixed(0)}${sharesStr}`;
  };

  return {
    tgtQqqVal,
    tgtQldVal,
    tgtCashVal,
    dQqq,
    dQld,
    dCash,
    summary: [
      fmtLeg('QQQ', dQqq, pf.qqqPrice),
      fmtLeg('QLD', dQld, pf.qldPrice),
      `現金/SGOV ${dCash >= 0 ? '+' : '-'}$${Math.abs(dCash).toFixed(0)}`,
    ].join(' | '),
  };
}

// ─────────────────────────────────────────────────────────────────────────────
// 3. 主執行流程：寫入 Signal_Log ＋ 突破 ±15% 死區時寄發通知
// ─────────────────────────────────────────────────────────────────────────────

function runDailyRebalanceSignal() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  if (!ss.getSheetByName(CONFIG.SHEET_SIGNAL_LOG) || !ss.getSheetByName(CONFIG.SHEET_PORTFOLIO)) {
    setupSheets();
  }

  const mkt = fetchMarketReturnSeries();
  const irxInfo = fetchLatestIrxRate();
  const volIdx = fetchLatestVolatilityIndices();
  const hv21 = computeAnnualizedVol(mkt.returns, CONFIG.SHORT_WINDOW);
  const hv125 = computeAnnualizedVol(mkt.returns, CONFIG.LONG_WINDOW);
  const alloc = computeTargetAllocation(hv21, hv125, irxInfo, volIdx);
  const pf = readCurrentPortfolio();

  const deltaBeta = alloc.targetBeta - pf.actualBeta;
  const triggered = Math.abs(deltaBeta) >= CONFIG.NO_TRADE_BAND;
  const statusLabel = triggered ? 'TRIGGER_REBALANCE' : 'HOLD_IN_BAND';
  const tradePlan = buildTradePlan(pf, alloc);

  const nowStr = Utilities.formatDate(new Date(), Session.getScriptTimeZone(), 'yyyy-MM-dd HH:mm:ss');
  const actionText = triggered
    ? `${tradePlan.summary} [${alloc.overlayNote}]`
    : `維持現狀 (偏離 ${(deltaBeta * 100).toFixed(2)}% 未達 ±${(CONFIG.NO_TRADE_BAND * 100).toFixed(0)}% 死區) [${alloc.overlayNote}]`;

  const logRow = [
    nowStr,
    mkt.latestDate,
    CONFIG.STRATEGY_MODE,
    mkt.latestClose,
    hv21,
    hv125,
    alloc.sigmaEff,
    irxInfo.rfAnnual,
    irxInfo.source,
    volIdx.vxn !== null ? volIdx.vxn : 'N/A',
    alloc.targetBeta,
    pf.actualBeta,
    deltaBeta,
    statusLabel,
    alloc.targetQqqPct,
    alloc.targetQldPct,
    alloc.targetCashPct,
    actionText,
  ];

  _appendOrUpdateLog(ss.getSheetByName(CONFIG.SHEET_SIGNAL_LOG), logRow, mkt.latestDate);

  if (triggered || CONFIG.ALWAYS_NOTIFY) {
    const payload = {
      nowStr,
      mkt,
      irxInfo,
      volIdx,
      hv21,
      hv125,
      alloc,
      pf,
      deltaBeta,
      triggered,
      tradePlan,
      actionText,
    };
    sendEmailAlert(payload);
    if (CONFIG.WEBHOOK_URL) {
      sendWebhookAlert(payload);
    }
  }

  Logger.log(
    `[${mkt.latestDate}] ${CONFIG.STRATEGY_MODE} ${statusLabel} | ^IRX=${(irxInfo.rfAnnual * 100).toFixed(2)}% (${irxInfo.source}) | ` +
      `HV21=${(hv21 * 100).toFixed(2)}% HV125=${(hv125 * 100).toFixed(2)}% | ` +
      `Target=${(alloc.targetBeta * 100).toFixed(1)}% Actual=${(pf.actualBeta * 100).toFixed(1)}%`
  );
}

function _appendOrUpdateLog(sheet, rowValues, dataDate) {
  const lastRow = sheet.getLastRow();
  let targetRow = lastRow + 1;

  if (!CONFIG.ALLOW_DUPLICATE_DATE_LOG && lastRow >= 2) {
    const prevDate = String(sheet.getRange(lastRow, 2).getValue()).slice(0, 10);
    if (prevDate === dataDate) targetRow = lastRow;
  }

  sheet.getRange(targetRow, 1, 1, rowValues.length).setValues([rowValues]);
  sheet.getRange(targetRow, 4).setNumberFormat('#,##0.00');
  sheet.getRange(targetRow, 5, 1, 4).setNumberFormat('0.00%');
  sheet.getRange(targetRow, 11, 1, 3).setNumberFormat('0.00%');
  sheet.getRange(targetRow, 15, 1, 3).setNumberFormat('0.0%');

  const statusCell = sheet.getRange(targetRow, 14);
  if (rowValues[13] === 'TRIGGER_REBALANCE') {
    statusCell.setBackground('#7f1d1d').setFontColor('#fca5a5').setFontWeight('bold');
  } else {
    statusCell.setBackground('#14532d').setFontColor('#4ade80').setFontWeight('normal');
  }
}

// ─────────────────────────────────────────────────────────────────────────────
// 4. 通知模組：MailApp Email & 選配 Webhook (Discord / Slack / Generic)
// ─────────────────────────────────────────────────────────────────────────────

function sendEmailAlert(p) {
  const recipient = CONFIG.EMAIL_TO || Session.getActiveUser().getEmail();
  if (!recipient) return;

  const pct = (v) => `${(v * 100).toFixed(2)}%`;
  const tag = p.triggered ? '【觸發調倉】' : '【日常摘要】';
  const subject = `${CONFIG.EMAIL_SUBJECT_PREFIX} ${tag} ${p.mkt.latestDate} 目標曝險 ${pct(p.alloc.targetBeta)} (Δ ${pct(p.deltaBeta)})`;

  const htmlBody = `
    <div style="font-family:Segoe UI,Roboto,sans-serif;max-width:640px;color:#1e293b;line-height:1.6">
      <h2 style="color:${p.triggered ? '#dc2626' : '#2563eb'};margin-bottom:8px">
        ${tag} NDX 利率感知非對稱凱利訊號 (${p.mkt.latestDate})
      </h2>
      <p style="font-size:13px;color:#475569">
        策略模式：<strong>${CONFIG.STRATEGY_MODE}</strong>（${CONFIG.WINDOW_MODE}）｜
        μ0=${pct(CONFIG.MU_LONG_RUN)} ｜ 利差=${pct(CONFIG.BORROW_SPREAD)} ｜ 上限 L=${CONFIG.L_MAX.toFixed(2)}x ｜ 死區 δ=±${pct(CONFIG.NO_TRADE_BAND)}
      </p>
      <table style="width:100%;border-collapse:collapse;margin:12px 0;font-size:13px">
        <tr style="background:#f1f5f9"><th style="text-align:left;padding:6px">指標</th><th style="text-align:right;padding:6px">數值</th></tr>
        <tr><td style="padding:6px;border-bottom:1px solid #e2e8f0">行情來源 / 收盤價</td><td style="padding:6px;text-align:right;border-bottom:1px solid #e2e8f0">${p.mkt.source} / ${p.mkt.latestClose.toFixed(2)}</td></tr>
        <tr><td style="padding:6px;border-bottom:1px solid #e2e8f0">^IRX 即時年利率 / 來源</td><td style="padding:6px;text-align:right;border-bottom:1px solid #e2e8f0"><strong>${pct(p.irxInfo.rfAnnual)}</strong> (${p.irxInfo.source})</td></tr>
        <tr><td style="padding:6px;border-bottom:1px solid #e2e8f0">HV_21d / HV_125d / 有效波動率</td><td style="padding:6px;text-align:right;border-bottom:1px solid #e2e8f0">${pct(p.hv21)} / ${pct(p.hv125)} / <strong>${pct(p.alloc.sigmaEff)}</strong></td></tr>
        <tr><td style="padding:6px;border-bottom:1px solid #e2e8f0">目前實際 Beta → 目標 Beta</td><td style="padding:6px;text-align:right;border-bottom:1px solid #e2e8f0">${pct(p.pf.actualBeta)} → <strong>${pct(p.alloc.targetBeta)}</strong> (Δ ${pct(p.deltaBeta)})</td></tr>
        <tr><td style="padding:6px;border-bottom:1px solid #e2e8f0">目前投資組合總淨值</td><td style="padding:6px;text-align:right;border-bottom:1px solid #e2e8f0">$${p.pf.totalNav.toFixed(2)}</td></tr>
      </table>

      <h3 style="margin:14px 0 6px;font-size:14px">建議目標配置與調倉指令</h3>
      <table style="width:100%;border-collapse:collapse;font-size:13px">
        <tr style="background:#f1f5f9">
          <th style="text-align:left;padding:6px">標的</th>
          <th style="text-align:right;padding:6px">目標比例</th>
          <th style="text-align:right;padding:6px">目前市值</th>
          <th style="text-align:right;padding:6px">目標市值</th>
          <th style="text-align:right;padding:6px">建議買賣金額</th>
        </tr>
        <tr>
          <td style="padding:6px;border-bottom:1px solid #e2e8f0"><strong>QQQ (1×)</strong></td>
          <td style="padding:6px;text-align:right;border-bottom:1px solid #e2e8f0">${pct(p.alloc.targetQqqPct)}</td>
          <td style="padding:6px;text-align:right;border-bottom:1px solid #e2e8f0">$${p.pf.qqqVal.toFixed(0)}</td>
          <td style="padding:6px;text-align:right;border-bottom:1px solid #e2e8f0">$${p.tradePlan.tgtQqqVal.toFixed(0)}</td>
          <td style="padding:6px;text-align:right;border-bottom:1px solid #e2e8f0;font-weight:bold">${p.tradePlan.dQqq >= 0 ? '+' : '-'}$${Math.abs(p.tradePlan.dQqq).toFixed(0)}</td>
        </tr>
        <tr>
          <td style="padding:6px;border-bottom:1px solid #e2e8f0"><strong>QLD (2×)</strong></td>
          <td style="padding:6px;text-align:right;border-bottom:1px solid #e2e8f0">${pct(p.alloc.targetQldPct)}</td>
          <td style="padding:6px;text-align:right;border-bottom:1px solid #e2e8f0">$${p.pf.qldVal.toFixed(0)}</td>
          <td style="padding:6px;text-align:right;border-bottom:1px solid #e2e8f0">$${p.tradePlan.tgtQldVal.toFixed(0)}</td>
          <td style="padding:6px;text-align:right;border-bottom:1px solid #e2e8f0;font-weight:bold">${p.tradePlan.dQld >= 0 ? '+' : '-'}$${Math.abs(p.tradePlan.dQld).toFixed(0)}</td>
        </tr>
        <tr>
          <td style="padding:6px;border-bottom:1px solid #e2e8f0"><strong>Cash / SGOV</strong></td>
          <td style="padding:6px;text-align:right;border-bottom:1px solid #e2e8f0">${pct(p.alloc.targetCashPct)}</td>
          <td style="padding:6px;text-align:right;border-bottom:1px solid #e2e8f0">$${p.pf.cashVal.toFixed(0)}</td>
          <td style="padding:6px;text-align:right;border-bottom:1px solid #e2e8f0">$${p.tradePlan.tgtCashVal.toFixed(0)}</td>
          <td style="padding:6px;text-align:right;border-bottom:1px solid #e2e8f0;font-weight:bold">${p.tradePlan.dCash >= 0 ? '+' : '-'}$${Math.abs(p.tradePlan.dCash).toFixed(0)}</td>
        </tr>
      </table>

      <p style="margin-top:12px;padding:10px;background:#eff6ff;border-left:4px solid #2563eb;font-size:13px">
        <strong>執行摘要：</strong>${p.actionText}
      </p>
      <p style="font-size:11px;color:#94a3b8;margin-top:12px">
        執行時間：${p.nowStr} · 本訊號由 Google Apps Script 自動計算，僅供研究與紀錄參考。
      </p>
    </div>
  `;

  MailApp.sendEmail({
    to: recipient,
    subject,
    body: `${subject}\n\n${p.actionText}\n^IRX=${pct(p.irxInfo.rfAnnual)}, HV21=${pct(p.hv21)}, HV125=${pct(p.hv125)}, Target=${pct(p.alloc.targetBeta)}, Actual=${pct(p.pf.actualBeta)}`,
    htmlBody,
  });
}

function sendWebhookAlert(p) {
  const pct = (v) => `${(v * 100).toFixed(1)}%`;
  const msg = [
    `📊 **NDX Rate-Kelly 訊號 (${p.mkt.latestDate})** — ${p.triggered ? '🚨 觸發調倉' : '✅ 維持現狀'}`,
    `• ^IRX: ${pct(p.irxInfo.rfAnnual)} | HV21: ${pct(p.hv21)} | HV125: ${pct(p.hv125)}`,
    `• Beta: ${pct(p.pf.actualBeta)} → **${pct(p.alloc.targetBeta)}** (Δ ${pct(p.deltaBeta)})`,
    `• 目標配置: QQQ ${pct(p.alloc.targetQqqPct)} / QLD ${pct(p.alloc.targetQldPct)} / Cash ${pct(p.alloc.targetCashPct)}`,
    `• 指令: ${p.actionText}`,
  ].join('\n');

  let bodyObj;
  if (CONFIG.WEBHOOK_FORMAT === 'DISCORD') bodyObj = { content: msg };
  else if (CONFIG.WEBHOOK_FORMAT === 'SLACK') bodyObj = { text: msg };
  else bodyObj = { date: p.mkt.latestDate, triggered: p.triggered, irx: p.irxInfo.rfAnnual, hv21: p.hv21, hv125: p.hv125, targetBeta: p.alloc.targetBeta, actualBeta: p.pf.actualBeta, summary: p.actionText };

  UrlFetchApp.fetch(CONFIG.WEBHOOK_URL, {
    method: 'post',
    contentType: 'application/json',
    payload: JSON.stringify(bodyObj),
    muteHttpExceptions: true,
  });
}

function _calendarDaysSince(isoDateStr) {
  const parts = isoDateStr.split('-').map(Number);
  if (parts.length !== 3) return 999;
  const d = new Date(parts[0], parts[1] - 1, parts[2]);
  return Math.floor((Date.now() - d.getTime()) / (1000 * 60 * 60 * 24));
}
