"""Standalone helper to push local backend/pj_algo.db cache directly into Turso Cloud SQLite."""

from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path

from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

load_dotenv(BACKEND_DIR.parent / ".env")
load_dotenv(BACKEND_DIR / ".env")

from database import DB_PATH, get_conn, get_db_mode, get_db_stats, init_db  # noqa: E402


def main() -> None:
    if get_db_mode() != "TURSO_CLOUD":
        print("ERROR: Set TURSO_DATABASE_URL and TURSO_AUTH_TOKEN environment variables first.")
        sys.exit(1)
    if not DB_PATH.exists():
        print(f"ERROR: Local database not found at {DB_PATH}")
        sys.exit(1)

    print(f"Initializing Turso schema ({os.environ['TURSO_DATABASE_URL']})...")
    init_db()

    src = sqlite3.connect(str(DB_PATH))
    src.row_factory = sqlite3.Row
    try:
        tables = [
            (
                "expired_fno_daily_cache",
                "SELECT * FROM expired_fno_daily_cache",
                """
                INSERT OR REPLACE INTO expired_fno_daily_cache (
                    option_symbol, resolution, trade_date, candles_json, created_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                lambda r: (
                    str(r["option_symbol"] or "").strip(),
                    str((r["resolution"] if "resolution" in r.keys() else None) or "5").strip() or "5",
                    str(r["trade_date"] or "").strip(),
                    str(r["candles_json"] or "[]"),
                    str(r["created_at"] or ""),
                ),
            ),
            (
                "scanned_spot_days_cache",
                "SELECT underlying, trade_date, day_json, created_at FROM scanned_spot_days_cache",
                """
                INSERT OR REPLACE INTO scanned_spot_days_cache (
                    underlying, trade_date, day_json, created_at
                ) VALUES (?, ?, ?, ?)
                """,
                lambda r: (r["underlying"], r["trade_date"], r["day_json"], r["created_at"]),
            ),
            (
                "expired_contracts_cache",
                "SELECT underlying, expiry_date, contracts_json, created_at FROM expired_contracts_cache",
                """
                INSERT OR REPLACE INTO expired_contracts_cache (
                    underlying, expiry_date, contracts_json, created_at
                ) VALUES (?, ?, ?, ?)
                """,
                lambda r: (r["underlying"], r["expiry_date"], r["contracts_json"], r["created_at"]),
            ),
        ]

        with get_conn() as dst:
            for name, select_sql, insert_sql, mapper in tables:
                rows = src.execute(select_sql).fetchall()
                print(f"Syncing {len(rows)} rows for {name}...")
                for i in range(0, len(rows), 50):
                    chunk = rows[i : i + 50]
                    dst.executemany(insert_sql, [mapper(r) for r in chunk])
                print(f"  -> Done: {name}")
    finally:
        src.close()

    print("Sync complete! Turso stats:", get_db_stats())


if __name__ == "__main__":
    main()
