# NDX 蒙地卡羅模擬器

[English](README.md) | **繁體中文**

單一檔案、純前端執行的 Nasdaq-100（NDX）投資組合蒙地卡羅模擬器，支援槓桿 ETF、多種再平衡策略、定期定額（DCA）、定期取款、質押借款與初始債務模擬。

> **風險聲明**
> 本工具僅供學術研究與教育用途，不構成任何投資建議。槓桿投資涉及高度風險，可能導致損失超過本金。過去績效不代表未來表現。

---

## 功能特色

- **Bootstrap 抽樣** — 支援固定長度區塊（Moving Block, MBB，預設 L=126d）、平穩隨機區塊（Stationary Bootstrap, Politis & Romano）、逐日（i.i.d.）與完整曆年拼接之年度區塊抽樣，涵蓋 1985 年至今的歷史 NDX 資料
- **槓桿 ETF 模擬** — 合成 NDX 2× 與 3× 每日複利序列，內含借貸成本（`(L − 1) × r_f`）與現行內扣費用率
- **14 種再平衡策略** — 7 種靜態／規則策略（不再平衡、固定間隔、Beta 閾值、智能調整、彈性防守／進取、滑翔路徑）＋ 7 種動態波動率與利率調倉策略（定案 Top 5：Rate-Kelly KF 與 Dual-HV、Moreira-Muir 1/σ²、Rate-Lo、Lo Dual 20%/1.2×；另含 2 組對照：Lo Dual 28%/1.6×、MA200 × Lo Dual），所有調倉統一計入單邊 5 bps 換手交易成本
- **定期投入（DCA）** — 支援每月／每季／每年定期定額投入
- **定期取款** — 支援固定比例（%/年）與固定金額（元/期）提領模式
- **質押取款（Margin Loan）** — 依各資產 LTV 進行每月借款提領，並模擬精確追繳與強制平倉
- **初始債務** — 模擬房貸、信貸或股票質押／融資融券，支援選配觸發強平、優先還債與曾負淨值路徑統計
- **歷史資料分頁** — 提供 NDX 年度報酬率、USD M2 貨幣供給、無風險利率與滾動 Kelly 比例等互動圖表
- **組合比較分頁** — 多組參數並列模擬，提供扇形圖、箱形圖與並排統計表
- **報表匯出** — 所有分頁皆可匯出 PNG 或 PDF，並自動附帶風險聲明
- **免架設伺服器** — 純靜態 HTML/JS，直接以瀏覽器開啟 `index.html` 即可使用
- **行動裝置自適應** — 支援小螢幕側滑選單介面

---

## 快速開始

```
# 複製專案
git clone https://github.com/petahung/monte_carlo_sim.git
cd monte_carlo_sim

# 直接於瀏覽器開啟 — 無需建置步驟
open index.html        # macOS
start index.html       # Windows
```

---

## 專案結構

```
index.html                          主模擬器（獨立單檔）
ndx_strategy_report.html            Phase 1–4 量化研究綜合報告
STRATEGY_BENCHMARK_SPEC.md          量化研究憲法與晉升門檻規格
ARCHITECTURE_SPEC.md                GitHub + GAS + StockerX + Widget 架構規格

data/
  ndx_leveraged.csv                 合成 NDX 2× / 3× 序列（1985 年至今；單一資料源）
  irx_history.csv                   ^IRX（13 週美債）無風險利率歷史資料
  vxn_history.csv                   ^VXN（NDX 隱含波動率）歷史資料
  *_leveraged.csv                   跨市場與預載指數之合成槓桿序列
  QLD.csv / TQQQ.csv                實際 QLD（2×）與 TQQQ（3×）歷史資料
  presets.json                      前端預載標的設定檔

scripts/
  update_all.ps1                    執行完整 17 步驟本機資料更新
  update_data.py                    更新並嵌入 NDX 資料
  update_irx_data.py                更新 data/ 內 ^IRX 資料
  update_vxn_data.py                更新 data/ 內 ^VXN 資料
  update_skew_data.py               更新 data/ 內 ^SKEW 資料
  update_ticker_data.py             更新預載標的／槓桿序列資料
  build_leveraged_etf.py            由原始 CSV 重建合成槓桿序列
  run_phase12_verify.py             Phase 1–2 回測、同β 校準與成本壓力測試
  run_cross_market_check.py         Phase 3 跨市場樣本外驗證
  run_audit.py                      PR 自動 LLM 核察腳本

gas/
  BetaMonitor.gs                    Google Apps Script 每日監控、推播與 doGet()
  README.md                         GAS 指令碼屬性、Config 與 CI/CD 部署指南

reports/
  LESSONS_LEARNED.md                定案 Top 5、實證紀錄與剔除策略清單

.github/workflows/
  update_data.yml                   每日排程自動更新 data/ 市場資料
  deploy_gas.yml                    GAS V8 測試與 clasp CI/CD 自動部署
  llm_audit.yml                     PR 策略與程式碼自動核察
```

---

## 資料來源

| 資料集 | 來源 |
|--------|------|
| NDX／跨市場指數、QLD / TQQQ | Yahoo Finance（透過 `.github/workflows/update_data.yml` 與 `scripts/update_data.py`／`scripts/update_ticker_data.py` 每日更新至 `data/`） |
| `^IRX`、`^VXN`、`^SKEW` | Yahoo Finance 與備援來源（分別由 `scripts/update_irx_data.py`、`scripts/update_vxn_data.py`、`scripts/update_skew_data.py` 更新） |
| NDX 早期歷史資料（1985 年起） | [Investing.com](https://www.investing.com/indices/nasdaq-100-historical-data)（由 `scripts/build_leveraged_etf.py` 合併） |
| USD M2 貨幣供給 | [FRED M2SL](https://fred.stlouisfed.org/series/M2SL)（年度資料內嵌於 `index.html`） |
| 無風險利率 | `data/irx_history.csv`（`^IRX`，搭配早期美元貨幣市場基金利率補齊） |

---

## 更新與重建市場資料

`data/` 內的每日市場資料由 GitHub Actions（`.github/workflows/update_data.yml`）自動排程更新。如需在本機手動更新或重建合成槓桿序列：

```powershell
# 安裝／更新 17 個資料更新步驟共用的 Python 相依套件
python -m pip install yfinance pandas requests

# PowerShell（本機完整更新）
.\update_all.ps1

# 或直接執行個別 Python 更新步驟
python scripts/update_data.py
python scripts/update_irx_data.py
python scripts/update_vxn_data.py
python scripts/update_skew_data.py
python scripts/build_leveraged_etf.py
```

`update_all.ps1` 會執行與 `.github/workflows/update_data.yml` 相同的 17 個更新步驟，依序更新利率／波動率指數、NDX 與預載標的槓桿序列；結束後可選擇是否提交並推送 `data/` 與 `index.html`。

`scripts/build_leveraged_etf.py` 會合併原始 NDX CSV 檔案、依日期去重，並以每日複利（扣除借貸成本與費用率）輸出含合成 2× / 3× 欄位的 `data/ndx_leveraged.csv`。

---

## 模擬方法論

### 報酬模型
每次模擬從歷史序列以 Bootstrap 重抽樣抽取 `years × 252` 個交易日之**簡單日報酬率**（`r_ndx`；年度 Bootstrap 僅抽取完整曆年 `≥ 200` 交易日並整年首尾拼接，無 252 日截斷或回繞）。合成槓桿日報酬依每日倍數與成本調整：

```
r_2x = 2 × r_ndx − 1 × r_f / 252 − er_2x / 252
r_3x = 3 × r_ndx − 2 × r_f / 252 − er_3x / 252
```

其中 `r_f` 為當日對應之年化無風險利率，`er` 為商品年化內扣費用率（QLD `0.95%`、TQQQ `0.88%`）。

> **模型簡化與揭露**
> - **融資利差區隔**：合成 2×／3× 槓桿 ETF 序列（`v1`/`v2`）內含融資採純無風險利率 `r_f`（未加 Swap／Repo 利差，故合成序列略偏樂觀）；但**利率感知動態策略（`Rate-Kelly`／`Rate-Lo`）在計算槓桿倉位（`w > 1`）時已明確加計 `0.75%` 年化借貸利差（`r_borrow = r_f + 0.75%`）**。
> - **現行費用率回溯全歷史**：以現行 QLD（`0.95%`）／TQQQ（`0.88%`）費用率回溯套用於 1985 年至今之全段歷史。
> - **價格報酬 vs 含息總報酬**：預設內嵌 NDX 為價格報酬指數（Price Return，不含約 0.6%–1.0%/年股息）；其餘標示 `TR` 的預載標的（`S&P500 TR`、`TAIEX TR`、`元大台50 TR`）則為含息總報酬。
> - **統一調倉交易成本**：所有再平衡策略（靜態策略 2–7 與動態策略 8–14）皆統一扣除**單邊 5 bps（0.05%）**換手交易成本；純買入持有（策略 1）無調倉成本。

### Kelly 比例（Kelly Fraction）
滾動最佳槓桿倍數係以過去 5 / 10 / 15 / 20 年視窗，對 NDX 簡單日報酬率之年化算術均值與年化樣本變異數套用連續時間 Kelly 準則估算：

```
f* = (μ − r_f) / σ²
```

（歷史資料分頁圖表提供是否扣除無風險利率 `r_f` 之切換選項；半 Kelly `f*/2` 僅犧牲 25% 之**超額**對數成長率 `g − r_f`，同時將波動率減半。）

---

## 再平衡策略（Rebalancing Strategies）

本模擬器提供 **14 種再平衡策略**（7 種靜態／規則策略＋ 7 種動態波動率與利率策略：定案 Top 5 ＋ 2 組對照）。資產配置包含 4 個部位：1× 原型指數（`v0`）、2× 槓桿 ETF（`v1`）、3× 槓桿 ETF（`v2`）與現金（`v3`）。除非另有說明，執行標準再平衡時會將**總資產市值**（`gross = v0 + v1 + v2 + v3 = 淨資產 + 總債務餘額`）依目標權重重新分配，不直接異動既有貸款餘額，並統一對換手部位扣除**單邊 5 bps** 交易成本。

### 策略總覽

| # | 策略名稱 | 觸發條件 | 可調參數 | 核心特性 |
|---|----------|----------|----------|----------|
| 1 | **不再平衡** | 不觸發 | 無 | 完全 Buy & Hold，作為基準對照組 |
| 2 | **固定時間間隔** | 每隔固定交易日數 | 間隔：每月（21日）／每季（63日）／每半年（126日）／每年（252日，預設） | 定期將總資產重置回初始配置比例 |
| 3 | **Beta 恆定閾值** | 即時總資產 Beta 偏離目標超過閾值（最短間隔 5 個交易日） | Beta 偏移閾值：`0.05`–`1.00`（預設 `0.30`） | 僅在曝險顯著漂移時再平衡，減少無效交易 |
| 4 | **智能調整（聰明再平衡）** | 每年年底（每 252 個交易日） | 上漲年轉移比例（`10%–100%`，預設 `40%`）<br>下跌年補倉比例（`1%–10%`，預設 `2%`） | 上漲年將扣除現金流干擾後的槓桿獲利鎖入現金；下跌年以現金逢低補倉槓桿 |
| 5 | **彈性再平衡（防守）** | 每年年底（每 252 個交易日） | 同策略 4 | 上漲年槓桿獲利轉入現金；下跌年賣出 1× 原型補倉槓桿，**不動用現金緩衝** |
| 6 | **彈性再平衡（進取）** | 每年年底（每 252 個交易日） | 同策略 4 | 上漲年槓桿獲利轉入 1× 原型（維持曝險）；下跌年以現金 **1.5 倍幅度**積極補倉槓桿 |
| 7 | **滑翔路徑（Glide Path）** | 依固定時間間隔定期調整 | 期末目標配置（合計須為 100%）、再平衡間隔（同策略 2） | 隨時間從初始配置線性過渡至期末目標配置（如高槓桿逐步降為低槓桿） |
| 8–14 | **動態波動率與利率調倉（Top 5 + 2 對照）** | 每日依 `t−1` 滯後訊號檢查，當 `|w_target − w_actual| ≥ δ`（預設絕對 Beta 差 `δ = 0.15×`）時調倉 | 依策略提供 `μ, k, spread, c, SR, σ_tgt, bearMult` 與 `L_max`, `δ` | 以未校準 `KF-Smooth↑`（`1/σ²` 家族）或雙窗口 `max(HV21, HV125)`（`1/σ` 家族）搭配 `^IRX` 利率或 `MA200` 動態控管目標 Beta（Rate-Kelly KF 與 Dual-HV、Moreira-Muir 固定常數 `c`、Rate-Lo、Lo Dual 20%/1.2× 與 2 組對照）。詳見 [`STRATEGY_BENCHMARK_SPEC.md`](./STRATEGY_BENCHMARK_SPEC.md) 與 [`reports/LESSONS_LEARNED.md`](./reports/LESSONS_LEARNED.md)。 |

### 各策略運作細節

1. **不再平衡（None）**
   模擬期間不執行任何再平衡，各部位隨日報酬自然漂移。單邊牛市中可完整保留高槓桿部位的複利效應，但組合實效 Beta 會隨行情劇烈偏移。

2. **固定時間間隔（Fixed Interval）**
   每滿指定交易日數（21 / 63 / 126 / 252 日），將總資產 `gross` 依初始目標比例重新分配回各部位（並扣除單邊 5 bps 換手成本）。

3. **Beta 恆定閾值（Beta Threshold）**
   每日計算投資組合的即時總資產 Beta，並與初始目標 Beta 比較：

   ```
   curBeta = (1×v0 + 2×v1 + 3×v2) / (v0 + v1 + v2 + v3)
   tgtBeta = 1×w0 + 2×w1 + 3×w2
   觸發條件：距離上次再平衡 ≥ 5 個交易日，且 |curBeta − tgtBeta| > betaThr
   ```

   觸發後將總資產依初始目標比例重新配置，並重置冷卻天數。

4. **智能調整 / 聰明再平衡（Smart Rebalancing）**
   每年年底比較年底槓桿總市值（`levNow = v1 + v2`）與**扣除年內現金流干擾後的年度成本基準**（`levStart = ys1 + ys2`，已隨年內 DCA 投入、定期取款、強制平倉與現金利息再投入同步調整），並於調整後更新翌年基準值：
   - **上漲年（`levNow > levStart`）**：提取槓桿年度淨獲利 `(levNow − levStart) × gainPct`（上限為現有槓桿總值），依基準 2×／3× 權重比例扣除後轉入**現金**。
   - **下跌年（`levNow ≤ levStart`）**：從**現金**提撥 `min(總資產 × downPct, 現有現金)`，依初始 2×／3× 目標權重比例補倉至槓桿部位。

5. **彈性再平衡（防守，Flexible — Defensive）**
   以**保護現金緩衝**為優先，同樣於每年年底執行：
   - **上漲年（`levNow > levStart`）**：分別依現金流調整後基準計算 2× 與 3× 的年度正獲利 `g1 = max(0, v1 − ys1)`、`g2 = max(0, v2 − ys2)`，將 `(g1 + g2) × gainPct`（依各自正獲利佔比扣除）轉入**現金**。
   - **下跌年（`levNow ≤ levStart`）**：不動用現金，改賣出 **1× 原型部位** `min(總資產 × downPct, 現有 1× 部位)`，依初始 2×／3× 目標權重比例補倉至槓桿部位（需配置 1× 原型資產方能補倉）。

6. **彈性再平衡（進取，Flexible — Aggressive）**
   以**維持高市場曝險（Beta）**為目標，同樣於每年年底執行：
   - **上漲年（`levNow > levStart`）**：依與防守型相同的正獲利計算 `(g1 + g2) × gainPct`，從 2×／3× 扣除後轉入 **1× 原型部位**（而非現金），持續留在市場複利。
   - **下跌年（`levNow ≤ levStart`）**：從**現金**提撥較積極的 1.5 倍幅度 `min(總資產 × downPct × 1.5, 現有現金)`，依初始 2×／3× 目標權重比例補倉至槓桿部位。

7. **滑翔路徑（Glide Path）**
   適合模擬生命週期投資法（Lifecycle Investing）。每次到達固定再平衡間隔時，依已進行進度 `f = min(當前交易日 / 總交易日數, 1)`，將目標權重由初始配置線性內插至期末目標配置並正規化：

   ```
   target_i(t) = alloc_i × (1 − f) + glideEnd_i × f
   ```

   再將總資產依 `target(t)` 重新分配。

---

## 定期取款（Periodic Withdrawals）

用於模擬退休提領或定期現金流需求（Systematic Withdrawal Rate, SWR）。

> **注意**：定期取款與「質押取款（Margin Loan）」互斥，啟用其中一項時系統會自動關閉另一項。

### 取款方式

| 模式 | 參數設定 | 扣款計算方式 | 特性 |
|------|----------|--------------|------|
| **固定比例（`%/年`）** | 年提領率（預設 `4%`） | 每個交易日依當日淨資產 `tv` 按日提領：<br>`wAmt = tv × (年提領率 / 100) / 252` | 提領額隨淨資產動態縮放，較不易提早耗盡資產，但實際領取現金流隨市場波動 |
| **固定金額（`元/期`）** | 每期取款額、取款間隔（每月 21 日預設／每季 63 日／每年 252 日） | 每達間隔日提領固定金額 `wAmt`（未自動調整通膨） | 現金流穩定可預期，但在初期遇熊市時承受較高報酬順序風險（Sequence of Returns Risk） |

### 扣款與破產規則

- **等比例減倉**：每次取款時，依各資產當下市值佔總資產（`gross = v0 + v1 + v2 + v3`）的比例同步減倉 `v_i × (1 − wAmt / gross)`，不改變既有部位比例。
- **資產耗盡（破產）**：若當日總資產市值 `gross ≤ wAmt`，表示資產不足以支付該期取款，該條模擬路徑立即終止（計入破產，最終淨資產為 `0`）。
- **搭配「優先償還初始債務」**：若同時設有初始債務並勾選優先還債，每次賣出資產取得的款項會先償還初始債務餘額，僅剩餘部分（以及還清債務後的各期提領）才計入累積取款總額。

---

## 初始債務（Initial Debt）

用於模擬透過外部借貸加槓桿投資的情境，如房貸增貸、信用貸款、股票質押或融資融券。

### 本金與計息機制

- **起始投入**：設定「初始債務金額」後，借款金額於第 0 日即與初始資金合併，依初始資產配置比例全數投入市場：
  ```
  起始總資產 = 初始資金 + 初始債務金額
  起始淨資產 = 起始總資產 − 初始債務金額 = 初始資金
  ```
- **浮動計息**：債務利率為 **當日無風險年利率 + 2% 利差**，每日複利滾入債務餘額（不另行從外部現金支付利息）：
  ```
  initLoanBal_t = initLoanBal_(t-1) × (1 + rf_daily + 0.02 / 252)
  ```
- **與質押取款共存**：若同時啟用質押取款（Margin Loan），初始債務與質押借款餘額會分開追蹤與獨立計息，各自依所屬規則判定是否觸發強平。
- **期末結算**：`最終淨資產 = max(0, 期末總資產 − 期末總債務餘額)`；模擬結果亦會分別統計「淨資產 Beta（曝險 ÷ 淨資產，僅對正淨值交易日取平均）」與「總資產 Beta（曝險 ÷ 總資產）」。

### 強制平倉模式（觸發強平開關）

| 模式 | 適用情境 | 追繳／減倉機制 | 破產與存活條件 |
|------|----------|----------------|----------------|
| **關閉觸發強平（預設）** | 房貸、信貸等無維持率追繳之週轉金 | 不會因資產下跌強制賣股；即使淨資產暫時為負仍可持續持有 | 僅總資產市值歸零（`gross ≤ 0`）才中途終止；期末淨資產須 `> 0` 始計存活，且介面會同步揭露「曾負淨值路徑比例」 |
| **開啟觸發強平** | 股票質押、融資融券等受 LTV 限制之借款 | 可設定 **強平觸發 LTV**（`0%–100%`，預設 `70%`）。當 `貸款 > 總資產 × 強平 LTV` 時，依各部位比例強制賣出資產償還債務，以精確代數解將維持率壓回 `r_tgt = liqLtv × 0.9`：`repay = min((loan − gross × r_tgt) / (1 − r_tgt), gross, loan)` | 總資產 ≤ 總債務餘額（淨資產歸零或轉負）或減倉後仍無法滿足維持率即立即終止 |

### 優先償還初始債務（Repay Debt First）

當「初始債務金額 > 0」且同時啟用 **DCA（定期投入）**、**定期取款** 或 **質押取款** 時，可勾選「優先償還初始債務」：

- **搭配 DCA 定期投入**：每期定投金額先用來償還初始債務餘額，還清後多餘資金與後續各期才依配置比例買入資產（仍計入總投入本金）。
- **搭配定期取款**：每期賣出資產所得金額先償還初始債務，還清後恢復正常提領至累積取款。
- **搭配質押取款**：每月（每 21 交易日）改以等比例賣出資產的方式償還初始債務（每期上限為設定之每月提款額），期間不新增質押借款也不計入累積取款；待初始債務清償完畢後，才恢復正常質押借款提領。

### 每日模擬處理順序

為了讓各項機制交互作用保持一致，模擬引擎於每個交易日依序執行：

1. 套用當日各資產報酬與現金無風險利息（若啟用「現金利息再投入」，利息按風險資產目標比例投入）
2. 計算初始債務與質押借款當日複利利息，並執行破產檢查
3. 執行再平衡策略
4. 執行強平檢查（質押取款與初始債務各自獨立檢查 LTV）
5. 執行 DCA 定期投入（若勾選優先還債則先還初始債務）
6. 執行定期取款或質押取款（若勾選優先還債則先還初始債務）
7. 重新計算淨資產、執行最終破產檢查並更新回撤與年度報酬統計

---

## 技術棧

| 套件 | 版本 | 用途 |
|------|------|------|
| [Chart.js](https://www.chartjs.org/) | 4.4.0 | 所有圖表繪製 |
| [@sgratzl/chartjs-chart-boxplot](https://github.com/sgratzl/chartjs-chart-boxplot) | 4.4.0 | 箱形圖 |
| [html2canvas](https://html2canvas.hertzen.com/) | 1.4.1 | 報表截圖 |
| [jsPDF](https://github.com/parallax/jsPDF) | 2.5.1 | PDF 匯出 |

所有相依套件皆由 CDN 載入，無需 npm 或任何建置工具。

---

## 授權聲明

© 2026 Peta Hung · All rights reserved.

本工具由 Claude (Anthropic) 協作開發，僅供個人教育與學術研究使用，不得用於商業目的。
