---
name: quant-system-guardrail
description: 個人量化研究與 GitHub + GAS + StockerX 自動化執行系統的跨對話審查與開發護欄。
---

# Quant System Guardrail

## 1. SSOT 原則
- 所有策略公式、參數、實驗門檻與實證數據一律以 repo 內三份核心 MD 為準：
  1. `STRATEGY_BENCHMARK_SPEC.md`
  2. `ARCHITECTURE_SPEC.md`
  3. `reports/LESSONS_LEARNED.md`
- 禁止在未查核 MD 或原始數據時推測數值或混用不同版本的回測口徑。

## 2. 量化審查防呆（收到回測報告或比較估計器時強制執行）
1. 確認零前視偏誤：第 `t` 期訊號與調倉僅使用 `t-1` 收盤資訊。
2. 確認是否具備同平均有效 Beta 對照（Same-Beta Matching），避免把「更高槓桿」誤判為「更好擇時」。
3. 確認 `5–20 bps` 單邊交易成本壓力測試與 MC 配對勝率。
4. 正確解讀波動率指標：區分 QLIKE（預測精度）與保守包絡線差異（如 `Dual-HV`）。
5. 明確區隔不同參數行為（如 `KF-Smooth↑` 與 `KF-Fast`），不得混為一談。

## 3. GAS 與架構安全紅線（產出或修改 `.gs` / 前端時強制執行）
- 所有密鑰與試算表／資料夾 ID（如 `LineAccessToken`、`MainSheetID`、`WidgetToken`、`StockerXFolderID`、`StockerXOutputSheetID`，完整清單見 `gas/README.md` §1）必須透過 `PropertiesService.getScriptProperties()` 讀取，禁止明文寫入程式碼或 Git。
- 禁止以 `Logger.log` / `console.log` 輸出 `Script Properties` 明文值（GAS 內建執行記錄無手動刪除按鈕，搬移憑證須經 UI 單筆貼上或閱後即刪暫存檔；若誤印須立即輪換對應 Token）。
- 單一資料源：GAS 只讀 GitHub `data/`，不重複爬取外部行情。
- 持倉同步固定採方案 B：`StockerX` 未加密 `<Account>-YYYYMMDD.csv` → Google Drive（`StockerXFolderID`）→ `syncPortfolioFromDrive_()` / `buildStockerXAllocationSheet()`（須含 `LastTranslatedFileID_<Account>` 去重、解析失敗防覆寫，並寫入獨立 `StockerXOutputSheetID`，絕不覆寫 `MainSheetID` 原表）。
- Widget 端點 `doGet()` 僅回傳精簡唯讀狀態欄位（`date`, `account`, `target_beta`, `actual_beta`, `rebalance`, `data_stale`, `rules`），不得回傳總資產金額、持股股數或下單建議。
- **個人財務資料去識別化（OPSEC 紅線）**：嚴禁將截圖、通知或對話中出現的任何真實個人資訊（包含帳戶姓名、真實持倉標的代號、股數、金額、Beta 精確值、現金零頭差等）寫入任何程式碼、測試檔（`tests/`）、範例文件、commit 訊息或 PR 說明；撰寫測試與範例一律使用明顯虛構的匿名佔位符與整數（如 `Acct1`、`ETF2X`、`1,000 股`、`NT$100,000`）。

## 4. 法遵與公開邊界
- 若討論對外發布、募款、贊助或廣告牆，必須區隔「公開量化研究／方法論」與「個人自用每日調倉訊號」，並提示《投信投顧法》第 4 條與第 107 條及資料源非商用授權風險。

## 5. 紀錄沉澱格式
- 每次確認新實證結論或剔除策略時，輸出可貼回 `reports/LESSONS_LEARNED.md` 的精簡條目，包含：
  - 階段與結論
  - 具體原因
  - 關鍵量化差距
  - 重新評估條件
- 文件寫作紀律（Docs-as-Code）：描述規則與結論須明確量化（禁模糊形容詞）；跨檔案引用一律採章節連結，禁止重複複製已定義的規格或參數。

## 6. PR Push 後自動 LLM 核察閉環（Auto-Audit & Fix Loop）
- **適用時機**：凡透過 Agent 執行 `git push` 至 PR 分支，且變更觸及 `.github/workflows/llm_audit.yml` 監控路徑（`.py`, `.gs`, `.js`, `.html`, `.md`, `data/schemas/**`）。
- **強制執行步驟**：
  1. **自動等待結果**：推完後以 `gh run watch` 或輪詢 `gh pr view --comments` 等待對應 commit 的 `LLM Strategy & Code Audit` 完成，並讀取最新一則 `🤖 自動 LLM 核察報告` 留言。
  2. **依結論分流**：
     - `PASS`：結束閉環並回報使用者。
     - `⚠️ Gemini API 暫時過載`（略過）：回報使用者並提示可於 GitHub Actions 重跑。
     - `FAIL`：**嚴禁未查核即盲改**，必須先逐條比對原始檔、完整 diff 與三份 SSOT 核心 MD，將每項指摘分類為：
       - **真缺陷（True Positive）**：立即修正程式碼／文件 → 執行對應本地確定性驗證（語法檢查、單元測試或回測驗證）→ commit 並 push 至同一 PR 分支 → 回到步驟 1 重新確認。
       - **誤報（False Positive，如超過 `scripts/run_audit.py` 的 `MAX_DIFF_CHARS` 截斷上限或語境不足）** 或 **涉及核心門檻／權限紅線變更**：停止自動 push，整理程式碼行號與反證回報使用者裁決。
     - **OPSEC 疑似洩漏升級（無論結論為 `PASS` 或 `FAIL`，凡報告提及疑似真實私人財務資料／PII 皆強制觸發）**：
       1. 立即以純虛構佔位符與整數覆寫檔案，使用 `git commit --amend` + `git push --force-with-lease` 移除分支上的原值（嚴禁只開新 commit 追加修改）。
       2. 立即透過 `gh api` 刪除含有舊版編輯歷史的 `github-actions[bot]` Audit 留言，以及舊 commit SHA 對應的所有 GitHub Actions 執行紀錄與日誌。
       3. 主動明確通報使用者：舊 dangling commit SHA（需至 GitHub Support 申請 purge 快取／GC）與個人 Email 通知信（需手動刪除），不得隱匿或等待使用者發現。
  3. **迴圈上限（Loop Guard）**：單次任務最多自動修正並重推 **2 輪**；若第 2 輪後仍為 `FAIL`，立即停止自動修正並將剩餘問題整理給使用者決策。

