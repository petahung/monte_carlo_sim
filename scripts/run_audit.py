import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

MAX_DIFF_CHARS = 30000
MAX_SPEC_CHARS = 40000
RETRYABLE_CODES = {429, 500, 502, 503, 504}
DEFAULT_FALLBACK_MODELS = ["gemini-helium", "gemini-3.8-flash", "gemini-3.5-flash-lite"]


def read_file(path: str, limit: int) -> str:
    p = Path(path)
    if not p.exists():
        return f"[MISSING: {path}]"
    text = p.read_text(encoding="utf-8", errors="replace")
    return text[:limit] + ("\n...[truncated]" if len(text) > limit else "")


def build_prompt() -> str:
    diff = read_file("pr_diff.patch", MAX_DIFF_CHARS)
    bench = read_file("STRATEGY_BENCHMARK_SPEC.md", MAX_SPEC_CHARS)
    arch = read_file("ARCHITECTURE_SPEC.md", MAX_SPEC_CHARS)
    lessons = read_file("reports/LESSONS_LEARNED.md", MAX_SPEC_CHARS)

    return f"""你是嚴格的量化研究與系統架構審查員。請根據以下三份核心規格與本次 PR diff 進行對抗式核察。

## 核心防呆檢查清單
1. **零前視偏誤**：第 t 日訊號/調倉是否只使用截至 t-1 收盤資料？有無跨區塊或未來資訊外洩？
2. **量化歸因完整性**：若 PR 宣稱某策略或估計器勝出，是否包含：
   - 同平均有效 Beta 對照（Same-Beta Matching）
   - 5–20 bps 單邊成本壓力測試
   - MC 配對勝率（不只給邊際分位數）
   - 正確區分 QLIKE（預測精度）與保守包絡線差異（如 Dual-HV）
3. **GAS / 安全紅線**：
   - `.gs` 檔案是否出現明文 Token / Webhook / `FOLDER_ID`（必須改用 `PropertiesService.getScriptProperties()`）
   - GAS 是否違規直連 Yahoo Finance（應單一讀取 GitHub `data/`）
   - `doGet()` 是否外洩總資產金額或持股股數
   - `syncPortfolioFromDrive_()` 是否具備去重（`FILE_ID` / 時間戳）與解析失敗防覆寫機制
4. **法遵與公開邊界**：公開端（GitHub Pages）是否混入個人持倉或付費/廣告牆訊號邏輯？

## 輸出格式（嚴格遵守，簡潔直接）
- **結論**：`PASS` 或 `FAIL`
- **關鍵問題**：列出檔案與行號、違反項目、風險說明（無則填「無」）
- **建議追加至 `reports/LESSONS_LEARNED.md` 的條目**（若本 PR 無新實驗或策略淘汰則填「無」）

---
## PR Diff
```diff
{diff}
```

## ARCHITECTURE_SPEC.md
{arch}

## STRATEGY_BENCHMARK_SPEC.md
{bench}

## reports/LESSONS_LEARNED.md
{lessons}
"""


def call_gemini(prompt: str) -> str:
    api_key = os.environ.get("GEMINI_API_KEY")
    primary_model = (os.environ.get("AUDIT_MODEL") or "").strip()
    if not primary_model:
        raise ValueError("請先設定 Repository Variable: AUDIT_MODEL")

    # 支援逗號分隔 AUDIT_FALLBACK_MODEL，並內建預設備援鏈（去重保序）
    raw_fb = os.environ.get("AUDIT_FALLBACK_MODEL", "")
    fb_list = [m.strip() for m in raw_fb.split(",") if m.strip()]
    models = []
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
                text = data["candidates"][0]["content"]["parts"][0]["text"]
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


def post_pr_comment(body: str) -> None:
    repo = os.environ["GITHUB_REPO"]
    pr_num = os.environ["PR_NUMBER"]
    token = os.environ["GITHUB_TOKEN"]
    url = f"https://api.github.com/repos/{repo}/issues/{pr_num}/comments"
    payload = {"body": f"### 🤖 自動 LLM 核察報告\n\n{body}"}
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        resp.read()


def is_audit_fail(report: str) -> bool:
    """Return True when the first line-anchored LLM audit verdict is FAIL."""
    match = re.search(
        r"^[ \t]*(?:[-*][ \t]+)?[*`_]*結論[*`_]*[ \t]*[:：][ \t*`_]*(PASS|FAIL)\b",
        report,
        re.IGNORECASE | re.MULTILINE,
    )
    return bool(match and match.group(1).upper() == "FAIL")


if __name__ == "__main__":
    report = call_gemini(build_prompt())
    post_pr_comment(report)
    print(report)
    if is_audit_fail(report):
        print("\nLLM audit verdict is FAIL. Exiting with status 1.", file=sys.stderr)
        sys.exit(1)

