# Google Apps Script (GAS) 部署與設定說明

本目錄存放多帳戶動態 Beta 監控腳本 [`BetaMonitor.gs`](./BetaMonitor.gs)，完全符合 [`ARCHITECTURE_SPEC.md`](../ARCHITECTURE_SPEC.md) 的安全與零前視規範：

- **零機密、零個資入庫**：所有 Token、試算表 ID、LINE User ID、Email 皆從 `PropertiesService.getScriptProperties()` 讀取，且帳戶名稱與對應屬性鍵名完全由 Google Sheets `Config` 分頁驅動（程式碼內無任何個人姓名）。
- **單一資料來源**：每日直接從 GitHub `data/ndx_leveraged.csv` 讀取 `t-1` 收盤序列，不直接爬取 Yahoo Finance。
- **與模擬器 0.000% 數值一致**：內建定案 Top 5 公式（含未校準 `KF-Smooth↑`、`Dual-HV`、`Moreira-Muir`、`Rate-Lo`、`Lo 20%/1.2×`；`×1.113` 僅作同β 檢核，實盤不乘事後常數）。
- **可選複數通報**：每個帳戶可在試算表 `Config` 分頁以逗號自由組合多條規則（例如 `beta_drift,rate_kelly_kf`），同日觸發時彙整為單一則 LINE／Email 警報。

---

## 1. 指令碼屬性（Script Properties）對照表

| 屬性名稱 | 必要 | 說明 |
| :--- | :---: | :--- |
| `LineAccessToken` | 必填 | LINE Messaging API Channel Access Token |
| `MainSheetID` | 必填 | 主控試算表 ID（內含各帳戶分頁、`Config`、`State`） |
| `LogBetaSheetID` | 必填 | `Beta log` 紀錄試算表 ID |
| `<Account>LineID` | 必填 | 各帳戶對應的 LINE User ID（自動以 `Config` A 欄 `Account` 為前綴組成，例如 `Acct1LineID`） |
| `<Account>SheetID` | 選填 | 各帳戶備份試算表 ID（自動以 `Config` A 欄 `Account` 為前綴組成，未設則略過備份） |
| `AlertEmail` | 選填 | 觸發警報時同步寄信之 Email（未設定則自動略過 Email，僅發 LINE） |
| `WidgetToken` | 選填 | `doGet()` 唯讀 Widget JSON 的查詢金鑰 `?token=...`（建議設定；與 `NotifyToken` 獨立輪替） |
| `NotifyToken` | 選填（啟用 `?action=notify` 時必填） | `doGet(?action=notify)` 主動觸發推播之獨立金鑰；未設定時 notify 端點一律 fail-closed 拒絕（`WidgetToken` 不可觸發 notify）。視同密碼，分享手機捷徑前請先移除，外洩時改此屬性即可輪替 |
| `StockerXFolderID` | 選填 | Google Drive `StockerX` 資料夾 ID（存放 `<Account>-YYYYMMDD.csv`） |
| `StockerXOutputSheetID` | 選填 | 轉譯輸出之資產配置試算表 ID（未填時首次執行 `buildStockerXAllocationSheet()` 會自動於 `StockerXFolderID` 內建立並回存；絕不覆寫 `MainSheetID` 原表） |

> **StockerX 轉譯規則**：每日排程呼叫 `syncPortfolioFromDrive_()`（手動強制重算可呼叫 `syncPortfolioNow()`／`buildStockerXAllocationSheet(true)`），以 `Script Properties` 內自動維護的 `LastTranslatedFileID_<Account>` 去重，將 `District = CRYPTO` 拆分至獨立 `Crypto` 分頁，主帳戶分頁僅保留持倉股數並於底部附上**手動現金與場外負債列**（台幣／美金定存、房貸、信貸、股票質押，負債請填負數以正確計入淨資產 Beta），日後更新 CSV 重新轉譯時會自動保留您手動填入的現金／負債與 Beta 上下限。
>
> **策略健康度 LINE 通知（方案 A）**：每日總覽自動讀取 GitHub `data/strategy_health_latest.json` 並於底部附上一行燈號摘要（抓取失敗時靜默降級，不影響每日監控）；每當季度報告更新或燈號／觸發項變動時，以自動維護之 `LastHealthNotifiedKey` 去重，額外推播一次完整三支柱與波動率叢聚診斷卡片至主要帳戶。

---

## 2. `Config` 分頁（首次執行自動建立範本）

首次執行 `refreshMarketState()` 或 `periodicCheckBeta()` 時，若 `MainSheetID` 尚未存在 `Config` 分頁，會自動建立通用範本列；程式會**自動以 A 欄 `Account` 當作前綴**讀取 `<Account>LineID` 與 `<Account>SheetID`（完全免填重複鍵名，且表頭採欄位名稱解析，向下相容舊版含 `LineIdProp`／`ArchiveSheetProp`／`NotifyPrimaryOnAlert` 的試算表；下表預設策略參數以 [`reports/LESSONS_LEARNED.md` §1.1](../reports/LESSONS_LEARNED.md#11-frozen-benchmark-top-5-evaluation-baseline--approved-2026-12-19-same-beta-reference) 為 SSOT）：

| Account | Enabled | IsPrimary | NotifyAlso | Rules（可逗號複選） | mu | kelly_k | spread | l_max | deadband | mm_c | sr_target | lo_vol_target | lo_l_max | RebalAssets（選填） |
| :--- | :---: | :---: | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| `Acct1` | `TRUE` | `TRUE` | | `beta_drift,rate_kelly_kf` | `0.16` | `0.50` | `0.0075` | `1.60` | `0.15` | `0.055` | `0.65` | `0.20` | `1.20` | `""` |
| `Acct2` | `TRUE` | `FALSE` | `Acct1` | `beta_drift` | `0.16` | `0.50` | `0.0075` | `1.60` | `0.15` | `0.055` | `0.65` | `0.20` | `1.20` | `""` |
| `Acct3` | `TRUE` | `FALSE` | `Acct1` | `beta_drift` | `0.16` | `0.50` | `0.0075` | `1.60` | `0.15` | `0.055` | `0.65` | `0.20` | `1.20` | `""` |

- **`NotifyAlso` 說明**：每個帳戶 `ACCn` 觸發狀態警報時，預設通知 `ACCn` 本身（`<ACCn>LineID`），若於 `NotifyAlso` 指定另一個帳戶 `ACCm`（亦支援逗號複選如 `Acct1,Acct2`），會同步通知 `<ACCm>LineID`（自動去重不重複推播；即使 `ACCm` 未列於 `Config` 分頁，只要 Script Properties 有 `<ACCm>LineID` 也能收訊）。

### 支援的 `Rules` 代碼（可任意逗號組合）
- `beta_drift`：原版靜態 `BetaLowerBound ~ BetaUpperBound` 檢查（觸發時以被觸碰的邊界值作為建議股數之目標 Beta）
- `rate_kelly_kf`：**★ Top 1** Rate-Kelly (`KF-Smooth↑`, `k=0.50`, 無事後校準常數)
- `rate_kelly_dual`：**Top 2** Rate-Kelly 原版 (`Dual-HV`)
- `mm_kf`：**Top 3** Moreira-Muir `1/σ²` (`KF-Smooth↑`，固定常數 `c`、不追蹤動態利率)
- `rate_lo_065`：**Top 4** Rate-Lo 防禦版 (`SR=0.65, Dual-HV`)
- `lo_20_12`：**Top 5** Lo Dual 防禦版 (`20%/1.2×, Dual-HV`，無 `μ`、無 `r_f`)
- **多策略權重混合（選填 `:權重` 語法，完全向下相容）**：
  - 不寫權重（如 `beta_drift,rate_kelly_kf`）維持各規則獨立通報。
  - 加上 `:權重` 或 `:百分比%`（如 `rate_kelly_kf:0.6,beta_drift:0.4`、`rate_kelly_kf:60%,lo_20_12:40%`）時，會自動正規化權重、合併為單一 `blended` 目標 Beta，並上限截斷至 `[0, l_max]`（觸及上限時標註「已 cap 至 Lmax」），僅與 `CurrentBeta` 比對一次死區 `deadband`。
  - **`beta_drift` 混入語意（靜態錨點）**：`beta_drift` 納入權重混合時一律以**靜態中點錨點** `(BetaLowerBound + BetaUpperBound) / 2` 參與計算（標籤明示 `beta_drift中點`，非 band 守衛）；且 `BetaLowerBound` 與 `BetaUpperBound` 必須同時有效，單缺或雙缺皆視為 `config_error`。
  - **Fail-closed 設定防呆**：凡出現未知規則名、重複規則、`weight <= 0` 或格式錯誤（如 `rate_kelly_kf:0`、`rate_kelly_kf:abc`、`rate_kelly_kf:`）一律視為 `config_error`（本次不產出 target Beta，並同日同錯誤去重發送一次 LINE＋Email 警示）。若要停用某規則，請直接從 `Rules` 欄位移除該代碼，勿寫 `:0`。
  - **混搭優先序**：可混搭獨立規則與混合規則（如 `beta_drift,rate_kelly_kf:0.6,lo_20_12:0.4`）；Widget `target_beta`（`primary_rule`）與調倉股數試算共用固定優先序：**`blended` > 第一條 unweighted 動態規則 > `beta_drift` 邊界**。

### 多資產建議調倉股數試算（僅附於私人 LINE / Email 警報）
- 觸發警報時，會依上述優先序（`blended` > 第一條觸發的 unweighted 動態規則 > `beta_drift` 邊界）自動計算一版建議買賣股數；`doGet()` Widget JSON 仍維持精簡，**絕不外洩資產金額或股數**。
- `RebalAssets` 留空（或舊表尚未新增該欄）時，自動納入該帳戶所有可交易持倉（排除現金、場外負債與 `其他` 類別），依 Beta 分層（槓桿 `>1.2×`、核心 `0.8–1.2×`、防禦 `<0.8×`）按現有市值比例進行**自融資置換**，不足時才退回現金腿；若填入代碼清單（如 `QQQ,QLD,00662,00670L,00687B`）則僅限調整清單內標的。
- **台股整張單位**：幣別為 `NTD`／`TWD` 之標的（含台股與台幣計價債券 ETF）一律以 **1,000 股（1 張）** 為單位四捨五入，賣出上限亦取整張（未滿 1,000 股之零股不納入賣出）；非台幣標的（如 `USD` 美股）維持 1 股精度。

---

## 3. 上線步驟

1. 將 [`BetaMonitor.gs`](./BetaMonitor.gs) 貼入 GAS 編輯器（或透過 `clasp push` 部署）。
2. 確認 GAS「專案設定 → 指令碼屬性」已設定所需鍵值（可另補上選配 `AlertEmail`、`WidgetToken`、`NotifyToken`）。
3. 手動執行一次 `refreshMarketState()`：自動建立 `Config` 與 `State` 分頁，再把 `Config` 中的 `Account`（`Acct1`/`Acct2`/`Acct3`）與 `NotifyAlso` 改成您實際的分頁與副通知帳戶名稱即可（`<Account>LineID` 與 `<Account>SheetID` 會自動以 A 欄為前綴對應）。
4. 手動執行 `dbg_sendLineMessage()` 確認 LINE 推播與多規則評估正常。
5. **設定時間驅動觸發條件（僅需 1 個）**：於 GAS 左側「觸發條件 → 新增觸發條件」設定函式 `periodicCheckBeta`（部署作業 `Head`、活動來源 `時間驅動`、類型 `日計時器`、失敗通知 `立即通知我`；程式內已自動略過週六與週日）。
   - **建議時段（`Asia/Taipei`）**：GitHub Actions `Daily Data Update` 於台灣時間 `09:00`（UTC `01:00`）更新 `data/ndx_leveraged.csv`。選 **`上午 10 點至 11 點`** 可於台股盤中當日執行；選 **`下午 7 點至 8 點`** 則台股已收盤、`GOOGLEFINANCE` 報價最穩定，且位於美股開盤（夏令 `21:30`／冬令 `22:30`）前 1.5–3.5 小時，方便當晚美股掛單與台股隔日開盤執行。
   - **勿重複建觸發器**：`refreshMarketState`、`syncPortfolioNow`、`checkEveryBeta`、`checkBetaAndNotify` 皆已由 `periodicCheckBeta` 串接，單獨排程會導致重複推播；`doGet` 走網頁應用程式部署，不需觸發條件。
6. （選配）點選「部署 → 新增部署 → 網頁應用程式」啟用 `doGet()`：
   - **唯讀 Widget**（iOS Scriptable / Android KWGT，使用 `WidgetToken`）：
     ```
     https://script.google.com/macros/s/<DEPLOYMENT_ID>/exec?account=<YourAccount>&token=<WidgetToken>
     ```
     回傳最小唯讀 JSON（含 `primary_rule`，絕不包含資產總額、股數或個資）。
   - **手機捷徑主動推播**（使用獨立 `NotifyToken`，未設定時一律拒絕）：
     ```
     https://script.google.com/macros/s/<DEPLOYMENT_ID>/exec?action=notify&token=<NotifyToken>[&account=<YourAccount>][&force=1]
     ```
     內建併發鎖（`busy`）、週末／非新交易日／過期數據守衛（`stale_data` 連 `force=1` 亦不繞過）、同市場日去重（`deduped:true`）、10 分鐘最小間隔節流（`rate_limited`）與結構化 `results` 狀態（`alert_sent`/`within_band`/`disabled`/`beta_unavailable`/`config_error`，零資產／股數 PII）。Token 視同密碼，分享捷徑前務必移除。
   - **LINE 官方帳號圖文選單 Webhook（`doPost()`，免暴露 Token）**：
     將同一個 Web App `/exec` 網址填入 LINE Developers Console → Messaging API → **Webhook URL** 並開啟 **Use webhook**。`doPost()` 以常數時間比對 `event.source.userId` 白名單（僅接受 `Config` 登錄的 `<Account>LineID`，陌生人靜默忽略），支援圖文選單「文字」或「Postback」指令：`今日總覽`（主帳戶）、`檢查` / `檢查 <帳戶>`、`同步倉位` / `同步 <帳戶>`（自動轉譯 Drive 最新 StockerX CSV 並帶入主控表股數，回覆變更明細與新 Beta）、`狀態`（免費 Reply API 即時查詢）、`說明`，並內建 60 秒觸發冷卻。若需稽核選單點擊或擷取新成員 `userId`，可選填指令碼屬性 `WebhookLogSheetID`（預設留空關閉、零額外開銷；填入試算表 ID 時寫入 `Line` 分頁或作用中分頁，並自動防公式注入）。

---

## 4. 使用 GitHub Actions + `clasp` 自動部署（CI/CD）

本 repo 已內建 [`.github/workflows/deploy_gas.yml`](../.github/workflows/deploy_gas.yml)：
- **開 PR 時（`validate-gas`）**：自動執行安全／個資掃描、`appsscript.json` 驗證、以及 Node.js V8 VM 單元測試（**不會推送到 GAS**）。
- **合併至 `main` 或手動觸發 `workflow_dispatch` 時（`deploy-gas`）**：驗證通過後自動執行 `clasp push --force` 同步至 Google Apps Script，結束後立即銷毀暫存憑證。

### 一次性設定步驟（僅需在本機操作一次）
1. **開啟 Google Apps Script API**：前往 https://script.google.com/home/usersettings 將「Google Apps Script API」切換為開啟。
2. **本機登入取得 OAuth Token**：在本機終端機執行：
   ```bash
   npx @google/clasp@2.4.2 login
   ```
   登入完成後，複製 `~/.clasprc.json`（Windows 為 `%USERPROFILE%\.clasprc.json`）的**完整 JSON 內容**。
3. **新增兩個 GitHub Repository Secrets**（GitHub Repo → `Settings` → `Secrets and variables` → `Actions` → `New repository secret`）：
   - `GAS_SCRIPT_ID`：您的 GAS 專案「指令碼 ID」（GAS 編輯器左側齒輪「專案設定」中可複製）。
   - `CLASPRC_JSON`：步驟 2 取得的 `.clasprc.json` 完整 JSON 內容。
4. 設定完成後，未來只要修改 `gas/` 並合併 PR 進 `main`，就會自動驗證並部署到 GAS；也可於 GitHub Actions 手動點選 **GAS CI & Clasp Deploy → Run workflow** 立即同步。

> ⚠️ **安全提醒**：`.clasp.json` 與 `.clasprc.json` 已加入 `.gitignore`，切勿手動提交到公開 repo。若 OAuth refresh token 日後過期（Google 測試狀態應用程式約 7 天，正式發布則長期有效），只需重新執行 `npx @google/clasp@2.4.2 login` 並更新 `CLASPRC_JSON` Secret 即可。
>
> ⚠️ **多市場參數提醒（Tier 1 `μ` 誤設風險）**：GAS 預設 Rate-Kelly 參數（`μ=16%`, `s=0.75%`）係針對高成長／高波動之 `NDX` 校準。依 `Track A Batch 4` 跨市場壓力測試，若未調整即套用於低成長／長期橫盤市場（如 `Nikkei`、`FTSE`、`SSE`），動態槓桿會過度加碼並落後 `1× B&H`；跨市場部署建議依資產實際風險溢酬下調 `μ`，或改採無 `μ` 依賴之防禦配置（如 `S3a Lo 20%/1.2×`）。
