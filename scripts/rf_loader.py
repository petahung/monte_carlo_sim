#!/usr/bin/env python3
"""
rf_loader.py — Shared Daily Risk-Free Rate (^IRX) Loader with Legacy Fallback
=============================================================================
Provides a unified risk-free rate lookup for all scripts in this project:

  1. Primary source: `data/irx_history.csv` (daily 13-week US T-Bill yield, ^IRX,
     1960-01-04 to present, maintained daily by `scripts/update_irx_data.py`).
     - Exact trading-day match returns that day's ^IRX annual yield (%).
     - Non-bond-market days within the ^IRX history span (e.g. BTC weekends,
       TWSE trading days on US holidays, US equity-open / bond-closed holidays)
       strictly carry forward the most recent prior ^IRX close (<= date) with
       zero look-ahead bias.
  2. Newer dates past `data/irx_history.csv`: uses live `current_rf_pct` if
     provided, else carries forward the latest ^IRX close up to `max_stale_days`.
  3. Fallback (dates earlier than `irx_history.csv` or if the file is absent):
     linearly interpolates from legacy `data/*貨幣市場*.csv` annual anchors.

Pure Python standard library (zero external dependencies).
"""

from __future__ import annotations

import bisect
import csv
import datetime as dt
import math
import os
import re
from typing import Callable, List, Optional, Tuple, Union

DateLike = Union[str, dt.date, dt.datetime]


def _to_date(value: DateLike) -> dt.date:
    """Normalize str / date / datetime / pandas.Timestamp to datetime.date."""
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    # Support pandas.Timestamp without importing pandas
    if hasattr(value, "date") and callable(value.date):
        return value.date()
    s = str(value).strip()[:10]
    return dt.date.fromisoformat(s)


def find_legacy_rf_csv(data_dir: str) -> Optional[str]:
    """Locate legacy annual money-market CSV in `data_dir`, if present."""
    if not os.path.isdir(data_dir):
        return None
    for name in sorted(os.listdir(data_dir)):
        if name.endswith(".csv") and "貨幣市場" in name:
            return os.path.join(data_dir, name)
    return None


def load_irx_history(data_dir: str) -> Tuple[List[dt.date], List[float]]:
    """Load sorted (dates, annual_pcts) from `data/irx_history.csv`."""
    irx_path = os.path.join(data_dir, "irx_history.csv")
    if not os.path.exists(irx_path):
        return [], []

    by_date = {}
    with open(irx_path, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            d_str = (row.get("Date") or "").strip()
            v_str = (row.get("IRX_Annual_Pct") or "").strip()
            if not d_str or not v_str:
                continue
            try:
                d_obj = dt.date.fromisoformat(d_str[:10])
                val = float(v_str)
            except ValueError:
                continue
            if math.isfinite(val) and 0.0 <= val <= 30.0:
                by_date[d_obj] = val

    if not by_date:
        return [], []
    dates = sorted(by_date.keys())
    rates = [by_date[d] for d in dates]
    return dates, rates


def load_legacy_rf_anchors(
    data_dir: str,
    legacy_rf_path: Optional[str] = None,
    current_rf_pct: Optional[float] = None,
) -> Tuple[List[dt.date], List[float]]:
    """Load legacy annual money-market anchor points for fallback interpolation."""
    path = legacy_rf_path or find_legacy_rf_csv(data_dir)
    anchors: List[Tuple[dt.date, float]] = []
    today = dt.date.today()

    if path and os.path.exists(path):
        with open(path, "r", encoding="utf-8-sig", newline="") as f:
            reader = csv.reader(f)
            next(reader, None)  # skip header
            for row in reader:
                if len(row) < 2:
                    continue
                yr_str = str(row[0]).strip().strip('"')
                try:
                    pct = float(str(row[1]).strip().strip('"'))
                except ValueError:
                    continue
                if re.search(r"\(", yr_str):
                    anchors.append((today, pct))
                else:
                    m = re.search(r"(\d{4})", yr_str)
                    if m:
                        yr = int(m.group(1))
                        anchors.append((dt.date(yr, 12, 31), pct))

    if current_rf_pct is not None and math.isfinite(current_rf_pct):
        anchors.append((today, float(current_rf_pct)))

    if not anchors:
        return [], []

    # Deduplicate by date keeping latest value, then sort ascending
    by_date = {}
    for d_obj, pct in anchors:
        by_date[d_obj] = pct
    dates = sorted(by_date.keys())
    rates = [by_date[d] for d in dates]
    return dates, rates


class RiskFreeRateLookup:
    """Callable daily risk-free rate (%) lookup preferring `data/irx_history.csv`."""

    def __init__(
        self,
        data_dir: str,
        current_rf_pct: Optional[float] = None,
        legacy_rf_path: Optional[str] = None,
        max_stale_days: int = 10,
        default_rf_pct: float = 4.0,
    ) -> None:
        self.data_dir = data_dir
        self.current_rf_pct = (
            float(current_rf_pct)
            if current_rf_pct is not None and math.isfinite(current_rf_pct)
            else None
        )
        self.max_stale_days = max_stale_days
        self.default_rf_pct = default_rf_pct

        self.irx_dates, self.irx_rates = load_irx_history(data_dir)
        self.legacy_dates, self.legacy_rates = load_legacy_rf_anchors(
            data_dir,
            legacy_rf_path=legacy_rf_path,
            current_rf_pct=self.current_rf_pct,
        )

    @property
    def has_irx(self) -> bool:
        return bool(self.irx_dates)

    @property
    def irx_count(self) -> int:
        return len(self.irx_dates)

    @property
    def irx_start(self) -> Optional[str]:
        return self.irx_dates[0].isoformat() if self.irx_dates else None

    @property
    def irx_end(self) -> Optional[str]:
        return self.irx_dates[-1].isoformat() if self.irx_dates else None

    def _interp_legacy(self, target: dt.date) -> Optional[float]:
        if not self.legacy_dates:
            return None
        idx = bisect.bisect_right(self.legacy_dates, target) - 1
        if idx < 0:
            return self.legacy_rates[0]
        if idx >= len(self.legacy_dates) - 1:
            return self.legacy_rates[-1]
        d0, d1 = self.legacy_dates[idx], self.legacy_dates[idx + 1]
        r0, r1 = self.legacy_rates[idx], self.legacy_rates[idx + 1]
        span = max((d1 - d0).days, 1)
        frac = (target - d0).days / span
        return r0 + (r1 - r0) * frac

    def lookup_with_source(self, d: DateLike) -> Tuple[float, str]:
        """Return `(annual_rf_pct, source_tag)` for date `d`."""
        target = _to_date(d)

        if self.irx_dates and target >= self.irx_dates[0]:
            idx = bisect.bisect_right(self.irx_dates, target) - 1
            matched_date = self.irx_dates[idx]
            matched_rate = self.irx_rates[idx]
            if matched_date == target:
                return matched_rate, "irx_exact"
            if target <= self.irx_dates[-1]:
                return matched_rate, "irx_prior"
            # Date is newer than latest row in irx_history.csv
            if self.current_rf_pct is not None:
                return self.current_rf_pct, "live_irx"
            if (target - self.irx_dates[-1]).days <= self.max_stale_days:
                return matched_rate, "irx_carry"

        legacy_val = self._interp_legacy(target)
        if legacy_val is not None:
            return legacy_val, "legacy_mmf"
        if self.current_rf_pct is not None:
            return self.current_rf_pct, "live_irx"
        return self.default_rf_pct, "default"

    def __call__(self, d: DateLike) -> float:
        rate, _ = self.lookup_with_source(d)
        return rate


def build_rf_lookup(
    data_dir: str,
    current_rf_pct: Optional[float] = None,
    legacy_rf_path: Optional[str] = None,
    max_stale_days: int = 10,
    default_rf_pct: float = 4.0,
) -> RiskFreeRateLookup:
    """Factory returning a `RiskFreeRateLookup` instance."""
    return RiskFreeRateLookup(
        data_dir=data_dir,
        current_rf_pct=current_rf_pct,
        legacy_rf_path=legacy_rf_path,
        max_stale_days=max_stale_days,
        default_rf_pct=default_rf_pct,
    )
