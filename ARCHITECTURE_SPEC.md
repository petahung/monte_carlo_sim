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
   - Deployed automatically via GitHub Actions + `clasp@2.4.2` (code only; secrets excluded).
   - **Google Drive Sync Folder (`StockerXFolderID`, e.g. `StockerX/`):**
     - Receives unencrypted `<Account>-YYYYMMDD.csv` exports from StockerX.
     - Deduplicated per account via `LastTranslatedFileID_<Account>` in `Script Properties` to prevent double processing.
   - **Google Sheets (Data & Config Hub):**
     - `MainSheetID` (Primary Spreadsheet): holds `Config` tab (strategy parameters `mu`, `kelly_k`, `spread`, `l_max`, `deadband`, `mm_c`, `sr_target`, `lo_vol_target`, `lo_l_max`, `RebalAssets`, `DefBuyAssets`, `ExcludeAssets`, `MinTradeNtd`), `State` tab (`last_date`, `rf_ann`, `sigma_dual`, `sigma_kf_sb`, `vxn`, `vxn_date`, `data_stale`, recursive filter continuity), and per-account monitoring tabs (`Acct1`, etc.).
     - `StockerXOutputSheetID` (Dedicated Translated Allocation Spreadsheet): auto-created in `StockerXFolderID` if unset and updated by `syncPortfolioFromDrive_()` / `buildStockerXAllocationSheet()`. Splits `District = CRYPTO` into a separate `Crypto` tab while preserving manual cash and off-brokerage loan rows — **never overwrites `MainSheetID`**.
   - **Script Properties (`PropertiesService.getScriptProperties()`):**
     - Stores all secrets and IDs (`LineAccessToken`, `MainSheetID`, `LogBetaSheetID`, `<Account>LineID`, optional `<Account>SheetID`, `AlertEmail`, `WidgetToken`, `StockerXFolderID`, `StockerXOutputSheetID`, and auto-managed `LastTranslatedFileID_<Account>`, `LastHealthNotifiedKey`). See [`gas/README.md` §1](./gas/README.md#1-指令碼屬性script-properties對照表) for the complete key reference.
   - **GAS Daily Trigger:**
     1. Run `syncPortfolioFromDrive_()` to ingest any new StockerX CSV and update `StockerXOutputSheetID` (splitting `CRYPTO` into a separate tab while preserving manual cash/off-brokerage loan balances).
     2. Fetch `t-1` close data from GitHub `data/ndx_leveraged.csv`, `data/vxn_history.csv`, and quarterly `data/strategy_health_latest.json` raw URLs via `UrlFetchApp` (do NOT re-scrape Yahoo Finance).
     3. Check `last_date` in `State` (flag `data_stale` if older than 5 calendar days).
     4. Update unadjusted ex-ante `KF-Smooth↑` & `Dual-HV` state, compute `target_beta`, compare with `actual_beta` against dead-zone `delta` (if `CurrentBeta` is non-finite / `#N/A`, send active anomaly alert instead of silently skipping).
     5. Send daily overview (with 1-line strategy health status) and, when `data/strategy_health_latest.json` updates or changes status (`LastHealthNotifiedKey` deduped), push the detailed quarterly health diagnostic card to primary LINE; send private LINE/Email rebalance alerts if any configured rule triggers, appending a currency-segregated multi-asset suggested share plan (`RebalAssets`, `DefBuyAssets`, `ExcludeAssets`, `MinTradeNtd`; forbids selling 2×/3× to buy 1×), `σ_KF` vs. `VXN` lag warning, and separate portfolio vs. market dates.
     6. Write updated state back to `State`.
   - **GAS CI/CD & Security Discipline:** Automated via `.github/workflows/deploy_gas.yml` (V8 parity tests + security/PII scan + `clasp@2.4.2 push --force` with silent-failure exit guard on `main` pushes). Never log `Script Properties`; see [`reports/LESSONS_LEARNED.md` §5.1](./reports/LESSONS_LEARNED.md#51-gas--cicd-operational-security-lessons-2026-12-21).
   - **GAS Web App `doGet()`:**
     - Protected by optional query token (`WidgetToken`).
     - Returns minimal read-only JSON (NO total asset value, NO share counts, NO trade suggestions).

4. **User Interface & Notification Layer**
   - Push Alerts (LINE / Email): conditional rebalance notification with target beta, allocation hint, and private multi-asset suggested trade share counts.
   - Home Screen Widget (iOS Scriptable / Android KWGT): polls `doGet()` read-only JSON.
   - Manual Loop: user executes trade at broker -> records trade in StockerX -> exports unencrypted `<Account>-YYYYMMDD.csv` to Google Drive (`StockerXFolderID`).

## 2. Data Contracts

### 2.1 `doGet()` Minimal JSON Response
```json
{
  "date": "2026-12-17",
  "account": "Acct1",
  "target_beta": 1.25,
  "actual_beta": 1.10,
  "rebalance": true,
  "data_stale": false,
  "rules": []
}
```
*(Strictly read-only status fields: `rules` contains only per-rule code/target/trigger status; never returns total asset value, share counts, or trade suggestions.)*

### 2.2 StockerX CSV Ingestion Rules (`syncPortfolioFromDrive_()`)
- Encoding: support `UTF-8` (with BOM stripping; Big5 fallback only if confirmed needed).
- Parsing: use `Utilities.parseCsv()` + `parseStockerXRows_()` transaction-log aggregator (supports ragged 10/14/15-col rows and all 7 StockerX types: `Buy`, `Sell`, `DividendShare`, `DividendCash`, `Cash`, `CashConvert`, `Fee`).
- Deduplication: track per-account `LastTranslatedFileID_<Account>` in `Script Properties` before modifying `StockerXOutputSheetID`.
- Write Strategy: deterministically aggregate holdings by ticker and write to the dedicated `StockerXOutputSheetID` spreadsheet (splitting `CRYPTO` into its own tab and preserving manual cash/loan rows); never overwrite `MainSheetID`.
- Error Handling: on missing columns or parse failure, do NOT overwrite existing tabs; log error and send LINE failure alert.

## 3. Security & Responsibility Boundaries

- **Antigravity / Code Agent Responsibilities:**
  - Implement Phase 1–4 backtest scripts & `reports/LESSONS_LEARNED.md`.
  - Keep `.gs` files reading secrets strictly via `PropertiesService` (zero PII/secrets in Git).
  - Maintain `syncPortfolioFromDrive_()` / `buildStockerXAllocationSheet()`, trading-day guard, `doGet()`, and GAS V8 parity tests (deployment runs via `.github/workflows/deploy_gas.yml` on `main`).
  - Add/maintain PWA `manifest.json` + icons on GitHub Pages.
- **User Manual Responsibilities (Never delegate secrets to repo or agent):**
  - Create/populate `Script Properties` values (`LineAccessToken`, `MainSheetID`, `LogBetaSheetID`, `<Account>LineID`, `WidgetToken`, `StockerXFolderID`, etc.) in GAS web UI and GitHub Actions Secrets (`GAS_SCRIPT_ID`, `CLASPRC_JSON`).
  - Rotate any token previously exposed in Git history or Executions logs.
  - Complete initial Google OAuth consent & configure time-driven Triggers.
