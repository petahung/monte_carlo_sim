#!/usr/bin/env python3
"""
update_skew_data.py — ^SKEW (CBOE SKEW Index) History & Daily Updater
=====================================================================
Maintains `data/skew_history.csv` (1990-01-02 to present) for higher-moment
left-tail risk guardrails (S6b), mirroring `scripts/update_irx_data.py` and
`scripts/update_vxn_data.py`.

Data Sources (in priority order):
  1. Yahoo Finance (`^SKEW`, CBOE SKEW Index, daily since 1990)
  2. CBOE Official Historical CSV (`cdn.cboe.com/.../SKEW_History.csv`)
  3. Stooq Daily CSV (`^skew`)

Usage:
    python3 scripts/update_skew_data.py
    python3 scripts/update_skew_data.py --rebuild
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import os
import ssl
import urllib.request
from typing import Dict, List, Optional, Tuple

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(SCRIPT_DIR)
DATA_DIR = os.path.join(ROOT_DIR, "data")
SKEW_CSV_PATH = os.path.join(DATA_DIR, "skew_history.csv")

COLS = ["Date", "SKEW_Close", "Source"]
HISTORY_START = "1990-01-01"


def normalize_skew(raw_val: float) -> Optional[float]:
    if raw_val != raw_val:
        return None
    val = float(raw_val)
    if val < 80.0 or val > 250.0:
        return None
    return val


def fetch_yfinance_skew(start: str, end: str) -> List[Tuple[str, float, str]]:
    try:
        import yfinance as yf  # type: ignore

        raw = yf.download(
            "^SKEW", start=start, end=end, auto_adjust=False, progress=False, multi_level_index=False
        )
        if raw is None or raw.empty or "Close" not in raw.columns:
            return []
        rows: List[Tuple[str, float, str]] = []
        for idx, val in raw["Close"].dropna().items():
            v = normalize_skew(float(val))
            if v is not None:
                rows.append((idx.strftime("%Y-%m-%d"), v, "yfinance_skew"))
        return rows
    except Exception as e:
        print(f"  [yfinance ^SKEW] skipped/failed: {e}")
        return []


def fetch_cboe_skew(start: str) -> List[Tuple[str, float, str]]:
    try:
        url = "https://cdn.cboe.com/api/global/us_indices/daily_prices/SKEW_History.csv"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        ctx = ssl.create_default_context()
        with urllib.request.urlopen(req, timeout=15, context=ctx) as resp:
            text = resp.read().decode("utf-8", errors="ignore")
        rows: List[Tuple[str, float, str]] = []
        for r in csv.DictReader(io.StringIO(text)):
            d_raw = (r.get("DATE") or r.get("Date") or "").strip()
            c_raw = (r.get("SKEW") or r.get("CLOSE") or r.get("Close") or "").strip()
            if not d_raw or not c_raw:
                continue
            try:
                if "/" in d_raw:
                    d_str = dt.datetime.strptime(d_raw, "%m/%d/%Y").strftime("%Y-%m-%d")
                else:
                    d_str = dt.datetime.strptime(d_raw[:10], "%Y-%m-%d").strftime("%Y-%m-%d")
                v = normalize_skew(float(c_raw))
            except ValueError:
                continue
            if v is not None and d_str >= start:
                rows.append((d_str, v, "cboe_skew"))
        return rows
    except Exception as e:
        print(f"  [CBOE SKEW] skipped/failed: {e}")
        return []


def read_existing_skew_csv(path: str) -> Dict[str, Tuple[float, str]]:
    out: Dict[str, Tuple[float, str]] = {}
    if not os.path.exists(path):
        return out
    with open(path, "r", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            d = (r.get("Date") or "").strip()
            v = (r.get("SKEW_Close") or r.get("SKEW") or "").strip()
            s = (r.get("Source") or "unknown").strip()
            if d and v:
                try:
                    nv = normalize_skew(float(v))
                    if nv is not None:
                        out[d] = (nv, s)
                except ValueError:
                    continue
    return out


def write_skew_csv(path: str, records: Dict[str, Tuple[float, str]]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(COLS)
        for d in sorted(records.keys()):
            v, s = records[d]
            w.writerow([d, f"{v:.4f}", s])


def update_skew_history(rebuild: bool = False) -> bool:
    today_str = (dt.datetime.now(dt.timezone.utc).date() + dt.timedelta(days=1)).strftime("%Y-%m-%d")
    existing = read_existing_skew_csv(SKEW_CSV_PATH)
    if rebuild or not existing:
        rows = fetch_yfinance_skew(HISTORY_START, today_str) or fetch_cboe_skew(HISTORY_START)
        if not rows:
            print("[SKEW] Online sources unreachable; no data/skew_history.csv rows fetched.")
            return False
        merged = {d: (v, s) for d, v, s in rows}
        write_skew_csv(SKEW_CSV_PATH, merged)
        dates = sorted(merged.keys())
        print(f"✓ Saved {SKEW_CSV_PATH}: {len(dates):,} rows ({dates[0]} ~ {dates[-1]}, latest={merged[dates[-1]][0]:.2f})")
        return True

    last_date = max(existing.keys())
    fetch_start = (dt.datetime.strptime(last_date, "%Y-%m-%d").date() - dt.timedelta(days=5)).strftime("%Y-%m-%d")
    rows = fetch_yfinance_skew(fetch_start, today_str) or fetch_cboe_skew(fetch_start)
    if not rows:
        print("[SKEW] No new online ^SKEW rows retrieved; keeping existing CSV unchanged.")
        return False
    added = 0
    for d, v, s in rows:
        if d not in existing:
            added += 1
        existing[d] = (v, s)
    write_skew_csv(SKEW_CSV_PATH, existing)
    latest_d = max(existing.keys())
    print(f"✓ Updated {SKEW_CSV_PATH}: +{added} new row(s), total {len(existing):,} rows (latest: {latest_d} = {existing[latest_d][0]:.2f})")
    return True


def main() -> None:
    ap = argparse.ArgumentParser(description="Update data/skew_history.csv (CBOE ^SKEW)")
    ap.add_argument("--rebuild", action="store_true")
    args = ap.parse_args()
    update_skew_history(rebuild=args.rebuild)


if __name__ == "__main__":
    main()
