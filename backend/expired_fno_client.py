"""Dedicated FYERS v3 Expired F&O API client for diagnostic historical retrieval.

Uses a separate SQLite database (diagnostic_cache.db) for caching, resumable
downloads, and request/response audit logging so production modules remain untouched.
"""

from __future__ import annotations

import json
import sqlite3
import time as time_mod
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterator
from zoneinfo import ZoneInfo

import pandas as pd
import requests

IST = ZoneInfo("Asia/Kolkata")
EXPIRED_BASE_URL = "https://api-t1.fyers.in/data/history/fno/expired"
DIAG_DB_PATH = Path(__file__).resolve().parent / "diagnostic_cache.db"


@contextmanager
def _get_diag_conn() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(str(DIAG_DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_diag_db() -> None:
    """Initialize diagnostic cache and API audit log tables."""
    with _get_diag_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS expired_futures_cache (
                contract_symbol TEXT NOT NULL,
                range_from TEXT NOT NULL,
                range_to TEXT NOT NULL,
                candles_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (contract_symbol, range_from, range_to)
            );

            CREATE TABLE IF NOT EXISTS expired_api_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                endpoint TEXT NOT NULL,
                params_json TEXT NOT NULL,
                status_code INTEGER,
                fyers_status TEXT,
                rows_returned INTEGER DEFAULT 0,
                error_message TEXT DEFAULT NULL
            );
            """
        )


init_diag_db()


class ExpiredFnoClient:
    """Rate-limited, retrying FYERS Expired F&O API client with SQLite caching."""

    def __init__(
        self,
        client_id: str,
        access_token: str,
        min_interval_sec: float = 1.3,
        max_retries: int = 3,
    ) -> None:
        self.client_id = client_id.strip()
        self.access_token = access_token.strip()
        self.min_interval_sec = min_interval_sec
        self.max_retries = max_retries
        self._last_call_ts = 0.0
        self.stats: dict[str, int] = {
            "total_requests": 0,
            "success": 0,
            "failed": 0,
            "no_data": 0,
            "cache_hits": 0,
        }

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"{self.client_id}:{self.access_token}"}

    def _throttle(self) -> None:
        elapsed = time_mod.monotonic() - self._last_call_ts
        if elapsed < self.min_interval_sec:
            time_mod.sleep(self.min_interval_sec - elapsed)
        self._last_call_ts = time_mod.monotonic()

    def _log_request(
        self,
        endpoint: str,
        params: dict[str, Any],
        status_code: int | None,
        fyers_status: str,
        rows_returned: int = 0,
        error_message: str | None = None,
    ) -> None:
        with _get_diag_conn() as conn:
            conn.execute(
                """
                INSERT INTO expired_api_log (
                    created_at, endpoint, params_json, status_code,
                    fyers_status, rows_returned, error_message
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    datetime.now(IST).isoformat(),
                    endpoint,
                    json.dumps(params),
                    status_code,
                    fyers_status,
                    rows_returned,
                    error_message,
                ),
            )

    def _get(self, endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
        url = f"{EXPIRED_BASE_URL}/{endpoint}"
        last_err: str | None = None
        for attempt in range(1, self.max_retries + 1):
            self._throttle()
            self.stats["total_requests"] += 1
            try:
                resp = requests.get(url, params=params, headers=self.headers, timeout=20)
                if resp.status_code == 429 or resp.status_code >= 500:
                    last_err = f"HTTP {resp.status_code}"
                    time_mod.sleep(min(10.0, 1.5 * (2 ** (attempt - 1))))
                    continue
                payload = resp.json()
                f_status = str(payload.get("s", "unknown"))
                if f_status == "ok":
                    self.stats["success"] += 1
                elif f_status == "no_data":
                    self.stats["no_data"] += 1
                else:
                    self.stats["failed"] += 1
                self._log_request(endpoint, params, resp.status_code, f_status)
                return payload
            except Exception as exc:
                last_err = str(exc)
                time_mod.sleep(min(8.0, 1.5 * attempt))

        self.stats["failed"] += 1
        self._log_request(endpoint, params, None, "error", error_message=last_err)
        return {"s": "error", "message": last_err or "Request failed"}

    def get_expiry_dates(
        self,
        symbol: str = "NSE:NIFTY50-INDEX",
        from_date: str = "2026-01-01",
        to_date: str = "2026-11-30",
        instrument_type: str = "futures",
    ) -> list[str]:
        payload = self._get(
            "expiry-dates",
            {
                "symbol": symbol,
                "date_format": "1",
                "range_from": from_date,
                "range_to": to_date,
            },
        )
        if payload.get("s") != "ok":
            return []
        raw = payload.get("data", {}).get("expiry_dates") or payload.get("data", [])
        if isinstance(raw, dict):
            if instrument_type == "all":
                items = list(raw.get("futures", [])) + list(raw.get("options", []))
            else:
                items = list(raw.get(instrument_type, []))
        else:
            items = list(raw) if isinstance(raw, list) else []

        out: list[str] = []
        for item in items:
            if isinstance(item, str):
                out.append(item[:10])
            elif isinstance(item, dict) and item.get("date"):
                out.append(str(item["date"])[:10])
        return sorted(set(out))

    def get_expired_contracts(
        self,
        symbol: str = "NSE:NIFTY50-INDEX",
        expiry_date: str = "",
    ) -> dict[str, list[dict[str, Any]]]:
        payload = self._get(
            "underlying-symbols",
            {"symbol": symbol, "expiry_date": expiry_date},
        )
        if payload.get("s") != "ok":
            return {"futures": [], "options": []}
        contracts = payload.get("data", {}).get("contracts", {})
        if not isinstance(contracts, dict):
            return {"futures": [], "options": []}
        return {
            "futures": list(contracts.get("futures", [])),
            "options": list(contracts.get("options", [])),
        }

    def get_expired_candles(
        self,
        contract_symbol: str,
        range_from: str,
        range_to: str,
        resolution: str = "5",
        include_oi: bool = True,
        include_greeks: bool = False,
        use_cache: bool = True,
    ) -> dict[str, Any]:
        if use_cache:
            with _get_diag_conn() as conn:
                row = conn.execute(
                    """
                    SELECT candles_json FROM expired_futures_cache
                    WHERE contract_symbol = ? AND range_from = ? AND range_to = ?
                    """,
                    (contract_symbol, range_from, range_to),
                ).fetchone()
                if row:
                    self.stats["cache_hits"] += 1
                    candles = json.loads(row["candles_json"])
                    return {"s": "ok", "candles": candles, "cached": True}

        params = {
            "symbol": contract_symbol,
            "resolution": resolution,
            "date_format": "1",
            "range_from": range_from,
            "range_to": range_to,
            "include_oi": "1" if include_oi else "0",
            "include_greeks": "1" if include_greeks else "0",
        }
        payload = self._get("historical-data", params)
        if payload.get("s") != "ok":
            return {"s": payload.get("s", "error"), "candles": [], "message": payload.get("message")}

        candles = payload.get("candles") or payload.get("data", {}).get("candles") or []
        if use_cache and candles:
            with _get_diag_conn() as conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO expired_futures_cache (
                        contract_symbol, range_from, range_to, candles_json, created_at
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (contract_symbol, range_from, range_to, json.dumps(candles), datetime.now(IST).isoformat()),
                )
        return {"s": "ok", "candles": candles, "cached": False}

    def fetch_jan_nov_2026_futures(self) -> dict[str, Any]:
        """Resolve and fetch isolated monthly NIFTY Futures for Jan-Nov 2026."""
        expiries = self.get_expiry_dates(
            "NSE:NIFTY50-INDEX", "2026-01-01", "2026-11-30", instrument_type="futures"
        )
        monthly_contracts: list[dict[str, Any]] = []
        prev_end = datetime(2025, 12, 31).date()

        for monthly_exp in sorted(expiries):
            ym = monthly_exp[:7]
            contracts = self.get_expired_contracts("NSE:NIFTY50-INDEX", monthly_exp)
            futs = contracts.get("futures", [])
            fut_sym = None
            for f in futs:
                sym = f.get("symbol") if isinstance(f, dict) else str(f)
                if sym:
                    fut_sym = sym
                    break

            seg_start = (prev_end + timedelta(days=1)).strftime("%Y-%m-%d")
            seg_end = monthly_exp
            prev_end = datetime.strptime(monthly_exp, "%Y-%m-%d").date()

            if not fut_sym:
                monthly_contracts.append({
                    "month": ym,
                    "expiry_date": monthly_exp,
                    "symbol": None,
                    "status": "NO_CONTRACT_FOUND",
                    "candles_count": 0,
                    "trading_days": 0,
                })
                continue

            res = self.get_expired_candles(fut_sym, seg_start, seg_end, resolution="5", include_oi=True)
            candles = res.get("candles", [])
            days = set()
            for c in candles:
                dt = datetime.fromtimestamp(c[0], tz=IST).strftime("%Y-%m-%d")
                days.add(dt)

            monthly_contracts.append({
                "month": ym,
                "expiry_date": monthly_exp,
                "range_from": seg_start,
                "range_to": seg_end,
                "symbol": fut_sym,
                "status": res.get("s"),
                "cached": res.get("cached", False),
                "candles_count": len(candles),
                "trading_days": len(days),
            })

        return {
            "total_expiries_found": len(expiries),
            "monthly_contracts": monthly_contracts,
            "api_stats": dict(self.stats),
        }
