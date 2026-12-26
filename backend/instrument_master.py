"""Dynamic FYERS NSE F&O Instrument Master resolver.

Downloads and caches https://public.fyers.in/sym_details/NSE_FO.csv locally
so lot_size, tick_size, expiry_date, strike_price, option_type, and exact
contract symbols are never hardcoded.
"""

from __future__ import annotations

import calendar
import csv
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import requests

IST = ZoneInfo("Asia/Kolkata")
NSE_FO_URL = "https://public.fyers.in/sym_details/NSE_FO.csv"
MASTER_CACHE_PATH = Path(__file__).resolve().parent / "nse_fo_master.csv"
CACHE_MAX_AGE_HOURS = 12


@dataclass(frozen=True)
class InstrumentSpec:
    symbol: str
    underlying_root: str
    instrument_type: str  # "FUT" or "CE" / "PE"
    lot_size: int
    tick_size: float
    expiry_date: str  # YYYY-MM-DD
    strike_price: float


def ensure_instrument_master(force_refresh: bool = False) -> Path:
    """Download NSE_FO.csv if missing or stale (>12h)."""
    if MASTER_CACHE_PATH.exists() and not force_refresh:
        age_hours = (datetime.now().timestamp() - MASTER_CACHE_PATH.stat().st_mtime) / 3600.0
        if age_hours < CACHE_MAX_AGE_HOURS:
            return MASTER_CACHE_PATH

    resp = requests.get(NSE_FO_URL, timeout=30)
    resp.raise_for_status()
    MASTER_CACHE_PATH.write_text(resp.text, encoding="utf-8")
    return MASTER_CACHE_PATH


def load_nse_fo_master(underlying_root: str | None = None) -> list[InstrumentSpec]:
    """Parse NSE_FO.csv into InstrumentSpec records, optionally filtered by underlying root."""
    path = ensure_instrument_master()
    specs: list[InstrumentSpec] = []
    root_filter = underlying_root.upper() if underlying_root else None

    with path.open("r", encoding="utf-8", errors="ignore") as f:
        reader = csv.reader(f)
        for row in reader:
            if len(row) < 17:
                continue
            u_root = row[13].strip().upper()
            if root_filter and u_root != root_filter:
                continue
            sym = row[9].strip()
            if not sym:
                continue
            try:
                lot = int(float(row[3]))
                tick = float(row[4])
                exp_epoch = int(float(row[8]))
                exp_date = datetime.fromtimestamp(exp_epoch, tz=IST).strftime("%Y-%m-%d")
                strike = float(row[15])
                opt_type = row[16].strip().upper()
                inst_type = "FUT" if opt_type == "XX" else opt_type
            except (ValueError, TypeError):
                continue

            specs.append(
                InstrumentSpec(
                    symbol=sym,
                    underlying_root=u_root,
                    instrument_type=inst_type,
                    lot_size=lot,
                    tick_size=tick,
                    expiry_date=exp_date,
                    strike_price=strike,
                )
            )
    return specs


def resolve_active_futures_contract(
    underlying_root: str = "NIFTY",
    ref_date: date | None = None,
) -> InstrumentSpec | None:
    """Resolve the nearest valid active Futures contract (rolling to next on/after expiry)."""
    today = ref_date or datetime.now(IST).date()
    today_str = today.strftime("%Y-%m-%d")
    specs = [
        s for s in load_nse_fo_master(underlying_root)
        if s.instrument_type == "FUT" and s.expiry_date >= today_str
    ]
    if not specs:
        return None
    specs.sort(key=lambda s: s.expiry_date)
    # On expiry day itself, if caller wants next available expiry when today == expiry_date:
    if specs[0].expiry_date == today_str and len(specs) > 1:
        return specs[1]
    return specs[0]


def resolve_active_option_contract(
    underlying_root: str = "NIFTY",
    strike: float = 0.0,
    side: str = "CE",
    ref_date: date | None = None,
) -> InstrumentSpec | None:
    """Resolve nearest valid Option contract from NSE_FO.csv (on expiry day, roll to next)."""
    today = ref_date or datetime.now(IST).date()
    today_str = today.strftime("%Y-%m-%d")
    side_u = side.upper()
    specs = [
        s for s in load_nse_fo_master(underlying_root)
        if s.instrument_type == side_u
        and abs(s.strike_price - strike) < 1e-3
        and s.expiry_date >= today_str
    ]
    if not specs:
        return None
    specs.sort(key=lambda s: s.expiry_date)
    if specs[0].expiry_date == today_str and len(specs) > 1:
        return specs[1]
    return specs[0]


def get_instrument_spec(symbol: str) -> InstrumentSpec | None:
    """Look up an exact symbol in NSE_FO.csv."""
    sym_u = symbol.strip().upper()
    for s in load_nse_fo_master():
        if s.symbol.upper() == sym_u:
            return s
    return None


def _last_tuesday_of_month(year: int, month: int) -> date:
    last_day = calendar.monthrange(year, month)[1]
    d = date(year, month, last_day)
    offset = (d.weekday() - 1) % 7
    return d - timedelta(days=offset)


def build_monthly_futures_schedule(
    start_date: date,
    end_date: date,
    underlying_root: str = "NIFTY",
) -> list[dict[str, Any]]:
    """Build non-overlapping single-contract monthly Futures schedule so no VWAP session mixes contracts."""
    root = underlying_root.upper()
    schedule: list[dict[str, Any]] = []

    cur = start_date
    while cur <= end_date:
        exp = _last_tuesday_of_month(cur.year, cur.month)
        if cur > exp:
            yr, mo = (cur.year + 1, 1) if cur.month == 12 else (cur.year, cur.month + 1)
            exp = _last_tuesday_of_month(yr, mo)
        else:
            yr, mo = cur.year, cur.month

        yy = f"{yr % 100:02d}"
        mmm = calendar.month_abbr[mo].upper()
        sym = f"NSE:{root}{yy}{mmm}FUT"
        seg_end = min(exp, end_date)
        schedule.append(
            {
                "symbol": sym,
                "start_date": cur.strftime("%Y-%m-%d"),
                "end_date": seg_end.strftime("%Y-%m-%d"),
                "expiry_date": exp.strftime("%Y-%m-%d"),
            }
        )
        cur = seg_end + timedelta(days=1)

    return schedule
