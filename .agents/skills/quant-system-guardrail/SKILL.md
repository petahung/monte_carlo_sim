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
- 所有密鑰、`WEBHOOK_URL`、`WIDGET_TOKEN`、`STOCKERX_FOLDER_ID` 必須透過 `PropertiesService.getScriptProperties()` 讀取，禁止明文寫入程式碼或 Git。
- 禁止以 `Logger.log` / `console.log` 輸出 `Script Properties` 明文值（GAS 內建執行記錄無手動刪除按鈕，搬移憑證須經 UI 單筆貼上或閱後即刪暫存檔；若誤印須立即輪換對應 Token）。
- 單一資料源：GAS 只讀 GitHub `data/`，不重複爬取外部行情。
- 持倉同步固定採方案 B：`StockerX` 未加密 CSV → Google Drive `StockerX_Imports/` → `syncPortfolioFromDrive_()`（須含 `FILE_ID` 去重與解析失敗防覆寫）。
- Widget 端點 `doGet()` 僅回傳精簡狀態欄位（`date`, `target_beta`, `actual_beta`, `rebalance`, `data_stale`），不得回傳總資產金額或持股股數。

## 4. 法遵與公開邊界
- 若討論對外發布、募款、贊助或廣告牆，必須區隔「公開量化研究／方法論」與「個人自用每日調倉訊號」，並提示《投信投顧法》第 4 條與第 107 條及資料源非商用授權風險。

## 5. 紀錄沉澱格式
- 每次確認新實證結論或剔除策略時，輸出可貼回 `reports/LESSONS_LEARNED.md` 的精簡條目，包含：
  - 階段與結論
  - 具體原因
  - 關鍵量化差距
  - 重新評估條件
- 文件寫作紀律（Docs-as-Code）：描述規則與結論須明確量化（禁模糊形容詞）；跨檔案引用一律採章節連結，禁止重複複製已定義的規格或參數。
