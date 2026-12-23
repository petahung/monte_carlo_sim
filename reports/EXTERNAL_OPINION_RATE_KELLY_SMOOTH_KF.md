# 外部意見：Rate-Kelly + KF-Smooth↑ 的挑戰理由與單一標的替代方案

> **對象：** Antigravity
> **用途：** 研究審查與待辦實作指示；不是交易指令，也不取代 SSOT。
> **日期：** 2026-12-23
> **範圍：** 以 repo 已研究的 NDX 單一市場標的為主。公式、回測口徑、參數與完整實證請以 [`STRATEGY_BENCHMARK_SPEC.md`](../STRATEGY_BENCHMARK_SPEC.md)、[`ARCHITECTURE_SPEC.md`](../ARCHITECTURE_SPEC.md) 及 [`LESSONS_LEARNED.md`](LESSONS_LEARNED.md) 為準。

## 結論摘要

不建議只憑歷史 CAGR 或 Sharpe，就把目前的 Rate-Kelly + KF-Smooth↑ 判為錯誤或立即換掉。它在 NDX 歷史與配對模擬中有競爭力；但它同時承擔固定預期報酬 `μ` 的模型風險、KF 危機減槓桿延遲、估計器與實際曝險的混淆，以及實盤成本／操作風險。這些是要求挑戰它的充分理由，不等於已證明有單一策略在所有風險偏好下更好。

若目標是**降低模型依賴及左尾風險**，專案外部策略中最值得先測的是固定風險預算的目標波動率控制；若目標是**維持相近曝險並比較擇時核心**，則應把連續趨勢與波動率組合、回撤控制或經參數交易成本測試的選擇權尾部保護納入控制組。這些都不是已證明優於現行策略的結論，僅是尚未在本專案受完整 gate 驗證的新候選。已完成的專案內 `Lo 20%/1.2× + Dual-HV`、`Dual-HV Rate-Kelly` 與 `1× B&H` 仍可作基準；事後 beta 倍數不得成為可上線參數。

## 為什麼挑戰 Rate-Kelly + KF-Smooth↑

| 挑戰點 | Repo 內證據／解讀 | 建議措施 |
| :--- | :--- | :--- |
| **固定 `μ=16%` 是高風險輸入** | `μ` 屬最高風險參數；敏感度批次中把 `μ` 從 16% 提至 20% 已觸發 MDD 脆弱性門檻。跨市場實驗也顯示固定 NDX `μ` 不適合直接外推。參見 [`STRATEGY_BENCHMARK_SPEC.md` §3.1–3.2](../STRATEGY_BENCHMARK_SPEC.md#31-three-tier-parameter-taxonomy) 與 [`LESSONS_LEARNED.md` §3.4–3.5](LESSONS_LEARNED.md#34-deferred-follow-up-items-completed--phase-34-2026-12-19)。 | NDX 研究須保留 `μ` 壓力測試；不得把 NDX 固定值外推到其他標的。優先比較無 `μ` 的防禦控制組。若重開動態 `μ_t`，先預註冊並完成完整配對 MC 與成本壓力，不可因單一路徑結果直接採用。 |
| **KF-Smooth↑ 的平滑可能延遲危機降曝險** | 歷史危機檢視中，KF-Smooth↑ 在 5 個危機中的 4 個落後 Dual-HV；2008 年到達 `β≤0.75×` 花 `229` 個交易日，Dual-HV 為 `10` 日。平滑不是免費降噪，可能以危機反應速度換低換手。參見 [`LESSONS_LEARNED.md` §2.1、§5.3](LESSONS_LEARNED.md#21-kf-smooth-vs-dual-hv-leverage-effect-vs-timing-skill)。 | 執行 R₁₀ parity 前後的危機日期回放，逐日核對訊號、曝險、最大回撤與到達 `β≤0.75×` 的交易日數；不可只比較全期間 CAGR。測試必須嚴守 `t-1` 資訊。 |
| **表面績效增益可能是曝險差，而非擇時能力** | 原始 KF 與 Dual-HV 的平均 beta 不同；同 beta 的 `×1.113` 是全樣本事後校準，只能作歸因診斷，不得拿來當 live 參數。未調整 KF 的歷史 MDD 亦深於 Dual-HV。參見 [`LESSONS_LEARNED.md` §1.1、§2.1、§3.3](LESSONS_LEARNED.md#11-frozen-benchmark-top-5-evaluation-baseline--approved-2026-12-19-same-beta-reference)。 | 比較策略時報告平均有效 beta，使用相同曝險的控制組；配對勝率須在同一路徑計算。禁止把 ex-post `×1.113` 或其變形植入正式策略。若要做可部署的 beta 匹配，只能事前定義風險預算／曝險上限並重新驗證。 |
| **換手、稅費與執行摩擦模型不完整** | KF-Smooth↑ 歷史／MC 換手高於低槓桿 Lo Dual；目前標準成本壓力仍未涵蓋所有實際摩擦。台灣 ETF 賣出交易稅、買賣價差、溢折價、匯兌、延遲執行及應稅帳戶實現損益可能改變排名。參見 [`STRATEGY_BENCHMARK_SPEC.md` §1](../STRATEGY_BENCHMARK_SPEC.md#1-core-backtest-invariants-non-negotiable) 及 [`LESSONS_LEARNED.md` §5.3](LESSONS_LEARNED.md#53-live-execution-risk-trade-off-annual-static-β12-vs-pure-rate-kelly-kf-smooth)。 | 將實際標的／ETF 的交易稅與費用獨立列項；對 `t-2` 延遲及合理滑價做敏感度。沿用規格中的雙成本情境與換手報告；若標的不是 NDX 指數本身，另驗證追蹤誤差、總報酬口徑與溢折價。 |
| **單一標的訊號不等於整體投組風險控制** | NDX 波動率狀態不能代表台股、個股、加密資產、債券或帳外負債的風險；實際投組可能有基差與保證金風險。參見 [`LESSONS_LEARNED.md` §5.3](LESSONS_LEARNED.md#53-live-execution-risk-trade-off-annual-static-β12-vs-pure-rate-kelly-kf-smooth)。 | 本研究結論限定於 NDX／其明確指定的可交易代理標的，不宣稱適用於整體資產配置；採用前做標的映射與帳戶風險審查。 |
| **KF 實作常數 parity 尚未關閉** | 已發現 `W=10` 的精確觀測變異數與 live JS/GAS 常數不同；這可能改變 Kalman gain、換手與危機反應。現有文件把 Phase 4 R₁₀ parity 和危機回放列為 P0，故不能把既有研究結果誤讀為 live 實作已完全驗證。參見 [`LESSONS_LEARNED.md` §3.5、§5.2](LESSONS_LEARNED.md#52-filter-constant--paired-benchmark-verification-guardrails-2026-12-22)。 | 先完成並審核 P0 parity；比對 `index.html`、`gas/BetaMonitor.gs`、Python／Node 驗證器和輸出訊號。未通過前，不要變更 live 策略或以新常數宣稱策略改善。 |

## 單一市場標的有沒有本專案範圍之外的更好策略？

**目前沒有可由 repo 證據支持的無條件答案；但有四類值得進入正式外部挑戰的策略。**「更好」仍取決於成長、MDD、UC/Lock-up、模型風險、換手或執行成本。以下候選須被視為新策略，不可重複使用已完成的專案內成果冒充外部實證：

| 候選（專案外部策略） | 核心規則 | 單一 NDX 標的上的潛在優點 | 領先風險／尚未證明 |
| :--- | :--- | :--- | :--- |
| **目標波動率控制（Inverse Volatility / Volatility Targeting）** | `w_t = min(w_max, σ_target / σ_t, w_risk)`；先用嚴格 `t-1` 波動率估計器，最初可用 EWMA 或實證已存在的 Dual-HV／KF，只比較相同估計器與相同風險預算。 | 移除固定 `μ`，直接把槓桿連結到投資者接受的波動率預算；低波動擴張、高波動降槓桿；不需估計預期報酬。相關研究背景：[S1]、[S2]。 | 是否消除或改善尾部取決於估計器反應速度；與 Lo/Kelly 結果混用會造成曝險差。須區分目標值、cap、rebalancing deadband 與成本。 |
| **連續趨勢 × 波動率控制（Smooth Trend-Volatility Overlay）** | `w_t = cap(σ_target / σ_t · f(trend_t))`；趨勢因子使用連續平滑趨勢，例如 logistic-scaled 200/250d trend，不允許已拒絕的 binary switch。 | 對 sustain bear 有額外方向制動；比只看當期波動更可能在趨勢反轉前降低曝險；可設計為連續控制，降低 whipsaw。相關趨勢研究背景：[S3]、[S4]。 | 註冊後須證明不是專案內已拒絕的 MA/TSMOM 變形；參數搜尋、趨勢延遲與過度過配易產生 false edge。 |
| **回撤控制／CPPI（Cushion & Drawdown Control）** | 以回撤參考價或 cushion 設定 `w_t = clamp(k_cushion × (V_t - floor_t) / V_t, 0, w_max)`；每一期只使用可得資訊更新 peak／floor。 | 明確鎖定最大回撤／資產保護需求；可少用預期報酬。CPPI 的理論背景見 [S5]。 | floor 偏高時容易過度下槓桿或永久失去長期成長；需處理連續複利、保證金、虛擬 peak 與實盤交易缺口。 |
| **尾部對沖／買跌保護的 CVaR Overlay** | 以小比例尾部保護或動態期權 delta 套入核心風險，目標是降低 portfolio CVaR 或 tail beta；不得將回測中的期權協定替代為事後便宜的保護。 | 在 NDX／可交易代理上，可能在崩盤或右尾成本高的 regime 明確改善 MDD；波動高時可切換，可能比純指數波動控制更快。 | 套利、買賣價差、rho/roll、期權流動性、稅務、保費成本、realized margin 與隱含波動率偏高是硬風險；目前 repo 沒有可靠現貨期權資料可直接實證。 |

額外候選：**弱化後的 Robust Kelly**（將預期報酬 shrink 至保守先驗／zero-risk center；僅允許 `μ` 在不可預測區間內變動）可以是研究方向，但它可能只是固定 μ、Lo 或 conservatively target 的變體；若在同一套指標下能重現，應重新分類而不是給予新策略名稱。

**尾部對沖／買跌保護（CVaR Overlay）**作為候選的依據是風險管理假設，而非本 repo 或以下文獻已證明它能改善 NDX 淨績效。只有能取得可交易的歷史期權報價、期限／履約價及完整交易成本時才進入回測；不可用標的現貨波動率替代期權保費。

### 外部策略的優先順序

1. **第一優先：目標波動率控制。** 最直接、可重用、參數數量較少，可與現行 Dual-HV、KF-Smooth、Moreira-Muir 和 Lo 做相同風險預算比較。
2. **第二優先：連續趨勢 × 波動率控制。** 只在新趨勢因子未單純重現 repo 已拒絕的 MA200／binary switch 時考慮；須證明平滑形式和換手門檻。
3. **第三優先：回撤控制／CPPI。** 將「深度回撤」本身定義為目標，而不是用 Sharpe 作代理；低於既定 floor 時要驗證 margin-call、執行延遲與 real-time rebalance。
4. **尾部對沖僅在有實際期權資料和交易成本時進入正式回測。** 不能用完整歷史實現波動率或事後最佳保護費率替代實盤期權成本。

### 專案內基準仍可保留

| 候選（專案內已實證） | 用途 |
| :--- | :--- |
| **`Lo 20%/1.2× + Dual-HV`** | 防禦型、低模型依賴與低換手控制組；不屬本回合「外部策略」。 |
| **`Dual-HV + Rate-Kelly`** | 對現行 KF-Smooth 的直接 estimator control；不消除固定 `μ` 模型風險。 |
| **`1× B&H`** | 零動態參數參照。 |
| **`Moreira-Muir` 固定 `c`（KF）** | 移除明確 `μ` 的現有策略，仍屬專案內候選，不是外部新策略。 |
| **靜態 `β≈1.2` 年度再平衡** | 操作簡單性對照；已有大回撤與長期水下風險，不當作預設優選。 |

### 建議的單一標的決策

1. **若投資者主要在意較低回撤、較低槓桿與較低模型風險：**先驗證外部的目標波動率控制或回撤控制，再比較專案內 `Lo 20%/1.2× + Dual-HV`。這是風險預算選擇，不是同風險優越性的結論。
2. **若目標是 NDX 長期成長且接受模型／回撤風險：**暫不替換；先完成未結研究，再用連續趨勢、目標波動率或 Tail Overlay 分別控制方向、風險預算與尾部，而不是混成單一「外部黑箱」。
3. **若想宣稱一策略在同等風險下優於另一策略：**須使用可事前部署的相同波動率預算／平均 effective beta；不得使用事後全樣本校準倍數；完成配對 MC、成本、參數穩健性、out-of-sample 及危機回放後再下結論。

## 給 Antigravity 的執行指示：先查核已完成事項

本文件是外部意見，不是要求重跑所有既有研究。開始任何實作前，請按以下順序：

1. **先檢查當前 worktree、分支及最新 commit**，再讀三份 SSOT 的相關章節；確認是否已有更新的 PR、報告或測試結果。不要覆蓋未提交修改，也不要依本文件日期假設當前狀態。
2. **核實已完成項目，不要重複開工：**
   - Same-Beta、配對 MC 勝率、`5–20 bps` 成本壓力與 Phase 1–2 已記錄於 [`LESSONS_LEARNED.md` §3.3](LESSONS_LEARNED.md#33-open-verification-gaps-completed--phase-12-2026-12-18)。
   - 跨市場 OOS 與 μ 估計診斷已記錄於 [`LESSONS_LEARNED.md` §3.4](LESSONS_LEARNED.md#34-deferred-follow-up-items-completed--phase-34-2026-12-19)。
   - Sensitivity Track A Batches 1–3 已完成；`KF-Multi` 已完成並拒絕。不可把它們重新當成待做項目；只有新證據改變結論時才提議重開。
3. **查核仍未關閉的項目，再決定實作範圍：**
   - **P0：** R₁₀ parity（含 crisis-speed replay）目前在研究紀錄中標為待辦。先確認是否已有後續 PR／合併結果；若仍未完成，優先完成一致性檢查並記錄 live 訊號、換手、危機反應與 Top 5 排名差異。
   - **Track A Batch 4：** 文件標為等待 P0 後執行，範圍包含 secular-bear、去趨勢壓力、槓桿上限敏感度及正式 Same-Beta／MC 重驗。先確認 P0 狀態；不可略過前置條件。
   - 單一 NDX 的專案外部策略比較仍屬新研究：先預註冊公式、觀測向量、參數、cost、資料缺失與 promotion gate，再搜尋／重用現有 benchmark 與配對 MC 驗證器，不得直接改寫或包裝現有策略。
4. **僅在核實後實作尚未完成的部分。** 新策略／參數先預註冊；不得直接改 live `index.html` 或 GAS。任何 live promotion 都必須遵守 SSOT 的因果性、成本、曝險匹配與 parity 門檻。
5. **更新證據而非只寫結論：** 新增結果須註明資料期間、訊號延遲、費用／交易稅、平均有效 beta、換手、配對 MC 勝率與失敗條件；通過或拒絕後依 [`LESSONS_LEARNED.md` §4](LESSONS_LEARNED.md#4-rejected--excluded-strategies-log) 的紀錄格式更新，並同步修正 backlog 狀態。若新實證未達既有 gate，明確保留為研究候選，不宣稱勝出。

## 本意見的主要引用

- [`STRATEGY_BENCHMARK_SPEC.md` §1–4](../STRATEGY_BENCHMARK_SPEC.md#1-core-backtest-invariants-non-negotiable)：因果性、成本與 MC 協定、Phase 0–4 門檻、參數風險及預註冊規則。
- [`LESSONS_LEARNED.md` §2–3](LESSONS_LEARNED.md#2-key-empirical-findings--peer-review-corrections-2026-12-17)：KF 與 Dual-HV 歸因、危機表現、Same-Beta 及既有驗證。
- [`LESSONS_LEARNED.md` §3.5、§5.2–5.3](LESSONS_LEARNED.md#35-pre-registered-research-backlog-2026-12-22--2026-12-23)：未結研究、R₁₀ parity 與實盤風險取捨。

### 外部策略文獻（背景，不是本專案實證）

以下來源提供候選方法的理論或跨資產研究背景。其市場、樣本、訊號、成本與槓桿設定不等同本 repo 的單一 NDX 測試，不能據此宣稱候選策略在本案勝出；須以 SSOT protocol 獨立重現。

- **[S1]** Moreira, A. & Muir, T. (2017). “Volatility Managed Portfolios.” *The Journal of Finance*, 72(4), 1611–1644. [https://doi.org/10.1111/jofi.12513](https://doi.org/10.1111/jofi.12513). 波動率縮放投組的研究背景。
- **[S2]** Harvey, C. R., Hoyle, E., Korgaonkar, R., Rattray, S., Sargaison, M. & Van Hemert, O. (2018). “The Impact of Volatility Targeting.” *The Journal of Portfolio Management*, 45(1), 14–33. [https://doi.org/10.3905/jpm.2018.45.1.014](https://doi.org/10.3905/jpm.2018.45.1.014). 波動率目標策略的跨資產研究背景。
- **[S3]** Moskowitz, T. J., Ooi, Y. H. & Pedersen, L. H. (2012). “Time Series Momentum.” *Journal of Financial Economics*, 104(2), 228–250. [https://doi.org/10.1016/j.jfineco.2011.11.003](https://doi.org/10.1016/j.jfineco.2011.11.003). 時間序列動能的研究背景；不代表本文件提出的平滑 overlay 已被驗證。
- **[S4]** Daniel, K. & Moskowitz, T. J. (2016). “Momentum Crashes.” *Journal of Financial Economics*, 122(2), 221–247. [https://doi.org/10.1016/j.jfineco.2015.12.002](https://doi.org/10.1016/j.jfineco.2015.12.002). 動能策略的崩盤風險與風險控制背景。
- **[S5]** Black, F. & Perold, A. F. (1992). “Theory of Constant Proportion Portfolio Insurance.” *Journal of Economic Dynamics and Control*, 16(3–4), 403–426. [https://doi.org/10.1016/0165-1889(92)90056-8](https://doi.org/10.1016/0165-1889(92)90056-8). CPPI 的理論來源。

**來源邊界：** 本文件中關於既有策略表現、危機損益、turnover、Same-Beta、paired MC 與已完成／待辦工作的數字，來源一律是上列 repo SSOT 連結，不是 [S1]–[S5]。本環境未能連線取回 DOI 落地頁；新增引用依出版書目資訊列示，外部實作前請由 Antigravity 核實 DOI／書目與全文條件。
