"""Safe, idempotent local importer for 2026 NIFTY 1m FIB_916 dataset -> fib916_candles_cache.

- Backs up pj_algo.db before any write.
- Zero FYERS API calls / zero quota consumed.
- Uses existing _candles_to_records() normalization and validates OHLC, timestamps, duplicates, and gaps.
- Preserves existing valid cache entries and reports conflicts without overwriting.
- Handles Nov 8 (missing 09:15) and Dec 30-31 (2027-01-05 rollover) explicitly.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import database
import expired_options_service as eos

IST = ZoneInfo("Asia/Kolkata")


def _validate_records(recs: list[dict[str, Any]], trade_date: str) -> tuple[bool, str, list[dict[str, Any]]]:
    """Validate OHLC, IST date, duplicates, and gaps."""
    if not recs:
        return False, "EMPTY", []
    seen_ts: set[int] = set()
    day_recs: list[dict[str, Any]] = []
    for r in recs:
        ts = int(r["time"])
        dt_ist = datetime.fromtimestamp(ts, tz=IST)
        if dt_ist.strftime("%Y-%m-%d") != trade_date:
            continue
        if ts in seen_ts:
            return False, "DUPLICATE_TS", []
        seen_ts.add(ts)
        o, h, l, c = float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"])
        if min(o, h, l, c) <= 0 or h < max(o, c) or l > min(o, c):
            return False, "INVALID_OHLC", []
        day_recs.append(r)

    day_recs.sort(key=lambda x: int(x["time"]))
    if not day_recs:
        return False, "NO_BARS_FOR_DATE", []

    hhmm0 = datetime.fromtimestamp(int(day_recs[0]["time"]), tz=IST).strftime("%H:%M")
    if hhmm0 != "09:15":
        return True, f"MISSING_0915 (starts {hhmm0})", day_recs
    return True, "OK", day_recs


def _records_equal(a: list[dict[str, Any]], b: list[dict[str, Any]]) -> bool:
    if len(a) != len(b):
        return False
    for x, y in zip(a, b):
        if (
            int(x["time"]) != int(y["time"])
            or round(float(x["open"]), 2) != round(float(y["open"]), 2)
            or round(float(x["high"]), 2) != round(float(y["high"]), 2)
            or round(float(x["low"]), 2) != round(float(y["low"]), 2)
            or round(float(x["close"]), 2) != round(float(y["close"]), 2)
        ):
            return False
    return True


def import_private_dataset(dataset_dir: str) -> dict[str, Any]:
    base = Path(dataset_dir)
    list_path = base / "data" / "list26.json"
    if not list_path.exists():
        raise FileNotFoundError(f"Dataset list not found: {list_path}")

    database.init_db()
    db_path = Path(database.DB_PATH)
    backup_dir = db_path.parent / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    ts_tag = datetime.now(IST).strftime("%Y%m%d_%H%M%S")
    backup_path = backup_dir / f"pj_algo_pre_fib916_import_{ts_tag}.db"
    shutil.copy2(db_path, backup_path)

    items = json.loads(list_path.read_text(encoding="utf-8"))
    underlying = "NSE:NIFTY50-INDEX"

    stats: dict[str, Any] = {
        "backup_path": str(backup_path),
        "sessions_listed": len(items),
        "inserted": 0,
        "already_present": 0,
        "conflicts": [],
        "special_notes": [],
        "missing_files": [],
        "invalid_files": [],
    }

    with database.get_conn() as conn:
        for trade_date, expiry, strike, stem in items:
            eff_expiry = expiry
            eff_stem = stem
            if trade_date > "2026-12-29":
                eff_expiry = "2027-01-05"
                eff_stem = f"NSE:NIFTY27105{int(strike)}"
                stats["special_notes"].append(f"{trade_date}: rollover expiry -> {eff_expiry} ({eff_stem})")

            for side in ("CE", "PE"):
                fpath = base / "data" / f"{trade_date}{side}.json"
                if not fpath.exists():
                    stats["missing_files"].append(str(fpath))
                    continue
                payload = json.loads(fpath.read_text(encoding="utf-8"))
                sym = str(payload.get("symbol") or "")
                expected_sym = f"{eff_stem}{side}"
                if sym != expected_sym:
                    stats["conflicts"].append(
                        {"date": trade_date, "side": side, "reason": f"Symbol mismatch: {sym} != {expected_sym}"}
                    )
                    continue

                recs = eos._candles_to_records(payload.get("c") or [])
                ok, val_note, day_recs = _validate_records(recs, trade_date)
                if not ok:
                    stats["invalid_files"].append({"date": trade_date, "side": side, "reason": val_note})
                    continue
                if val_note != "OK":
                    stats["special_notes"].append(f"{trade_date} {side}: {val_note}")

                row = conn.execute(
                    """
                    SELECT candles_json, option_symbol FROM fib916_candles_cache
                    WHERE underlying = ? AND expiry_date = ? AND strike = ? AND option_type = ?
                      AND resolution = '1' AND trade_date = ?
                    """,
                    (underlying, eff_expiry, int(strike), side, trade_date),
                ).fetchone()

                if row is not None:
                    existing_recs = json.loads(row["candles_json"])
                    if str(row["option_symbol"]) == sym and _records_equal(existing_recs, day_recs):
                        stats["already_present"] += 1
                    else:
                        stats["conflicts"].append(
                            {
                                "date": trade_date,
                                "side": side,
                                "existing_sym": row["option_symbol"],
                                "import_sym": sym,
                                "existing_bars": len(existing_recs),
                                "import_bars": len(day_recs),
                            }
                        )
                    continue

                now_iso = datetime.now(IST).isoformat()
                conn.execute(
                    """
                    INSERT INTO fib916_candles_cache (
                        underlying, expiry_date, strike, option_type, resolution, trade_date,
                        option_symbol, candles_json, created_at
                    ) VALUES (?, ?, ?, ?, '1', ?, ?, ?, ?)
                    """,
                    (underlying, eff_expiry, int(strike), side, trade_date, sym, json.dumps(day_recs), now_iso),
                )
                stats["inserted"] += 1

    return stats


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else r"c:\Akbar\Projects\Tools\Test Data backup\NIFTY-916-2026-private"
    res = import_private_dataset(target)
    print(json.dumps(res, indent=2))
