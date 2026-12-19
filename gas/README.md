# Google Apps Script (GAS) 部署與設定說明

本目錄存放重構後的家庭多帳戶動態 Beta 監控腳本 [`Code.gs`](./Code.gs)，完全符合 [`ARCHITECTURE_SPEC.md`](../ARCHITECTURE_SPEC.md) 的安全與零前視規範：

- **零機密入庫**：所有 Token、試算表 ID、LINE User ID、Email 皆從 `PropertiesService.getScriptProperties()` 讀取。
- **單一資料來源**：每日直接從 GitHub `data/ndx_leveraged.csv` 讀取 `t-1` 收盤序列，不直接爬取 Yahoo Finance。
- **與模擬器 0.000% 數值一致**：內建定案 Top 5 公式（含 `KF-Smooth↑×1.113`、`Dual-HV`、`Moreira-Muir`、`Rate-Lo`、`Lo 20%/1.2×`）。
- **可選複數通報**：每個帳戶可在試算表 `Config` 分頁以逗號自由組合多條規則（例如 `beta_drift,rate_kelly_kf`），同日觸發時彙整為單一則 LINE／Email 警報。

---

## 1. 指令碼屬性（Script Properties）對照表

您既有的 9 組屬性名稱已**原封不動保留**，無須改名；下方另列出 3 組選配屬性：

| 屬性名稱 | 必要 | 說明 |
| :--- | :---: | :--- |
| `LineAccessToken` | 必填 | LINE Messaging API Channel Access Token（既有） |
| `MainSheetID` | 必填 | 主控試算表 ID，內含 `Peta`、`Sylvia`、`Mom` 分頁（既有） |
| `LogBetaSheetID` | 必填 | `Beta log` 紀錄試算表 ID（既有） |
| `PetaLineID` / `SylviaLineID` / `MomLineID` | 必填 | 三人 LINE User ID（既有） |
| `PetaSheetID` / `SylviaSheetID` / `MomSheetID` | 必填 | 三人備份試算表 ID，供 `copySheetToAnotherSpreadsheet()` 使用（既有） |
| `AlertEmail` | 選填 | 觸發警報時同步寄信之 Email（未設定則自動略過 Email，僅發 LINE） |
| `WidgetToken` | 選填 | `doGet()` 唯讀 Widget JSON 的查詢金鑰 `?token=...`（建議設定） |
| `StockerXFolderID` | 選填 | Google Drive `StockerX_Imports/` 資料夾 ID（待提供 CSV 範本後啟用解析） |

---

## 2. `Config` 分頁（首次執行自動建立）

首次執行 `refreshMarketState()` 或 `periodicCheckBeta()` 時，若 `MainSheetID` 尚未存在 `Config` 分頁，會自動建立並填入以下預設值（之後可直接於 Google Sheets 編輯，免改程式）：

| Account | Enabled | Rules（可逗號複選） | mu | kelly_k | spread | l_max | deadband | mm_c | sr_target | lo_vol_target | lo_l_max | NotifyPetaOnAlert |
| :--- | :---: | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `Peta` | `TRUE` | `beta_drift,rate_kelly_kf` | `0.16` | `0.50` | `0.0075` | `1.60` | `0.15` | `0.055` | `0.65` | `0.20` | `1.20` | `FALSE` |
| `Sylvia` | `TRUE` | `beta_drift` | `0.16` | `0.50` | `0.0075` | `1.60` | `0.15` | `0.055` | `0.65` | `0.20` | `1.20` | `TRUE` |
| `Mom` | `TRUE` | `beta_drift` | `0.16` | `0.50` | `0.0075` | `1.60` | `0.15` | `0.055` | `0.65` | `0.20` | `1.20` | `TRUE` |

### 支援的 `Rules` 代碼（可任意逗號組合）
- `beta_drift`：原版靜態 `BetaLowerBound ~ BetaUpperBound` 檢查
- `rate_kelly_kf`：**★ Top 1** Rate-Kelly 同β (`KF-Smooth↑×1.113`)
- `rate_kelly_dual`：**Top 2** Rate-Kelly 原版 (`Dual-HV`)
- `mm_kf`：**Top 3** Moreira-Muir `1/σ²` (`KF-Smooth↑×1.113`，無 `μ`、無 `r_f`)
- `rate_lo_065`：**Top 4** Rate-Lo 防禦版 (`SR=0.65, Dual-HV`)
- `lo_20_12`：**Top 5** Lo Dual 防禦版 (`20%/1.2×, Dual-HV`，無 `μ`、無 `r_f`)

---

## 3. 上線步驟

1. 將 [`Code.gs`](./Code.gs) 貼入 GAS 編輯器（或透過 `clasp push` 部署）。
2. 於 GAS「專案設定 → 指令碼屬性」補上選配屬性 `AlertEmail`（及若要啟用手機 Widget 則補上 `WidgetToken`）。
3. 手動執行一次 `refreshMarketState()`：確認 `Config` 與 `State` 兩張分頁自動建立，且 `State` 寫入最新 NDX 波動率與 Top 5 目標 Beta。
4. 手動執行 `dbg_sendLineMessage()` 確認 LINE 推播與多規則評估正常。
5. （選配）點選「部署 → 新增部署 → 網頁應用程式」啟用 `doGet()`，手機 Widget（iOS Scriptable / Android KWGT）即可呼叫：
   ```
   https://script.google.com/macros/s/<DEPLOYMENT_ID>/exec?account=Peta&token=<WidgetToken>
   ```
   回傳最小唯讀 JSON（絕不包含資產總額、股數或個資）。
