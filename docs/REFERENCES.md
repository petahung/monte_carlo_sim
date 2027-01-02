# 引用文獻盤點表（Repository References Inventory）

> **目的**：彙整 `petahung/monte_carlo_sim` 全倉庫（`reports/`、`*_SPEC.md`、`README*.md`、`docs/` 含 `legacy/`、`index.html`、`Quantitative_Finance_Primer_v2.html`、`gas/`、`scripts/`、`tests/`）所引用的學術文獻與理論出處，嚴格去重並標明目前定位。
> **收錄原則**：嚴禁腦補——原文未載明標題、期刊或發表年份者一律標註 `[原文未載明]`。
> **最後更新**：2027-01-02

---

## 1. 波動率管理（Volatility Management）

| 作者與年份 | 文獻標題與出處 | 本專案採用的核心概念或指標 | 對應策略編號或模組 | 引用位置 | 目前定位 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Moreira & Muir (2017)** | *Volatility Managed Portfolios*, *The Journal of Finance*, 72(4), 1611–1644 (`doi:10.1111/jofi.12513`) | 變異數倒數縮放 `w_t = min(L_max, c / σ²)`（固定常數 `c`） | `S2m`（`index.html`、`gas/BetaMonitor.gs`、`scripts/run_phase12_verify.py`、`scripts/run_param_sensitivity.js`、`scripts/run_mu_ab_experiment.py`） | `reports/EXTERNAL_OPINION_RATE_KELLY_SMOOTH_KF.md`、`index.html`、`README.md`、`README.zh-TW.md`、`STRATEGY_BENCHMARK_SPEC.md`、`reports/LESSONS_LEARNED.md`、`docs/MASTER_PLAN.md`、`gas/BetaMonitor.gs`、`gas/README.md`、`scripts/archive/gas_rebalance_signal.gs` | **Active SSOT**（Frozen Top 5 #3） |
| **Harvey, Hoyle, Korgaonkar, Rattray, Sargaison & Van Hemert (2018)** | *The Impact of Volatility Targeting*, *The Journal of Portfolio Management*, 45(1), 14–33 (`doi:10.3905/jpm.2018.45.1.014`；第 16 頁**註腳 7** 記載 `1/σ` 換手率低於 `1/σ²`) | Volatility scaling (`1/σ`) 與 Variance scaling (`1/σ²`) 換手率與風險調整報酬差異 | `S3a/S4`（`1/σ`）vs. `S2a/S2b/S2m`（`1/σ²`）雙軌對照、Phase 1 最小實驗設計（`p=2` 固定依據） | `reports/EXTERNAL_OPINION_RATE_KELLY_SMOOTH_KF.md`、`docs/MASTER_PLAN.md` | **Active SSOT**（研究設計與歸因依據） |
| **Lo (2016)** | `[原文未載明標題與出處]`（`index.html` 載明 *Volatility Targeting — Low-Vol Defensive (Lo, 2016)*） | 一次方目標波動縮放 `w_t = min(L_max, σ_tgt / σ)`，並延伸動態利率版 `Rate-Lo` | `S3a`、`S3b`、`S4`（`index.html`、`gas/BetaMonitor.gs`、`scripts/run_phase12_verify.py`、`scripts/run_mu_ab_experiment.py`） | `index.html`、`README.md`、`README.zh-TW.md`、`STRATEGY_BENCHMARK_SPEC.md`、`reports/LESSONS_LEARNED.md`、`gas/BetaMonitor.gs`、`scripts/run_phase12_verify.py` | **Active SSOT**（Frozen Top 5 #4 `S4`、#5 `S3a`） |
| **Cederburg, O'Doherty, Wang & Yan (2020)** | *On the Performance of Volatility-Managed Portfolios*, *Journal of Financial Economics*, 138(1), 95–117 (`doi:10.1016/j.jfineco.2020.04.015`) | 103 種權益策略即時回測無系統性超額表現；指出事後全樣本常數縮放與實盤即時實作的落差 | 禁止 ex-post 常數（如 `×1.113`）進入生產引擎之反例依據（`STRATEGY_BENCHMARK_SPEC.md` §1） | `docs/REFERENCES.md`（外部文獻補強，原引自 Summitward 2026 導讀） | **Classic Benchmark**（反確認偏誤／即時可行性邊界） |
| **Bongaerts, Kang & van Dijk (2020)** | *Conditional Volatility Targeting*, *Financial Analysts Journal*, 76(4), 54–71 (`doi:10.1080/0015198X.2020.1790853`) | 10 國股市（1982–2019）跨市場檢驗：傳統波動率控管在非美市場可能加深 MDD 並拉高 Expected Shortfall；僅在極端波動狀態調整曝險之條件式規則較穩健 | 跨市場 OOS 檢驗警覺（`Nikkei`/`FTSE`/`SSE`）與未來「條件式極端波動煞車」候選對照 | `docs/REFERENCES.md`（外部文獻補強，原引自 Summitward 2026 導讀） | **Classic Benchmark**（跨市場邊界與條件式控制參考） |
| **Barroso & Detzel (2021)** | *Do Limits to Arbitrage Explain the Benefits of Volatility-Managed Portfolios?*, *Journal of Financial Economics*, 140(3), 744–767 (`doi:10.1016/j.jfineco.2021.02.009`) | 計入交易成本後多數非市場因子之波動率管理優勢歸零；市場因子雖可承受成本，但超額表現高度集中於高市場情緒期 | `5–20 bps` 成本壓力測試與 `< 250%/yr` 換手紅線之實證支撐（`STRATEGY_BENCHMARK_SPEC.md` §1–§2） | `docs/REFERENCES.md`（外部文獻補強，原引自 Summitward 2026 導讀） | **Classic Benchmark**（交易成本與情緒狀態邊界） |
| **Hood & Raughtigan (2024 / 2025)** | *Volatility Targeting Is Trendy: Documenting the Trend Exposure Embedded in Volatility-Managed Strategies*（`SSRN 4773781`, `doi:10.2139/ssrn.4773781`, Jan 2024）；刊出題名 *Volatility Targeting Is Trendy: How Trend Following Explains Alpha in Volatility-Managed Strategies*, *The Journal of Portfolio Management*, 52(1), 100（Nov 2025；迄頁 `[原文未載明]`） | 股市槓桿效應（下跌伴隨高波、上漲伴隨低波）使波動率目標策略在機械結構上內建平滑趨勢曝險；控制趨勢曝險後，美股長史與 14 國股指期貨之 Vol Targeting Alpha 主要歸因於趨勢，而無槓桿效應之商品、債券、匯率期貨則不成立 | 解釋 `experiments/smooth_trend_verify.py`（`tanh/sigmoid × Vol Control` 於 NDX `0/18` 淘汰）與 `experiments/oracle_bounds.py`（`O1-SB` 提前避險紅利）之機制歸因；界定跨資產外推邊界（股指紅利不可直接外推至債券／商品／加密貨幣） | `docs/REFERENCES.md`（外部文獻補強，對應 `reports/LESSONS_LEARNED.md` §4 `Continuous Smooth Trend` 淘汰歸因） | **Classic Benchmark**（機制歸因與跨資產邊界依據） |

---

## 2. 時間序列動能（Time-Series Momentum）

| 作者與年份 | 文獻標題與出處 | 本專案採用的核心概念或指標 | 對應策略編號或模組 | 引用位置 | 目前定位 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Moskowitz, Ooi & Pedersen (2012)** | *Time Series Momentum*, *Journal of Financial Economics*, 104(2), 228–250 (`doi:10.1016/j.jfineco.2011.11.003`) | `252d` 與 `21/63/252` 混合時間序列動能訊號、60 日質心 EWMA 波動率 | `S5a`（AQR TSMOM 252d）、`S5b`（Multi-TSMOM）、`scripts/benchmark_strategies.py`、`scripts/run_phase12_verify.py`、`scripts/run_param_sensitivity.js` | `reports/EXTERNAL_OPINION_RATE_KELLY_SMOOTH_KF.md`、`scripts/benchmark_strategies.py`、`scripts/run_phase12_verify.py`、`reports/LESSONS_LEARNED.md` | **已否決或反例**（Track A Batches 1–2 淘汰，雙巴換手 `802%–1,620%`） |
| **Daniel & Moskowitz (2016)** | *Momentum Crashes*, *Journal of Financial Economics*, 122(2), 221–247 (`doi:10.1016/j.jfineco.2015.12.002`) | 動能策略反彈期崩盤風險與波動率控管背景 | 外部審查對趨勢 overlay 之風險背景討論 | `reports/EXTERNAL_OPINION_RATE_KELLY_SMOOTH_KF.md` | **Classic Benchmark**（理論風險背景） |
| **Barroso & Santa-Clara (2015)** | *Momentum Has Its Moments*, *Journal of Financial Economics*, 116(1), 111–120 (`doi:10.1016/j.jfineco.2014.11.010`) | 動能策略波動率高度時變且具可預測性，定波動縮放可大幅壓縮動能崩盤尾部風險並拉高 Sharpe | 2027 Backlog「連續平滑趨勢乘數 × 波動率控管」（`docs/MASTER_PLAN.md` §5.2，已驗證淘汰） | `docs/REFERENCES.md`（外部文獻補強，原引自 Summitward 2026 導讀） | **Classic Benchmark**（趨勢 × 波動率疊加理論參考） |

---

## 3. 凱利公式與最佳槓桿（Kelly Criterion & Optimal Leverage）

| 作者與年份 | 文獻標題與出處 | 本專案採用的核心概念或指標 | 對應策略編號或模組 | 引用位置 | 目前定位 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Kelly (1956)** | 《資訊率的新詮釋》（貝爾實驗室論文；英文原題與期刊卷期 `[原文未載明]`） | 最大化對數財富成長率之最佳下注比例 `f*`，延伸為含無風險利率與融資利差之半凱利 `0.5·(μ − r_f − s)/σ²` | `S2a` / `S2b`（`Rate-Kelly`）、`index.html`、`gas/BetaMonitor.gs`、`Quantitative_Finance_Primer_v2.html` | `index.html`、`Quantitative_Finance_Primer_v2.html`、`docs/legacy/2024-10-19_monte_carlo_sim_cagr.md`、`docs/legacy/2024-11-13_optimal_exposure_kelly.md`、`STRATEGY_BENCHMARK_SPEC.md`、`reports/LESSONS_LEARNED.md`、`README.md`、`README.zh-TW.md` | **Active SSOT**（Frozen Top 5 #1 `S2b`、#2 `S2a`） |
| **Thorp (`[發表年份未載明]` / 2017 自傳)** | *The Kelly Criterion and the Stock Market*（連結載於 legacy md；期刊出處 `[原文未載明]`）；*《A Man for All Markets》（2017）* | Kelly 準則於股市之最佳槓桿實證、Half-Kelly 安全邊際 | 概念導讀與 Half-Kelly 風險控管背景 | `docs/legacy/2024-10-19_monte_carlo_sim_cagr.md`、`docs/legacy/2024-11-13_optimal_exposure_kelly.md`、`index.html` | **Legacy**（理論背景與導讀） |
| **Shannon (1948)** | 《通訊的數學理論》（英文原題與期刊 `[原文未載明]`）與 Shannon's Demon | 資訊熵與對數成長率數學根源、再平衡波動率萃取直覺 | 概念導讀與理論背景 | `index.html`、`docs/legacy/2024-11-13_optimal_exposure_kelly.md` | **Legacy**（理論背景與導讀） |

---

## 4. 濾波與統計方法（Filtering & Bootstrap / Econometric Methods）

| 作者與年份 | 文獻標題與出處 | 本專案採用的核心概念或指標 | 對應策略編號或模組 | 引用位置 | 目前定位 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Politis & Romano (1994)** | `[原文未載明標題與期刊]`（載明 Stationary Block Bootstrap, 1994） | 幾何分布區塊長度（`L = 126`）之平穩區塊重抽樣，用於配對 MC 路徑模擬 | MC 模擬引擎（`index.html`、`scripts/backtest_rebalance_triggers.py`、`scripts/benchmark_kalman_vol.py`、`scripts/run_phase12_verify.py`、`scripts/run_kf_multi_verify.js`） | `README.md`、`README.zh-TW.md`、`index.html`、`scripts/backtest_rebalance_triggers.py`、`scripts/benchmark_kalman_vol.py` | **Active SSOT**（核心 MC 評測引擎） |
| **Corsi (2009)** | `[原文未載明標題與期刊]`（載明 `HAR-RV (Corsi 2009)`） | 日／週／月（1d/5d/21d）異質自回歸已實現波動率模型（擴展視窗 Ridge OLS） | `HAR-RV` 波動率估計器對照組（`scripts/run_phase12_verify.py`） | `scripts/run_phase12_verify.py`、`reports/LESSONS_LEARNED.md` | **已否決或反例**（Phase 1–2 MDD `-58.0%`、QLIKE `0.3620`，僅作計量基準） |

---

## 5. 其他理論與反例（Other Theories & Counterexamples）

| 作者與年份 | 文獻標題與出處 | 本專案採用的核心概念或指標 | 對應策略編號或模組 | 引用位置 | 目前定位 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Merton (`[年份未載明]`)** | `[原文未載明標題與出處]`（Merton's Blur；另於 `index.html` 提及 Merton & Scholes LTCM 案例） | 預期報酬 `μ` 估計誤差極大（Merton's Blur），解釋為何純滾動 `μ_t` 劣於靜態或貝氏收縮估計 | `STRATEGY_BENCHMARK_SPEC.md` §3.1（Tier 1 誤設風險）、`scripts/run_mu_ab_experiment.py` | `STRATEGY_BENCHMARK_SPEC.md`、`reports/LESSONS_LEARNED.md`、`index.html` | **Active SSOT**（研究憲法核心風險原則） |
| **黃正傳 (`[年份未載明]`)** | `H-Model`（`[原文未載明正式出版資訊]`，作者自述未公開規則） | 無停損槓桿原則（已由 Half-Kelly + `L_max` 覆蓋） | 排除策略紀錄 | `reports/LESSONS_LEARNED.md` §4 | **已否決或反例**（Pre-screen excluded） |

---

## 6. 程式碼或規格有使用到學術模型，但尚未標註引用來源的項目

1. **Kalman Filter 狀態空間對數波動率模型（`KF-Smooth↑` / `KF-Fast` / `KF-Multi`）**（`index.html`、`gas/BetaMonitor.gs`、`scripts/benchmark_strategies.py`、`scripts/run_kf_multi_verify.js`）：使用 AR(1) 狀態空間、$\chi^2_{df=9}$ 對數標準差偏差修正 `0.5*(digamma(4.5)-ln(4.5))` 與變異數 `0.25*trigamma(4.5)`、以及 Joseph-form 協方差更新，未標註 Kalman 濾波與對數卡方波動率狀態空間模型原始文獻。
2. **`GJR-GARCH(1,1)`**（`scripts/run_phase12_verify.py`、`reports/LESSONS_LEARNED.md`）：作為非對稱計量經濟波動率基準，未標註原始文獻出處。
3. **`Forward-21d QLIKE` 損失函數**（`STRATEGY_BENCHMARK_SPEC.md`、`reports/LESSONS_LEARNED.md`、`scripts/run_phase12_verify.py`）：使用嚴格正則變異數評分準則 `r²/σ̂² - ln(r²/σ̂²) - 1`，未標註來源文獻。
4. **`DSR`（Deflated Sharpe Ratio）與 `PBO`（Probability of Backtest Overfitting）**（`reports/LESSONS_LEARNED.md` §3–§4）：用於多重檢定過度擬合懲罰與淘汰門檻，未標註來源文獻。
5. **`CUSUM` 變點偵測（`E4b` 規格）**（`docs/MASTER_PLAN.md` §2.3）：使用單邊累積和 `C_t⁺ = max(0, C_{t-1}⁺ + z_t - k)`，未標註來源文獻。
6. **`Black-Scholes` / `Itô's Lemma` / `Markowitz 1/N` / `Sharpe` / `Sortino` / `Calmar` 指標**（`Quantitative_Finance_Primer_v2.html`、`index.html`、`scripts/benchmark_strategies.py`）：教育導讀與績效指標有實作或介紹，未附正式書目出處。
