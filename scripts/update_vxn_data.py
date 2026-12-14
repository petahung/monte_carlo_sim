#!/usr/bin/env python3
"""
update_vxn_data.py — ^VXN (CBOE Nasdaq-100 Volatility Index) History & Daily Updater
====================================================================================
Maintains `data/vxn_history.csv` for Dual-Sensor Kalman Filter (Model B) and
VXN-Hybrid volatility-targeting backtests, mirroring `scripts/update_irx_data.py`.

Data Sources (in priority order):
  1. Yahoo Finance (`^VXN`, CBOE Nasdaq-100 Volatility Index, daily since 2001-01-23)
  2. CBOE Official Historical CSV (`cdn.cboe.com/.../VXN_History.csv`, since 2001)
  3. FRED Direct CSV (`VXNCLS`, CBOE NASDAQ 100 Volatility Index, daily since 2001)
  4. Stooq Daily CSV (`^vxn`)

Behavior:
  - Default mode (daily run / GitHub Actions):
      * If `data/vxn_history.csv` does not exist or is empty, runs a full online
        backfill from 2001-01-01 to present.
      * Otherwise fetches incremental rows starting 5 calendar days before the
        latest recorded date to capture any revisions and append new trading days.
  - `--rebuild`: Force full online history rebuild from 2001-01-01.

Usage:
    python3 scripts/update_vxn_data.py
    python3 scripts/update_vxn_data.py --rebuild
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
VXN_CSV_PATH = os.path.join(DATA_DIR, "vxn_history.csv")

COLS = ["Date", "VXN_Close", "Source"]
HISTORY_START = "2001-01-01"


def normalize_vxn_pct(raw_val: float) -> Optional[float]:
    """
    Normalize ^VXN quote to annualized volatility percentage points (e.g. 21.45 for 21.45%).
    Guards against NaN, zero, negative, or corrupted extreme values.
    """
    if raw_val != raw_val:  # NaN check
        return None
    val = float(raw_val)
    if val < 1.0 or val > 200.0:
        return None
    return val


def fetch_yfinance_vxn(start: str, end: str) -> List[Tuple[str, float, str]]:
    """Fetch ^VXN daily close via yfinance."""
    try:
        import yfinance as yf  # type: ignore

        raw = yf.download(
            "^VXN",
            start=start,
            end=end,
            auto_adjust=False,
            progress=False,
            multi_level_index=False,
        )
        if raw is None or raw.empty or "Close" not in raw.columns:
            return []
        rows: List[Tuple[str, float, str]] = []
        for idx, val in raw["Close"].dropna().items():
            pct = normalize_vxn_pct(float(val))
            if pct is not None:
                rows.append((idx.strftime("%Y-%m-%d"), pct, "yfinance_vxn"))
        return rows
    except Exception as e:
        print(f"  [yfinance ^VXN] skipped/failed: {e}")
        return []


def fetch_cboe_vxn(start: str) -> List[Tuple[str, float, str]]:
    """Fetch official CBOE daily VXN historical CSV."""
    try:
        url = "https://cdn.cboe.com/api/global/us_indices/daily_prices/VXN_History.csv"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        ctx = ssl.create_default_context()
        with urllib.request.urlopen(req, timeout=15, context=ctx) as resp:
            text = resp.read().decode("utf-8", errors="ignore")
        rows: List[Tuple[str, float, str]] = []
        for r in csv.DictReader(io.StringIO(text)):
            d_raw = (r.get("DATE") or r.get("Date") or "").strip()
            c_raw = (r.get("CLOSE") or r.get("Close") or "").strip()
            if not d_raw or not c_raw:
                continue
            try:
                if "/" in d_raw:
                    d_str = dt.datetime.strptime(d_raw, "%m/%d/%Y").strftime("%Y-%m-%d")
                else:
                    d_str = dt.datetime.strptime(d_raw[:10], "%Y-%m-%d").strftime("%Y-%m-%d")
                pct = normalize_vxn_pct(float(c_raw))
            except ValueError:
                continue
            if pct is not None and d_str >= start:
                rows.append((d_str, pct, "cboe_vxn"))
        return rows
    except Exception as e:
        print(f"  [CBOE VXN] skipped/failed: {e}")
        return []


def fetch_fred_vxncls(start: str) -> List[Tuple[str, float, str]]:
    """Fetch FRED VXNCLS (CBOE NASDAQ 100 Volatility Index, daily) direct CSV."""
    try:
        url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id=VXNCLS&cosd={start}"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        ctx = ssl.create_default_context()
        with urllib.request.urlopen(req, timeout=15, context=ctx) as resp:
            text = resp.read().decode("utf-8", errors="ignore")
        rows: List[Tuple[str, float, str]] = []
        reader = csv.reader(io.StringIO(text))
        header = next(reader, None)
        if not header:
            return []
        for r in reader:
            if len(r) < 2:
                continue
            d_str, v_str = r[0].strip(), r[1].strip()
            if not d_str or not v_str or v_str == ".":
                continue
            try:
                pct = normalize_vxn_pct(float(v_str))
            except ValueError:
                continue
            if pct is not None and d_str >= start:
                rows.append((d_str, pct, "fred_vxncls"))
        return rows
    except Exception as e:
        print(f"  [FRED VXNCLS] skipped/failed: {e}")
        return []


def fetch_stooq_vxn(start: str, end: str) -> List[Tuple[str, float, str]]:
    """Fetch Stooq ^vxn daily CSV fallback."""
    try:
        d1 = start.replace("-", "")
        d2 = end.replace("-", "")
        url = f"https://stooq.com/q/d/l/?s=%5evxn&d1={d1}&d2={d2}&i=d"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        ctx = ssl.create_default_context()
        with urllib.request.urlopen(req, timeout=12, context=ctx) as resp:
            text = resp.read().decode("utf-8", errors="ignore")
        rows: List[Tuple[str, float, str]] = []
        for r in csv.DictReader(io.StringIO(text)):
            d_str = (r.get("Date") or "").strip()
            c_str = (r.get("Close") or "").strip()
            if not d_str or not c_str:
                continue
            try:
                pct = normalize_vxn_pct(float(c_str))
            except ValueError:
                continue
            if pct is not None:
                rows.append((d_str, pct, "stooq_vxn"))
        return rows
    except Exception as e:
        print(f"  [Stooq ^vxn] skipped/failed: {e}")
        return []


def read_existing_vxn_csv(path: str) -> Dict[str, Tuple[float, str]]:
    existing: Dict[str, Tuple[float, str]] = {}
    if not os.path.exists(path):
        return existing
    with open(path, "r", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            d_str = (r.get("Date") or "").strip()
            v_str = (r.get("VXN_Close") or r.get("VXN") or "").strip()
            src = (r.get("Source") or "unknown").strip()
            if not d_str or not v_str:
                continue
            try:
                pct = normalize_vxn_pct(float(v_str))
            except ValueError:
                continue
            if pct is not None:
                existing[d_str] = (pct, src)
    return existing


def write_vxn_csv(path: str, records: Dict[str, Tuple[float, str]]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    sorted_dates = sorted(records.keys())
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(COLS)
        for d in sorted_dates:
            vxn_pct, src = records[d]
            w.writerow([d, f"{vxn_pct:.4f}", src])


def fetch_online_range(start: str, end: str) -> List[Tuple[str, float, str]]:
    """Try Yahoo Finance ^VXN -> CBOE VXN_History.csv -> FRED VXNCLS -> Stooq ^vxn."""
    rows = fetch_yfinance_vxn(start, end)
    if rows:
        return rows
    rows = fetch_cboe_vxn(start)
    if rows:
        return rows
    rows = fetch_fred_vxncls(start)
    if rows:
        return rows
    return fetch_stooq_vxn(start, end)


def update_vxn_history(rebuild: bool = False) -> bool:
    """Run full backfill or incremental update for data/vxn_history.csv. Returns True if updated."""
    today_str = (dt.datetime.now(dt.timezone.utc).date() + dt.timedelta(days=1)).strftime("%Y-%m-%d")
    existing = read_existing_vxn_csv(VXN_CSV_PATH)

    if rebuild or not existing:
        reason = "--rebuild" if rebuild else "missing/empty"
        print(f"[VXN] Running full online fetch ({reason}) from {HISTORY_START} → {today_str} ...")
        online_rows = fetch_online_range(HISTORY_START, today_str)
        if online_rows:
            merged: Dict[str, Tuple[float, str]] = {d: (v, s) for d, v, s in online_rows}
            write_vxn_csv(VXN_CSV_PATH, merged)
            dates = sorted(merged.keys())
            print(
                f"✓ Saved live ^VXN history to {VXN_CSV_PATH}: {len(dates):,} rows "
                f"({dates[0]} ~ {dates[-1]}, latest={merged[dates[-1]][0]:.4f} [{merged[dates[-1]][1]}])"
            )
            return True

        print("[VXN] Online sources unreachable; no data/vxn_history.csv rows fetched.")
        return False

    # Incremental daily update
    last_date = max(existing.keys())
    fetch_start_dt = dt.datetime.strptime(last_date, "%Y-%m-%d").date() - dt.timedelta(days=5)
    fetch_start = fetch_start_dt.strftime("%Y-%m-%d")
    print(f"[VXN] Incremental update: fetching ^VXN {fetch_start} → {today_str} (last local: {last_date}) ...")

    new_rows = fetch_online_range(fetch_start, today_str)
    if not new_rows:
        print("[VXN] No new online ^VXN rows retrieved; keeping existing CSV unchanged.")
        return False

    added = 0
    for d, v, s in new_rows:
        if d not in existing:
            added += 1
        existing[d] = (v, s)

    write_vxn_csv(VXN_CSV_PATH, existing)
    latest_d = max(existing.keys())
    print(
        f"✓ Updated {VXN_CSV_PATH}: +{added} new row(s), total {len(existing):,} rows "
        f"(latest: {latest_d} = {existing[latest_d][0]:.4f} [{existing[latest_d][1]}])"
    )
    return True


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Update data/vxn_history.csv (^VXN CBOE Nasdaq-100 Volatility Index)")
    ap.add_argument("--rebuild", action="store_true", help="Force full online history rebuild from 2001-01-01")
    return ap.parse_args()


def main() -> None:
    args = parse_args()
    update_vxn_history(rebuild=args.rebuild)


if __name__ == "__main__":
    main()
