#!/usr/bin/env python3
"""
update_irx_data.py — ^IRX (13-Week US Treasury Bill Yield) History & Daily Updater
===================================================================================
Maintains `data/irx_history.csv` for the Asymmetric Rate-Kelly / Volatility Targeting
rebalancing workflow (consumed by both backtests and `scripts/gas_rebalance_signal.gs`).

Data Sources (in priority order):
  1. Yahoo Finance (`^IRX`, 13-Week Treasury Bill Index, daily since 1960)
  2. FRED Direct CSV (`DTB3`, 3-Month Treasury Bill Secondary Market Rate, daily since 1954)
  3. Stooq Daily CSV (`^irx`)
  4. Offline bootstrap fallback: extracts daily `RF_Annual_Pct` from `data/ndx_leveraged.csv`
     (1985–present, interpolated from USD money-market history + daily ^IRX updates)

Behavior:
  - Default mode (daily run / GitHub Actions):
      * If `data/irx_history.csv` does not exist OR still contains baseline fallback rows
        (`project_rf_baseline`), automatically attempts a full online backfill of real
        daily `^IRX` / `DTB3` history.
      * Otherwise fetches only incremental new rows after the latest recorded date.
  - `--rebuild`: Force full online rebuild from 1960-01-01.
  - `--offline-init`: Build initial `data/irx_history.csv` from local `data/ndx_leveraged.csv`
    without network calls.

Usage:
    python3 scripts/update_irx_data.py
    python3 scripts/update_irx_data.py --rebuild
    python3 scripts/update_irx_data.py --offline-init
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import os
import ssl
import sys
import urllib.request
from typing import Dict, List, Optional, Tuple

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(SCRIPT_DIR)
DATA_DIR = os.path.join(ROOT_DIR, "data")
IRX_CSV_PATH = os.path.join(DATA_DIR, "irx_history.csv")
NDX_CSV_PATH = os.path.join(DATA_DIR, "ndx_leveraged.csv")

COLS = ["Date", "IRX_Annual_Pct", "IRX_Daily_Pct", "Source"]
TRADING_DAYS_PER_YEAR = 252.0


def normalize_irx_pct(raw_val: float) -> Optional[float]:
    """
    Normalize ^IRX / DTB3 quote to annual percentage points (e.g. 4.25 for 4.25%).
    Guards against CBOE x10 quote scaling (e.g. 42.5 -> 4.25) and negative/NaN glitches.
    """
    if raw_val != raw_val:  # NaN check
        return None
    val = float(raw_val)
    if val < -2.0 or val > 250.0:
        return None
    if val > 25.0:
        val = val / 10.0
    if val < 0.0:
        val = 0.0
    return val


def fetch_yfinance_irx(start: str, end: str) -> List[Tuple[str, float, str]]:
    """Fetch ^IRX daily close via yfinance."""
    try:
        import yfinance as yf  # type: ignore

        raw = yf.download(
            "^IRX",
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
            pct = normalize_irx_pct(float(val))
            if pct is not None:
                rows.append((idx.strftime("%Y-%m-%d"), pct, "yfinance_irx"))
        return rows
    except Exception as e:
        print(f"  [yfinance ^IRX] skipped/failed: {e}")
        return []


def fetch_fred_dtb3(start: str) -> List[Tuple[str, float, str]]:
    """Fetch FRED DTB3 (3-Month Treasury Bill Secondary Market Rate, daily) direct CSV."""
    try:
        url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id=DTB3&cosd={start}"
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
                pct = normalize_irx_pct(float(v_str))
            except ValueError:
                continue
            if pct is not None and d_str >= start:
                rows.append((d_str, pct, "fred_dtb3"))
        return rows
    except Exception as e:
        print(f"  [FRED DTB3] skipped/failed: {e}")
        return []


def fetch_stooq_irx(start: str, end: str) -> List[Tuple[str, float, str]]:
    """Fetch Stooq ^irx daily CSV fallback."""
    try:
        d1 = start.replace("-", "")
        d2 = end.replace("-", "")
        url = f"https://stooq.com/q/d/l/?s=%5eirx&d1={d1}&d2={d2}&i=d"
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
                pct = normalize_irx_pct(float(c_str))
            except ValueError:
                continue
            if pct is not None:
                rows.append((d_str, pct, "stooq_irx"))
        return rows
    except Exception as e:
        print(f"  [Stooq ^irx] skipped/failed: {e}")
        return []


def load_local_ndx_rf_baseline() -> List[Tuple[str, float, str]]:
    """Extract existing project daily RF series from data/ndx_leveraged.csv."""
    if not os.path.exists(NDX_CSV_PATH):
        return []
    rows: List[Tuple[str, float, str]] = []
    with open(NDX_CSV_PATH, "r", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            d_str = (r.get("Date") or "").strip()
            v_str = (r.get("RF_Annual_Pct") or "").strip()
            if not d_str or not v_str:
                continue
            try:
                pct = normalize_irx_pct(float(v_str))
            except ValueError:
                continue
            if pct is not None:
                rows.append((d_str, pct, "project_rf_baseline"))
    return rows


def read_existing_irx_csv(path: str) -> Dict[str, Tuple[float, str]]:
    existing: Dict[str, Tuple[float, str]] = {}
    if not os.path.exists(path):
        return existing
    with open(path, "r", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            d_str = (r.get("Date") or "").strip()
            v_str = (r.get("IRX_Annual_Pct") or "").strip()
            src = (r.get("Source") or "unknown").strip()
            if not d_str or not v_str:
                continue
            try:
                existing[d_str] = (float(v_str), src)
            except ValueError:
                continue
    return existing


def write_irx_csv(path: str, records: Dict[str, Tuple[float, str]]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    sorted_dates = sorted(records.keys())
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(COLS)
        for d in sorted_dates:
            ann_pct, src = records[d]
            daily_pct = ann_pct / TRADING_DAYS_PER_YEAR
            w.writerow([d, f"{ann_pct:.4f}", f"{daily_pct:.6f}", src])


def fetch_online_range(start: str, end: str) -> List[Tuple[str, float, str]]:
    """Try Yahoo Finance ^IRX -> FRED DTB3 -> Stooq ^irx."""
    rows = fetch_yfinance_irx(start, end)
    if rows:
        return rows
    rows = fetch_fred_dtb3(start)
    if rows:
        return rows
    return fetch_stooq_irx(start, end)


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Update data/irx_history.csv (^IRX 13-week Treasury Bill yield)")
    ap.add_argument("--rebuild", action="store_true", help="Force full online history rebuild from 1960-01-01")
    ap.add_argument("--offline-init", action="store_true", help="Initialize from local data/ndx_leveraged.csv without network")
    return ap.parse_args()


def main() -> None:
    args = parse_args()
    today_str = (dt.datetime.now(dt.timezone.utc).date() + dt.timedelta(days=1)).strftime("%Y-%m-%d")

    existing = read_existing_irx_csv(IRX_CSV_PATH)
    has_baseline_only = bool(existing) and all(src == "project_rf_baseline" for _, src in existing.values())

    if args.offline_init:
        print("[IRX] --offline-init: building initial baseline from data/ndx_leveraged.csv ...")
        base_rows = load_local_ndx_rf_baseline()
        if not base_rows:
            print("ERROR: data/ndx_leveraged.csv not found or empty.", file=sys.stderr)
            sys.exit(1)
        merged: Dict[str, Tuple[float, str]] = {d: (v, s) for d, v, s in base_rows}
        write_irx_csv(IRX_CSV_PATH, merged)
        dates = sorted(merged.keys())
        print(f"✓ Saved {IRX_CSV_PATH}: {len(dates):,} rows ({dates[0]} ~ {dates[-1]}, latest={merged[dates[-1]][0]:.4f}%)")
        return

    # Full online backfill if requested, missing, or upgrading baseline file on first online run
    if args.rebuild or not existing or has_baseline_only:
        reason = "--rebuild" if args.rebuild else ("missing" if not existing else "upgrading baseline to live ^IRX")
        print(f"[IRX] Running full online fetch ({reason}) from 1960-01-01 → {today_str} ...")
        online_rows = fetch_online_range("1960-01-01", today_str)
        if online_rows:
            # Prefer real ^IRX / DTB3; keep any unmatched historical dates only if earlier/missing
            merged = {d: (v, s) for d, v, s in online_rows}
            write_irx_csv(IRX_CSV_PATH, merged)
            dates = sorted(merged.keys())
            print(
                f"✓ Saved live ^IRX history to {IRX_CSV_PATH}: {len(dates):,} rows "
                f"({dates[0]} ~ {dates[-1]}, latest={merged[dates[-1]][0]:.4f}% [{merged[dates[-1]][1]}])"
            )
            return

        if not existing:
            print("[IRX] Online sources unreachable; falling back to local data/ndx_leveraged.csv baseline ...")
            base_rows = load_local_ndx_rf_baseline()
            merged = {d: (v, s) for d, v, s in base_rows}
            write_irx_csv(IRX_CSV_PATH, merged)
            dates = sorted(merged.keys())
            print(f"✓ Saved baseline {IRX_CSV_PATH}: {len(dates):,} rows ({dates[0]} ~ {dates[-1]})")
        else:
            print("[IRX] Online sources unreachable; keeping existing data/irx_history.csv unchanged.")
        return

    # Incremental daily update
    last_date = max(existing.keys())
    fetch_start_dt = dt.datetime.strptime(last_date, "%Y-%m-%d").date() - dt.timedelta(days=5)
    fetch_start = fetch_start_dt.strftime("%Y-%m-%d")
    print(f"[IRX] Incremental update: fetching ^IRX {fetch_start} → {today_str} (last local: {last_date}) ...")

    new_rows = fetch_online_range(fetch_start, today_str)
    if not new_rows:
        print("[IRX] No new online ^IRX rows retrieved; keeping existing CSV unchanged.")
        return

    added = 0
    for d, v, s in new_rows:
        if d not in existing or existing[d][1] == "project_rf_baseline":
            added += 1
        existing[d] = (v, s)

    write_irx_csv(IRX_CSV_PATH, existing)
    latest_d = max(existing.keys())
    print(
        f"✓ Updated {IRX_CSV_PATH}: +{added} new/upgraded row(s), total {len(existing):,} rows "
        f"(latest: {latest_d} = {existing[latest_d][0]:.4f}% [{existing[latest_d][1]}])"
    )


if __name__ == "__main__":
    main()
