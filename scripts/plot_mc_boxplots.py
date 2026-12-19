#!/usr/bin/env python3
"""
Render Stationary Block Bootstrap (MC) CAGR / MDD box-and-whisker plots per strategy.

Input : reports/mc_boot_cache.json  (written by scripts/benchmark_strategies.py)
Output: reports/mc_boxplots.html    (self-contained, pure SVG + vanilla JS, no CDN)

Box   = P25–P75 (IQR), center line = P50 (median), diamond = mean
Whisker = P5–P95 (default) or Tukey 1.5×IQR (toggle), dots = paths outside whiskers
Yellow ▼│ = actual historical path statistic; extra panels: MC 20Y terminal wealth (log)
and actual historical wealth multiple (log bars)

Usage:
    python3 scripts/plot_mc_boxplots.py [--cache reports/mc_boot_cache.json] [--out reports/mc_boxplots.html]
"""
import argparse
import json
import os
from typing import Any, Dict, List

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPORTS_DIR = os.path.join(ROOT, "reports")


def build_cache(specs: List[Any], boot_by_era: Dict[str, Dict[str, Dict[str, Any]]],
                era_labels: Dict[str, str], meta: Dict[str, Any],
                hist_by_era: Dict[str, Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
    eras = {}
    hist_by_era = hist_by_era or {}
    for era, boot in boot_by_era.items():
        if not boot:
            continue
        rows = []
        hmap = hist_by_era.get(era, {})
        for sp in specs:
            b = boot.get(sp.key)
            if b is None:
                continue
            row = {
                "key": sp.key, "code": sp.code, "name": sp.name, "vol": sp.vol_label,
                "cagr": [round(x, 2) for x in b["c_raw"]],
                "mdd": [round(x, 2) for x in b["m_raw"]],
                "sharpe": [round(x, 3) for x in b["s_raw"]],
            }
            h = hmap.get(sp.key)
            if h is not None:
                row["hist"] = {
                    "cagr": round(h["cagr"], 2), "mdd": round(h["mdd"], 2), "sharpe": round(h["sharpe"], 3),
                    "end_mul": round(h["end_mul"], 2), "years": round(h["years"], 2),
                    "start": h["start_date"], "end": h["end_date"],
                }
            rows.append(row)
        eras[era] = {"label": era_labels.get(era, era), "rows": rows}
    return {"meta": meta, "eras": eras}


def save_cache(cache: Dict[str, Any], path: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, separators=(",", ":"))


HTML_TMPL = r"""<!DOCTYPE html>
<html lang="zh-Hant"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>NDX 策略 MC 盒鬚圖 — CAGR / MDD / 資產倍數</title>
<style>
body{font-family:-apple-system,"Segoe UI","Noto Sans TC",sans-serif;background:#0f1419;color:#e6e6e6;margin:0;padding:16px}
h1{font-size:19px;margin:0 0 6px} .sub{color:#9aa4ad;font-size:12.5px;margin-bottom:12px;line-height:1.5}
.ctl{display:flex;gap:14px;flex-wrap:wrap;align-items:center;margin-bottom:10px;font-size:13px}
select{background:#1c242c;color:#e6e6e6;border:1px solid #33404c;border-radius:4px;padding:4px 8px}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:14px}
@media(max-width:1300px){.grid{grid-template-columns:1fr}}
.card{background:#151c23;border:1px solid #26313b;border-radius:8px;padding:10px;overflow-x:auto}
.card h2{font-size:14.5px;margin:2px 0 2px} .card .note{font-size:11.5px;color:#8b949e;margin-bottom:4px}
svg text{fill:#c9d1d9;font-size:11px}
.tip{position:fixed;pointer-events:none;background:#000e;border:1px solid #445;padding:6px 8px;border-radius:4px;font-size:12px;display:none;white-space:pre;font-family:ui-monospace,monospace;z-index:9}
.legend{font-size:12px;margin-bottom:8px;line-height:1.9} .legend span{display:inline-block;margin-right:12px} .legend i{display:inline-block;width:10px;height:10px;margin-right:4px;border-radius:2px;vertical-align:-1px}
.tw{overflow-x:auto} table{border-collapse:collapse;font-size:12px;margin-top:14px;width:100%;white-space:nowrap}
th,td{border-bottom:1px solid #26313b;padding:3px 6px;text-align:right} th:nth-child(-n+2),td:nth-child(-n+2){text-align:left}
th{color:#9aa4ad} td.h{color:#ffd33d}
</style></head><body>
<h1>NDX 動態槓桿策略 — Stationary Block Bootstrap 盒鬚圖 + 歷史路徑</h1>
<div class="sub" id="sub"></div>
<div class="ctl">
 <label>區間 <select id="era"></select></label>
 <label>排序 <select id="sort">
   <option value="orig">原始順序</option><option value="hmul">歷史資產倍數 ↓</option><option value="cagr50">MC CAGR 中位數 ↓</option>
   <option value="cagr5">MC CAGR P5 ↓</option><option value="mdd50">MC MDD 中位數 ↑(淺→深)</option>
   <option value="mdd95">MC MDD P95 ↑(尾部淺→深)</option><option value="sh50">MC Sharpe 中位數 ↓</option>
 </select></label>
 <label>鬚 <select id="wh"><option value="p">P5–P95</option><option value="t">Tukey 1.5×IQR</option><option value="m">Min–Max</option></select></label>
 <label><input type="checkbox" id="out"> 鬚外路徑點</label>
 <label><input type="checkbox" id="sharpe"> 加畫 Sharpe</label>
</div>
<div class="legend" id="legend"></div>
<div class="grid" id="grid"></div>
<div class="tw"><table id="tbl"></table></div>
<div class="tip" id="tip"></div>
<script>
const DATA = __DATA__;
const HC = "#ffd33d";
const FAM = [["S0","#8b949e","S0 Buy&Hold"],["S1","#a371f7","S1 靜態"],["S2a","#f0883e","S2a RK Dual-HV"],["S2b","#ff7b72","S2b RK KF"],
 ["S3a","#3fb950","S3a Lo Dual"],["S3b","#56d364","S3b Lo KF"],["S4","#58a6ff","S4 Rate-Lo"],["S5","#d29922","S5 TSMOM"],["S6","#db61a2","S6 高階矩"]];
function famColor(code){let best=null;for(const f of FAM){if(code.startsWith(f[0])&&(!best||f[0].length>best[0].length))best=f;}return best?best[1]:"#c9d1d9";}
function q(s,p){const i=(s.length-1)*p,lo=Math.floor(i),hi=Math.ceil(i);return s[lo]+(s[hi]-s[lo])*(i-lo);}
function stats(a){const s=[...a].sort((x,y)=>x-y);const st={p5:q(s,.05),p25:q(s,.25),p50:q(s,.5),p75:q(s,.75),p95:q(s,.95),min:s[0],max:s[s.length-1],mean:a.reduce((x,y)=>x+y,0)/a.length,sorted:s};
 const iqr=st.p75-st.p25;st.tlo=s.find(v=>v>=st.p25-1.5*iqr);st.thi=[...s].reverse().find(v=>v<=st.p75+1.5*iqr);return st;}
function pctRank(sorted,v){let lo=0,hi=sorted.length;while(lo<hi){const m=(lo+hi)>>1;if(sorted[m]<v)lo=m+1;else hi=m;}return lo/sorted.length*100;}
function fmtMul(v){return v>=100?v.toFixed(0)+"×":v>=10?v.toFixed(1)+"×":v.toFixed(2)+"×";}
const $=id=>document.getElementById(id);
const m=DATA.meta, Y=m.mc_years;
for(const k in DATA.eras){const o=document.createElement("option");o.value=k;o.textContent=DATA.eras[k].label;$("era").appendChild(o);}
$("legend").innerHTML=FAM.map(f=>`<span><i style="background:${f[1]}"></i>${f[2]}</span>`).join("")+
 `<br><span>▭ 盒 = MC P25–P75</span><span>│ 白線 = MC 中位數</span><span>◆ = MC 平均</span><span><b style="color:${HC}">▼│ 黃色 = 歷史實際路徑</b>（右側數字為歷史值）</span>`;
const tip=$("tip");
function ticksLin(mn,mx){const step=Math.pow(10,Math.floor(Math.log10((mx-mn)/5)));const s2=[1,2,5,10].map(x=>x*step).find(x=>(mx-mn)/x<=8);const t=[];for(let v=Math.ceil(mn/s2)*s2;v<=mx;v+=s2)t.push(+v.toFixed(6));return t;}
function ticksLog(mn,mx){const t=[];for(let e=Math.floor(Math.log10(mn));e<=Math.ceil(Math.log10(mx));e++)for(const k of [1,2,5]){const v=k*Math.pow(10,e);if(v>=mn&&v<=mx)t.push(v);}return t;}

function render(){
 const eraKey=$("era").value, era=DATA.eras[eraKey];
 const rows=era.rows.map(r=>{const mul=r.cagr.map(c=>Math.pow(1+c/100,Y));return {...r,S:{cagr:stats(r.cagr),mdd:stats(r.mdd),sharpe:stats(r.sharpe),mul:stats(mul)}};});
 const h0=rows.find(r=>r.hist)?.hist;
 $("sub").innerHTML=`MC：${m.sims.toLocaleString()} 條聯合列 Stationary Block Bootstrap 路徑 · 每條 ${Y} 年 · 平均區塊長 L=${m.block_len} 日 · 抽樣池：${era.label}<br>`+
  (h0?`<span style="color:${HC}">歷史實際路徑：${h0.start} ~ ${h0.end}（${h0.years.toFixed(1)} 年，初始 = 1.0×）</span>`:"");
 const so=$("sort").value;const key={hmul:r=>-(r.hist?.end_mul??0),cagr50:r=>-r.S.cagr.p50,cagr5:r=>-r.S.cagr.p5,mdd50:r=>r.S.mdd.p50,mdd95:r=>r.S.mdd.p95,sh50:r=>-r.S.sharpe.p50}[so];
 if(key)rows.sort((a,b)=>key(a)-key(b));
 const metrics=[
  {k:"cagr",title:"CAGR (%) — 越右越好",note:`MC ${Y} 年路徑 CAGR 分佈；黃線 = 歷史全路徑 CAGR`,unit:"%",hv:r=>r.hist?.cagr,f:v=>v.toFixed(1)+"%"},
  {k:"mdd",title:"最大回撤 MDD (%) — 越左越好",note:`MC ${Y} 年路徑 MDD 分佈；黃線 = 歷史全路徑 MDD`,unit:"%",hv:r=>r.hist?.mdd,f:v=>v.toFixed(1)+"%"},
  {k:"mul",title:`MC ${Y} 年終值資產倍數（對數軸）— 越右越好`,note:`(1+CAGR)^${Y}；黃線 = 歷史 CAGR 折算 ${Y} 年的倍數`,unit:"×",log:true,hv:r=>r.hist?Math.pow(1+r.hist.cagr/100,Y):undefined,f:fmtMul},
  {k:"hbar",title:"歷史路徑實際資產倍數（對數軸）",note:h0?`${h0.start} ~ ${h0.end}，初始 1.0× 的最終淨值`:"",bar:true},
 ];
 if($("sharpe").checked)metrics.splice(2,0,{k:"sharpe",title:"Sharpe Ratio — 越右越好",note:"黃線 = 歷史全路徑 Sharpe",unit:"",hv:r=>r.hist?.sharpe,f:v=>v.toFixed(2)});
 $("grid").innerHTML="";
 for(const M of metrics){
  const card=document.createElement("div");card.className="card";card.innerHTML=`<h2>${M.title}</h2><div class="note">${M.note}</div>`;$("grid").appendChild(card);
  const W=Math.max(560,(card.clientWidth||700)-20),lab=290,rpad=66,rh=22,top=24,H=top+rows.length*rh+10;const wm=$("wh").value;
  let mn=Infinity,mx=-Infinity;
  const lohi=r=>{const s=r.S[M.k];return wm==="p"?[s.p5,s.p95]:wm==="t"?[s.tlo,s.thi]:[s.min,s.max];};
  if(M.bar){for(const r of rows){if(r.hist){mx=Math.max(mx,r.hist.end_mul);mn=Math.min(mn,r.hist.end_mul);}}mn=Math.max(0.5,Math.min(1,mn));mx*=1.15;}
  else{for(const r of rows){const s=r.S[M.k];const [a,b]=$("out").checked?[s.min,s.max]:lohi(r);mn=Math.min(mn,a);mx=Math.max(mx,b);const hv=M.hv(r);if(hv!==undefined){mn=Math.min(mn,hv);mx=Math.max(mx,hv);}}
   if(M.log){mn=Math.max(mn,0.05);mn/=1.08;mx*=1.08;}else{const pad=(mx-mn)*.04;mn-=pad;mx+=pad;}}
  const LOG=M.log||M.bar;const x0=lab,x1=W-rpad;
  const X=v=>LOG?x0+(Math.log(v)-Math.log(mn))/(Math.log(mx)-Math.log(mn))*(x1-x0):x0+(v-mn)/(mx-mn)*(x1-x0);
  let g=`<svg width="${W}" height="${H}">`;
  for(const t of (LOG?ticksLog(mn,mx):ticksLin(mn,mx))){g+=`<line x1="${X(t)}" x2="${X(t)}" y1="${top-4}" y2="${H-8}" stroke="#26313b"/><text x="${X(t)}" y="${top-8}" text-anchor="middle">${LOG?fmtMul(t):(+t.toFixed(3))+M.unit}</text>`;}
  g+=`<text x="${W-4}" y="${top-8}" text-anchor="end" fill="${HC}" style="fill:${HC}">${M.bar?"倍數":"歷史"}</text>`;
  const bh=rows.find(r=>r.key==="s0_bh");
  if(bh&&!M.bar)g+=`<line x1="${X(bh.S[M.k].p50)}" x2="${X(bh.S[M.k].p50)}" y1="${top}" y2="${H-8}" stroke="#8b949e" stroke-dasharray="4 3"/>`;
  if(bh&&M.bar&&bh.hist)g+=`<line x1="${X(bh.hist.end_mul)}" x2="${X(bh.hist.end_mul)}" y1="${top}" y2="${H-8}" stroke="#8b949e" stroke-dasharray="4 3"/>`;
  rows.forEach((r,i)=>{const y=top+i*rh+rh/2,c=famColor(r.code);
   g+=`<g data-i="${i}" class="row"><rect x="0" y="${y-rh/2}" width="${W}" height="${rh}" fill="${i%2?'#ffffff06':'#00000000'}"/>`;
   g+=`<text x="4" y="${y+4}"><tspan fill="${c}" style="fill:${c}" font-weight="600">${r.code}</tspan> ${(r.name+" ["+r.vol+"]").slice(0,42)}</text>`;
   if(M.bar){if(r.hist){const v=r.hist.end_mul;g+=`<rect x="${X(mn)}" y="${y-7}" width="${Math.max(1,X(v)-X(mn))}" height="14" fill="${c}" fill-opacity=".55" stroke="${c}"/>`;
     g+=`<text x="${W-4}" y="${y+4}" text-anchor="end" style="fill:${HC}" font-weight="600">${fmtMul(v)}</text>`;}
     g+=`</g>`;return;}
   const s=r.S[M.k];const [wl,wh]=lohi(r);
   if($("out").checked){for(const v of s.sorted){if(v<wl||v>wh)g+=`<circle cx="${X(v)}" cy="${y}" r="1.4" fill="${c}" opacity=".35"/>`;}}
   g+=`<line x1="${X(wl)}" x2="${X(wh)}" y1="${y}" y2="${y}" stroke="${c}"/><line x1="${X(wl)}" x2="${X(wl)}" y1="${y-5}" y2="${y+5}" stroke="${c}"/><line x1="${X(wh)}" x2="${X(wh)}" y1="${y-5}" y2="${y+5}" stroke="${c}"/>`;
   g+=`<rect x="${X(s.p25)}" y="${y-7}" width="${Math.max(1,X(s.p75)-X(s.p25))}" height="14" fill="${c}" fill-opacity=".30" stroke="${c}"/>`;
   g+=`<line x1="${X(s.p50)}" x2="${X(s.p50)}" y1="${y-7}" y2="${y+7}" stroke="#fff" stroke-width="2"/>`;
   const mxp=X(s.mean);g+=`<path d="M${mxp} ${y-4}L${mxp+4} ${y}L${mxp} ${y+4}L${mxp-4} ${y}Z" fill="#fff" opacity=".75"/>`;
   const hv=M.hv(r);if(hv!==undefined){const hx=X(hv);
     g+=`<line x1="${hx}" x2="${hx}" y1="${y-9}" y2="${y+9}" stroke="${HC}" stroke-width="2.5"/><path d="M${hx-4} ${y-11}L${hx+4} ${y-11}L${hx} ${y-6}Z" fill="${HC}"/>`;
     g+=`<text x="${W-4}" y="${y+4}" text-anchor="end" style="fill:${HC}" font-weight="600">${M.f(hv)}</text>`;}
   g+=`</g>`;});
  g+="</svg>";card.insertAdjacentHTML("beforeend",g);
  card.querySelectorAll(".row").forEach(el=>{el.addEventListener("mousemove",e=>{const r=rows[+el.dataset.i];let txt=`${r.code} ${r.name} [${r.vol}]\n`;
   if(M.bar){txt+=r.hist?`歷史資產倍數 ${fmtMul(r.hist.end_mul)}\n歷史 CAGR ${r.hist.cagr.toFixed(2)}%  MDD ${r.hist.mdd.toFixed(1)}%`:"無歷史資料";}
   else{const s=r.S[M.k],f=M.f;txt+=`MC P5  ${f(s.p5)}\nMC P25 ${f(s.p25)}\nMC P50 ${f(s.p50)}\nMC P75 ${f(s.p75)}\nMC P95 ${f(s.p95)}\nMC 平均 ${f(s.mean)}\nMC Min/Max ${f(s.min)} / ${f(s.max)}`;
    const hv=M.hv(r);if(hv!==undefined)txt+=`\n歷史 ${f(hv)}  (位於 MC 第 ${pctRank(s.sorted,hv).toFixed(0)} 百分位)`;}
   tip.style.display="block";tip.style.left=Math.min(e.clientX+14,innerWidth-320)+"px";tip.style.top=(e.clientY+10)+"px";tip.textContent=txt;});
   el.addEventListener("mouseleave",()=>tip.style.display="none");});
 }
 let t=`<tr><th>Code</th><th>策略 [波動率核心]</th><th>歷史倍數</th><th>歷史CAGR</th><th>歷史MDD</th><th>歷史Sharpe</th><th>MC CAGR P5</th><th>P50</th><th>P95</th><th>歷史CAGR於MC百分位</th><th>MC MDD P5</th><th>P50</th><th>P95</th><th>歷史MDD於MC百分位</th><th>MC ${Y}Y倍數 P50</th><th>MC Sharpe P50</th></tr>`;
 for(const r of rows){const a=r.S.cagr,b=r.S.mdd,h=r.hist;const hc=v=>`<td class="h">${v}</td>`;
  t+=`<tr><td style="color:${famColor(r.code)}">${r.code}</td><td>${r.name} [${r.vol}]</td>`+
   (h?hc(fmtMul(h.end_mul))+hc(h.cagr.toFixed(2)+"%")+hc(h.mdd.toFixed(1)+"%")+hc(h.sharpe.toFixed(3)):"<td>—</td><td>—</td><td>—</td><td>—</td>")+
   [a.p5,a.p50,a.p95].map(v=>`<td>${v.toFixed(1)}%</td>`).join("")+(h?hc(pctRank(a.sorted,h.cagr).toFixed(0)):"<td>—</td>")+
   [b.p5,b.p50,b.p95].map(v=>`<td>${v.toFixed(1)}%</td>`).join("")+(h?hc(pctRank(b.sorted,h.mdd).toFixed(0)):"<td>—</td>")+
   `<td>${fmtMul(r.S.mul.p50)}</td><td>${r.S.sharpe.p50.toFixed(3)}</td></tr>`;}
 $("tbl").innerHTML=t;
}
["era","sort","wh","out","sharpe"].forEach(id=>$(id).addEventListener("change",render));
let rt;window.addEventListener("resize",()=>{clearTimeout(rt);rt=setTimeout(render,150);});render();
</script></body></html>
"""


def write_boxplot_html(cache: Dict[str, Any], out_path: str) -> None:
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    html = HTML_TMPL.replace("__DATA__", json.dumps(cache, ensure_ascii=False, separators=(",", ":")))
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", default=os.path.join(REPORTS_DIR, "mc_boot_cache.json"))
    ap.add_argument("--out", default=os.path.join(REPORTS_DIR, "mc_boxplots.html"))
    a = ap.parse_args()
    with open(a.cache, encoding="utf-8") as f:
        cache = json.load(f)
    write_boxplot_html(cache, a.out)
    print(f"[Done] {a.out}")


if __name__ == "__main__":
    main()
