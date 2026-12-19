import json
import os
import urllib.request
from pathlib import Path

MAX_DIFF_CHARS = 30000
MAX_SPEC_CHARS = 12000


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
    api_key = os.environ["GEMINI_API_KEY"]
    model = os.environ.get("AUDIT_MODEL", "").strip()
    if not model:
        raise ValueError("請先設定 Repository Variable: AUDIT_MODEL")

    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model}:generateContent?key={api_key}"
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.1},
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="ignore")
        print(f"HTTP {e.code} Error body:\n{body}")
        raise
    return data["candidates"][0]["content"]["parts"][0]["text"]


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


if __name__ == "__main__":
    report = call_gemini(build_prompt())
    post_pr_comment(report)
    print(report)
