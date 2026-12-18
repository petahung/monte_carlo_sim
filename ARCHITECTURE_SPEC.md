# System Architecture Specification (GitHub + GAS + StockerX + PWA/Widget)

> Scope: Personal quantitative strategy research, signal calculation, notification, and portfolio tracking.
> Execution Mode: Option B — Semi-automated portfolio sync via StockerX unencrypted CSV export to Google Drive.

## 1. High-Level Architecture (4 Layers)

1. **Research & Backtest Layer (Local / Antigravity / Claude Code)**
   - Constitution: `STRATEGY_BENCHMARK_SPEC.md` (Phase 1–4 gates, parameter freeze).
   - Engine: Experiment 0 (dividend/swap spread calibration), Experiment 2 (KF / Dual HV estimator quality), Stationary Block Bootstrap (1,000 paths).
   - Output: `reports/` and `reports/LESSONS_LEARNED.md` (frozen formulas & constants referenced by GitHub Pages and GAS).

2. **GitHub Cloud Layer (`petahung/monte_carlo_sim`)**
   - `GitHub Actions` (daily schedule): fetches `NDX`, `^IRX`, `^VXN`, `QQQ`, `QLD` (and optional `TWD=X` / TW proxies).
   - `data/` (CSV/JSON): **single source of truth** for market data & public baseline series. Zero PII, zero API keys.
   - `GitHub Pages` (Static Frontend + PWA): Monte Carlo simulator, manual parameter tuning, `manifest.json` + icons (`192x192`, `512x512`).

3. **Google Cloud Execution Layer (GAS + Google Sheets + Google Drive)**
   - Deployed via `clasp` (code only; secrets excluded).
   - **Google Drive Sync Folder (`StockerX_Imports/`):**
     - Receives unencrypted CSV exports from StockerX.
     - Processed files are moved to `StockerX_Imports/processed/` (or marked by `FILE_ID` + timestamp in `Script Properties` to prevent double counting).
   - **Google Sheets (Data & Config Hub):**
     - `Config` tab: strategy parameters (`mu`, `k`, `L_max`, `delta`, `slippage_bps`, `spread`).
     - `Portfolio` tab: current share holdings (`QQQ`, `QLD`, `00662`, `00670L`, etc.) and cash balance, **auto-updated by `syncPortfolioFromDrive_()`**.
     - `State` tab: recursive filter state (`last_date`, `x_hat`, `P`, `expanding_mean_log_vol`) for non-trading-day guards & continuity.
   - **Script Properties (`PropertiesService.getScriptProperties()`):**
     - Stores all secrets (`BOT_TOKEN`, `WEBHOOK_URL`, `WIDGET_TOKEN`, `STOCKERX_FOLDER_ID`, `LAST_PROCESSED_FILE_ID`).
   - **GAS Daily Trigger:**
     1. Run `syncPortfolioFromDrive_()` to ingest any new StockerX CSV and update `Portfolio`.
     2. Fetch `t-1` close data from GitHub `data/` raw URL via `UrlFetchApp` (do NOT re-scrape Yahoo Finance).
     3. Check `last_date` in `State` (exit silently on market holidays / stale data).
     4. Update recursive filter state, compute `target_beta`, compare with `actual_beta` from `Portfolio` against dead-zone `delta`.
     5. Send alert only if `|target_beta - actual_beta| >= delta` or guardrail triggers.
     6. Write updated state back to `State`.
   - **GAS Web App `doGet()`:**
     - Protected by optional query token (`WIDGET_TOKEN`).
     - Returns minimal read-only JSON (NO total asset value or share counts).

4. **User Interface & Notification Layer**
   - Push Alerts (Telegram / Discord / Email): conditional rebalance notification with target beta & suggested allocation ratio.
   - Home Screen Widget (iOS Scriptable / Android KWGT): polls `doGet()` read-only JSON.
   - Manual Loop: user executes trade at broker -> records trade in StockerX -> exports unencrypted CSV to Google Drive `StockerX_Imports/`.

## 2. Data Contracts

### 2.1 `doGet()` Minimal JSON Response
```json
{
  "date": "2026-12-17",
  "target_beta": 1.25,
  "actual_beta": 1.10,
  "rebalance": true,
  "data_stale": false
}
```

### 2.2 StockerX CSV Ingestion Rules (`syncPortfolioFromDrive_()`)
- Encoding: support `UTF-8` (verify BOM stripping; handle Big5 fallback only if confirmed needed by real sample).
- Parsing: use `Utilities.parseCsv()`.
- Deduplication: track processed `FILE_ID`s or trade IDs/timestamps in `Script Properties` before modifying `Portfolio`.
- Write Strategy: prefer full-snapshot overwrite over incremental append if StockerX export contains full holdings; if transaction-log format, aggregate deterministically by ticker and reconcile against latest timestamp.
- Error Handling: on missing columns or parse failure, do NOT overwrite `Portfolio`; log error and send failure alert.

## 3. Security & Responsibility Boundaries

- **Antigravity / Code Agent Responsibilities:**
  - Implement Phase 1–4 backtest scripts & `reports/LESSONS_LEARNED.md`.
  - Refactor `.gs` files to read tokens strictly via `PropertiesService`.
  - Implement `syncPortfolioFromDrive_()`, trading-day guard, and `doGet()`.
  - Add PWA `manifest.json` + icons to GitHub Pages.
  - Run `clasp push` for code updates.
- **User Manual Responsibilities (Never delegate secrets to repo or agent):**
  - Create/populate `Script Properties` values (`BOT_TOKEN`, `WEBHOOK_URL`, `WIDGET_TOKEN`, `STOCKERX_FOLDER_ID`) in GAS web UI.
  - Rotate any token previously committed in Git history.
  - Complete initial Google OAuth consent & configure time-driven Triggers.
  - Provide one sanitized sample StockerX export CSV (column headers + 1–2 dummy rows) before Antigravity codes the parser.
