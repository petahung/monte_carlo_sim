# `petahung/monte_carlo_sim` 整合研究與工程總計畫（Master Plan）

> **更新日期**：2026-12-29（v1.0 路線圖已結案，現行焦點轉入 §5 Active Backlog 2027）
> **現行主力 SSOT**：`Rate-Kelly (KF-Smooth↑)`（`10d`、`μ=16.0%`、`k=0.50`、`Spread=0.75%`、`δ=0.15×`、`L_max=1.6×`、`R_10=0.06218128`）
> **v1.0 執行順序（已全數完成）**：**`P0（GAS 防護）→ P1-B（CI 回歸）→ P1-C（文獻盤點）→ P1-A（E3 → E5 → E4b）→ Track A Batch 4 → P2/P3 → E2 IMM / O3 附錄`**
> **總體策略**：**v1.0 數值地基、CI 回歸與核心消融驗證均已結案；後續僅推進 §5 Active Backlog（具明確預註冊與推翻條件之候選）與前瞻 `strategy_health_log.csv` 季度健檢。**

---

## 0. 執行路線圖與優先級（Executive Summary）

| 優先級 | 工作流（Workstream） | 狀態／定位 | 核心結果與參考 |
| :---: | :--- | :--- | :--- |
| **P0** | **GAS 實盤通知與調倉邏輯修補** | ✅ **已完成**（PR #73 / #92） | 排除非流動資產、分幣別資金池、fail-closed 混搭與通知防護、`R_10=0.06218128` Parity |
| **P1-B** | **最小 CI 回歸測試（T1–T6）** | ✅ **已完成**（PR #72/#74/#75/#92） | 零依賴 `node --test` ＋凍結 fixture 鎖住常數 parity、槓桿成本、強平、TWR、因果性與 GAS 防護 |
| **P1-C** | **引用文獻盤點 → `docs/REFERENCES.md`** | ✅ **已完成**（PR #76） | 全 repo 去重文獻表與未標註引用模型盤點完成 |
| **P1-A** | **Phase 1 最小版實驗（E3 + E5 + E4b）** | ✅ **已完成（全數否決）**（PR #77） | `E3` / `E5` / `E4b` 未達 §2.4 門檻，維持 `C1`（`Q×25` + `δ=0.15×`）；詳見 `LESSONS_LEARNED.md §4` |
| **Track A** | **Batch 4 失落十年／去趨勢／Post-`R_10` 重審** | ✅ **已完成**（PR #80/#82） | 確認 `L_max=1.6×` 與 Post-`R_10` Top 5 基準（`LESSONS_LEARNED.md §3.5`） |
| **P2 / P3** | **摩擦稅負 / `QLD/TQQQ` / 前端揭露** | ✅ **已完成**（PR #83/#85） | `R1–R3` 台灣賣稅與 `t-2` 延遲、合成 vs. 實盤 Parity、前端 PRNG 與截尾揭露完成 |
| **Backlog** | **`E2a/E2b IMM` 與 `O3` 蜘蛛網附錄** | ✅ **已完成（全數結案）**（PR #95/#102） | 兩者皆未晉升；`Active Backlog (2027)` 見 §5.1 |

### 0.1 與既有工作流程整合守則（Workflow Alignment）
1. **PR 審查與 Diff 截斷防護（[`.github/workflows/llm_audit.yml`](../.github/workflows/llm_audit.yml)）**：在 P1-B1 PR 同步於 `git diff` 排除清單補上 `:!tests/fixtures/*.csv`，避免凍結測試資料撐爆 `scripts/run_audit.py` 的 `MAX_DIFF_CHARS` 上限。
2. **GAS CI 與回歸 CI 分工（[`.github/workflows/deploy_gas.yml`](../.github/workflows/deploy_gas.yml)）**：`regression.yml` 專責 `tests/t1..t5` 數值／因果／Parity；`deploy_gas.yml` 專責 PII 掃描、StockerX 解析與 `clasp` 部署（兩者共用 `t1_parity` 驗證）。
3. **GAS `Config` 向後相容**：P0 上線時須於 Google Sheet `Config` 分頁補齊 `DefBuyAssets`、`ExcludeAssets`、`MinTradeNtd`，且 `gas/BetaMonitor.gs` 須實作欄位缺省時的預設值處理。
4. **研究排程對齊（[`reports/LESSONS_LEARNED.md`](../reports/LESSONS_LEARNED.md) §3.5）**：`P1-A` 優先於 `Track A Batch 4` 或依 §3.5 登記順序執行，所有實驗於 `experiments/phase1_minimal.py` 獨立實作，不修改根目錄 SSOT 或生產引擎。

---

## 1. 背景脈絡：為何需要這份整合計畫

### 1.1 衍生品微結構下的風險背景（實盤與壓力測試前提）
隨著 Futures、Options（含 0DTE 與造市商 Gamma 對沖）及 Swaps（LETF 交換合約）普及，底層資產波動率呈現非平穩變化：
- **低波悖論（Gamma 壓抑與跳躍式爆波）**：做市商淨正 Gamma 時壓抑日常波動，誘導二次方縮放（$1/\sigma^2$）將曝險推至槓桿上限 $L_{\max}$；一旦跨越 Gamma 翻轉點，波動率常跳躍式爆衝，平滑濾波器容易在滿倉下承受首段重擊。
- **隱含波動率（IV）微結構失真**：如 `2024/8/5` 盤前低流動性拉寬價外 Put 價差導致 VIX 假性飆升但近月期貨脫鉤；0DTE 極短天期波動亦不直接反映於 30 天期 VIX 中。
- **尾盤單向再平衡與流動性共振**：LETF Swap 對手須於收盤前執行單向「漲買跌賣」再平衡，危機期 Vol-Control、Risk Parity 與 CTA 易同向去槓桿，放大滑價與雙巴（Whipsaw）損耗。

### 1.2 近期實盤回測現象診斷（`2021–2026` 利率週期與 V 轉）
- **5Y 視窗（`2021–2026`）**：原型 `Moreira-Muir`（`14.6% / MDD -27%`）領先 `Rate-Kelly`（`13.2% / MDD -35%`），主因是 `2022` 上半年「短率貼地（`0.07%–1.5%`）、股市卻因升息預期暴跌」，固定名目 $\mu$ 減即時短率 $r_f$ 的分子結構讓 `Rate-Kelly` 在低利熊市多承擔約 30–38% 曝險（如 `2021-12-23` 起始日 `MM=0.81×` vs. `RK=1.11×`），並在 `2023–2024` 高利多頭（`r_f > 4.25%`）反過來壓抑曝險。
- **3Y 視窗（`2023-12 ~ 2026-12`）**：`B1.2 Beta Drift (±0.05)`（`20.5%`）領先 `Rate-Kelly`（`16.8%`），主因是該 3 年無趨勢性長熊市、僅有 4 次急跌 V 轉（如 `2025/4` `Rate-Kelly` 砍至 `0.17×`），展現 `1/σ²` 在急跌 V 轉行情中「殺在谷底、回補偏慢」的天然代價。
- **跨市場 Proxy 邊界**：台幣 `00631L` 雖高度連動 AI/半導體週期，但具台積電高度集中、純台幣匯率曝險（危機時缺乏美元升值緩衝）、交易時區錯位與較高證交稅摩擦（單邊約 `8–12 bps`），**不可直接套用 NDX 參數視為 1:1 Proxy**。

---

## 2. Workstream P1-A：Phase 1 最小版實驗規格（E3 + E5 + E4b）

> 本版取代原 7 組大矩陣，**先跑三個變因完全隔離、可嚴格歸因的最小實驗**。

### 2.1 與原擴充規格的收斂理由

| 原規格項目 | 最小版處置 | 理由 |
| :--- | :--- | :--- |
| `E1a/E1b` AGC、`E2a/E2b` IMM | **移入 Backlog（§5）** | IMM 與已否決的 `KF-Multi` 同屬估計器複雜化；AGC 是 `Dual HV max()` 連續化，先用 E3 證明「非對稱」有價值再談 |
| `p=1` × `p=2` 雙軌 | **`p` 固定 = 2** | `1/σ`（定波動、較低換手）與 `1/σ²`（Kelly 成長）的差異屬已知理論結論（Harvey et al., 2018 註腳 7） |
| `E5` MPC（原註腳探索組） | **正式納入主表** | Exact `R_10` 後換手 `158% → 231%`，MPC/Partial Adjustment 正是針對換手效率的控制律，與 E3 屬同問題的兩種解法 |
| `CUSUM` 與 `C1` 整體比較 | **改為 Ablation（拆開 Surprise 分支）** | 既有 `KF-Smooth↑` 已有單期 Surprise 分支（`e > 2√S` 時 `Q×25`）；須驗證「累積型」是否勝過「單期型」 |

### 2.2 共同條件與執行紀律
- **基準組**：`C1 = Rate-Kelly KF-Smooth↑`（exact `R_10 = 0.06218128`）、`C2 = Lo Dual HV`、`B1 = Same-Beta 靜態月再平衡`。
- **引擎條件**：`t−1` 嚴格因果、`L_max = 1.6×`、單邊成本 `5 bps`（另跑 `20 bps` 壓力）。死區 `δ = 0.15` 為 `C1 / E3 / E4b` 共同條件；**`E5` 以 MPC 控制律取代死區**。
- **區間**：全區間 `1986–2026`；危機子區間 `1987`、`2000–2002`、`2008`、`2020`、`2022` 分別報告。
- **獨立實作**：新增 `experiments/phase1_minimal.py`，**不修改根目錄 SSOT 或生產引擎**。
- **必報指標**：`CAGR`、`Ann. Vol`、`Sharpe`、`Sortino`、`MDD`、`Calmar`、平均 Beta、年化換手率、`Same-Beta Excess Sharpe`；`E4b` 另報觸發次數與日期；`E5` 另報追蹤誤差（`|w − w_target|` 平均與 P90）。

### 2.3 三組實驗定義

#### A. `E3`：Slew-Rate（非對稱「快降慢升」硬上限，最先跑）
- **實作**：降倉不限速；回補時，**目標 Beta 單日增幅**上限 `Δw⁺ ∈ {0.05, 0.10, 0.20}`（3 個 plateau 點）。死區 `δ` 對「限速後的目標」評估（目標先爬升、累積偏離達 `δ` 才交易）。
- **對照**：`C1` 原版（不限速）。
- **判讀**：檢驗復甦期（`2009`、`2020H2`、`2023`）報酬損失 vs. 危機期 `MDD` 改善與換手率變化。

#### B. `E5`：MPC 二次懲罰 / Partial Adjustment（控制律效率實驗）
- **變因隔離**：固定使用 `C1` 的 `KF-Smooth↑` 目標 Beta 序列，不疊加 E3 或 E4b；**最小交易門檻固定 `|Δw| < 0.02` 不交易**。
- **控制律**：每期最小化 `q·(w − w_target)² + r·(Δw)²`，等價於 `w_t = w_{t−1} + λ·(w_target − w_{t−1})`，其中 `λ = q/(q+r)`。
  - `E5-sym`（對稱）：`λ ∈ {0.25, 0.50, 0.75}`
  - `E5-asym`（非對稱）：降倉 `λ⁻ = 1.0`（即時），回補 `λ⁺ ∈ {0.25, 0.50}`
- **判讀重點**：繪製「換手率 vs. 追蹤誤差」**效率前緣散點圖**（確認是否外移，而非沿同一條前緣移動）；並將 `E5-asym`（比例式慢升）與 `E3`（硬上限慢升）直接對比。

#### C. `E4b`：CUSUM Ablation（累積型變點偵測 vs. 單期 Surprise）
| 組別 | 既有 Surprise 分支（`e > 2√S, Q×25`） | CUSUM 重置 |
| :--- | :---: | :---: |
| `C1`（基準） | 開 | 無 |
| `C1-nosurp` | **關** | 無 |
| `C1-cusum` | **關** | 有 |

- **CUSUM 公式**：`z_t = e_t/√S_t`，上行累積和 `C_t⁺ = max(0, C_{t−1}⁺ + z_t − k)`；當 `C_t⁺ > h` 時執行 `P ← γ·P` 並將 `C_t⁺` 歸零。
- **參數 plateau（2×2）**：`k ∈ {0.5, 1.0}`、`h ∈ {3, 5}`；`γ` 固定使用與既有 surprise 分支等效的放大倍數，不做額外掃描。
- **判讀**：須同時勝過 `C1-nosurp`（證明 CUSUM 本身有效）且勝過 `C1`（證明值得取代單期 surprise）；若觸發點大量落在平靜期（受波動率叢聚干擾誤報），直接判機制不成立。

### 2.4 預註冊勝出門檻（跑之前寫死，任一不過即淘汰）
1. **Same-Beta Sharpe ≥ C1 + 0.02**，且 `Calmar` 不低於 `C1`。
2. **MDD 至少淺 2pp**，或 MDD 不深於 `C1` 且 `CAGR ≥ C1 + 0.5pp`。
3. **年化換手率 ≤ 250%** 且 `≤ C1 + 20pp`。（**`E5` 效率勝出例外條款**：換手 `≤ C1 − 50pp` 且 `Sharpe ≥ C1 − 0.01`、MDD 不深於 `C1`）。
4. **20 bps 成本下排名不反轉**（對 `C1` 的 Sharpe 領先仍為正；`E5` 效率勝出者 `20 bps` 下差距不得擴大至 `−0.03` 以下）。
5. **危機子區間**：5 個子區間中至少 3 個 `MDD` 不比 `C1` 深超過 `1pp`。
6. **Plateau 穩健性**：相鄰參數點結論同號；單點勝出視為過擬合淘汰。

### 2.5 確定性壓力測試（取代模糊區間）
- **跳空爆波測試（Jump-to-High-Vol）**：從平靜期（`σ` 取近一年低分位、`w` 近 `L_max`）啟動，第 1–5 日報酬固定為 `−4%, −3%, −2%, 0%, +2%`，第 6–20 日為年化 `σ = 60%` 的交替 `±2%`（符號固定 `− + − + …`）。並列輸出 `C1 / E3 / C1-cusum / E5-sym(λ=0.5) / E5-asym(λ⁺=0.5)` 每日 `w_t`、降至 `1.0×` 以下所需天數與累計回撤。
- **危機期滑價倍增測試**：在 `σ` 高於歷史 P90 的日子將單邊交易成本由 `5 bps` 拉高至 **`20 bps`**，其餘 `5 bps`，檢驗淨 CAGR 與排名變化。

### 2.6 執行順序與停損
1. **先跑 `E3`**：若 3 個 plateau 點全數淘汰，則 **AGC 不再重啟**。
2. **次跑 `E5`**：與 `E3` 橫向對比；若效率前緣未外移，MPC 結案、維持死區。
3. **最後跑 `E4b`**：若不勝 `C1-nosurp` 則結案；若勝 `C1-nosurp` 但不勝 `C1`，代表既有 surprise 分支已足夠，同樣結案。
4. 先在對話回報「總表＋6 項門檻 pass/fail＋E5 效率前緣圖＋結論」，經核可後才寫入 `reports/LESSONS_LEARNED.md`。

---

## 3. Workstream P1-B：最小 CI 回歸測試規格（`petahung/monte_carlo_sim`）

- **目標**：用零依賴 `node --test`（Node ≥ 20）＋凍結 fixture CSV（截取約 600 列，不吃活資料 `data/ndx_leveraged.csv`）鎖住五個核心數值行為，離線執行時間 `< 10–60 秒`。
- **檔案佈局**：
  ```text
  tests/
    fixtures/ndx_fixture.csv      # 凍結序列（危機段 + 平穩段）
    helpers/extract.js            # index.html 常數擷取、GAS vm 載入
    t1_parity.test.js             # 常數與 GAS σ parity + 封殺 1.11x 變體
    t2_leverage_cost.test.js      # 2x/3x 合成報酬與 -34% 截斷行為
    t3_liquidation.test.js        # 質押強平精確解與 isBankrupt 真值表
    t4_twr.test.js                # TWR 現金流乾淨性與 MWRR=IRR
    t5_causality_kf.test.js       # t-1 因果性（改末 30 天前段不變）+ KF 一步更新與 Rate-Kelly
  .github/workflows/regression.yml
  ```
- **五組測試重點**：
  - **T1（Parity）**：擷取 `index.html` 兩處 `KF_R_10` 斷言 `= 0.06218127575867008`（容差 `1e-15`）；`vm` 載入 `gas/BetaMonitor.gs` 比對 `KF_CONST` 全常數與凍結資料 `σ_kf`（差 `< 1e-12`）；正則 `1\.11[0-9]` 掃描禁止 ex-post scalar 殘留。
  - **T2（槓桿成本）**：`L ∈ {2,3}`、`r ∈ {-5%, 0%, +5%}`、`r_f ∈ {0%, 4.3%}` 驗證 `L·r − (L−1)·r_f/252 − ER/252`，並鎖死 `r = -34%` 地板行為。
  - **T3（強平精確解）**：驗證 repay 後 `(loan−repay)/(assets−repay) = liqLtv × 0.9`（容差 `1e-9`）及 `isBankrupt` 真值表。
  - **T4（TWR 乾淨性）**：合成路徑＋DCA 注入＋提領，驗證 TWR CAGR 與無現金流版一致（容差 `1e-9`），檔頭註明目前屬複寫層驗證。
  - **T5（因果性與 KF）**：將 fixture 末 30 天改為 `±20%`，斷言先前 `σ` 序列逐位元不變；手算驗證 KF 正常／Surprise（`Q×25`）雙分支與 `Rate-Kelly` 目標函數邊界。
- **CI 觸發與 3 PR 落地步驟**：`regression.yml` 僅監聽 `index.html`、`gas/**`、`scripts/**`、`tests/**`（排除 `data/**`）。
  - **PR 1 (`P1-B1`)**：骨架＋fixture＋T1＋`regression.yml`＋同步更新 `.github/workflows/llm_audit.yml` 排除 `:!tests/fixtures/*.csv`
  - **PR 2 (`P1-B2`)**：T2＋T3＋T5
  - **PR 3 (`P1-B3`)**：T4＋寫入 `LESSONS_LEARNED.md` 與 golden 變更規範

---

## 4. Workstream P1-C：引用文獻盤點指令（目標產出 `docs/REFERENCES.md`）

請掃描整個 repository（`reports/` 含 `archive/`、根目錄 `*_SPEC.md` 與 `README.md`、`docs/` 含 `legacy/`、所有 `.html` 及 `.py / .js / .gs` 註解）：
1. **嚴格規則**：嚴禁腦補（原文未載明標題／期刊／年份時標註 `[原文未載明]`）；同篇去重合併並列出所有出現路徑；依主題分類（波動率管理／時間序列動能／凱利公式與最佳槓桿／濾波與統計方法／其他理論與反例）。
2. **必填欄位**：`作者與年份`、`文獻標題與出處`、`本專案採用的核心概念或指標`、`對應策略編號或模組`、`引用位置`、`目前定位（Active SSOT / Classic Benchmark / Legacy / 已否決或反例）`。
3. **額外清單**：文末獨立列出「程式碼或規格有使用到學術模型，但尚未標註引用來源」的項目。
4. **輸出方式**：先於對話中輸出供核對，確認無誤後再寫入 `docs/REFERENCES.md`。

*(附註：先前已核對 **Harvey et al. (2018)**，其 *The Impact of Volatility Targeting*, JPM 45(1) 第 16 頁**註腳 7**明確記載 volatility scaling (`1/σ`) 換手率低於 variance scaling (`1/σ²`)，建議盤點時直接依此註腳層級精確登錄。)*

---

## 5. Backlog（2027 Active vs. Closed / Shelved）

### 5.1 Active Backlog（2027 尚待執行）
- **Forward OOS Shadow Period（1–2 季實盤對照，`reports/strategy_health_log.csv`）**：持續追蹤 `beta_drift,rate_kelly_kf` 平行運行與季度三支柱健檢（PR #98/#99）。**推翻／檢討條件**：觸發 RED 警戒（依 60d gap 護欄）或實盤追蹤誤差／摩擦顯著偏離 `R3` 預期。
- **OHLC 區間波動率估計器（Garman-Klass / Yang-Zhang，2026-12-28 登錄）**：以每日 `OHLC` 取代純收盤 `HV10` 作為 `1D KF` 觀測輸入（`2026-12-29` 查核確認 `data/ndx_leveraged.csv` 目前僅含收盤價，須先補齊並驗證 `1986–2000` 區間 `Open/High/Low` 完整度）。**升版門檻**：嚴格 `t-1` 因果、`Forward-21d QLIKE < 0.295`、`5/20 bps` 同 β 配對 MC（權威基準為 `200p` Strict In-Path 重算）全面勝過 `1D KF-Smooth↑`，且年化換手 `< 250%`。**推翻條件**：`QLIKE ≥ 0.295`、`TO ≥ 250%`，或 `20 bps` In-Path Sharpe 勝率 `≤ 50%`。

### 5.2 Closed / Shelved Items（已結案或擱置）
- **連續平滑趨勢乘數疊加（Continuous Smooth Trend × Vol Control）**：**Closed（已驗證並淘汰，2026-12-29）** — `experiments/smooth_trend_verify.py` 確認 `0/18` 高原點於 NDX 同 β 勝過 `C1`（`200p` Strict In-Path MC Sharpe 勝率僅 `15.5%–24.0%`）；跨市場 `C1×Sym` 勝出主因係抵銷 `μ=16%` 過度槓桿，無 `μ` 之 `S3a Lo Dual` 仍於 `7/10`（`20bp`: `8/10`）市場以不到一半換手領先；詳見 `LESSONS_LEARNED.md §4`。
- **`E1a / E1b`（Asymmetric AGC）**：**Closed（不再重啟）** — `E3` 三個 plateau 點已全數淘汰（PR #77），`LESSONS_LEARNED.md §4`。
- **`E2a / E2b`（2-State IMM）**：**Closed（已驗證並淘汰，PR #95）** — `experiments/e2_imm_verify.py` 確認 `E2a` 劣化 QLIKE、`E2b` 推升 TO 至 `315%–358%` 並於 `20 bps` 反轉；詳見 `LESSONS_LEARNED.md §4`。
- **`O3`（Proportional Spider-Web / Drift / 3×）**：**Closed（附錄對照組，PR #102/#103）** — 純價格逆勢無熔斷網格家族 MDD `-91.8%~-99.5%`，永久保留作為反面教材。
- **`p=1` 縮放雙軌對照**：**Shelved** — 一次方定波動 vs. 二次方 Kelly；僅在未來有獨立「純定波動產品線」需求時重啟。
- **VIX / VXN 隱含波動率觀測整合**：**Shelved** — `KF-Multi` 已否決；若重啟須限定正規時段收盤數據並與近月期貨價差交叉檢核（防範 `2024/8/5` 盤前失真）。
- **GAS 實盤防護（P0）**：**Completed（PR #73 / #92）** — `Config` 防護與 `doGet(notify)` / blending fail-closed 已由 `tests/t6_blending_notify.test.js` 鎖死。
