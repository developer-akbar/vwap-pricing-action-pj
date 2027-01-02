"""Safe, idempotent local importer for Class 7 historical ATM + premium-selected 1m candles.

- Backs up pj_algo.db before any write.
- Zero FYERS API calls consumed.
- Preserves existing valid cache entries in fib916_candles_cache without overwriting.
- Imports both ATM (data/YYYY-MM-DD{CE,PE}.json) and ITM premium-selected (data/prem/YYYY-MM-DD{CE,PE}).
"""

from __future__ import annotations

import csv
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import database
import expired_options_service as eos

IST = ZoneInfo("Asia/Kolkata")


def import_class7_dataset(dataset_dir: str) -> dict[str, Any]:
    base = Path(dataset_dir)
    comp_path = base / "NIFTY-2026-day-comparison.csv"
    if not comp_path.exists():
        raise FileNotFoundError(f"Comparison CSV not found: {comp_path}")

    database.init_db()
    db_path = Path(database.DB_PATH)
    backup_dir = db_path.parent / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    ts_tag = datetime.now(IST).strftime("%Y%m%d_%H%M%S")
    backup_path = backup_dir / f"pj_algo_pre_class7_import_{ts_tag}.db"
    shutil.copy2(db_path, backup_path)

    underlying = "NSE:NIFTY50-INDEX"
    rows = list(csv.DictReader(comp_path.open(encoding="utf-8")))
    stats: dict[str, Any] = {
        "backup_path": str(backup_path),
        "sessions_listed": len(rows),
        "atm_inserted": 0,
        "atm_already_present": 0,
        "prem_inserted": 0,
        "prem_already_present": 0,
        "conflicts": [],
    }

    with database.get_conn() as conn:
        for r in rows:
            d = r["date"]
            expiry = r["expiry"]
            atm_strike = int(r["strike"])

            for side in ("CE", "PE"):
                # 1. ATM JSON
                atm_path = base / "data" / f"{d}{side}.json"
                if atm_path.exists():
                    payload = json.loads(atm_path.read_text(encoding="utf-8"))
                    sym = str(payload.get("symbol") or "")
                    recs = eos._candles_to_records(payload.get("c") or [])
                    if recs:
                        existing = conn.execute(
                            """
                            SELECT option_symbol FROM fib916_candles_cache
                            WHERE underlying = ? AND expiry_date = ? AND strike = ? AND option_type = ?
                              AND resolution = '1' AND trade_date = ?
                            """,
                            (underlying, expiry, atm_strike, side, d),
                        ).fetchone()
                        if existing is not None:
                            stats["atm_already_present"] += 1
                        else:
                            conn.execute(
                                """
                                INSERT INTO fib916_candles_cache (
                                    underlying, expiry_date, strike, option_type, resolution, trade_date,
                                    option_symbol, candles_json, created_at
                                ) VALUES (?, ?, ?, ?, '1', ?, ?, ?, ?)
                                """,
                                (underlying, expiry, atm_strike, side, d, sym, json.dumps(recs), datetime.now(IST).isoformat()),
                            )
                            stats["atm_inserted"] += 1

                # 2. Premium-selected ITM file (data/prem/YYYY-MM-DD{CE,PE})
                prem_path = base / "data" / "prem" / f"{d}{side}"
                if prem_path.exists():
                    p_strike, p_bars, _checks = json.loads(prem_path.read_text(encoding="utf-8"))
                    p_strike = int(p_strike)
                    if p_bars:
                        recs_p = eos._candles_to_records(p_bars)
                        if recs_p:
                            existing_p = conn.execute(
                                """
                                SELECT option_symbol FROM fib916_candles_cache
                                WHERE underlying = ? AND expiry_date = ? AND strike = ? AND option_type = ?
                                  AND resolution = '1' AND trade_date = ?
                                """,
                                (underlying, expiry, p_strike, side, d),
                            ).fetchone()
                            if existing_p is not None:
                                stats["prem_already_present"] += 1
                            else:
                                # Derive symbol stem from ATM symbol by replacing strike
                                prem_sym = f"NSE:NIFTY_{expiry}_{p_strike}{side}"
                                if atm_path.exists():
                                    atm_sym = str(json.loads(atm_path.read_text(encoding="utf-8")).get("symbol") or "")
                                    if f"{atm_strike}{side}" in atm_sym:
                                        prem_sym = atm_sym.replace(f"{atm_strike}{side}", f"{p_strike}{side}")
                                conn.execute(
                                    """
                                    INSERT INTO fib916_candles_cache (
                                        underlying, expiry_date, strike, option_type, resolution, trade_date,
                                        option_symbol, candles_json, created_at
                                    ) VALUES (?, ?, ?, ?, '1', ?, ?, ?, ?)
                                    """,
                                    (underlying, expiry, p_strike, side, d, prem_sym, json.dumps(recs_p), datetime.now(IST).isoformat()),
                                )
                                stats["prem_inserted"] += 1

    return stats


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else r"c:\Akbar\Projects\Tools\Test Data backup\Class7-private"
    print(json.dumps(import_class7_dataset(target), indent=2))
