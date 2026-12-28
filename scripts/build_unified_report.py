#!/usr/bin/env python3
"""
build_unified_report.py — Build Unified 3-Tab NDX Strategy & Phase 1–2 HTML Report
==================================================================================
Consolidates the 3 previous reports (kalman_vs_dual_hv.html, strategy_comparison.html,
mc_boxplots.html) plus all Phase 1–2 verification results into a single HTML file
with 3 tabs:
  Tab 1: 波動率估計器與 Phase 1–2 驗證 (QLIKE, Same-Beta, 5–20bps Slippage, mu/Spread,
         MC Paired Win-Rates, Strict In-Path Bootstrap Audit, Vol Trajectory)
  Tab 2: 全策略回測與危機壓力測試 (Full & 2001–2026 Table, Log Equity, Dynamic Beta,
         5 Major Crises Stress Test)
  Tab 3: MC 盒鬚圖與歷史路徑對照 (Pure SVG Box-Whisker CAGR/MDD/20Y Wealth +
         Historical Actual Wealth Multiple Bars + Yellow Historical Markers)

Input : reports/phase12_results.json
Output: reports/ndx_strategy_report.html
"""

from __future__ import annotations

import argparse
import json
import os

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(SCRIPT_DIR)
REPORTS_DIR = os.path.join(ROOT_DIR, "reports")

HTML_TMPL = r"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>NDX 動態槓桿策略 — Phase 1–2 整合研究報告</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.3/dist/chart.umd.min.js"></script>
<style>
:root{
  --bg:#0d1117;--card:#151c24;--card2:#1a222c;--bd:#283442;
  --tx:#e6edf3;--mut:#8b949e;--acc:#58a6ff;--yel:#ffd33d;--grn:#3fb950;--red:#f85149;--org:#f0883e;
}
*{box-sizing:border-box}
body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Noto Sans TC",sans-serif;background:var(--bg);color:var(--tx);margin:0;line-height:1.45}
.topbar{position:sticky;top:0;z-index:20;background:#0d1117ee;backdrop-filter:blur(8px);border-bottom:1px solid var(--bd);padding:12px 18px 0}
.topbar h1{font-size:18px;margin:0 0 4px}
.topbar .meta{font-size:12px;color:var(--mut);margin-bottom:10px}
.tabs{display:flex;gap:6px;overflow-x:auto}
.tab{background:transparent;color:var(--mut);border:1px solid transparent;border-bottom:none;border-radius:8px 8px 0 0;padding:8px 14px;font-size:13.5px;font-weight:600;cursor:pointer;white-space:nowrap}
.tab:hover{color:var(--tx);background:#ffffff08}
.tab.active{color:var(--tx);background:var(--card);border-color:var(--bd);border-bottom:2px solid var(--acc)}
.wrap{max-width:1520px;margin:0 auto;padding:16px 18px 40px}
.pane{display:none}.pane.active{display:block}
.card{background:var(--card);border:1px solid var(--bd);border-radius:10px;padding:14px 16px;margin-bottom:16px}
.card h2{font-size:15.5px;margin:0 0 4px;display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px}
.note{font-size:12px;color:var(--mut);margin:0 0 10px}
.ctl{display:flex;gap:12px;flex-wrap:wrap;align-items:center;margin-bottom:10px;font-size:12.5px}
select,button.btn{background:var(--card2);color:var(--tx);border:1px solid var(--bd);border-radius:6px;padding:4px 9px;font-size:12.5px;cursor:pointer}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:14px}
@media(max-width:1180px){.grid2{grid-template-columns:1fr}}
.tw{overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:12px;white-space:nowrap}
th,td{border-bottom:1px solid #222c37;padding:5px 7px;text-align:right}
th:nth-child(-n+2),td:nth-child(-n+2){text-align:left}
th{color:var(--mut);font-weight:600;background:#11171e;position:sticky;top:0}
th.sort{cursor:pointer}th.sort:hover{color:var(--tx)}
tr:hover td{background:#ffffff06}
tr.ctrl td{background:#f59e0b14;font-weight:600}
.pos{color:var(--grn)}.neg{color:var(--red)}.yel{color:var(--yel)}.mut{color:var(--mut)}
.badge{display:inline-block;padding:1px 6px;border-radius:4px;font-size:11px;font-weight:600}
.chart-box{position:relative;height:360px;width:100%}
.chart-box.sm{height:300px}
.kpi-row{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:10px;margin-bottom:14px}
.kpi{background:var(--card2);border:1px solid var(--bd);border-radius:8px;padding:10px 12px}
.kpi .k{font-size:11.5px;color:var(--mut)}.kpi .v{font-size:17px;font-weight:700;margin-top:2px}.kpi .s{font-size:11.5px;color:var(--mut);margin-top:2px}
svg text{fill:#c9d1d9;font-size:11px}
.tip{position:fixed;pointer-events:none;background:#000e;border:1px solid #445;padding:7px 9px;border-radius:6px;font-size:12px;display:none;white-space:pre;font-family:ui-monospace,monospace;z-index:99}
.legend{font-size:12px;margin-bottom:8px;line-height:1.9}.legend span{display:inline-block;margin-right:12px}.legend i{display:inline-block;width:10px;height:10px;margin-right:4px;border-radius:2px;vertical-align:-1px}
.fgrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:12px}
.fcard{background:var(--card2);border:1px solid var(--bd);border-radius:8px;padding:12px 14px}
.fcard h3{font-size:14px;margin:0 0 6px;display:flex;align-items:center;gap:6px}
.fcard p{font-size:12.5px;color:#c9d1d9;margin:4px 0}
.formula{background:#0d1117;border:1px solid #222c37;border-radius:6px;padding:6px 9px;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:11.5px;color:#79c0ff;margin:6px 0;overflow-x:auto}
.pill{display:inline-block;padding:1px 7px;border-radius:999px;font-size:11px;font-weight:600;border:1px solid #30363d}
.wrap-tbl{white-space:normal}.wrap-tbl td,.wrap-tbl th{text-align:left;vertical-align:top}.wrap-tbl td:first-child{white-space:nowrap;font-weight:600}
.head-row{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;margin-bottom:4px}
.head-row h1{margin:0}
.nav-link{display:inline-flex;align-items:center;gap:5px;padding:4px 10px;border-radius:6px;border:1px solid var(--bd);background:var(--card2);color:var(--acc);text-decoration:none;font-size:12.5px;font-weight:600;white-space:nowrap}
.nav-link:hover{background:#58a6ff1f;border-color:var(--acc)}
</style>
</head>
<body>
<div class="topbar">
  <div class="head-row">
    <h1>NDX 動態波動率與利率調倉 — 整合研究與延伸驗證報告</h1>
    <a href="./index.html" class="nav-link" title="返回 NDX 蒙地卡羅投資組合模擬器">← 返回模擬器</a>
  </div>
  <div class="meta" id="metaLine"></div>
  <div class="tabs">
    <button class="tab active" data-tab="t0">0. 策略總覽與說明</button>
    <button class="tab" data-tab="t1">1. 波動率估計器與 Phase 1–2 驗證</button>
    <button class="tab" data-tab="t2">2. 全策略回測與危機壓力測試</button>
    <button class="tab" data-tab="t3">3. MC 盒鬚圖與歷史路徑對照</button>
    <button class="tab" data-tab="t4">4. 跨市場與 μ 估計健檢 (10大市場)</button>
    <button class="tab" data-tab="t5">5. 後期延伸壓測與消融 (P0–P2 · Blending)</button>
  </div>
</div>

<div class="wrap">
  <!-- ===================== TAB 0 ===================== -->
  <section id="t0" class="pane active">
    <div class="card" style="border-color:#f0883e88;background:#f0883e12">
      <h2>
        <span>📌 實盤治理與後期延伸測試口徑說明（2026-12-21 ~ 12-28 更新）</span>
        <button class="btn" onclick="document.querySelector('.tab[data-tab=t5]').click()">前往 Tab 5 查看完整延伸測試 →</button>
      </h2>
      <div class="note" style="color:#e6edf3;margin-bottom:0">
        <b>Tab 0–4</b> 完整保留 2026-12-19 Phase 1–4 原始歸因基準（含評估用 <code>×1.113</code> 同 β 乘數與舊版 <code>R_10=0.12436</code>）。
        自 <b>2026-12-21 / 12-23</b> 起，實盤（<code>index.html</code>、<code>gas/BetaMonitor.gs</code>）已全面移除事後常數 <code>×1.113</code> 改跑純事前未校準 <b><code>KF-Smooth↑ (1.0×)</code></b>，並校準精確 χ² 觀測變異數 <b><code>R_10 = 0.25·ψ₁(4.5) = 0.06218128</code></b>。
        所有後期延伸驗證（<b>P0 R<sub>10</sub> 重播、Track A Batches 1–4、Track B KF-Multi、P1-A 消融、P2 摩擦與真實 QLD/TQQQ、Bayesian Shrinkage、Blending 權重混搭</b>）請切換至 <b>Tab 5</b> 檢視（SSOT：<code>reports/LESSONS_LEARNED.md</code>）。
      </div>
    </div>

    <div class="card">
      <h2><span>0.1 共通回測口徑、資產映射與零前視紀律</span></h2>
      <div class="fgrid" id="t0Protocol"></div>
    </div>

    <div class="card">
      <h2><span>0.2 策略家族公式與設計邏輯（S0a – S6b）</span></h2>
      <div class="note">所有動態策略皆於第 t 日開盤前，僅使用截至 t-1 日收盤之波動率估計 σ<sub>t-1</sub>、無風險利率 r<sub>f,t-1</sub>（與可選動能／SKEW 訊號）計算目標有效 Beta w<sub>t</sub>，超過交易死區 δ 才執行調倉。</div>
      <div class="fgrid" id="t0Families"></div>
    </div>

    <div class="card">
      <h2><span>0.3 波動率估計核心一覽（Volatility Estimators）</span></h2>
      <div class="note">區分「保守包絡線（Dual-HV / VXN-Hybrid）」、「平滑狀態空間濾波（Kalman Filter）」、「經典計量模型（GJR-GARCH / HAR-RV）」與「高階尾部矩（Downside / Cornish-Fisher）」。</div>
      <div class="tw"><table id="tblVolDesc" class="wrap-tbl"></table></div>
    </div>

    <div class="card">
      <h2><span>0.4 本報告全部策略字典（共 <span id="t0Count"></span> 組）</span></h2>
      <div class="note">依報告呈現順序列出所有策略之代號、波動率核心、死區參數、公式摘要與 Phase 1–2 驗證定位。</div>
      <div class="tw"><table id="tblStratDict" class="wrap-tbl"></table></div>
    </div>
  </section>

  <!-- ===================== TAB 1 ===================== -->
  <section id="t1" class="pane">
    <div class="kpi-row" id="t1Kpis"></div>

    <div class="card">
      <h2>
        <span>1.1 波動率估計器品質（Forward-21d QLIKE / 日跳動 / 均波動率）</span>
        <select id="t1DiagEra"><option value="full">全區間 1986–2026</option><option value="2001">現代區間 2001–2026（含即時 ^VXN）</option></select>
      </h2>
      <div class="note">QLIKE 為嚴格適當變異數評分規則（越低代表對未來 21 日實現變異數預測越準）；Dual-HV 平均波動率較高係因 max(21d,125d) 保守包絡線結構，不等同於 KF 低估。</div>
      <div class="tw"><table id="tblVolDiag"></table></div>
    </div>

    <div class="card">
      <h2><span>1.2 波動率估計曲線對比（年化 %）</span></h2>
      <div class="note">比較 Dual-HV、KF-Smooth↑、max(KF-Sm↑,HV125) 包絡線、GJR-GARCH(1,1)、HAR-RV 與 VXN-EMA5-Hybrid 的平滑度與危機反應。</div>
      <div class="chart-box"><canvas id="cVol"></canvas></div>
    </div>

    <div class="card">
      <h2><span>1.3 同平均有效 Beta 對照（Same-Beta Matching &amp; 保守包絡線）</span></h2>
      <div class="note" id="sbNote"></div>
      <div class="tw"><table id="tblSameBeta"></table></div>
    </div>

    <div class="grid2">
      <div class="card">
        <h2>
          <span>1.4 單邊滑價壓力測試（5 / 10 / 15 / 20 bps）</span>
          <select id="t1SlipEra"><option value="full">1986–2026</option><option value="2001">2001–2026</option></select>
        </h2>
        <div class="note">檢驗高換手候選（KF-Fast、VXN-Hybrid）在 10–20 bps 壓力滑價下的淨超額報酬衰減。</div>
        <div class="tw"><table id="tblSlip"></table></div>
      </div>
      <div class="card">
        <h2><span>滑價衰減曲線（CAGR % vs 單邊成本 bps）</span></h2>
        <div class="note">觀察斜率：換手率越高的策略，隨成本上升衰減越陡。</div>
        <div class="chart-box sm"><canvas id="cSlip"></canvas></div>
      </div>
    </div>

    <div class="card">
      <h2><span>1.5 預期報酬 μ（10%–16%）與融資利差（1.50%）敏感度測試</span></h2>
      <div class="note">檢驗在較保守 μ（10%–12%）或更高融資利差（1.50%）下，各波動率核心的穩健性（皆為 Rate-Kelly δ=15%, 1986–2026）。</div>
      <div class="tw"><table id="tblSens"></table></div>
    </div>

    <div class="grid2">
      <div class="card">
        <h2>
          <span>1.6 MC 1,000 條路徑配對勝率（vs Dual-HV δ=15%）</span>
          <select id="t1PairEra"><option value="full">1986–2026 抽樣池</option><option value="2001">2001–2026 抽樣池</option></select>
        </h2>
        <div class="note">逐路徑配對比較（非僅看邊際分位數）：顯示勝過 Dual-HV 的路徑比例與配對中位差 Δ。</div>
        <div class="tw"><table id="tblPaired"></table></div>
      </div>
      <div class="card">
        <h2><span>1.7 Bootstrap 路徑一致性稽核（Joint-Row vs Strict In-Path）</span></h2>
        <div class="note">於 300 條相同 20 年合成路徑（前加 252 日路徑內暖機）上，比較「聯合列抽樣」與「嚴格路徑內重算 HV/KF 狀態」之差異，驗證區塊接縫不影響排名結論。</div>
        <div class="tw"><table id="tblInpath"></table></div>
      </div>
    </div>
  </section>

  <!-- ===================== TAB 2 ===================== -->
  <section id="t2" class="pane">
    <div class="card">
      <h2>
        <span>2.1 全策略歷史與 MC 摘要對照表（點擊欄首排序）</span>
        <select id="t2Era"><option value="full">全區間 1986–2026</option><option value="2001">現代區間 2001–2026（VXN 時代）</option></select>
      </h2>
      <div class="note">統一口徑：t-1 收盤訊號（零前視）、單邊成本 5 bps、融資利差 0.75%、預設死區 δ=15%。</div>
      <div class="tw"><table id="tblAll"></table></div>
    </div>

    <div class="card">
      <h2>
        <span>2.2 完整歷史路徑累計淨值（初始 = 1.0×）</span>
        <select id="t2Scale"><option value="logarithmic">對數軸 (Log)</option><option value="linear">線性軸 (Linear)</option></select>
      </h2>
      <div class="chart-box"><canvas id="cEq"></canvas></div>
    </div>

    <div class="card">
      <h2><span>2.3 歷史動態有效 Beta 走勢（對照危機期降倉行為）</span></h2>
      <div class="chart-box sm"><canvas id="cBeta"></canvas></div>
    </div>

    <div class="card">
      <h2>
        <span>2.4 五大重大危機微觀壓力測試</span>
        <select id="t2Crisis"></select>
      </h2>
      <div class="note">檢視 1987、2000–2002、2008、2020、2022 期間之區間報酬、區間 MDD、由高點降倉至 ≤1.0× / &lt;0.6× 所需交易日數與最低有效 Beta。</div>
      <div class="tw"><table id="tblCrisis"></table></div>
    </div>
  </section>

  <!-- ===================== TAB 3 ===================== -->
  <section id="t3" class="pane">
    <div class="card">
      <h2><span>3.1 Stationary Block Bootstrap 盒鬚圖 + 歷史實際路徑標記</span></h2>
      <div class="note" id="t3Sub"></div>
      <div class="ctl">
        <label>抽樣池 <select id="bEra"></select></label>
        <label>排序 <select id="bSort">
          <option value="orig">原始順序</option><option value="hmul">歷史資產倍數 ↓</option>
          <option value="cagr50">MC CAGR 中位數 ↓</option><option value="cagr5">MC CAGR P5 ↓</option>
          <option value="mdd50">MC MDD 中位數 ↑(淺→深)</option><option value="mdd95">MC MDD P95 ↑(尾部淺→深)</option>
          <option value="sh50">MC Sharpe 中位數 ↓</option>
        </select></label>
        <label>鬚 <select id="bWh"><option value="p">P5–P95</option><option value="t">Tukey 1.5×IQR</option><option value="m">Min–Max</option></select></label>
        <label><input type="checkbox" id="bOut"> 鬚外路徑點</label>
        <label><input type="checkbox" id="bSharpe"> 加畫 Sharpe</label>
      </div>
      <div class="legend" id="bLegend"></div>
      <div class="grid2" id="bGrid"></div>
    </div>
    <div class="card">
      <h2><span>3.2 MC 分位數與歷史路徑百分位完整對照表</span></h2>
      <div class="tw"><table id="bTbl"></table></div>
    </div>
  </section>

  <!-- ===================== TAB 4 ===================== -->
  <section id="t4" class="pane">
    <div class="kpi-row" id="t4Kpis"></div>
    <div class="card">
      <h2><span>4.1 跨市場零調參總覽（NDX 凍結公式與超參數原封不動套用）</span></h2>
      <div class="note" id="t4Note"></div>
      <div class="tw"><table id="tblCmSummary"></table></div>
    </div>
    <div class="card">
      <h2>
        <span>4.2 單一市場全策略明細（歷史路徑 + 500 條 10Y 配對 MC）</span>
        <select id="t4Market"></select>
      </h2>
      <div class="note" id="t4MNote"></div>
      <div class="tw"><table id="tblCmDetail"></table></div>
    </div>
    <div class="card">
      <h2><span>4.3 預期報酬 μ 估計法 A/B 實證對照（NDX + 10 大市場，嚴格第 6 年後樣本外）</span></h2>
      <div class="note">所有方法皆共用凍結波動率核心 KF-Smooth↑×1.113（Rate-Kelly, δ=15%, 5 bps）。實證確認「純滾動 5Y/10Y 追蹤 μ」因 Merton's Blur 與追高殺低效應全面遜於固定 μ 與貝葉斯收縮（→ rf+6%, T₀=10Y）。</div>
      <div class="tw"><table id="tblMuAb"></table></div>
    </div>
  </section>

  <!-- ===================== TAB 5 ===================== -->
  <section id="t5" class="pane">
    <div class="kpi-row" id="t5Kpis"></div>

    <div class="card">
      <h2><span>5.1 P0 R<sub>10</sub> 精確校準（0.12436 → 0.06218）與 Post-R<sub>10</sub> Top 5 重審</span></h2>
      <div class="note">
        全系統（<code>index.html</code>、<code>gas/BetaMonitor.gs</code>、Python）已對齊精確 χ² 觀測變異數 <code>R_10 = 0.25·ψ₁(4.5) = 0.06218128</code> 與 <code>BIAS_10 = -0.0576032</code>（差距 <code>3.94e-15</code>），且實盤移除事後 <code>×1.113</code> 改跑 <b><code>KF-Smooth↑ 1.0×</code></b>。
        對 5 大危機降槓桿速度（達 <code>≤0.75×</code> 天數）全面改善，其中 <b>2008 GFC 由 229 天縮短至 12 天（-217 天）</b>、2022 MDD 由 <code>-38.8% → -36.0%</code>。
      </div>
      <div class="tw"><table id="tblT5Top5"></table></div>
    </div>

    <div class="card">
      <h2><span>5.2 Track A 參數敏感度與低成長熊市誤設壓測（Batches 1–4）</span></h2>
      <div class="note">
        Batch 1–3（±25% 平台與濾波器穩定度）：濾波器 8/8 全數 <code>PASS</code>，<code>L_max=1.6×</code> 與 <code>δ=0.15×</code> 為最優點；唯一 <code>FAIL</code> 為 <code>μ=16%→20%</code> 上調（<code>S2b</code> MDD <code>-43.5%→-53.9%</code>）。
        下表為 Batch 4（<code>scripts/run_track_a_batch4.py</code>）以 NDX 預設參數未調參直接套用至低成長市場與去趨勢 NDX（<code>-4pp / -8pp</code>）之結果：
      </div>
      <div class="tw"><table id="tblT5Secular"></table></div>
    </div>

    <div class="card">
      <h2><span>5.3 延伸消融與否決總覽（Track B KF-Multi · P1-A E3/E5/E4b · P2 Bayesian Shrinkage）</span></h2>
      <div class="note">
        嚴格依預註冊門檻（Same-Beta Sharpe <code>+0.02</code>、MDD <code>-2pp</code>、雙重 <code>5/20 bps</code> 成本與 200p Strict In-Path MC）審查；<b>最佳 QLIKE ≠ 最佳交易控制訊號</b>，所有未過關方案皆對稱紀錄於 <code>reports/LESSONS_LEARNED.md</code> §4 並維持原凍結核心不變。
      </div>
      <div class="tw"><table id="tblT5Ablation" class="wrap-tbl"></table></div>
    </div>

    <div class="grid2">
      <div class="card">
        <h2><span>5.4a P2 實盤執行摩擦壓測（台股 0.1% 賣稅 R1 · t-2 延遲 R2/R3）</span></h2>
        <div class="note"><code>scripts/run_p2_execution_friction.py</code>（NDX 1986–2026，5/20 bps）：<code>KF-Smooth↑</code>（φ=0.98）平滑吸收 <code>t-2</code> 延遲，而 <code>Dual-HV</code> 在 <code>t-2</code> 下 MDD 加深 <code>-4.1pp</code>（<code>-36.7%→-40.8%</code>）。</div>
        <div class="tw"><table id="tblT5Friction"></table></div>
      </div>
      <div class="card">
        <h2><span>5.4b P2 真實 QLD / TQQQ 含息追蹤對照（2006–2026）</span></h2>
        <div class="note"><code>scripts/run_p2_real_qld_tqqq_parity.py</code>：真實 <code>QLD</code>（r=0.99575，RMSE 26.7 bps；高利率 2022–26 r=0.99968，RMSE 7.9 bps）因含息使全策略 CAGR 提升 <code>+0.53~+0.64pp</code> 且排序零反轉，驗證合成序列略保守且無偏。</div>
        <div class="tw"><table id="tblT5Qld"></table></div>
      </div>
    </div>

    <div class="card">
      <h2>
        <span>5.5 多策略權重混搭（Blending）實證對照（對應 GAS <code>Rules</code> 混搭語法）</span>
        <select id="t5BlendCost">
          <option value="5">MC 單邊成本 5 bps</option>
          <option value="20">MC 單邊成本 20 bps</option>
        </select>
      </h2>
      <div class="note">
        <code>scripts/run_blending_eval.py</code>（NDX <code>1986-09-25 ~ 2026-12-24</code>，40.24y，精確 <code>R_10=0.06218</code>，未校準 <code>KF 1.0×</code>，<code>1,000</code> 條 20Y 配對 MC）。
        <b>核心結論：</b>混搭靜態 <code>1.2×</code> 會大幅拖深尾部回撤（<code>60% RK + 40% St1.2</code> MDD <code>-68.5%</code>），而 <b><code>60% RK + 40% Lo</code></b> 在 20 bps 下 Sharpe（<code>0.682</code>）打平純 RK（<code>0.681</code>）、週轉大降 34%（<code>231%→153%</code>）、MC MDD 淺於純 RK 的勝率達 <b>95.8–96.1%</b>。
      </div>
      <div class="tw"><table id="tblT5Blend"></table></div>
    </div>
  </section>
</div>
<div class="tip" id="tip"></div>

<script>
const R = __DATA__;
const $ = id => document.getElementById(id);
const HC = "#ffd33d";
const M = R.meta;
const spMap = Object.fromEntries(R.specs.map(s => [s.key, s]));

$("metaLine").textContent =
  `資料區間 ${M.start} ~ ${M.end} (${M.years}y) · 單邊成本 5 bps · 融資利差 0.75% · MC ${M.sims.toLocaleString()} 條 × ${M.mc_years} 年 (L=${M.block_len}d) · 產出 ${M.generated_at}`;

const FAM = [
  ["S0","#8b949e","S0 Buy&Hold"],["S1","#a371f7","S1 靜態"],["S2a","#f0883e","S2a RK Dual-HV"],
  ["S2b","#3fb950","S2b RK KF"],["S2c","#22d3ee","S2c VXN-Hybrid"],["S2d","#c084fc","S2d GARCH/HAR"],
  ["S3","#fb923c","S3 Lo"],["S4","#f472b6","S4 Rate-Lo"],["S5","#eab308","S5 TSMOM"],["S6","#db61a2","S6 高階矩"]
];
function famColor(code){
  let best=null;
  for(const f of FAM){ if(code.startsWith(f[0]) && (!best || f[0].length>best[0].length)) best=f; }
  return best ? best[1] : "#c9d1d9";
}
function fmtMul(v){ return v>=100 ? v.toFixed(0)+"×" : v>=10 ? v.toFixed(1)+"×" : v.toFixed(2)+"×"; }

// ── Tab switching ──
const charts = {};
let t1Built = false, t2Built = false, t3Built = false;
document.querySelectorAll(".tab").forEach(btn => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach(b => b.classList.remove("active"));
    document.querySelectorAll(".pane").forEach(p => p.classList.remove("active"));
    btn.classList.add("active");
    const id = btn.dataset.tab;
    $(id).classList.add("active");
    if(id === "t1" && !t1Built){ renderTab1(); t1Built = true; }
    if(id === "t2" && !t2Built){ buildTab2Charts(); t2Built = true; }
    if(id === "t3"){ renderBoxplots(); t3Built = true; }
    Object.values(charts).forEach(ch => ch && ch.resize());
  });
});

// ═════════════════════════════════════════════════════════════════════════════
// TAB 0: STRATEGY OVERVIEW & METHODOLOGY
// ═════════════════════════════════════════════════════════════════════════════
function renderTab0(){
  const proto = [
    ["嚴格零前視（t-1 訊號）",
     `歷史區間 ${M.start} ~ ${M.end}（共 ${M.years} 年，扣除前 252 交易日暖機）。第 t 日目標倉位 w<sub>t</sub> 僅能使用截至 t-1 日收盤的報酬率、波動率 σ<sub>t-1</sub>、無風險利率 r<sub>f,t-1</sub>、^VXN<sub>t-1</sub> 與 ^SKEW<sub>t-1</sub>，於當日實現報酬。`],
    ["有效 Beta 資產映射（beta_to_alloc）",
     `w ≤ 1：持有 w 比例 1× NDX ＋ (1−w) 現金（賺取 r<sub>f</sub>）；1 < w ≤ 2：持有 (2−w) 1× NDX ＋ (w−1) 單日 2× NDX；2 < w ≤ 3：持有 (3−w) 2× ＋ (w−2) 3×。2×/3× 報酬序列已內含每日槓桿重置與管理費/融資拖累。`],
    ["摩擦成本與交易死區（δ）",
     `基準單邊交易成本 5 bps（分頁 1 另做 5 / 10 / 15 / 20 bps 滑價壓力測試），額外融資利差預設 0.75%（敏感度測試 1.50%）。預設交易死區 δ = 15%：僅當 |w<sub>t</sub> − β<sub>cur</sub>| ≥ δ 才執行調倉，以抑制平靜期無效換手。`],
    ["Stationary Block Bootstrap（MC）",
     `於「1986–2026 全區間」與「2001–2026 現代區間」各抽取 ${M.sims.toLocaleString()} 條聯合列路徑（每條 ${M.mc_years} 年、幾何區塊平均長 L = ${M.block_len} 日，保持波動聚集與利率相關性），並以 300 條嚴格路徑內重算濾波器稽核區塊接縫影響。`],
  ];
  $("t0Protocol").innerHTML = proto.map(([t,d]) => `<div class="fcard"><h3>${t}</h3><p>${d}</p></div>`).join("");

  const fams = [
    ["S0a / S0b", "#8b949e", "被動基準（Buy & Hold 1× / 單日 2×）",
     "S0a: w_t = 1.00 (100% 1× NDX)\nS0b: w_t = 2.00 (100% 單日 2× NDX)",
     "完全不調倉、零換手率的靜態對照基準。S0a 衡量原型市場報酬與回撤；S0b 呈現無風控下直接持有單日 2× 槓桿的複利放大與極端回撤（-98.9%）。"],
    ["S1a / S1b", "#a371f7", "靜態偏移與規則再平衡（原模擬器對照）",
     "S1a B1.2 Drift: 80% 1× + 20% 2× (|β−1.20| > 0.05 且 ≥5日調回)\nS1b 433 聰明再平衡: 40% 1× + 30% 2× + 30% 現金 (年調：2× 獲利抽30%轉現、虧損補2%總資產)",
     "不依賴波動率或利率預測的傳統機械式再平衡規則，用以檢驗「動態波動率調倉」是否真正優於固定槓桿或棘輪式提盈。"],
    ["S2 (S2a–S2d)", "#f0883e", "Rate-Kelly（利率感知不對稱半凱利，二次方分母）",
     "w_c = k·(μ − r_f) / σ²\nw_l = k·(μ − r_f − s) / σ²\nw_t = clip(w_c≤1 ? w_c : max(1, w_l), 0, L_max)",
     "核心預設 μ=16%、k=0.50（半凱利）、s=0.75%、L_max=1.6×。分母為變異數 σ²，危機期降倉最果斷且具利率感知。依波動率核心分為 S2a (Dual-HV)、S2b (KF)、S2b-β (同Beta對齊)、S2b-E (包絡線)、S2b-B (VXN雙感測器)、S2c (VXN-Hybrid)、S2d (GJR-GARCH / HAR-RV)。"],
    ["S2m", "#fbbf24", "Moreira-Muir 1/σ²（固定常數 c，無動態利率）",
     "w_t = min(L_max, c / σ_{t-1}²)\n凍結參數: c = 0.055, L_max = 1.6×, δ = 15%\n註: c 隱含錨定常態期 k·(μ − r_f)",
     "經典波動率管理投組（Moreira & Muir, 2017），與 Rate-Kelly 同屬二次方分母（1/σ²），但不追蹤即時 r_f；在 2022「低短率升息熊市」可避開固定名目 μ − r_f 分子偏高導致的多餘曝險（見 Tab 5 與本頁各表）。"],
    ["S3 (S3a / S3b)", "#fb923c", "Andrew Lo 波動率目標（一次方分母）",
     "w_t = min(L_max, σ_target / σ_{t-1})\n同 Beta 版: σ_target=28%, L_max=1.6×\n防禦版:     σ_target=20%, L_max=1.2×",
     "經典波動率目標策略（Volatility Targeting），分母為 σ 一次方，不引入預期報酬 μ 與利率假設；降倉曲線較 Rate-Kelly 平緩，防禦版（20%/1.2×）提供全表最淺的長期回撤護城河之一。"],
    ["S4 / S4*", "#f472b6", "Rate-Lo（利率感知一次方波動率目標）",
     "w_c = (μ − r_f) / (SR_target · σ_{t-1})\nw_l = (μ − r_f − s) / (SR_target · σ_{t-1})",
     "結合 Rate-Kelly 的不對稱利率扣除與 Lo 的一次方分母結構。提供標準防禦版（SR=0.65）與同 Beta 進攻版（SR=0.45），於低換手與高 Sharpe 間取得平衡。"],
    ["S5 (S5b)", "#eab308", "AQR 混合時間序列動能（TSMOM）",
     "w_t = mom_blend(21/63/252d) · min(1.6, 0.24 / σ_{t-1})",
     "以 21/63/252 日超額報酬正負號組合成連續動能權重，再乘上波動率目標。長空熊市防禦力極強（歷史 MDD 最低），但震盪盤換手率超過 1,400%，實務摩擦與稅負偏高。"],
    ["S6 (S6a / S6-CF / S6b)", "#db61a2", "高階統計量與尾部風控實驗組",
     "S6a:   僅計負報酬下檔半波動 (×√2 並因果對齊均值)\nS6-CF: 63日偏態/峰態 Cornish-Fisher 修正波動率\nS6b:   CBOE ^SKEW 10日均線 > 140 → 強制 L_max ≤ 1.0×",
     "檢驗超越二階變異數（偏態、峰態、下檔半變異數與選擇權左尾定價 ^SKEW）能否改善風險調整報酬。實證顯示三者皆未明確打敗對稱波動率核心（S6-CF 換手率最低，S6b 僅微幅改善）。"],
  ];
  $("t0Families").innerHTML = fams.map(([code, col, title, form, desc]) =>
    `<div class="fcard"><h3><span class="pill" style="color:${col};border-color:${col}55">${code}</span><span>${title}</span></h3><div class="formula">${form.replace(/\n/g,"<br>")}</div><p>${desc}</p></div>`
  ).join("");

  const volDescs = [
    ["Dual-HV（對照基準）", "max(HV_21d, HV_125d)", "快速追蹤 21 日飆升、但以 125 日慢窗撐住高波動約半年，形成保守包絡線；防禦穩健，平均估計波動較高（~25.7%）。"],
    ["KF-Smooth↑ (10d)", "對數 AR(1) KF（φ=0.98, Q=5e-4, 僅向上 >2√S 放大 25×）", "以 10 日實現波動取對數並做卡方偏差校正；平靜期極度平滑（日跳動僅 27 bp），向上突發危機才瞬間放大卡爾曼增益。"],
    ["KF-Smooth↑ 同β (×" + M.same_beta_mult.kf_smooth.toFixed(3) + ")", "m · σ_KF-Smooth↑（對齊 Dual-HV 平均有效 Beta = " + M.target_beta.toFixed(2) + "×）", "Phase 1–2 保守度對齊核心：消除「低估波動 → 高 Beta」干擾後，仍全面勝過 Dual-HV（CAGR / Sharpe / Calmar / MDD / 換手率全勝）。"],
    ["KF-Fast (5d) / 同β", "對數 AR(1) KF（5d 觀測, Q=4e-3, 雙向 >2√S 放大 10×）", "反應最快但雜訊高（日跳動 66.7 bp、換手率 ~400%）；同 Beta 對齊與 20 bps 滑價下皆敗給 Dual-HV，已降級排除。"],
    ["max(KF, HV125) 包絡線", "max(σ_KF, HV_125d)", "零參數保守包絡線實驗；因 KF-Smooth↑ 與 HV125 雙慢結構疊加，導致進出皆滯後，表現不如安全係數對齊版。"],
    ["KF-B (VXN, VRP=0)", "二維觀測 [ln(HV_10d), ln(^VXN)] 融合 KF", "2001 年後同時融合實現波動與 Nasdaq-100 隱含波動率 ^VXN；危機期 VRP 符號反轉導致預警增益有限。"],
    ["VXN-Hybrid / EMA5 / EMA10", "max(^VXN 或 EMA(^VXN), Dual-HV)", "以隱含波動率作下界；EMA-5 平滑可將換手率由 349% 壓至 224% 並維持淺 MDD（-34.1%），定位為純防禦降回撤工具。"],
    ["GJR-GARCH(1,1)", "h_t = ω_t + (0.04 + 0.09·I[r<0])·r² + 0.87·h_{t-1}", "因果非對稱計量模型（無樣本內 MLE 前視）。Forward-21d QLIKE 全表最準（0.2854），但日跳動 98.8 bp 導致 680% 換手率，證明最準預測≠最佳交易控制訊號。"],
    ["HAR-RV (5/21/63d)", "因果擴展窗口 Ridge OLS 預測 21d 前瞻對數波動", "每月（21 日）以過去已實現資料重估 5/21/63 日權重；於極端熊市估計偏低，歷史 MDD 深達 -58.0%。"],
    ["Down-KF / Cornish-Fisher 63d", "下檔半波動 KF / 63d 偏態峰態修正波動", "高階矩估計器：下檔半波動不如對稱版；Cornish-Fisher 63d 換手率極低（114%），Sharpe 接近 Dual-HV 但 MDD 較深。"],
  ];
  $("tblVolDesc").innerHTML =
    `<tr><th>估計器</th><th>核心公式 / 結構</th><th>行為特性與 Phase 1–2 實證定位</th></tr>` +
    volDescs.map(([n,f,d]) => `<tr><td>${n}</td><td style="font-family:ui-monospace,monospace;font-size:11.5px;color:#79c0ff">${f}</td><td>${d}</td></tr>`).join("");

  const stratNotes = {
    s0_bh: ["被動基準", "100% 持有 1× NDX 原型指數，零調倉。"],
    s0b_bh2x: ["被動基準", "100% 持有單日 2× 槓桿 NDX（含每日重置與槓桿拖累），零調倉；呈現無風控槓桿的極端左尾風險。"],
    s1a_drift: ["靜態對照", "80% 1× + 20% 2×（初始 Beta 1.20×），偏離 ±0.05 且距上次調倉 ≥5 日即復歸。"],
    s1b_433: ["規則對照", "40% 1× + 30% 2× + 30% 現金，每年底 2× 獲利抽 30% 轉現金、虧損補 2% 總資產。"],
    s2a_rk_dual: ["核心對照組", "原版 Rate-Kelly（Dual-HV, δ=15%），作為 Phase 1–2 所有同 Beta 與 MC 配對勝率之基準線。"],
    s2a_rk_dual10: ["死區對照", "縮小死區至 δ=10% 的 Dual-HV Rate-Kelly；歷史 MDD 較淺（-34.2%），但換手率略增且 MC 勝率未過半。"],
    s2b_rk_kfs: ["高報酬候選", "平滑向上觸發 10d Log-KF；低換手（159%）、高 CAGR，但平均 Beta 達 1.23×（較對照組高 0.11×）。"],
    s2b_rk_kfs_sb: ["Phase 1–2 冠軍候選", `乘上保守係數 ×${M.same_beta_mult.kf_smooth.toFixed(3)} 對齊至 1.12× Beta；CAGR/Sharpe/Calmar/MDD/換手率與 MC 配對勝率全面勝過 Dual-HV。`],
    s2b_rk_kfs_env: ["已排除", "零參數包絡線 max(KF-Smooth↑, HV125)；雙慢結構導致進出滯後，全指標落後 Dual-HV。"],
    s2b_rk_kff: ["已降級", "5d 快速雙向 KF；未對齊前報酬/Sharpe 最高，但換手率 392% 且 QLIKE 較差。"],
    s2b_rk_kff_sb: ["已降級", `同 Beta 對齊（×${M.same_beta_mult.kf_fast.toFixed(3)}）後全面輸給 Dual-HV，20 bps 滑價下 Sharpe 跌至 0.640。`],
    s2b_rk_kff_env: ["對照實驗", "max(KF-Fast, HV125) 包絡線；表現接近 Dual-HV 但換手率較高。"],
    s2m_mm_kf: ["Frozen Top 5（#3）", "Moreira-Muir 1/σ²（c=0.055, KF-Smooth↑, 不追蹤動態 r_f）；Tab 0–4 為 Phase 1–2 快照口徑（2026-12-18），最新 Post-R₁₀（0.06218, 1.0×）數據見 Tab 5。"],
    s2c_rk_vxn: ["防禦實驗", "2001 起採 max(^VXN, Dual-HV)；MDD 壓至 -33.0%，但換手率高達 349%（2001–26 達 416%）。"],
    s2c_rk_vxn_e5: ["防禦選項", "以 EMA-5 平滑 ^VXN 再取 max；換手率大降至 224% 並維持 MDD -34.1%，適合極度重視淺回撤者。"],
    s2c_rk_vxn_e10: ["防禦選項", "以 EMA-10 平滑 ^VXN；換手率進一步降至 198%，MDD -34.8%。"],
    s2c_rk_vxn_e5_d20: ["防禦選項", "VXN-EMA5 搭配放寬死區 δ=20%；年均僅 7.8 次調倉，但 Sharpe 略降。"],
    s2d_rk_gjr: ["計量基準（已排除）", "因果 GJR-GARCH(1,1)；QLIKE 全表最準，但 680% 換手率與 -49.3% MDD 不適合實盤調倉。"],
    s2d_rk_gjr_sb: ["計量基準（已排除）", `GJR-GARCH 同 Beta 版（×${M.same_beta_mult.gjr_garch.toFixed(3)}）；仍維持 685% 高換手與 -44.4% MDD。`],
    s2d_rk_har: ["計量基準（已排除）", "因果擴展 OLS HAR-RV；熊市降倉不足，MDD 深達 -58.0%。"],
    s2d_rk_har_sb: ["計量基準（已排除）", `HAR-RV 同 Beta 版（×${M.same_beta_mult.har_rv.toFixed(3)}）；換手率升至 408%，MDD 仍達 -52.2%。`],
    s6a_rk_dkfs: ["高階矩（已排除）", "僅計負報酬之下檔半波動 KF；實證 Sharpe 與 MDD 皆弱於對稱 KF-Smooth↑。"],
    s6a_rk_cf: ["高階矩對照", "63 日偏態/峰態 Cornish-Fisher 修正波動；換手率極低（114%），MDD -42.1%。"],
    s3a_lo28_dual: ["一次方對照", "Andrew Lo 目標波動 28%、上限 1.6×（Dual-HV）；一次方分母配 Dual-HV 較穩健。"],
    s3b_lo28_kfs: ["一次方實驗", "Andrew Lo 28%/1.6× 配 KF-Smooth↑；危機降倉較慢，歷史 MDD 達 -69.2%。"],
    s3a_lo20_dual: ["防禦核心", "Andrew Lo 防禦版 20%/1.2×（Dual-HV）；低 Beta 換取全表最淺之一長期回撤（MC MDD P95 -47.6%）。"],
    s4_rlo_065_dual: ["防禦候選", "Rate-Lo 利率感知一次方（SR=0.65, Dual-HV）；低換手、低回撤（-38.1% / MC P50 -31.4%）。"],
    s4_rlo_065_kfs: ["對照實驗", "Rate-Lo SR=0.65 配 KF-Smooth↑；歷史 MDD 較 Dual-HV 深（-51.2%）。"],
    s4_rlo_045_dual: ["成長候選", "Rate-Lo 同 Beta 進攻版（SR=0.45, Dual-HV）；CAGR 17.31% 與良好 Sharpe。"],
    s5b_tsmom_dual: ["動能對照", "AQR 21/63/252 日混合動能（Dual-HV）；歷史 MDD 最淺（-23.8%），但換手率 >1,400%。"],
    s2b_rk_kfb0: ["雙感測器實驗", "10d HV + ^VXN 雙感測器 KF（VRP=0）；表現介於 Dual-HV 與 KF-Smooth↑ 之間。"],
    s6b_rk_kfs_skew: ["尾部護欄（已排除）", "KF-Smooth↑ 加 ^SKEW 10d > 140 限倉 ≤1.0×；換手率增 55pp，Sharpe 僅 +0.007 且歷史 MDD 未降。"],
    s6b_rk_dual_skew: ["尾部護欄（已排除）", "Dual-HV 加 ^SKEW 10d > 140 限倉 ≤1.0×；換手率增 33pp，歷史 MDD 維持 -36.7%。"],
  };
  $("t0Count").textContent = R.specs.length;
  $("tblStratDict").innerHTML =
    `<tr><th>Code</th><th>策略名稱</th><th>波動率核心</th><th>死區 δ</th><th>階段定位</th><th>邏輯與實證摘要</th></tr>` +
    R.specs.map(s => {
      const [tag, note] = stratNotes[s.key] || ["對照組", "—"];
      const cls = s.key === "s2a_rk_dual" ? "ctrl" : "";
      const tagCol = tag.includes("冠軍") ? "var(--grn)" : tag.includes("排除")||tag.includes("降級") ? "var(--red)" : tag.includes("對照組") ? "var(--yel)" : "var(--acc)";
      return `<tr class="${cls}"><td style="color:${famColor(s.code)}">${s.code}</td><td>${s.name}</td><td>${s.vol_label}</td><td>${s.code.startsWith("S0")||s.code.startsWith("S1")?"—":(s.deadband*100).toFixed(0)+"%"}</td><td style="color:${tagCol};font-weight:600;white-space:nowrap">${tag}</td><td>${note}</td></tr>`;
    }).join("");
}

// ═════════════════════════════════════════════════════════════════════════════
// TAB 1: VOL ESTIMATORS & PHASE 1–2 VERIFICATION
// ═════════════════════════════════════════════════════════════════════════════
function renderTab1(){
  const hf = R.hist_full, bf = R.boot_summary_full;
  const ctrl = hf["s2a_rk_dual"];
  const kfsSb = hf["s2b_rk_kfs_sb"], kfsEnv = hf["s2b_rk_kfs_env"], kffSb = hf["s2b_rk_kff_sb"];
  const vxnE5 = hf["s2c_rk_vxn_e5"], gjr = hf["s2d_rk_gjr"], har = hf["s2d_rk_har"];
  const kpis = [
    ["對照基準 Dual-HV (δ=15%)", `${ctrl.cagr.toFixed(2)}% / Sh ${ctrl.sharpe.toFixed(3)}`, `MDD -${ctrl.mdd.toFixed(1)}% · Avg Beta ${ctrl.avg_beta.toFixed(2)}× · TO ${ctrl.ann_turnover_pct.toFixed(0)}%`],
    [`KF-Smooth↑ 同Beta (×${M.same_beta_mult.kf_smooth.toFixed(2)})`, `${kfsSb.cagr.toFixed(2)}% / Sh ${kfsSb.sharpe.toFixed(3)}`, `MDD -${kfsSb.mdd.toFixed(1)}% · Beta ${kfsSb.avg_beta.toFixed(2)}× · TO ${kfsSb.ann_turnover_pct.toFixed(0)}%`],
    ["max(KF-Smooth↑, HV125)", `${kfsEnv.cagr.toFixed(2)}% / Sh ${kfsEnv.sharpe.toFixed(3)}`, `零參數包絡線 · MDD -${kfsEnv.mdd.toFixed(1)}% · TO ${kfsEnv.ann_turnover_pct.toFixed(0)}%`],
    [`KF-Fast 同Beta (×${M.same_beta_mult.kf_fast.toFixed(2)})`, `${kffSb.cagr.toFixed(2)}% / Sh ${kffSb.sharpe.toFixed(3)}`, `MDD -${kffSb.mdd.toFixed(1)}% · TO ${kffSb.ann_turnover_pct.toFixed(0)}%`],
    ["VXN-EMA5-Hybrid (2001–26)", `${R.hist_2001["s2c_rk_vxn_e5"].cagr.toFixed(2)}% / MDD -${R.hist_2001["s2c_rk_vxn_e5"].mdd.toFixed(1)}%`, `2001–26 TO ${R.hist_2001["s2c_rk_vxn_e5"].ann_turnover_pct.toFixed(0)}% vs 原版 ${R.hist_2001["s2c_rk_vxn"].ann_turnover_pct.toFixed(0)}%`],
    ["GJR-GARCH / HAR-RV", `Sh ${gjr.sharpe.toFixed(3)} / ${har.sharpe.toFixed(3)}`, `MDD -${gjr.mdd.toFixed(1)}% / -${har.mdd.toFixed(1)}%`],
  ];
  $("t1Kpis").innerHTML = kpis.map(([k,v,s]) => `<div class="kpi"><div class="k">${k}</div><div class="v">${v}</div><div class="s">${s}</div></div>`).join("");

  renderVolDiag();
  renderSameBeta();
  renderSlippage();
  renderSens();
  renderPaired();
  renderInpath();

  // Vol trajectory chart
  const V = R.series;
  charts.vol = new Chart($("cVol"), {
    type: "line",
    data: {
      labels: V.dates_vol,
      datasets: [
        {label:"Dual-HV (對照)", data:V.vol.dual, borderColor:"#f59e0b", borderWidth:1.8, pointRadius:0},
        {label:"KF-Smooth↑(10d)", data:V.vol.kfs, borderColor:"#22c55e", borderWidth:1.6, pointRadius:0},
        {label:"max(KF-Sm↑,HV125)", data:V.vol.kfs_env, borderColor:"#16a34a", borderDash:[4,3], borderWidth:1.4, pointRadius:0},
        {label:"GJR-GARCH(1,1)", data:V.vol.gjr, borderColor:"#a855f7", borderWidth:1.3, pointRadius:0, hidden:true},
        {label:"HAR-RV", data:V.vol.har, borderColor:"#e879f9", borderWidth:1.3, pointRadius:0, hidden:true},
        {label:"VXN-EMA5-Hybrid", data:V.vol.vxn_e5, borderColor:"#22d3ee", borderWidth:1.4, pointRadius:0},
      ]
    },
    options: {
      responsive:true, maintainAspectRatio:false, interaction:{mode:"index",intersect:false},
      plugins:{legend:{labels:{color:"#c9d1d9",boxWidth:12,font:{size:11}}}},
      scales:{x:{ticks:{color:"#8b949e",maxTicksLimit:10},grid:{color:"#1f2933"}},y:{ticks:{color:"#8b949e",callback:v=>v+"%"},grid:{color:"#1f2933"}}}
    }
  });
}

function renderVolDiag(){
  const era = $("t1DiagEra").value;
  const rows = R.vol_diag[era];
  const bestQ = Math.min(...rows.map(r => r.qlike_fwd21));
  const bestJ = Math.min(...rows.map(r => r.daily_jump_bps));
  let h = `<tr><th>代號</th><th>波動率估計器</th><th>平均估計波動率</th><th>平均日跳動 (bps)</th><th>Forward-21d QLIKE (↓越準)</th></tr>`;
  rows.forEach(r => {
    const cls = r.key === "dual_hv" ? "ctrl" : "";
    h += `<tr class="${cls}"><td>${r.key}</td><td>${r.label}</td><td>${r.avg_vol_pct.toFixed(2)}%</td>`+
      `<td class="${r.daily_jump_bps===bestJ?'pos':''}">${r.daily_jump_bps.toFixed(1)} bp</td>`+
      `<td class="${r.qlike_fwd21===bestQ?'pos':''}">${r.qlike_fwd21.toFixed(4)}</td></tr>`;
  });
  $("tblVolDiag").innerHTML = h;
}
$("t1DiagEra").addEventListener("change", renderVolDiag);

function renderSameBeta(){
  $("sbNote").textContent = `將 KF-Smooth↑、KF-Fast、GJR-GARCH、HAR-RV 各自乘上保守係數對齊至 Dual-HV 控制組平均有效 Beta（${M.target_beta.toFixed(3)}×），並同時對照零參數包絡線 max(KF, HV125) 與平滑版 VXN-Hybrid。`;
  const keys = [
    "s2a_rk_dual","s2a_rk_dual10",
    "s2b_rk_kfs","s2b_rk_kfs_sb","s2b_rk_kfs_env",
    "s2b_rk_kff","s2b_rk_kff_sb","s2b_rk_kff_env",
    "s2c_rk_vxn","s2c_rk_vxn_e5","s2c_rk_vxn_e10","s2c_rk_vxn_e5_d20",
    "s2d_rk_gjr","s2d_rk_gjr_sb","s2d_rk_har","s2d_rk_har_sb"
  ];
  let h = `<tr><th>Code</th><th>策略 [波動率核心]</th><th>歷史倍數</th><th>CAGR</th><th>Sharpe</th><th>Calmar</th><th>MDD</th><th>Avg Beta</th><th>Tr/yr</th><th>TO%</th><th>MC CAGR P5/P50</th><th>MC Sh P50</th><th>MC MDD P50/P95</th></tr>`;
  keys.forEach(k => {
    const sp = spMap[k], x = R.hist_full[k], b = R.boot_summary_full[k];
    if(!sp || !x) return;
    h += `<tr class="${k==='s2a_rk_dual'?'ctrl':''}"><td style="color:${famColor(sp.code)}">${sp.code}</td><td>${sp.name} [${sp.vol_label}]</td>`+
      `<td class="yel">${fmtMul(x.end_mul)}</td><td>${x.cagr.toFixed(2)}%</td><td>${x.sharpe.toFixed(3)}</td><td>${x.calmar.toFixed(3)}</td><td>-${x.mdd.toFixed(1)}%</td>`+
      `<td>${x.avg_beta.toFixed(2)}×</td><td>${x.trades_per_yr.toFixed(1)}</td><td>${x.ann_turnover_pct.toFixed(0)}%</td>`+
      `<td>${b.cagr_p5.toFixed(1)} / ${b.cagr_p50.toFixed(1)}%</td><td>${b.sharpe_p50.toFixed(3)}</td><td>-${b.mdd_p50.toFixed(1)} / -${b.mdd_p95.toFixed(1)}%</td></tr>`;
  });
  $("tblSameBeta").innerHTML = h;
}

function renderSlippage(){
  const era = $("t1SlipEra").value;
  const rows = R.slippage[era];
  let h = `<tr><th>Code</th><th>策略</th><th>TO%</th><th>5bp CAGR</th><th>10bp</th><th>15bp</th><th>20bp</th><th>5→20bp 衰減</th><th>Sh(5→20)</th></tr>`;
  rows.forEach(r => {
    const drop = r.cagr_20 - r.cagr_5;
    h += `<tr class="${r.key==='s2a_rk_dual'?'ctrl':''}"><td style="color:${famColor(r.code)}">${r.code}</td><td>${r.label}</td>`+
      `<td>${r.to.toFixed(0)}%</td><td>${r.cagr_5.toFixed(2)}%</td><td>${r.cagr_10.toFixed(2)}%</td><td>${r.cagr_15.toFixed(2)}%</td><td>${r.cagr_20.toFixed(2)}%</td>`+
      `<td class="neg">${drop.toFixed(2)}%</td><td>${r.sharpe_5.toFixed(3)}→${r.sharpe_20.toFixed(3)}</td></tr>`;
  });
  $("tblSlip").innerHTML = h;

  const pick = ["s2a_rk_dual","s2b_rk_kfs","s2b_rk_kfs_sb","s2b_rk_kff","s2b_rk_kff_sb","s2c_rk_vxn","s2c_rk_vxn_e5","s2d_rk_gjr"];
  const ds = rows.filter(r => pick.includes(r.key)).map(r => ({
    label: r.label.replace("Rate-Kelly ",""),
    data: [r.cagr_5, r.cagr_10, r.cagr_15, r.cagr_20],
    borderColor: spMap[r.key]?.color || "#58a6ff",
    borderWidth: r.key==="s2a_rk_dual" ? 2.6 : 1.7,
    tension: 0.1
  }));
  if(charts.slip) charts.slip.destroy();
  charts.slip = new Chart($("cSlip"), {
    type:"line",
    data:{labels:["5 bps","10 bps","15 bps","20 bps"], datasets:ds},
    options:{
      responsive:true, maintainAspectRatio:false,
      plugins:{legend:{labels:{color:"#c9d1d9",boxWidth:10,font:{size:10.5}}}},
      scales:{x:{ticks:{color:"#8b949e"},grid:{color:"#1f2933"}},y:{ticks:{color:"#8b949e",callback:v=>v+"%"},grid:{color:"#1f2933"}}}
    }
  });
}
$("t1SlipEra").addEventListener("change", renderSlippage);

function renderSens(){
  let h = `<tr><th>Code</th><th>策略</th><th>μ=10% CAGR/Sh/MDD</th><th>μ=12% CAGR/Sh/MDD</th><th>μ=14% CAGR/Sh/MDD</th><th>μ=16% CAGR/Sh/MDD</th><th>利差 1.50% CAGR/Sh/MDD</th></tr>`;
  R.sensitivity.forEach(r => {
    h += `<tr class="${r.key==='s2a_rk_dual'?'ctrl':''}"><td style="color:${famColor(r.code)}">${r.code}</td><td>${r.label}</td>`+
      `<td>${r.mu10_cagr.toFixed(2)}% / ${r.mu10_sharpe.toFixed(3)} / -${r.mu10_mdd.toFixed(1)}%</td>`+
      `<td>${r.mu12_cagr.toFixed(2)}% / ${r.mu12_sharpe.toFixed(3)} / -${r.mu12_mdd.toFixed(1)}%</td>`+
      `<td>${r.mu14_cagr.toFixed(2)}% / ${r.mu14_sharpe.toFixed(3)} / -${r.mu14_mdd.toFixed(1)}%</td>`+
      `<td>${r.mu16_cagr.toFixed(2)}% / ${r.mu16_sharpe.toFixed(3)} / -${r.mu16_mdd.toFixed(1)}%</td>`+
      `<td>${r.sp150_cagr.toFixed(2)}% / ${r.sp150_sharpe.toFixed(3)} / -${r.sp150_mdd.toFixed(1)}%</td></tr>`;
  });
  $("tblSens").innerHTML = h;
}

function renderPaired(){
  const era = $("t1PairEra").value;
  const rows = R.paired[era] || [];
  let h = `<tr><th>Code</th><th>策略（對照 Dual-HV δ=15%）</th><th>CAGR 勝率 (Δ中位)</th><th>Sharpe 勝率 (Δ中位)</th><th>MDD 更淺勝率 (Δ中位)</th></tr>`;
  rows.forEach(p => {
    const cCls = p.win_cagr>=55?"pos":p.win_cagr<=45?"neg":"";
    const sCls = p.win_sharpe>=55?"pos":p.win_sharpe<=45?"neg":"";
    const mCls = p.win_mdd>=55?"pos":p.win_mdd<=45?"neg":"";
    h += `<tr><td style="color:${famColor(p.code)}">${p.code}</td><td>${p.label}</td>`+
      `<td class="${cCls}">${p.win_cagr.toFixed(1)}% (${p.med_dcagr>=0?"+":""}${p.med_dcagr.toFixed(2)}%)</td>`+
      `<td class="${sCls}">${p.win_sharpe.toFixed(1)}% (${p.med_dsharpe>=0?"+":""}${p.med_dsharpe.toFixed(3)})</td>`+
      `<td class="${mCls}">${p.win_mdd.toFixed(1)}% (${p.med_dmdd>=0?"+":""}${p.med_dmdd.toFixed(1)}%)</td></tr>`;
  });
  $("tblPaired").innerHTML = h;
}
$("t1PairEra").addEventListener("change", renderPaired);

function renderInpath(){
  const names = {dual_hv:"Dual-HV (max 21d/125d)", kf_smooth:"KF-Smooth↑ (10d)", kf_fast:"KF-Fast (5d)"};
  let h = `<tr><th>波動率核心</th><th>路徑數</th><th>CAGR P50 (Joint→InPath, Δ)</th><th>Sharpe P50 (Joint→InPath, Δ)</th><th>MDD P50 (Joint→InPath, Δ)</th><th>TO% P50 (Joint→InPath)</th></tr>`;
  Object.entries(R.inpath_audit).forEach(([k,v]) => {
    h += `<tr><td>${names[k]||k}</td><td>${v.sims}</td>`+
      `<td>${v.joint_cagr_p50.toFixed(2)}% → ${v.inpath_cagr_p50.toFixed(2)}% (${v.delta_cagr_p50>=0?"+":""}${v.delta_cagr_p50.toFixed(2)}%)</td>`+
      `<td>${v.joint_sharpe_p50.toFixed(3)} → ${v.inpath_sharpe_p50.toFixed(3)} (${v.delta_sharpe_p50>=0?"+":""}${v.delta_sharpe_p50.toFixed(3)})</td>`+
      `<td>-${v.joint_mdd_p50.toFixed(1)}% → -${v.inpath_mdd_p50.toFixed(1)}% (${v.delta_mdd_p50>=0?"+":""}${v.delta_mdd_p50.toFixed(1)}%)</td>`+
      `<td>${v.joint_to_p50.toFixed(0)}% → ${v.inpath_to_p50.toFixed(0)}%</td></tr>`;
  });
  $("tblInpath").innerHTML = h;
}

// ═════════════════════════════════════════════════════════════════════════════
// TAB 2: FULL STRATEGY TOURNAMENT & 5 CRISES
// ═════════════════════════════════════════════════════════════════════════════
let t2SortCol = null, t2SortAsc = false;
function renderTab2Table(){
  const era = $("t2Era").value;
  const hMap = era === "full" ? R.hist_full : R.hist_2001;
  const bMap = era === "full" ? R.boot_summary_full : R.boot_summary_2001;
  let rows = R.specs.map(s => ({s, h:hMap[s.key], b:bMap[s.key]})).filter(x => x.h);
  if(t2SortCol){
    const get = {
      mul:x=>x.h.end_mul, cagr:x=>x.h.cagr, vol:x=>x.h.vol, sh:x=>x.h.sharpe, calm:x=>x.h.calmar,
      mdd:x=>x.h.mdd, beta:x=>x.h.avg_beta, to:x=>x.h.ann_turnover_pct, mc50:x=>x.b?.cagr_p50??0, mcmdd:x=>x.b?.mdd_p50??0
    }[t2SortCol];
    if(get) rows.sort((a,b) => (get(a)-get(b)) * (t2SortAsc?1:-1));
  }
  const cols = [
    ["","Code"],["","策略 [波動率核心]"],["mul","歷史倍數"],["cagr","CAGR"],["vol","Vol"],["sh","Sharpe"],
    ["calm","Calmar"],["mdd","MDD"],["beta","Beta"],["to","TO%"],["mc50","MC CAGR P5/P50/P95"],["mcmdd","MC MDD P50/P95"]
  ];
  let html = "<tr>"+cols.map(([ck,lbl]) => ck ? `<th class="sort" data-c="${ck}">${lbl}${t2SortCol===ck?(t2SortAsc?" ↑":" ↓"):""}</th>` : `<th>${lbl}</th>`).join("")+"</tr>";
  rows.forEach(({s,h,b}) => {
    html += `<tr class="${s.key==='s2a_rk_dual'?'ctrl':''}"><td style="color:${famColor(s.code)}">${s.code}</td><td>${s.name} [${s.vol_label}]</td>`+
      `<td class="yel">${fmtMul(h.end_mul)}</td><td>${h.cagr.toFixed(2)}%</td><td>${h.vol.toFixed(1)}%</td><td>${h.sharpe.toFixed(3)}</td>`+
      `<td>${h.calmar.toFixed(3)}</td><td>-${h.mdd.toFixed(1)}%</td><td>${h.avg_beta.toFixed(2)}×</td><td>${h.ann_turnover_pct.toFixed(0)}%</td>`+
      `<td>${b?`${b.cagr_p5.toFixed(1)}/${b.cagr_p50.toFixed(1)}/${b.cagr_p95.toFixed(1)}%`:"—"}</td>`+
      `<td>${b?`-${b.mdd_p50.toFixed(1)}/-${b.mdd_p95.toFixed(1)}%`:"—"}</td></tr>`;
  });
  $("tblAll").innerHTML = html;
  $("tblAll").querySelectorAll("th.sort").forEach(th => th.addEventListener("click", () => {
    const c = th.dataset.c;
    if(t2SortCol === c) t2SortAsc = !t2SortAsc; else { t2SortCol = c; t2SortAsc = (c==="mdd"||c==="mcmdd"||c==="to"); }
    renderTab2Table();
  }));
}
$("t2Era").addEventListener("change", renderTab2Table);

function buildTab2Charts(){
  const S = R.series;
  const eqKeys = Object.keys(S.eq);
  charts.eq = new Chart($("cEq"), {
    type:"line",
    data:{
      labels: S.dates_eq,
      datasets: eqKeys.map(k => ({
        label: `${spMap[k].code} ${spMap[k].name} [${spMap[k].vol_label}]`,
        data: S.eq[k],
        borderColor: spMap[k].color,
        borderWidth: (k==="s2a_rk_dual"||k==="s0_bh"||k==="s0b_bh2x") ? 2.1 : 1.5,
        borderDash: (k==="s0_bh"||k==="s0b_bh2x") ? [5,4] : [],
        pointRadius: 0,
        hidden: !["s0_bh","s0b_bh2x","s2a_rk_dual","s2b_rk_kfs","s2b_rk_kfs_sb","s2b_rk_kfs_env","s2b_rk_kff","s2m_mm_kf","s2c_rk_vxn_e5","s2d_rk_gjr"].includes(k)
      }))
    },
    options:{
      responsive:true, maintainAspectRatio:false, interaction:{mode:"index",intersect:false},
      plugins:{legend:{labels:{color:"#c9d1d9",boxWidth:10,font:{size:10.5}}}},
      scales:{
        x:{ticks:{color:"#8b949e",maxTicksLimit:10},grid:{color:"#1f2933"}},
        y:{type:$("t2Scale").value, ticks:{color:"#8b949e",callback:v=>fmtMul(v)}, grid:{color:"#1f2933"}}
      }
    }
  });
  $("t2Scale").addEventListener("change", () => {
    charts.eq.options.scales.y.type = $("t2Scale").value;
    charts.eq.update();
  });

  const bKeys = Object.keys(S.beta);
  charts.beta = new Chart($("cBeta"), {
    type:"line",
    data:{
      labels: S.dates_eq,
      datasets: bKeys.map(k => ({
        label: `${spMap[k].code} [${spMap[k].vol_label}]`,
        data: S.beta[k],
        borderColor: spMap[k].color,
        borderWidth: k==="s2a_rk_dual" ? 2.0 : 1.4,
        pointRadius: 0,
        hidden: !["s2a_rk_dual","s2b_rk_kfs","s2b_rk_kfs_sb","s2b_rk_kfs_env","s2m_mm_kf","s2c_rk_vxn_e5"].includes(k)
      }))
    },
    options:{
      responsive:true, maintainAspectRatio:false, interaction:{mode:"index",intersect:false},
      plugins:{legend:{labels:{color:"#c9d1d9",boxWidth:10,font:{size:10.5}}}},
      scales:{x:{ticks:{color:"#8b949e",maxTicksLimit:10},grid:{color:"#1f2933"}},y:{min:0,max:1.7,ticks:{color:"#8b949e",callback:v=>v.toFixed(1)+"×"},grid:{color:"#1f2933"}}}
    }
  });
}

function initCrises(){
  R.crises.forEach(c => {
    const o = document.createElement("option");
    o.value = c.id; o.textContent = `${c.label} (${c.start} ~ ${c.end})`;
    $("t2Crisis").appendChild(o);
  });
  $("t2Crisis").addEventListener("change", renderCrisisTable);
  renderCrisisTable();
}

function renderCrisisTable(){
  const cid = $("t2Crisis").value;
  const cm = R.crisis_map[cid] || {};
  let h = `<tr><th>Code</th><th>策略 [波動率核心]</th><th>區間報酬</th><th>區間 MDD</th><th>降至 ≤1.0× 天數</th><th>降至 &lt;0.6× 天數</th><th>最低 Beta</th></tr>`;
  R.specs.forEach(s => {
    const c = cm[s.key]; if(!c) return;
    const d10 = c.days_le_10 !== null ? c.days_le_10+"d" : "—";
    const d06 = c.days_lt_06 !== null ? c.days_lt_06+"d" : "未達";
    h += `<tr class="${s.key==='s2a_rk_dual'?'ctrl':''}"><td style="color:${famColor(s.code)}">${s.code}</td><td>${s.name} [${s.vol_label}]</td>`+
      `<td class="${c.ret>=0?'pos':'neg'}">${c.ret>=0?"+":""}${c.ret.toFixed(1)}%</td><td>-${c.mdd.toFixed(1)}%</td>`+
      `<td>${d10}</td><td>${d06}</td><td>${c.min_b.toFixed(2)}×</td></tr>`;
  });
  $("tblCrisis").innerHTML = h;
}

// ═════════════════════════════════════════════════════════════════════════════
// TAB 3: PURE SVG MC BOX-WHISKER PLOTS + HISTORICAL MARKERS
// ═════════════════════════════════════════════════════════════════════════════
const MC = R.mc_cache;
for(const k in MC.eras){
  const o = document.createElement("option");
  o.value = k; o.textContent = MC.eras[k].label;
  $("bEra").appendChild(o);
}
$("bLegend").innerHTML = FAM.map(f=>`<span><i style="background:${f[1]}"></i>${f[2]}</span>`).join("") +
  `<br><span>▭ 盒 = MC P25–P75</span><span>│ 白線 = MC 中位數</span><span>◆ = MC 平均</span><span><b style="color:${HC}">▼│ 黃色 = 歷史實際路徑</b>（右側數字為歷史值）</span>`;

function q(s,p){ const i=(s.length-1)*p, lo=Math.floor(i), hi=Math.ceil(i); return s[lo]+(s[hi]-s[lo])*(i-lo); }
function stats(a){
  const s=[...a].sort((x,y)=>x-y);
  const st={p5:q(s,.05),p25:q(s,.25),p50:q(s,.5),p75:q(s,.75),p95:q(s,.95),min:s[0],max:s[s.length-1],mean:a.reduce((x,y)=>x+y,0)/a.length,sorted:s};
  const iqr=st.p75-st.p25;
  st.tlo=s.find(v=>v>=st.p25-1.5*iqr);
  st.thi=[...s].reverse().find(v=>v<=st.p75+1.5*iqr);
  return st;
}
function pctRank(sorted,v){ let lo=0,hi=sorted.length; while(lo<hi){ const m=(lo+hi)>>1; if(sorted[m]<v)lo=m+1; else hi=m; } return lo/sorted.length*100; }
function ticksLin(mn,mx){ const step=Math.pow(10,Math.floor(Math.log10((mx-mn)/5))); const s2=[1,2,5,10].map(x=>x*step).find(x=>(mx-mn)/x<=8); const t=[]; for(let v=Math.ceil(mn/s2)*s2;v<=mx;v+=s2)t.push(+v.toFixed(6)); return t; }
function ticksLog(mn,mx){ const t=[]; for(let e=Math.floor(Math.log10(mn));e<=Math.ceil(Math.log10(mx));e++) for(const k of [1,2,5]){ const v=k*Math.pow(10,e); if(v>=mn&&v<=mx)t.push(v); } return t; }

const tip = $("tip");
function renderBoxplots(){
  const Y = MC.meta.mc_years;
  const era = MC.eras[$("bEra").value];
  const rows = era.rows.map(r => {
    const mul = r.cagr.map(c => Math.pow(1+c/100, Y));
    return {...r, S:{cagr:stats(r.cagr), mdd:stats(r.mdd), sharpe:stats(r.sharpe), mul:stats(mul)}};
  });
  const h0 = rows.find(r=>r.hist)?.hist;
  $("t3Sub").innerHTML = `MC：${M.sims.toLocaleString()} 條聯合列 Stationary Block Bootstrap 路徑 · 每條 ${Y} 年 · L=${M.block_len} 日 · 抽樣池：${era.label}` +
    (h0 ? ` ｜ <span style="color:${HC}">歷史實際路徑：${h0.start} ~ ${h0.end}（${h0.years.toFixed(1)} 年，初始 = 1.0×）</span>` : "");

  const so = $("bSort").value;
  const key = {hmul:r=>-(r.hist?.end_mul??0), cagr50:r=>-r.S.cagr.p50, cagr5:r=>-r.S.cagr.p5, mdd50:r=>r.S.mdd.p50, mdd95:r=>r.S.mdd.p95, sh50:r=>-r.S.sharpe.p50}[so];
  if(key) rows.sort((a,b) => key(a) - key(b));

  const metrics = [
    {k:"cagr",title:"CAGR (%) — 越右越好",note:`MC ${Y} 年路徑 CAGR 分佈；黃線 = 歷史全路徑 CAGR`,unit:"%",hv:r=>r.hist?.cagr,f:v=>v.toFixed(1)+"%"},
    {k:"mdd",title:"最大回撤 MDD (%) — 越左越好",note:`MC ${Y} 年路徑 MDD 分佈；黃線 = 歷史全路徑 MDD`,unit:"%",hv:r=>r.hist?.mdd,f:v=>v.toFixed(1)+"%"},
    {k:"mul",title:`MC ${Y} 年終值資產倍數（對數軸）— 越右越好`,note:`(1+CAGR)^${Y}；黃線 = 歷史 CAGR 折算 ${Y} 年倍數`,unit:"×",log:true,hv:r=>r.hist?Math.pow(1+r.hist.cagr/100,Y):undefined,f:fmtMul},
    {k:"hbar",title:"歷史路徑實際資產倍數（對數軸）",note:h0?`${h0.start} ~ ${h0.end}，初始 1.0× 的最終淨值`:"",bar:true},
  ];
  if($("bSharpe").checked) metrics.splice(2,0,{k:"sharpe",title:"Sharpe Ratio — 越右越好",note:"黃線 = 歷史全路徑 Sharpe",unit:"",hv:r=>r.hist?.sharpe,f:v=>v.toFixed(2)});

  $("bGrid").innerHTML = "";
  for(const P of metrics){
    const card = document.createElement("div");
    card.className = "card";
    card.style.marginBottom = "0";
    card.innerHTML = `<h2><span>${P.title}</span></h2><div class="note">${P.note}</div>`;
    $("bGrid").appendChild(card);

    const W = Math.max(540, (card.clientWidth || 680) - 32), lab=280, rpad=64, rh=21, top=24, H=top+rows.length*rh+10;
    const wm = $("bWh").value;
    let mn=Infinity, mx=-Infinity;
    const lohi = r => { const s=r.S[P.k]; return wm==="p"?[s.p5,s.p95]:wm==="t"?[s.tlo,s.thi]:[s.min,s.max]; };
    if(P.bar){
      for(const r of rows){ if(r.hist){ mx=Math.max(mx,r.hist.end_mul); mn=Math.min(mn,r.hist.end_mul); } }
      mn=Math.max(0.5,Math.min(1,mn)); mx*=1.15;
    }else{
      for(const r of rows){
        const s=r.S[P.k]; const [a,b]=$("bOut").checked?[s.min,s.max]:lohi(r);
        mn=Math.min(mn,a); mx=Math.max(mx,b);
        const hv=P.hv(r); if(hv!==undefined){ mn=Math.min(mn,hv); mx=Math.max(mx,hv); }
      }
      if(P.log){ mn=Math.max(mn,0.05); mn/=1.08; mx*=1.08; } else { const pad=(mx-mn)*0.04; mn-=pad; mx+=pad; }
    }
    const LOG = P.log || P.bar;
    const x0=lab, x1=W-rpad;
    const X = v => LOG ? x0+(Math.log(v)-Math.log(mn))/(Math.log(mx)-Math.log(mn))*(x1-x0) : x0+(v-mn)/(mx-mn)*(x1-x0);

    let g = `<svg width="${W}" height="${H}">`;
    for(const t of (LOG?ticksLog(mn,mx):ticksLin(mn,mx))){
      g += `<line x1="${X(t)}" x2="${X(t)}" y1="${top-4}" y2="${H-8}" stroke="#26313b"/><text x="${X(t)}" y="${top-8}" text-anchor="middle">${LOG?fmtMul(t):(+t.toFixed(3))+P.unit}</text>`;
    }
    g += `<text x="${W-4}" y="${top-8}" text-anchor="end" style="fill:${HC}">${P.bar?"倍數":"歷史"}</text>`;
    const bh = rows.find(r=>r.key==="s0_bh");
    if(bh && !P.bar) g += `<line x1="${X(bh.S[P.k].p50)}" x2="${X(bh.S[P.k].p50)}" y1="${top}" y2="${H-8}" stroke="#8b949e" stroke-dasharray="4 3"/>`;
    if(bh && P.bar && bh.hist) g += `<line x1="${X(bh.hist.end_mul)}" x2="${X(bh.hist.end_mul)}" y1="${top}" y2="${H-8}" stroke="#8b949e" stroke-dasharray="4 3"/>`;

    rows.forEach((r,i) => {
      const y=top+i*rh+rh/2, c=famColor(r.code);
      g += `<g data-i="${i}" class="row"><rect x="0" y="${y-rh/2}" width="${W}" height="${rh}" fill="${r.key==='s2a_rk_dual'?'#f59e0b18':(i%2?'#ffffff05':'transparent')}"/>`;
      g += `<text x="4" y="${y+4}"><tspan style="fill:${c}" font-weight="600">${r.code}</tspan> ${(r.name+" ["+r.vol+"]").slice(0,40)}</text>`;
      if(P.bar){
        if(r.hist){
          const v=r.hist.end_mul;
          g += `<rect x="${X(mn)}" y="${y-6.5}" width="${Math.max(1,X(v)-X(mn))}" height="13" fill="${c}" fill-opacity=".55" stroke="${c}"/>`;
          g += `<text x="${W-4}" y="${y+4}" text-anchor="end" style="fill:${HC}" font-weight="600">${fmtMul(v)}</text>`;
        }
        g += `</g>`; return;
      }
      const s=r.S[P.k], [wl,wh]=lohi(r);
      if($("bOut").checked){ for(const v of s.sorted){ if(v<wl||v>wh) g+=`<circle cx="${X(v)}" cy="${y}" r="1.3" fill="${c}" opacity=".35"/>`; } }
      g += `<line x1="${X(wl)}" x2="${X(wh)}" y1="${y}" y2="${y}" stroke="${c}"/><line x1="${X(wl)}" x2="${X(wl)}" y1="${y-5}" y2="${y+5}" stroke="${c}"/><line x1="${X(wh)}" x2="${X(wh)}" y1="${y-5}" y2="${y+5}" stroke="${c}"/>`;
      g += `<rect x="${X(s.p25)}" y="${y-6.5}" width="${Math.max(1,X(s.p75)-X(s.p25))}" height="13" fill="${c}" fill-opacity=".30" stroke="${c}"/>`;
      g += `<line x1="${X(s.p50)}" x2="${X(s.p50)}" y1="${y-6.5}" y2="${y+6.5}" stroke="#fff" stroke-width="2"/>`;
      const mxp=X(s.mean); g+=`<path d="M${mxp} ${y-3.5}L${mxp+3.5} ${y}L${mxp} ${y+3.5}L${mxp-3.5} ${y}Z" fill="#fff" opacity=".75"/>`;
      const hv=P.hv(r);
      if(hv!==undefined){
        const hx=X(hv);
        g += `<line x1="${hx}" x2="${hx}" y1="${y-8.5}" y2="${y+8.5}" stroke="${HC}" stroke-width="2.4"/><path d="M${hx-3.5} ${y-10.5}L${hx+3.5} ${y-10.5}L${hx} ${y-5.5}Z" fill="${HC}"/>`;
        g += `<text x="${W-4}" y="${y+4}" text-anchor="end" style="fill:${HC}" font-weight="600">${P.f(hv)}</text>`;
      }
      g += `</g>`;
    });
    g += "</svg>";
    card.insertAdjacentHTML("beforeend", g);
    card.querySelectorAll(".row").forEach(el => {
      el.addEventListener("mousemove", e => {
        const r = rows[+el.dataset.i];
        let txt = `${r.code} ${r.name} [${r.vol}]\n`;
        if(P.bar){ txt += r.hist ? `歷史資產倍數 ${fmtMul(r.hist.end_mul)}\n歷史 CAGR ${r.hist.cagr.toFixed(2)}%  MDD -${r.hist.mdd.toFixed(1)}%` : "無歷史資料"; }
        else {
          const s=r.S[P.k], f=P.f;
          txt += `MC P5  ${f(s.p5)}\nMC P25 ${f(s.p25)}\nMC P50 ${f(s.p50)}\nMC P75 ${f(s.p75)}\nMC P95 ${f(s.p95)}\nMC 平均 ${f(s.mean)}\nMC Min/Max ${f(s.min)} / ${f(s.max)}`;
          const hv=P.hv(r);
          if(hv!==undefined) txt += `\n歷史 ${f(hv)}  (位於 MC 第 ${pctRank(s.sorted,hv).toFixed(0)} 百分位)`;
        }
        tip.style.display="block"; tip.style.left=Math.min(e.clientX+14,innerWidth-320)+"px"; tip.style.top=(e.clientY+10)+"px"; tip.textContent=txt;
      });
      el.addEventListener("mouseleave", () => tip.style.display="none");
    });
  }

  let t = `<tr><th>Code</th><th>策略 [波動率核心]</th><th>歷史倍數</th><th>歷史CAGR</th><th>歷史MDD</th><th>歷史Sh</th><th>MC CAGR P5</th><th>P50</th><th>P95</th><th>歷史CAGR百分位</th><th>MC MDD P5</th><th>P50</th><th>P95</th><th>歷史MDD百分位</th><th>MC ${Y}Y倍數 P50</th><th>MC Sh P50</th></tr>`;
  rows.forEach(r => {
    const a=r.S.cagr, b=r.S.mdd, h=r.hist;
    const hc = v => `<td class="yel">${v}</td>`;
    t += `<tr class="${r.key==='s2a_rk_dual'?'ctrl':''}"><td style="color:${famColor(r.code)}">${r.code}</td><td>${r.name} [${r.vol}]</td>` +
      (h ? hc(fmtMul(h.end_mul))+hc(h.cagr.toFixed(2)+"%")+hc("-"+h.mdd.toFixed(1)+"%")+hc(h.sharpe.toFixed(3)) : "<td>—</td><td>—</td><td>—</td><td>—</td>") +
      [a.p5,a.p50,a.p95].map(v=>`<td>${v.toFixed(1)}%</td>`).join("") + (h?hc(pctRank(a.sorted,h.cagr).toFixed(0)):"<td>—</td>") +
      [b.p5,b.p50,b.p95].map(v=>`<td>-${v.toFixed(1)}%</td>`).join("") + (h?hc(pctRank(b.sorted,h.mdd).toFixed(0)):"<td>—</td>") +
      `<td>${fmtMul(r.S.mul.p50)}</td><td>${r.S.sharpe.p50.toFixed(3)}</td></tr>`;
  });
  $("bTbl").innerHTML = t;
}
["bEra","bSort","bWh","bOut","bSharpe"].forEach(id => $(id).addEventListener("change", renderBoxplots));
let rt; window.addEventListener("resize", () => { clearTimeout(rt); rt = setTimeout(() => { if(t3Built) renderBoxplots(); }, 180); });

// ═════════════════════════════════════════════════════════════════════════════
// TAB 4: CROSS-MARKET ZERO-TUNING SANITY CHECK
// ═════════════════════════════════════════════════════════════════════════════
function renderTab4(){
  const CM = R.cross_market;
  if(!CM || !CM.markets || !CM.markets.length){
    $("t4Note").textContent = "尚無跨市場健檢資料（請先執行 scripts/run_cross_market_check.py）。";
    return;
  }
  const ms = CM.markets;
  const kfsWins = ms.filter(m => m.checks.kfsb_vs_dual_mc_sh_win > 50).length;
  const loPass = ms.filter(m => m.hist.s3a_lo20_dual.mdd < m.hist.s0_bh.mdd && m.boot.s3a_lo20_dual.mdd_p95 < m.boot.s0_bh.mdd_p95).length;
  const beat2x = ms.filter(m => m.hist.s2b_rk_kfs_sb.mdd < m.hist.s0b_bh2x.mdd && m.boot.s2b_rk_kfs_sb.cagr_p5 > m.boot.s0b_bh2x.cagr_p5).length;
  $("t4Kpis").innerHTML = [
    ["測試市場數（零調參）", `${ms.length} 大市場`, "美 / 全球 / 台×2 / 日 / 中 / 歐×2"],
    ["KF-Smooth↑×1.113 勝 Dual-HV", `${kfsWins} / ${ms.length} 市場`, "MC 配對 Sharpe 勝率 > 50% 且全 8 市場換手更低"],
    ["動態策略 vs 單日 2× B&H", `${beat2x} / ${ms.length} 市場全勝`, "歷史 MDD 更淺且 MC P5 左尾更佳"],
    ["無 μ 假設防禦組 (Lo 20%/1.2×)", `${loPass} / ${ms.length} 市場淺 MDD`, "歷史與 MC P95 皆淺於 1× B&H（不受 μ=16% 過估影響）"],
  ].map(([k,v,s]) => `<div class="kpi"><div class="k">${k}</div><div class="v">${v}</div><div class="s">${s}</div></div>`).join("");

  $("t4Note").textContent = `嚴格樣本外（Zero Look-Ahead）：各市場僅使用數據前 ${CM.meta.mu_est_years||6} 年（1,512 交易日）估算年化算術平均報酬 μ，並於第 6 年後完全樣本外評估歷史與 ${CM.meta.sims} 條 × ${CM.meta.mc_years} 年 MC (L=${CM.meta.block_len}d)；其餘超參數全部沿用 NDX 凍結值（k=0.50, s=0.75%, δ=15%, L_max=1.6×, KF-Smooth↑×${CM.meta.frozen_kfs_mult}）。`;

  let h = `<tr><th>市場 (地區)</th><th>前6年估計 μ</th><th>樣本外區間 (年)</th><th>S0a 1× B&H (CAGR/Sh/MDD)</th><th>S0b 2× B&H (CAGR/MDD)</th><th>S2a Dual-HV (CAGR/Sh/MDD/β)</th><th>S2b-β KF×1.113 (CAGR/Sh/MDD/β)</th><th>S2b-β 勝 Dual-HV (MC Sh%)</th><th>S3a Lo 20% (Sh/MDD/MC P5)</th><th>S4 Rate-Lo (Sh/MDD)</th></tr>`;
  ms.forEach(m => {
    const a=m.hist.s0_bh, b2=m.hist.s0b_bh2x, d=m.hist.s2a_rk_dual, k=m.hist.s2b_rk_kfs_sb, lo=m.hist.s3a_lo20_dual, rlo=m.hist.s4_rlo_065;
    const w = m.checks.kfsb_vs_dual_mc_sh_win;
    const muTxt = m.mu_est_pct !== undefined ? `${m.mu_est_pct.toFixed(1)}%` : "16.0%";
    h += `<tr><td><b>${m.name}</b> <span class="mut">(${m.region}${m.tr?"·TR":"·Price"})</span></td>`+
      `<td class="${(m.mu_est_pct??16)<0?'neg':'yel'}">${muTxt}</td>`+
      `<td>${m.start.slice(0,4)}–${m.end.slice(0,4)} (${m.years}y)</td>`+
      `<td>${a.cagr.toFixed(1)}% / ${a.sharpe.toFixed(2)} / -${a.mdd.toFixed(0)}%</td>`+
      `<td class="mut">${b2.cagr.toFixed(1)}% / <span class="neg">-${b2.mdd.toFixed(0)}%</span></td>`+
      `<td>${d.cagr.toFixed(1)}% / ${d.sharpe.toFixed(2)} / -${d.mdd.toFixed(0)}% / ${d.avg_beta.toFixed(2)}×</td>`+
      `<td class="${k.sharpe>=d.sharpe?'pos':''}">${k.cagr.toFixed(1)}% / ${k.sharpe.toFixed(2)} / -${k.mdd.toFixed(0)}% / ${k.avg_beta.toFixed(2)}×</td>`+
      `<td class="${w>=50?'pos':'neg'}">${w.toFixed(1)}%</td>`+
      `<td class="${lo.mdd<a.mdd?'pos':''}">${lo.sharpe.toFixed(2)} / -${lo.mdd.toFixed(0)}% / ${m.boot.s3a_lo20_dual.cagr_p5>=0?"+":""}${m.boot.s3a_lo20_dual.cagr_p5.toFixed(1)}%</td>`+
      `<td>${rlo.sharpe.toFixed(2)} / -${rlo.mdd.toFixed(0)}%</td></tr>`;
  });
  $("tblCmSummary").innerHTML = h;

  const sel = $("t4Market");
  sel.innerHTML = "";
  ms.forEach((m, i) => {
    const o = document.createElement("option");
    o.value = i; o.textContent = `${m.name} (${m.region} · 前6年 μ=${(m.mu_est_pct??16).toFixed(1)}% · OOS ${m.start.slice(0,4)}~${m.end.slice(0,4)})`;
    sel.appendChild(o);
  });
  function drawDetail(){
    const m = ms[+sel.value];
    $("t4MNote").textContent = `${m.name} (${m.ticker}) · 前6年估算窗 ${m.mu_window||"—"} → μ = ${(m.mu_est_pct??16).toFixed(2)}% ｜ 樣本外評估 ${m.start} ~ ${m.end}（${m.years} 年，${m.rows.toLocaleString()} 筆）· ${m.tr?"含息總報酬 (TR)":"價格指數（不含息）"}`;
    let dt = `<tr><th>Code</th><th>策略 [波動率核心]</th><th>歷史倍數</th><th>CAGR</th><th>Vol</th><th>Sharpe</th><th>Calmar</th><th>MDD</th><th>Avg Beta</th><th>TO%</th><th>MC 10Y CAGR P5/P50/P95</th><th>MC MDD P50/P95</th></tr>`;
    CM.specs.forEach(sp => {
      const hh = m.hist[sp.key], bb = m.boot[sp.key];
      dt += `<tr class="${sp.key==='s2a_rk_dual'?'ctrl':''}"><td style="color:${famColor(sp.code)}">${sp.code}</td><td>${sp.name} [${sp.vol_label}]</td>`+
        `<td class="yel">${fmtMul(hh.end_mul)}</td><td>${hh.cagr.toFixed(2)}%</td><td>${hh.vol.toFixed(1)}%</td><td>${hh.sharpe.toFixed(3)}</td><td>${hh.calmar.toFixed(3)}</td>`+
        `<td>-${hh.mdd.toFixed(1)}%</td><td>${hh.avg_beta.toFixed(2)}×</td><td>${hh.ann_turnover_pct.toFixed(0)}%</td>`+
        `<td>${bb.cagr_p5.toFixed(1)} / ${bb.cagr_p50.toFixed(1)} / ${bb.cagr_p95.toFixed(1)}%</td><td>-${bb.mdd_p50.toFixed(1)} / -${bb.mdd_p95.toFixed(1)}%</td></tr>`;
    });
    $("tblCmDetail").innerHTML = dt;
  }
  sel.onchange = drawDetail;
  drawDetail();

  // 4.3 μ-Estimation A/B Table
  const MU = R.mu_ab;
  if(MU && MU.markets && MU.markets.length){
    let mt = `<tr><th>市場 (樣本外年數)</th><th>1× B&H (Sh/MDD)</th><th>Lo 20% 無μ (Sh/MDD)</th><th>固定 16% (Sh/MDD)</th><th>前6年靜態 (Sh/MDD)</th><th>滾動 5Y (Sh/MDD)</th><th>滾動 10Y (Sh/MDD)</th><th>擴展窗口 (Sh/MDD)</th><th>貝葉斯收縮 (Sh/MDD)</th></tr>`;
    const fmt = (x, best) => `<td class="${x.sharpe===best?'pos':(x.sharpe<0?'neg':'')}">${x.sharpe.toFixed(2)} / -${x.mdd.toFixed(0)}%</td>`;
    MU.markets.forEach(m => {
      const r = m.res;
      const ks = ["fixed_16","first6y","roll5y","roll10y","expand","shrink"];
      const best = Math.max(...ks.map(k => r[k].sharpe));
      mt += `<tr><td><b>${m.name}</b> <span class="mut">(${m.oos_years}y)</span></td>`+
        `<td class="mut">${r.bh.sharpe.toFixed(2)} / -${r.bh.mdd.toFixed(0)}%</td>`+
        `<td>${r.lo20.sharpe.toFixed(2)} / -${r.lo20.mdd.toFixed(0)}%</td>`+
        ks.map(k => fmt(r[k], best)).join("") + `</tr>`;
    });
    const S = MU.summary;
    const sFmt = k => {
      const bStr = S[k].avg_beta != null ? `<br><span class="mut">β ${S[k].avg_beta.toFixed(2)}× · TO ${Math.round(S[k].avg_to_pct||0)}%</span>` : "";
      return `<td><b>${S[k].avg_sharpe.toFixed(3)}</b> / -${S[k].avg_mdd.toFixed(1)}%${bStr}</td>`;
    };
    mt += `<tr class="ctrl"><td colspan="1">全 ${MU.markets.length} 市場等權平均<br><span class="mut">(單路徑 5 bps 診斷篩選)</span></td>`+
      ["bh","lo20","fixed_16","first6y","roll5y","roll10y","expand","shrink"].map(sFmt).join("") + `</tr>`;
    mt += `<tr><td colspan="9" class="mut" style="text-align:left;font-size:11px;line-height:1.5">註：(1) NDX 之 <code>固定 16%</code> 屬事後錨定（hindsight-anchored）參考而非嚴格 OOS；(2) <code>Lo 20% 無μ</code> 採 Dual-HV 與較低槓桿上限（L_max=1.2×），曝險結構與 Rate-Kelly（KF, L_max=1.6×）不同，並列僅供無 μ 防禦基準對照；(3) 本表為單一歷史路徑 5 bps 診斷篩選，未經 MC 與 20 bps 滑價壓力測試。</td></tr>`;
    $("tblMuAb").innerHTML = mt;
  }
}

function renderTab5(){
  $("t5Kpis").innerHTML = [
    {k:"P0 R₁₀ 精確校準 (2008 GFC 反應)", v:"229d → 12d", s:"-217 天達 ≤0.75× · 5/5 危機 MDD 全面改善"},
    {k:"Track B / P1-A / P2 Bayes 消融", v:"全數未過門檻", s:"KF-Multi / E3 / E5 / E4b / Bayes 皆維持淘汰"},
    {k:"P2 真實 QLD 含息對照 (2006–26)", v:"r = 0.99575", s:"高利率期 RMSE 7.9 bps · 策略排序 0 反轉"},
    {k:"最佳防禦混搭 (60% RK + 40% Lo)", v:"Sh 0.682 (20bp)", s:"週轉 -34% (153%) · MC 淺 MDD 勝率 96.1%"}
  ].map(x=>`<div class="kpi"><div class="k">${x.k}</div><div class="v">${x.v}</div><div class="s">${x.s}</div></div>`).join("");

  // 5.1 Post-R10 Top 5 Re-Audit (LESSONS_LEARNED.md §3.5 Batch 4 & §5.2)
  const top5Rows = [
    ["S2b (1.0× 實盤)", "Rate-Kelly [KF-Smooth↑ 1.0×]", "18.44% / 18.03%", "0.696 / 0.681", "-42.5%", "1.21×", "231%", "18.5% / -57.8%", "87.5 / 67.6 / 21.2%", "87.0 / 71.5 / 19.0%"],
    ["S2b-β (×1.0990)", "Rate-Kelly [KF 同β 評估用]", "17.01% / 16.54%", "0.684 / 0.666", "-36.3%", "1.12×", "273%", "17.1% / -52.6%", "64.1 / 62.9 / 62.7%", "71.0 / 68.0 / 49.0%"],
    ["S2a (對照組)", "Rate-Kelly 原版 [Dual-HV]", "16.79% / 16.43%", "0.678 / 0.664", "-36.7%", "1.12×", "207%", "16.7% / -52.9%", "baseline", "baseline (M95 -51.3%)"],
    ["S2m (1.0×)", "Moreira-Muir 1/σ² [KF 1.0×]", "17.50% / 17.05%", "0.677 / 0.660", "-41.2%", "1.18×", "258%", "17.4% / -56.4%", "46.4 / 46.4 / 46.1% (同β)", "59.5 / 54.5 / 40.5% (同β)"],
    ["S4", "Rate-Lo 防禦 [SR=0.65, Dual]", "14.05% / 13.87%", "0.653 / 0.644", "-38.1%", "0.88×", "110%", "14.1% / -46.6%", "2.9 / 36.9 / 90.4%", "4.0 / 37.5 / 89.0%"],
    ["S3a", "Lo 防禦 [20%/1.2×, Dual]", "14.07% / 13.93%", "0.658 / 0.651", "-39.8%", "0.87×", "86%", "14.0% / -48.3%", "4.3 / 41.0 / 84.7%", "6.5 / 36.5 / 77.5%"]
  ];
  let h1 = `<tr><th>代號</th><th>策略 [核心]</th><th>Hist CAGR (5/20bp)</th><th>Sharpe (5/20bp)</th><th>Hist MDD</th><th>Avg β</th><th>TO%</th><th>1,000p MC C50 / M95</th><th>1,000p 勝率 vs S2a (C/S/M)</th><th>200p In-Path 勝率 (C/S/M)</th></tr>`;
  top5Rows.forEach((r, idx) => {
    h1 += `<tr class="${idx===2?'ctrl':''}"><td><b>${r[0]}</b></td><td>${r[1]}</td><td>${r[2]}</td><td>${r[3]}</td><td>${r[4]}</td><td>${r[5]}</td><td>${r[6]}</td><td>${r[7]}</td><td>${r[8]}</td><td>${r[9]}</td></tr>`;
  });
  h1 += `<tr><td colspan="10" class="mut" style="text-align:left;font-size:11px;white-space:normal">註：200p Strict In-Path（含 252d 暖機路徑內重算濾波器）下 <code>S2b-β</code> 對 <code>S2a</code> 的 MDD 勝率為 <code>49.0%</code>（20bp <code>48.0%</code>，M95 <code>-54.6%</code> vs <code>-51.3%</code>），顯示對 <code>Dual-HV</code> 的 MDD 優勢不應過度誇大；但 CAGR/Sharpe 勝率維持 <code>68–71%</code>。</td></tr>`;
  $("tblT5Top5").innerHTML = h1;

  // 5.2 Track A Batch 4 Secular-Bear & Detrended NDX
  const secRows = [
    ["NDX 2000–2012 (失落 12 年)", "-4.32% / -82.9%", "+7.27% / 7.02% (-43.8%)", "+7.00% / 6.75% (-36.7%)", "+6.26% / 5.94%", "+4.32% / 4.14%", "+3.40% / 3.29%"],
    ["NDX 全期去趨勢 -4pp/yr", "9.61% / -84.6%", "12.86% / 12.47% (-44.0%)", "11.74% / 11.39% (-39.6%)", "12.22% / 11.78%", "9.93% / 9.76%", "10.14% / 9.99%"],
    ["NDX 全期去趨勢 -8pp/yr", "5.31% / -89.2%", "7.58% / 7.20% (-54.7%)", "6.75% / 6.42% (-44.7%)", "7.03% / 6.61%", "6.59% / 6.42% (-39.4%)", "6.33% / 6.18%"],
    ["Nikkei 225 (未調 μ=16%)", "6.51% / -81.9%", "5.08% / 4.60% (-92.3%)", "— (μ 偏高)", "過度槓桿", "6.55% / 6.30% (-70.0%)", "5.39% / 5.25% (-77.6%)"],
    ["FTSE 100 (未調 μ=16%)", "5.32% / -52.6%", "3.59% / 3.39% (-72.1%)", "— (μ 偏高)", "過度槓桿 (β 1.44×)", "防禦控尾", "4.97% / 4.89% (-52.1%)"],
    ["SSE Composite (未調 μ=16%)", "3.65% / -72.0%", "0.60% / 0.17% (-77.4%)", "— (μ 偏高)", "過度槓桿 (β 1.22×)", "防禦控尾", "2.55% / 2.40% (-53.1%)"]
  ];
  let h2 = `<tr><th>壓力測試情境</th><th>1× B&amp;H (CAGR / MDD)</th><th>S2b RK-KF (5/20bp · MDD)</th><th>S2a RK-Dual (5/20bp · MDD)</th><th>S2m MM (c=0.055)</th><th>S4 Rate-Lo</th><th>S3a Lo 20%/1.2× (無 μ)</th></tr>`;
  secRows.forEach(r => {
    h2 += `<tr><td><b>${r[0]}</b></td><td class="mut">${r[1]}</td><td>${r[2]}</td><td>${r[3]}</td><td>${r[4]}</td><td>${r[5]}</td><td class="pos">${r[6]}</td></tr>`;
  });
  h2 += `<tr><td colspan="7" class="mut" style="text-align:left;font-size:11px;white-space:normal">結論：高波動熊市（NDX 2000–2012）下 Top 5 全面正報酬且大幅擊敗 1× B&amp;H；但低成長低波動市場若沿用 NDX 預設 <code>μ=16% / c=0.055</code> 會嚴重過度槓桿，跨市場部署應下調 <code>μ</code> 或改採無 <code>μ</code> 之 <code>S3a Lo 20%/1.2×</code>。</td></tr>`;
  $("tblT5Secular").innerHTML = h2;

  // 5.3 Rejected Extended Ablations
  const abRows = [
    ["Track B: KF-Multi (3D HV10+VXN+IRX)", "2001–26 最佳 QLIKE 0.2728 · TO 151%", "5/20bp: 15.18%/14.92%, Sh 0.631/0.621 (vs 1D KF 16.77%/0.686)；同β MC 勝率 2.7/6.2/17.2%", "淘汰 (不升版)", "熊市反彈 VXN 快速回落＋線上 VRP 吸收高波動，造成二次下跌前過早加槓桿。"],
    ["P1-A: E3 Slew-Rate (Δw⁺∈{0.05..0.20})", "MDD -42.5% (不變) · TO 231–234%", "SB-Sh 0.691–0.702 (Δ<+0.02)；200p In-Path C/S/M 46.0/50.5/54.5%", "淘汰 (關閉 AGC)", "KF (φ=0.98) + δ=0.15× 已具低通濾波效果，硬性斜率上限幾乎不觸發。"],
    ["P1-A: E5 MPC 部分調倉 (λ∈{0.25..0.75})", "TO 擴增至 230–324%", "對稱版 Sh 0.676–0.692、MDD -43.4~-44.7%；MC 20bp Sharpe 勝率 17–22%", "淘汰 (維持 δ=0.15×)", "連續小額調倉反覆交易每日雜訊，週轉放大卻未外推效率前緣。"],
    ["P1-A: E4b CUSUM (k∈{0.5,1.0}, h∈{3,5})", "最佳點 k=1,h=3 觸發 122 次 (原 92)", "18.75%, SB-Sh 0.707 (Δ+0.011 < +0.02), MDD -42.1% (Δ+0.4pp < +2pp)", "淘汰 (維持 e>2√S)", "波動群聚導致 k=0.5 假警報暴增；最佳點仍未達預註冊 G1/G2 升級門檻。"],
    ["P2: Bayesian Shrinkage μ_t (→rf+6%)", "低成長熊市壓低 MDD (Nikkei -92→-74%)", "TO 飆至 262–346%；NDX 同β 16.91%/Sh 0.634/MDD -56.6% (vs 固定 16% 18.44%/0.696/-42.5%)；200p In-Path C/S 12%/10%", "降級 (不升版)", "多頭末期 exp_mu 追高進場、熊市後又拖累復甦 Beta；跨市場表現亦不如無 μ 之 S3a。"]
  ];
  let h3 = `<tr><th>實驗項目</th><th>關鍵診斷指標</th><th>對照基準績效差距</th><th>決議</th><th>歸因與不升版原因</th></tr>`;
  abRows.forEach(r => {
    h3 += `<tr><td>${r[0]}</td><td>${r[1]}</td><td>${r[2]}</td><td class="neg"><b>${r[3]}</b></td><td>${r[4]}</td></tr>`;
  });
  $("tblT5Ablation").innerHTML = h3;

  // 5.4a P2 Execution Friction
  const frRows = [
    ["R0 基準 (t-1, 0 稅)", "18.44% / 18.03% (Sh 0.696 · -42.5%)", "16.79% / 16.43% (Sh 0.678 · -36.7%)", "64.1 / 62.9 / 62.7%"],
    ["R1 台股 0.1% 賣稅", "18.22% / 17.81% (-0.22pp, Sh 0.688)", "16.60% / — (-0.19pp)", "S4/S3a 僅損 -0.09/-0.06pp"],
    ["R2 t-2 執行延遲", "18.53% (MDD -44.2%, 幾乎無傷)", "16.44% (MDD -40.7%, 惡化 -4.0pp)", "Dual-HV 1987 惡化 -7.7pp"],
    ["R3 t-2 + 0.1% 賣稅", "18.30% / 17.87% (Sh 0.686 · -44.3%)", "16.25% / 15.90% (Sh 0.653 · -40.8%)", "64.6 / 64.8 / 65.6% (勝率擴大)"]
  ];
  let h4a = `<tr><th>摩擦情境</th><th>S2b KF 1.0× (5/20bp)</th><th>S2a Dual-HV (5/20bp)</th><th>S2b-β vs S2a (MC 勝率/備註)</th></tr>`;
  frRows.forEach((r, i) => {
    h4a += `<tr class="${i===3?'ctrl':''}"><td><b>${r[0]}</b></td><td>${r[1]}</td><td>${r[2]}</td><td>${r[3]}</td></tr>`;
  });
  h4a += `<tr><td colspan="4" class="mut" style="text-align:left;font-size:11px;white-space:normal">註：R3 下放寬 <code>δ=0.20/0.25</code> 雖降週轉（242%→182%），但 Sharpe（0.686→0.654）與 MDD（-44.3%→-47.5%）同步惡化，確認 <b><code>δ=0.15×</code> 維持最優</b>。</td></tr>`;
  $("tblT5Friction").innerHTML = h4a;

  // 5.4b P2 Real QLD / TQQQ Parity
  const qldRows = [
    ["QLD vs NDX2L_Adj (19.8y)", "r = 0.99575 · RMSE 26.7 bps", "25.04% vs 23.76% (+1.29pp/yr)", "高利率 2022–26: r=0.99968, RMSE 7.9 bps (+0.03pp)"],
    ["TQQQ vs NDX3L_Adj (16.2y)", "r = 0.99860 · RMSE 22.4 bps", "42.39% vs 40.56% (+1.83pp/yr)", "高利率期 -0.88pp（2× 互換利差高於股息）"],
    ["S2b (1.0×) 重播 (2006–26)", "合成 21.11% → 真實 QLD 21.75%", "Sh 0.833 → 0.859 · MDD -41.6% → -41.2%", "含息紅利 +0.64pp"],
    ["S2b-β vs S2a 配對 MC", "1,000p: 96.9/98.1/87.3% → 96.9/98.2/87.4%", "200p In-Path: 90.0/90.5/78.5% → 89.0/91.0/79.5%", "排序完全一致，無偏"]
  ];
  let h4b = `<tr><th>檢核項目</th><th>相關係數 / 轉換</th><th>績效 / 勝率對照</th><th>關鍵解讀</th></tr>`;
  qldRows.forEach(r => {
    h4b += `<tr><td><b>${r[0]}</b></td><td>${r[1]}</td><td class="pos">${r[2]}</td><td class="mut">${r[3]}</td></tr>`;
  });
  $("tblT5Qld").innerHTML = h4b;

  // 5.5 Multi-Strategy Blending Eval (scripts/run_blending_eval.py, 1986-09-25 ~ 2026-12-24)
  const blendData = [
    {n:"S2b: 100% RK-KF (Control)", c5:18.44, sh5:0.696, dsh:"+0.176", mdd:-42.5, cal:0.434, b:1.21, to:231, c20:18.03, sh20:0.681, m5y:"13.1%/-34.6%", cr:"-33.9 / -44.2 / -41.6 / -23.8 / -36.0%", mc5:"10.5/18.6% · 0.698 · -40.7/-56.2%", w5:"baseline", mc20:"9.9/18.0% · 0.679 · -41.2/-57.0%", w20:"baseline", ctrl:true},
    {n:"S2m: 100% MM-KF", c5:17.50, sh5:0.677, dsh:"+0.150", mdd:-41.2, cal:0.425, b:1.18, to:258, c20:17.05, sh20:0.660, m5y:"14.5%/-27.2%", cr:"-38.1 / -42.7 / -37.3 / -22.3 / -29.7%", mc5:"10.0/17.4% · 0.677 · -40.0/-56.4%", w5:"14.2/26.4/49.3%", mc20:"9.4/16.9% · 0.655 · -40.6/-57.0%", w20:"12.9/24.4/50.0%"},
    {n:"S3a: 100% Lo 20%/1.2×", c5:14.07, sh5:0.658, dsh:"+0.146", mdd:-39.8, cal:0.354, b:0.87, to:86, c20:13.93, sh20:0.651, m5y:"10.0%/-23.7%", cr:"-28.9 / -40.0 / -32.4 / -18.9 / -24.8%", mc5:"7.9/14.0% · 0.650 · -32.8/-47.9%", w5:"0.4/17.7/98.3%", mc20:"7.7/13.8% · 0.640 · -33.0/-48.3%", w20:"0.8/22.2/98.7%"},
    {n:"Static 1.2× (δ=0.15)", c5:15.50, sh5:0.520, dsh:"+0.000", mdd:-88.0, cal:0.176, b:1.20, to:2, c20:15.50, sh20:0.520, m5y:"11.6%/-41.2%", cr:"-45.6 / -87.6 / -59.8 / -33.1 / -41.4%", mc5:"3.4/15.3% · 0.524 · -63.5/-86.8%", w5:"22.4/7.6/2.0%", mc20:"3.3/15.3% · 0.524 · -63.5/-86.8%", w20:"26.6/10.6/2.0%"},
    {n:"Blend 80% RK + 20% St1.2", c5:17.47, sh5:0.652, dsh:"+0.131", mdd:-58.5, cal:0.299, b:1.20, to:173, c20:17.16, sh20:0.641, m5y:"12.4%/-36.9%", cr:"-37.5 / -58.5 / -45.7 / -24.4 / -38.6%", mc5:"9.1/17.9% · 0.669 · -44.1/-62.4%", w5:"21.5/16.1/12.5%", mc20:"8.7/17.5% · 0.655 · -44.5/-63.0%", w20:"27.0/20.4/13.9%"},
    {n:"Blend 60% RK + 40% St1.2", c5:17.33, sh5:0.629, dsh:"+0.109", mdd:-68.5, cal:0.253, b:1.20, to:113, c20:17.13, sh20:0.622, m5y:"13.2%/-35.7%", cr:"-38.9 / -68.3 / -50.5 / -28.1 / -38.3%", mc5:"7.7/17.3% · 0.632 · -49.1/-68.7%", w5:"21.3/12.5/7.5%", mc20:"7.4/17.0% · 0.622 · -49.4/-68.9%", w20:"25.9/15.8/8.7%"},
    {n:"Blend 50% RK + 50% St1.2", c5:17.00, sh5:0.610, dsh:"+0.090", mdd:-72.5, cal:0.234, b:1.20, to:86, c20:16.85, sh20:0.605, m5y:"11.6%/-39.3%", cr:"-40.7 / -73.5 / -51.3 / -26.5 / -38.9%", mc5:"7.2/17.1% · 0.615 · -51.1/-72.0%", w5:"21.9/12.9/6.8%", mc20:"7.0/16.9% · 0.609 · -51.3/-72.2%", w20:"27.6/17.2/7.7%"},
    {n:"★ Blend 60% RK + 40% Lo", c5:16.86, sh5:0.692, dsh:"+0.174", mdd:-39.4, cal:0.427, b:1.07, to:153, c20:16.59, sh20:0.682, m5y:"12.1%/-29.5%", cr:"-32.0 / -44.3 / -38.6 / -21.8 / -31.8%", mc5:"9.3/16.7% · 0.684 · -37.5/-52.7%", w5:"1.0/24.7/95.8%", mc20:"9.0/16.3% · 0.669 · -37.8/-53.4%", w20:"1.4/31.0/96.1%", hi:true},
    {n:"Blend 50% RK + 50% MM", c5:18.08, sh5:0.690, dsh:"+0.168", mdd:-40.3, cal:0.448, b:1.19, to:232, c20:17.67, sh20:0.675, m5y:"14.3%/-30.2%", cr:"-35.6 / -41.9 / -39.5 / -22.7 / -30.8%", mc5:"10.1/18.0% · 0.690 · -40.0/-56.3%", w5:"21.2/34.4/51.2%", mc20:"9.7/17.5% · 0.671 · -40.4/-57.0%", w20:"20.9/33.4/52.2%"},
    {n:"Blend 50% RK + 30% MM + 20% Lo", c5:17.16, sh5:0.684, dsh:"+0.172", mdd:-42.0, cal:0.409, b:1.11, to:186, c20:16.83, sh20:0.671, m5y:"12.9%/-31.6%", cr:"-33.6 / -44.0 / -38.2 / -22.5 / -33.0%", mc5:"9.7/17.2% · 0.683 · -38.6/-54.5%", w5:"1.7/24.1/82.7%", mc20:"9.3/16.8% · 0.666 · -39.0/-55.2%", w20:"2.6/27.7/83.5%"}
  ];
  function drawBlend(){
    const is20 = $("t5BlendCost").value === "20";
    let hb = `<tr><th>策略 / 混搭組合</th><th>CAGR (5/20bp)</th><th>Sharpe (5/20bp)</th><th>SB ΔSh</th><th>Hist MDD</th><th>Calmar</th><th>Avg β</th><th>TO%</th><th>近5Y (CAGR/MDD)</th><th>5 危機 MDD (87/00/08/20/22)</th><th>MC (${is20?20:5}bp: P5/50 · Sh · M50/95)</th><th>MC 勝率 vs S2b (C/S/M)</th></tr>`;
    blendData.forEach(x => {
      const cls = x.ctrl ? "ctrl" : (x.hi ? "style=\"background:#3fb95018\"" : "");
      const mddCls = x.mdd < -55 ? "neg" : (x.mdd > -40.5 ? "pos" : "");
      hb += `<tr ${cls.startsWith("style")?cls:`class="${cls}"`}><td><b>${x.n}</b></td><td>${x.c5.toFixed(2)}% / ${x.c20.toFixed(2)}%</td><td>${x.sh5.toFixed(3)} / ${x.sh20.toFixed(3)}</td><td class="pos">${x.dsh}</td><td class="${mddCls}">${x.mdd.toFixed(1)}%</td><td>${x.cal.toFixed(3)}</td><td>${x.b.toFixed(2)}×</td><td>${x.to}%</td><td>${x.m5y}</td><td class="mut">${x.cr}</td><td>${is20?x.mc20:x.mc5}</td><td>${is20?x.w20:x.w5}</td></tr>`;
    });
    $("tblT5Blend").innerHTML = hb;
  }
  $("t5BlendCost").onchange = drawBlend;
  drawBlend();
}

// Init Tab 0, Tab 2 tables, Tab 4 & Tab 5 immediately (Tab 1/2/3 charts build lazily on first visit)
renderTab0();
renderTab2Table();
initCrises();
renderTab4();
renderTab5();
</script>
</body>
</html>
"""


def _extract_data_from_html(html_path: str) -> dict:
    with open(html_path, encoding="utf-8") as f:
        text = f.read()
    marker = "const R = "
    idx = text.find(marker)
    if idx < 0:
        raise ValueError(f"Could not locate `{marker}` in {html_path}")
    start = idx + len(marker)
    end = text.find(";\nconst $ =", start)
    if end < 0:
        raise ValueError(f"Could not locate end of `const R` JSON in {html_path}")
    return json.loads(text[start:end])


def build_html(
    results_path: str,
    out_path: str,
    cross_market_path: str | None = None,
    mu_ab_path: str | None = None,
    from_existing_html: str | None = None,
) -> None:
    if from_existing_html:
        data = _extract_data_from_html(from_existing_html)
    elif os.path.exists(results_path):
        with open(results_path, encoding="utf-8") as f:
            data = json.load(f)
    elif os.path.exists(out_path):
        data = _extract_data_from_html(out_path)
    else:
        raise FileNotFoundError(f"Neither {results_path} nor existing {out_path} found.")

    cm_path = cross_market_path or os.path.join(REPORTS_DIR, "cross_market_results.json")
    if os.path.exists(cm_path):
        with open(cm_path, encoding="utf-8") as f:
            data["cross_market"] = json.load(f)
    mu_path = mu_ab_path or os.path.join(REPORTS_DIR, "mu_ab_results.json")
    if os.path.exists(mu_path):
        with open(mu_path, encoding="utf-8") as f:
            data["mu_ab"] = json.load(f)
    html = HTML_TMPL.replace("__DATA__", json.dumps(data, ensure_ascii=False, separators=(",", ":")))
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html)


def main() -> None:
    ap = argparse.ArgumentParser(description="Build unified 6-tab HTML report from phase12_results.json or existing HTML")
    ap.add_argument("--input", default=os.path.join(REPORTS_DIR, "phase12_results.json"))
    ap.add_argument("--cross-market", default=os.path.join(REPORTS_DIR, "cross_market_results.json"))
    ap.add_argument("--mu-ab", default=os.path.join(REPORTS_DIR, "mu_ab_results.json"))
    ap.add_argument("--from-existing-html", default=None, help="Extract embedded `const R` payload from an existing HTML report")
    ap.add_argument("--out", default=os.path.join(ROOT_DIR, "ndx_strategy_report.html"))
    args = ap.parse_args()
    build_html(args.input, args.out, args.cross_market, args.mu_ab, args.from_existing_html)
    print(f"[Done] Unified report written to {args.out}")


if __name__ == "__main__":
    main()
