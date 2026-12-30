#!/usr/bin/env python3
"""
Two-layer PR Audit Runner for petahung/monte_carlo_sim:
  Layer 1: Deterministic hard checks (SSOT presence, ex-post scalar ban,
           R_10 / KF_R_10 constant parity, security/log leak & GAS data-source guard).
  Layer 2: Structured LLM semantic review via Gemini REST API with
           multi-model fallback chain and exponential-backoff + jitter retries.
"""

from __future__ import annotations

import json
import os
import random
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

SSOT_FILES = [
    "STRATEGY_BENCHMARK_SPEC.md",
    "ARCHITECTURE_SPEC.md",
    "reports/LESSONS_LEARNED.md",
]

LIVE_FILES = [
    "index.html",
    "gas/BetaMonitor.gs",
]

MAX_DIFF_CHARS = 40_000
MAX_SPEC_CHARS = 60_000
RETRYABLE_CODES = {429, 500, 502, 503, 504}
DEFAULT_FALLBACK_MODELS = ["gemini-helium", "gemini-3.8-flash", "gemini-3.5-flash-lite"]

# Exact theoretical R_10 = 0.25 * psi_1(4.5)
EXACT_R10 = 0.06218128
R10_TOL = 1e-6

DIFF_EXCLUDES = [
    ":!data/*.csv",
    ":!data/*.json",
    ":!ndx_strategy_report.html",
    ":!reports/archive/*.html",
]


def run_git(args: list[str]) -> str:
    result = subprocess.run(
        ["git", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    return result.stdout


def get_pr_diff() -> str:
    patch_file = Path("pr_diff.patch")
    if patch_file.is_file():
        return patch_file.read_text(encoding="utf-8", errors="replace")

    base_ref = os.getenv("GITHUB_BASE_REF", "main")
    diff = run_git(["diff", f"origin/{base_ref}...HEAD", "--", ".", *DIFF_EXCLUDES])
    if not diff.strip():
        diff = run_git(["diff", "HEAD~1...HEAD", "--", ".", *DIFF_EXCLUDES])
    return diff


def extract_added_lines_by_file(diff: str) -> dict[str, list[tuple[int, str]]]:
    """Return {filepath: [(approx_new_lineno, line_text), ...]} for '+' lines."""
    added: dict[str, list[tuple[int, str]]] = {}
    current_file: str | None = None
    lineno = 0

    for raw in diff.splitlines():
        if raw.startswith("+++ b/"):
            current_file = raw[6:].strip()
            added.setdefault(current_file, [])
        elif raw.startswith("+++ "):
            current_file = None
        elif raw.startswith("@@ "):
            match = re.search(r"\+(\d+)", raw)
            if match:
                lineno = int(match.group(1))
        elif current_file and raw.startswith("+") and not raw.startswith("+++"):
            added[current_file].append((lineno, raw[1:]))
            lineno += 1
        elif not raw.startswith("-"):
            lineno += 1

    return added


def run_deterministic_checks(diff: str) -> tuple[list[str], list[str]]:
    """Return (blockers, warnings)."""
    blockers: list[str] = []
    warnings: list[str] = []

    # 1. SSOT existence & non-empty check
    for rel_path in SSOT_FILES:
        p = Path(rel_path)
        if not p.is_file() or not p.read_text(encoding="utf-8", errors="replace").strip():
            blockers.append(f"[SSOT_MISSING] Required spec file missing or empty: `{rel_path}`")

    added_by_file = extract_added_lines_by_file(diff)

    # 2. Ex-post scalar ban in live production files (index.html, gas/BetaMonitor.gs)
    scalar_pat = re.compile(r"\b1\.113\b")
    csv_row_pat = re.compile(r"^\d{4}-\d{2}-\d{2},")
    allow_comment_pat = re.compile(
        r"(removed|banned|diagnostic|evaluation-only|移除|禁止|同Beta)",
        re.I,
    )
    for live_path in LIVE_FILES:
        for lineno, text in added_by_file.get(live_path, []):
            stripped = text.strip()
            if csv_row_pat.match(stripped):
                continue
            if scalar_pat.search(text):
                if (stripped.startswith("//") or stripped.startswith("*")) and allow_comment_pat.search(text):
                    continue
                if allow_comment_pat.search(text) and "//" in text and text.index("//") < text.index("1.113"):
                    continue
                blockers.append(
                    f"[EX_POST_SCALAR] Found `1.113` in live file `{live_path}:{lineno}`: `{stripped[:120]}`"
                )

    # 3. R_10 / KF_R_10 constant parity check across live files
    r10_pat = re.compile(r"\b(?:KF_)?R_10\b\s*[:=]\s*([0-9]*\.?[0-9]+)")
    for live_path in LIVE_FILES:
        p = Path(live_path)
        if not p.is_file():
            continue
        content = p.read_text(encoding="utf-8", errors="replace")
        for m in r10_pat.finditer(content):
            val = float(m.group(1))
            if abs(val - EXACT_R10) > R10_TOL:
                lineno = content[: m.start()].count("\n") + 1
                warnings.append(
                    f"[R10_PARITY] `{live_path}:{lineno}` has `{m.group(0).strip()}` (exact expected: `{EXACT_R10}`)."
                )

    # 4. Security, GAS Script Properties logging & GAS direct Yahoo Finance guard
    secret_pat = re.compile(
        r"(AIza[0-9A-Za-z\-_]{35}|ghp_[0-9A-Za-z]{36}|xox[baprs]-[0-9A-Za-z\-]{10,}|"
        r"(?:BOT_TOKEN|LineAccessToken|WIDGET_TOKEN|WidgetToken|STOCKERX_FOLDER_ID|StockerXFolderID|FOLDER_ID)\s*[:=]\s*['\"][^'\"]{12,}['\"]|"
        r"WEBHOOK_URL\s*[:=]\s*['\"]https?://[^'\"]{12,}['\"])",
        re.I,
    )
    prop_log_pat = re.compile(
        r"(Logger\.log|console\.(log|info|warn|error))\s*\(.*(getProperty|getProperties|getScriptProperties)",
        re.I,
    )
    yahoo_pat = re.compile(r"query[12]\.finance\.yahoo\.com", re.I)

    for filepath, lines in added_by_file.items():
        is_gas = filepath.startswith("gas/") or filepath.endswith(".gs")
        for lineno, text in lines:
            if secret_pat.search(text):
                blockers.append(
                    f"[SECURITY_SECRET] Possible hardcoded secret in `{filepath}:{lineno}`."
                )
            if is_gas and prop_log_pat.search(text):
                blockers.append(
                    f"[SECURITY_LOG_LEAK] Potential Script Properties logging in `{filepath}:{lineno}`."
                )
            if is_gas and yahoo_pat.search(text):
                blockers.append(
                    f"[GAS_DATA_SOURCE] Direct Yahoo Finance fetch in GAS `{filepath}:{lineno}` (must read GitHub `data/` only)."
                )

    return blockers, warnings


def read_spec_truncated(path: str, limit: int = MAX_SPEC_CHARS) -> str:
    p = Path(path)
    if not p.is_file():
        return f"[MISSING: {path}]"
    text = p.read_text(encoding="utf-8", errors="replace")
    if len(text) > limit:
        return text[:limit] + f"\n\n...[TRUNCATED {len(text) - limit} chars]"
    return text


def build_prompt(diff: str, blockers: list[str], warnings: list[str]) -> str:
    bench = read_spec_truncated("STRATEGY_BENCHMARK_SPEC.md")
    arch = read_spec_truncated("ARCHITECTURE_SPEC.md")
    lessons = read_spec_truncated("reports/LESSONS_LEARNED.md")
    diff_trimmed = diff[:MAX_DIFF_CHARS]
    if len(diff) > MAX_DIFF_CHARS:
        diff_trimmed += f"\n\n...[TRUNCATED {len(diff) - MAX_DIFF_CHARS} chars]"

    det_summary = (
        f"Deterministic Blockers: {len(blockers)}\n"
        + ("\n".join(f"- {b}" for b in blockers) if blockers else "- None")
        + f"\nDeterministic Warnings: {len(warnings)}\n"
        + ("\n".join(f"- {w}" for w in warnings) if warnings else "- None")
    )

    return f"""你是 `petahung/monte_carlo_sim` 的嚴格量化研究與系統架構審查員。請以**繁體中文**根據以下三份 SSOT 核心規格、Layer 1 靜態檢查摘要與本次 PR diff 進行對抗式核察。

## 核心防呆檢查清單（請逐項標記 `PASS` / `WARN` / `BLOCK` / `N/A`）
1. **[CAUSALITY] 零前視偏誤**：第 `t` 日訊號、波動率、`^IRX`、`^VXN` 與調倉是否嚴格只使用截至 `t-1` 收盤資料？蒙地卡羅路徑是否避免跨區塊邊界洩漏？
2. **[NO_EX_POST] 禁止事後常數入正式端**：是否將全樣本校準常數（如 `×1.113`）或事後調整權重寫入 `index.html` 或 `gas/BetaMonitor.gs`？
3. **[COST_AND_ATTRIBUTION] 量化歸因完整性**：若 PR 宣稱某策略或估計器勝出或比較策略，是否包含：
   - 同平均有效 Beta 對照（Same-Beta Matching）
   - `5–20 bps` 單邊交易成本壓力測試（及適用時的台灣稅費／延遲執行揭露）
   - MC 配對勝率（不只給邊際分位數）
   - 正確區分 QLIKE（預測精度）與保守包絡線差異（如 `Dual-HV`）
4. **[SSOT_SYNC] SSOT 文件同步**：若本次 PR 修改策略狀態、參數、實驗結論或維運資安規範，是否同步更新對應 SSOT 文件且無跨章節矛盾？
5. **[FRONT_END_DISCLOSURE] 前端模擬揭露**：若修改 `index.html` 模擬輸出或圖表，是否影響隨機種子可重現性、水下期右設限計算或箱形圖離群點揭露？
6. **[GAS_SECURITY] GAS 與架構安全紅線**：
   - `.gs` 檔案是否出現明文 Token / Webhook / `FOLDER_ID`（必須改用 `PropertiesService.getScriptProperties()`）
   - 是否以 `Logger.log` / `console.log` 印出 `Script Properties` 明文值
   - GAS 是否違規直連 Yahoo Finance（應單一讀取 GitHub `data/`）
   - `doGet()` 是否外洩總資產金額或持股股數
   - `syncPortfolioFromDrive_()` 是否具備 `FILE_ID` 去重與解析失敗防覆寫機制
7. **[COMPLIANCE_BOUNDARY] 法遵與公開邊界**：公開端（GitHub Pages）是否混入個人持倉或付費／廣告牆訊號邏輯，破壞 GitHub(公開) / GAS(私有) 邊界？
8. **[OPSEC_PRIVACY] 個人財務資料去識別化與禁重印紅線**：程式碼、測試檔（`tests/`）、範例或文件中是否出現疑似真實的個人姓名／帳戶名、持倉標的代號、精確股數、金額或現金零頭差？
   - **豁免（避免誤報）**：公開模擬器的通用整數預設值（如 `1000000`、`100000`、`10000`、`1000` 等整百／整千／整萬佔位本金）、公開市場基準指數／ETF 討論（如回測設定中的 `NDX`、`QLD`、`TQQQ`、`SPY`）、以及明顯匿名合成佔位符（如 `Acct1`、`Acct2`、`Acct3`、`ETF2X`、`BOND1`、`U_TEST`），**不屬違規，不得誤判為 `FAIL`**。
   - **攔截條件**：僅針對疑似真實的精確／非整數持倉數值（如具體零頭股數、金額、現金零頭差）、真實個人姓名／家庭稱謂、Email、LINE User ID、試算表／資料夾 ID 等判定違規。
   - **只要發現疑似真實私人財務資料，結論一律必須判為 `FAIL`（列入 Blockers）**，不得僅列為 Suggestion。
   - **嚴禁在公開核察報告中重印或引用任何疑似真實的原始代號、股數、金額、Email 或 User ID**；舉證時**僅可標註檔案路徑與行號**（例如「`tests/foo.test.js:120–135` 疑似含真實持倉數值，已略去原值」）。

## 輸出格式（嚴格遵守，簡潔直接，第一行必須為結論）
- **結論**：`PASS` 或 `FAIL`

| 檢查項 | 狀態 | 證據（引用檔案與行號） |
| :--- | :---: | :--- |
| `[CAUSALITY]` | ... | ... |
| `[NO_EX_POST]` | ... | ... |
| `[COST_AND_ATTRIBUTION]` | ... | ... |
| `[SSOT_SYNC]` | ... | ... |
| `[FRONT_END_DISCLOSURE]` | ... | ... |
| `[GAS_SECURITY]` | ... | ... |
| `[COMPLIANCE_BOUNDARY]` | ... | ... |
| `[OPSEC_PRIVACY]` | ... | ... |

### 關鍵問題（Blockers）
- 列出檔案與行號、違反項目、風險說明（若涉 `[OPSEC_PRIVACY]` 嚴禁重印原值；無則填「無」）

### 建議（Suggestions）
- 簡短具體的改善建議（無則填「無」）

### 建議追加至 `reports/LESSONS_LEARNED.md` 的條目
- 若本 PR 無新實驗或策略淘汰則填「無」

---
## LAYER 1 DETERMINISTIC CHECK SUMMARY
{det_summary}

## PR Diff
```diff
{diff_trimmed}
```

## ARCHITECTURE_SPEC.md
{arch}

## STRATEGY_BENCHMARK_SPEC.md
{bench}

## reports/LESSONS_LEARNED.md
{lessons}
"""


def call_gemini(prompt: str) -> str:
    api_key = (os.environ.get("GEMINI_API_KEY") or "").strip()
    if not api_key:
        raise ValueError("Missing GEMINI_API_KEY environment variable.")

    primary_model = (os.environ.get("AUDIT_MODEL") or os.environ.get("GEMINI_MODEL") or "").strip()
    if not primary_model:
        raise ValueError("請先設定 Repository Variable: AUDIT_MODEL")

    # 支援逗號分隔 AUDIT_FALLBACK_MODEL，並內建預設備援鏈（去重保序）
    raw_fb = os.environ.get("AUDIT_FALLBACK_MODEL", "")
    fb_list = [m.strip() for m in raw_fb.split(",") if m.strip()]
    models: list[str] = []
    for m in [primary_model] + fb_list + DEFAULT_FALLBACK_MODELS:
        if m and m not in models:
            models.append(m)

    payload = json.dumps({
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.1},
    }).encode("utf-8")

    last_error = None
    any_transient = False
    fallback_reason = "暫時過載"
    for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        req = urllib.request.Request(
            url,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": api_key,
            },
            method="POST",
        )

        max_retries = 4
        for attempt in range(max_retries):
            try:
                with urllib.request.urlopen(req, timeout=180) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                candidates = data.get("candidates") or []
                if not candidates:
                    raise RuntimeError(f"Empty Gemini response: {str(data)[:300]}")
                parts = candidates[0].get("content", {}).get("parts", [])
                text = "".join(p.get("text", "") for p in parts).strip()
                if not text:
                    raise RuntimeError(f"Empty text in Gemini response: {str(data)[:300]}")
                if model != primary_model:
                    text = f"> ℹ️ 主模型 `{primary_model}` {fallback_reason}，已自動切換備援模型 `{model}` 完成核察。\n\n{text}"
                return text
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", errors="ignore")
                last_error = f"[{model}] HTTP {e.code}: {body[:200]}"
                if e.code in RETRYABLE_CODES:
                    any_transient = True
                    if attempt < max_retries - 1:
                        wait = 5 * (2 ** attempt) + random.uniform(0, 2)  # ~5s -> 10s -> 20s
                        print(f"[{model}] HTTP {e.code}, retrying in {wait:.1f}s... ({body[:150]})")
                        time.sleep(wait)
                        continue
                    print(f"[{model}] HTTP {e.code} exhausted retries; trying next fallback model.")
                    break
                if e.code == 404:
                    if model == primary_model:
                        fallback_reason = "不存在或已下架（HTTP 404）"
                    print(f"[{model}] HTTP 404 (model not found/deprecated); trying next fallback model. Body:\n{body[:200]}")
                    break
                print(f"[{model}] Non-retryable HTTP {e.code}. Body:\n{body}")
                raise
            except TimeoutError as e:
                any_transient = True
                last_error = f"[{model}] TimeoutError: {e}"
                if model == primary_model:
                    fallback_reason = "回應逾時（Timeout）"
                if attempt < 1:
                    wait = 5 + random.uniform(0, 2)
                    print(f"[{model}] Read timeout ({e}), retrying once in {wait:.1f}s...")
                    time.sleep(wait)
                    continue
                print(f"[{model}] Timed out twice; trying next fallback model.")
                break
            except urllib.error.URLError as e:
                any_transient = True
                last_error = f"[{model}] Network error: {e.reason}"
                if attempt < max_retries - 1:
                    wait = 5 * (2 ** attempt) + random.uniform(0, 2)
                    print(f"[{model}] Network error ({e.reason}), retrying in {wait:.1f}s...")
                    time.sleep(wait)
                    continue
                break

    if any_transient and os.environ.get("AUDIT_STRICT_ON_503", "").lower() != "true":
        return (
            f"⚠️ **Gemini API 暫時過載（已嘗試模型：`{', '.join(models)}`）**\n\n"
            f"本次自動 LLM 核察因外部服務暫時不可用而略過（非程式碼錯誤）。請稍後於 Actions 重跑此檢查。\n\n"
            f"最後錯誤：`{last_error}`"
        )
    raise RuntimeError(f"All Gemini models failed. Last error: {last_error}")


def is_audit_fail(report: str) -> bool:
    """Return True when the first line-anchored LLM audit verdict is FAIL."""
    match = re.search(
        r"^[ \t]*(?:[-*][ \t]+)?[*`_]*結論[*`_]*[ \t]*[:：][ \t*`_]*(PASS|FAIL)\b",
        report,
        re.IGNORECASE | re.MULTILINE,
    )
    return bool(match and match.group(1).upper() == "FAIL")


def main() -> int:
    diff = get_pr_diff()
    if not diff.strip():
        print("No diff detected; skipping audit.")
        return 0

    blockers, warnings = run_deterministic_checks(diff)

    report_lines = ["### 🤖 自動 LLM 核察報告", ""]
    report_lines.append("#### Layer 1: Deterministic Checks")
    if blockers:
        report_lines.append("**Blockers:**")
        report_lines.extend(f"- {b}" for b in blockers)
    else:
        report_lines.append("- Blockers: None")

    if warnings:
        report_lines.append("\n**Warnings:**")
        report_lines.extend(f"- {w}" for w in warnings)
    else:
        report_lines.append("- Warnings: None")

    llm_failed = False
    skip_llm = os.getenv("SKIP_LLM_AUDIT", "false").lower() == "true"

    if skip_llm:
        report_lines.append("\n#### Layer 2: LLM Semantic Review\n- Skipped (`SKIP_LLM_AUDIT=true`).")
    elif not os.getenv("GEMINI_API_KEY", "").strip():
        report_lines.append("\n#### Layer 2: LLM Semantic Review\n- Skipped (`GEMINI_API_KEY` not configured).")
    else:
        prompt = build_prompt(diff, blockers, warnings)
        try:
            llm_text = call_gemini(prompt)
            report_lines.append("\n#### Layer 2: LLM Semantic Review\n")
            report_lines.append(llm_text)
            llm_failed = is_audit_fail(llm_text)
        except Exception as e:
            report_lines.append(f"\n#### Layer 2: LLM Semantic Review\n- Error calling Gemini API: `{e}`")
            llm_failed = True

    report = "\n".join(report_lines) + "\n"
    Path("audit_report.md").write_text(report, encoding="utf-8")
    print(report)

    if blockers or llm_failed:
        print("\n[run_audit] Audit FAILED (Layer 1 blockers or Layer 2 FAIL).", file=sys.stderr)
        return 1

    print("\n[run_audit] Audit PASSED.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
