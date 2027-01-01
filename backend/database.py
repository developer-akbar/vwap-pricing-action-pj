"""SQLite3 persistence for Fyers tokens, backtest runs, and live/paper trade logs."""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

DB_PATH = Path(__file__).resolve().parent / "pj_algo.db"


class _TursoRow(dict):
    """Dict subclass mimicking sqlite3.Row (supports both string keys and integer indices)."""

    def __init__(self, columns: list[str], values: tuple[Any, ...] | list[Any]):
        super().__init__(zip(columns, values))
        self._values = tuple(values)

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, int):
            return self._values[key]
        return super().__getitem__(key)


class _TursoCursor:
    """sqlite3.Cursor-compatible wrapper around a libsql_client ResultSet."""

    def __init__(self, rs: Any):
        cols = list(getattr(rs, "columns", []) or [])
        raw_rows = list(getattr(rs, "rows", []) or [])
        self._rows = [_TursoRow(cols, r) for r in raw_rows]
        self._idx = 0
        self.rowcount = int(getattr(rs, "rows_affected", 0) or 0)
        self.lastrowid = getattr(rs, "last_insert_rowid", None)

    def fetchone(self) -> _TursoRow | None:
        if self._idx >= len(self._rows):
            return None
        row = self._rows[self._idx]
        self._idx += 1
        return row

    def fetchall(self) -> list[_TursoRow]:
        rem = self._rows[self._idx :]
        self._idx = len(self._rows)
        return rem

    def __iter__(self):
        return iter(self._rows)


class _TursoConn:
    """sqlite3.Connection-compatible wrapper around libsql_client sync client."""

    def __init__(self, url: str, auth_token: str):
        import libsql_client  # type: ignore

        http_url = url.strip()
        if http_url.startswith("libsql://"):
            http_url = "https://" + http_url[len("libsql://") :]
        self._client = libsql_client.create_client_sync(url=http_url, auth_token=auth_token.strip())

    def execute(self, sql: str, params: tuple[Any, ...] | list[Any] = ()) -> _TursoCursor:
        rs = self._client.execute(sql, list(params) if params else None)
        return _TursoCursor(rs)

    def executemany(self, sql: str, seq_of_params: list[tuple[Any, ...]] | list[list[Any]]) -> None:
        if not seq_of_params:
            return
        stmts = [(sql, list(p)) for p in seq_of_params]
        self._client.batch(stmts)

    def executescript(self, script: str) -> None:
        stmts = [s.strip() for s in script.split(";") if s.strip()]
        if stmts:
            self._client.batch(stmts)

    def commit(self) -> None:
        pass

    def close(self) -> None:
        self._client.close()


def get_db_mode() -> str:
    """Return 'TURSO_CLOUD' if Turso env vars are configured, else 'LOCAL_SQLITE'."""
    if os.getenv("TURSO_DATABASE_URL", "").strip() and os.getenv("TURSO_AUTH_TOKEN", "").strip():
        return "TURSO_CLOUD"
    return "LOCAL_SQLITE"


@contextmanager
def get_conn() -> Iterator[Any]:
    """Yield a Turso Cloud or local sqlite3 connection with Row factory and auto-commit."""
    if get_db_mode() == "TURSO_CLOUD":
        conn = _TursoConn(
            os.environ["TURSO_DATABASE_URL"],
            os.environ["TURSO_AUTH_TOKEN"],
        )
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()
        return

    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


get_connection = get_conn


def init_db() -> None:
    """Create required tables if they do not exist."""
    with get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS fyers_config (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                app_id TEXT NOT NULL DEFAULT '',
                secret_key TEXT NOT NULL DEFAULT '',
                redirect_uri TEXT NOT NULL DEFAULT 'http://127.0.0.1:8000/api/fyers/callback',
                access_token TEXT NOT NULL DEFAULT '',
                token_updated_at TEXT DEFAULT NULL,
                profile_name TEXT DEFAULT NULL
            );

            INSERT OR IGNORE INTO fyers_config (id) VALUES (1);

            CREATE TABLE IF NOT EXISTS backtest_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                underlying TEXT NOT NULL,
                data_source TEXT NOT NULL,
                params_json TEXT NOT NULL,
                summary_json TEXT NOT NULL,
                equity_curve_json TEXT NOT NULL,
                monthly_pnl_json TEXT NOT NULL,
                trades_json TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS live_trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                mode TEXT NOT NULL,
                underlying TEXT NOT NULL,
                option_symbol TEXT NOT NULL,
                side TEXT NOT NULL,
                trigger_setup TEXT NOT NULL,
                entry_time TEXT NOT NULL,
                entry_spot REAL NOT NULL,
                entry_option_price REAL NOT NULL,
                sl_spot REAL NOT NULL,
                target_spot REAL NOT NULL,
                trailing_sl_spot REAL NOT NULL,
                exit_time TEXT DEFAULT NULL,
                exit_spot REAL DEFAULT NULL,
                exit_option_price REAL DEFAULT NULL,
                exit_reason TEXT DEFAULT NULL,
                qty INTEGER NOT NULL,
                net_pnl REAL DEFAULT 0.0,
                status TEXT NOT NULL DEFAULT 'OPEN',
                order_id TEXT DEFAULT NULL
            );

            CREATE TABLE IF NOT EXISTS option_candles_cache (
                option_symbol TEXT NOT NULL,
                trade_date TEXT NOT NULL,
                data_source TEXT NOT NULL,
                candles_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (option_symbol, trade_date)
            );

            CREATE TABLE IF NOT EXISTS expired_fno_cache (
                option_symbol TEXT NOT NULL,
                resolution TEXT NOT NULL,
                range_from TEXT NOT NULL,
                range_to TEXT NOT NULL,
                candles_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (option_symbol, resolution, range_from, range_to)
            );

            CREATE TABLE IF NOT EXISTS expired_fno_daily_cache (
                option_symbol TEXT NOT NULL,
                resolution TEXT NOT NULL,
                trade_date TEXT NOT NULL,
                candles_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (option_symbol, resolution, trade_date)
            );

            CREATE TABLE IF NOT EXISTS fib916_candles_cache (
                underlying TEXT NOT NULL,
                expiry_date TEXT NOT NULL,
                strike INTEGER NOT NULL,
                option_type TEXT NOT NULL,
                resolution TEXT NOT NULL,
                trade_date TEXT NOT NULL,
                option_symbol TEXT NOT NULL,
                candles_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (underlying, expiry_date, strike, option_type, resolution, trade_date)
            );

            CREATE TABLE IF NOT EXISTS fyers_daily_api_usage (
                usage_date TEXT PRIMARY KEY,
                request_count INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS expired_contracts_cache (
                underlying TEXT NOT NULL,
                expiry_date TEXT NOT NULL,
                contracts_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (underlying, expiry_date)
            );

            CREATE TABLE IF NOT EXISTS scanned_spot_days_cache (
                underlying TEXT NOT NULL,
                trade_date TEXT NOT NULL,
                day_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (underlying, trade_date)
            );

            CREATE TABLE IF NOT EXISTS underlying_5m_cache (
                symbol TEXT NOT NULL,
                trade_date TEXT NOT NULL,
                candles_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (symbol, trade_date)
            );
            """
        )


def get_fyers_config() -> dict[str, Any]:
    """Return the stored Fyers configuration."""
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM fyers_config WHERE id = 1").fetchone()
        return dict(row) if row else {}


def update_fyers_credentials(app_id: str, secret_key: str, redirect_uri: str) -> dict[str, Any]:
    """Persist Fyers app credentials."""
    with get_conn() as conn:
        conn.execute(
            """
            UPDATE fyers_config
            SET app_id = ?, secret_key = ?, redirect_uri = ?
            WHERE id = 1
            """,
            (app_id.strip(), secret_key.strip(), redirect_uri.strip()),
        )
    return get_fyers_config()


def save_fyers_token(access_token: str, profile_name: str | None = None) -> dict[str, Any]:
    """Persist Fyers daily access token."""
    now_iso = datetime.now(timezone.utc).isoformat()
    with get_conn() as conn:
        conn.execute(
            """
            UPDATE fyers_config
            SET access_token = ?, token_updated_at = ?, profile_name = COALESCE(?, profile_name)
            WHERE id = 1
            """,
            (access_token.strip(), now_iso, profile_name),
        )
    return get_fyers_config()


def save_backtest_run(
    underlying: str,
    data_source: str,
    params: dict[str, Any],
    summary: dict[str, Any],
    equity_curve: list[dict[str, Any]],
    monthly_pnl: list[dict[str, Any]],
    trades: list[dict[str, Any]],
) -> int:
    """Save a completed backtest run and return its ID."""
    now_iso = datetime.now(timezone.utc).isoformat()
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO backtest_runs (
                created_at, underlying, data_source, params_json,
                summary_json, equity_curve_json, monthly_pnl_json, trades_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                now_iso,
                underlying,
                data_source,
                json.dumps(params),
                json.dumps(summary),
                json.dumps(equity_curve),
                json.dumps(monthly_pnl),
                json.dumps(trades),
            ),
        )
        return int(cur.lastrowid)


def get_latest_backtest_run() -> dict[str, Any] | None:
    """Return the most recent backtest run, or None if none exists."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM backtest_runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if not row:
            return None
        return {
            "id": row["id"],
            "created_at": row["created_at"],
            "underlying": row["underlying"],
            "data_source": row["data_source"],
            "params": json.loads(row["params_json"]),
            "summary": json.loads(row["summary_json"]),
            "equity_curve": json.loads(row["equity_curve_json"]),
            "monthly_pnl": json.loads(row["monthly_pnl_json"]),
            "trades": json.loads(row["trades_json"]),
        }


def insert_live_trade(trade: dict[str, Any]) -> int:
    """Insert a new live or paper trade."""
    now_iso = datetime.now(timezone.utc).isoformat()
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO live_trades (
                created_at, mode, underlying, option_symbol, side, trigger_setup,
                entry_time, entry_spot, entry_option_price, sl_spot, target_spot,
                trailing_sl_spot, qty, status, order_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                now_iso,
                trade["mode"],
                trade["underlying"],
                trade["option_symbol"],
                trade["side"],
                trade["trigger_setup"],
                trade["entry_time"],
                trade["entry_spot"],
                trade["entry_option_price"],
                trade["sl_spot"],
                trade["target_spot"],
                trade["trailing_sl_spot"],
                trade["qty"],
                trade.get("status", "OPEN"),
                trade.get("order_id"),
            ),
        )
        return int(cur.lastrowid)


def close_live_trade(
    trade_id: int,
    exit_time: str,
    exit_spot: float,
    exit_option_price: float,
    exit_reason: str,
    net_pnl: float,
) -> None:
    """Close an open live/paper trade."""
    with get_conn() as conn:
        conn.execute(
            """
            UPDATE live_trades
            SET exit_time = ?, exit_spot = ?, exit_option_price = ?,
                exit_reason = ?, net_pnl = ?, status = 'CLOSED'
            WHERE id = ?
            """,
            (exit_time, exit_spot, exit_option_price, exit_reason, net_pnl, trade_id),
        )


def update_live_trade_trailing_sl(trade_id: int, trailing_sl_spot: float) -> None:
    """Update the trailing SL of an open live/paper trade."""
    with get_conn() as conn:
        conn.execute(
            "UPDATE live_trades SET trailing_sl_spot = ? WHERE id = ?",
            (trailing_sl_spot, trade_id),
        )


def list_live_trades(limit: int = 100) -> list[dict[str, Any]]:
    """Return recent live/paper trades ordered newest first."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM live_trades ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]


def get_open_live_trades() -> list[dict[str, Any]]:
    """Return all currently OPEN live/paper trades."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM live_trades WHERE status = 'OPEN' ORDER BY id ASC"
        ).fetchall()
        return [dict(r) for r in rows]


def get_cached_option_candles(option_symbol: str, trade_date: str) -> dict[str, Any] | None:
    """Return cached option 5m candles from SQLite, or None if not cached."""
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT data_source, candles_json
            FROM option_candles_cache
            WHERE option_symbol = ? AND trade_date = ?
            """,
            (option_symbol, trade_date),
        ).fetchone()
        if not row:
            return None
        return {
            "data_source": row["data_source"],
            "candles": json.loads(row["candles_json"]),
        }


def save_cached_option_candles(
    option_symbol: str,
    trade_date: str,
    data_source: str,
    candles: list[dict[str, Any]],
) -> None:
    """Persist fetched option 5m candles in SQLite."""
    now_iso = datetime.now(timezone.utc).isoformat()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO option_candles_cache (
                option_symbol, trade_date, data_source, candles_json, created_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (option_symbol, trade_date, data_source, json.dumps(candles), now_iso),
        )


def get_cached_expired_fno(
    option_symbol: str, resolution: str, range_from: str, range_to: str
) -> list[dict[str, Any]] | None:
    """Return cached expired F&O candles (with OI/Greeks) for an exact span, or None."""
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT candles_json FROM expired_fno_cache
            WHERE option_symbol = ? AND resolution = ? AND range_from = ? AND range_to = ?
            """,
            (option_symbol, resolution, range_from, range_to),
        ).fetchone()
        if not row:
            return None
        return json.loads(row["candles_json"])


def save_cached_expired_fno(
    option_symbol: str,
    resolution: str,
    range_from: str,
    range_to: str,
    candles: list[dict[str, Any]],
) -> None:
    """Save fetched expired F&O candles into local SQLite cache."""
    now_iso = datetime.now(timezone.utc).isoformat()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO expired_fno_cache (
                option_symbol, resolution, range_from, range_to, candles_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (option_symbol, resolution, range_from, range_to, json.dumps(candles), now_iso),
        )


def get_fyers_daily_usage(usage_date: str) -> int:
    """Return number of uncached Fyers expired F&O requests made on usage_date (YYYY-MM-DD)."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT request_count FROM fyers_daily_api_usage WHERE usage_date = ?",
            (usage_date,),
        ).fetchone()
        return int(row["request_count"]) if row else 0


def increment_fyers_daily_usage(usage_date: str, delta: int = 1) -> int:
    """Increment and return today's Fyers expired F&O request count."""
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO fyers_daily_api_usage (usage_date, request_count)
            VALUES (?, ?)
            ON CONFLICT(usage_date) DO UPDATE SET request_count = request_count + excluded.request_count
            """,
            (usage_date, delta),
        )
        row = conn.execute(
            "SELECT request_count FROM fyers_daily_api_usage WHERE usage_date = ?",
            (usage_date,),
        ).fetchone()
        return int(row["request_count"]) if row else delta


def get_cached_expired_daily(
    option_symbol: str, resolution: str, trade_date: str
) -> list[dict[str, Any]] | None:
    """Return cached full-day expired option candles for a single trading date, or None."""
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT candles_json FROM expired_fno_daily_cache
            WHERE option_symbol = ? AND resolution = ? AND trade_date = ?
            """,
            (option_symbol, resolution, trade_date),
        ).fetchone()
        if not row:
            return None
        return json.loads(row["candles_json"])


def save_cached_expired_daily(
    option_symbol: str,
    resolution: str,
    trade_date: str,
    candles: list[dict[str, Any]],
) -> None:
    """Persist full-day expired option candles for a single trading date."""
    if not candles:
        return
    now_iso = datetime.now(timezone.utc).isoformat()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO expired_fno_daily_cache (
                option_symbol, resolution, trade_date, candles_json, created_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (option_symbol, resolution, trade_date, json.dumps(candles), now_iso),
        )


def list_cached_expired_daily_keys(resolution: str) -> set[tuple[str, str]]:
    """Return set of (option_symbol, trade_date) already cached for resolution."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT option_symbol, trade_date FROM expired_fno_daily_cache WHERE resolution = ?",
            (resolution,),
        ).fetchall()
        return {(str(r["option_symbol"]), str(r["trade_date"])) for r in rows}


def get_cached_fib916_candles(
    underlying: str,
    expiry_date: str,
    strike: int,
    option_type: str,
    resolution: str,
    trade_date: str,
) -> list[dict[str, Any]] | None:
    """Return cached 1m candles strictly keyed by (underlying, expiry, strike, side, resolution, session)."""
    candles, _ = get_cached_fib916_entry(
        underlying, expiry_date, strike, option_type, resolution, trade_date
    )
    return candles


def get_cached_fib916_entry(
    underlying: str,
    expiry_date: str,
    strike: int,
    option_type: str,
    resolution: str,
    trade_date: str,
) -> tuple[list[dict[str, Any]] | None, str | None]:
    """Return (candles, option_symbol) from fib916_candles_cache, or (None, None)."""
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT candles_json, option_symbol FROM fib916_candles_cache
            WHERE underlying = ? AND expiry_date = ? AND strike = ? AND option_type = ?
              AND resolution = ? AND trade_date = ?
            """,
            (underlying, expiry_date, int(strike), option_type.upper(), str(resolution), trade_date),
        ).fetchone()
        if not row:
            return None, None
        return json.loads(row["candles_json"]), (str(row["option_symbol"]) if row["option_symbol"] else None)


def save_cached_fib916_candles(
    underlying: str,
    expiry_date: str,
    strike: int,
    option_type: str,
    resolution: str,
    trade_date: str,
    candles: list[dict[str, Any]],
    option_symbol: str = "",
) -> None:
    """Persist 1m candles strictly keyed by (underlying, expiry, strike, side, resolution, session)."""
    if not candles:
        return
    now_iso = datetime.now(timezone.utc).isoformat()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO fib916_candles_cache (
                underlying, expiry_date, strike, option_type, resolution, trade_date,
                option_symbol, candles_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                underlying,
                expiry_date,
                int(strike),
                option_type.upper(),
                str(resolution),
                trade_date,
                option_symbol,
                json.dumps(candles),
                now_iso,
            ),
        )


def list_cached_fib916_keys(underlying: str, resolution: str = "1") -> set[tuple[str, int, str, str]]:
    """Return set of (expiry_date, strike, option_type, trade_date) cached for FIB_916."""
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT expiry_date, strike, option_type, trade_date FROM fib916_candles_cache
            WHERE underlying = ? AND resolution = ?
            """,
            (underlying, str(resolution)),
        ).fetchall()
        return {
            (str(r["expiry_date"]), int(r["strike"]), str(r["option_type"]).upper(), str(r["trade_date"]))
            for r in rows
        }


def get_cached_fib916_all_for_underlying(
    underlying: str, resolution: str = "1"
) -> dict[tuple[str, int, str, str], tuple[list[dict[str, Any]], str]]:
    """Bulk-load all cached FIB_916 sessions for an underlying in one DB query."""
    out: dict[tuple[str, int, str, str], tuple[list[dict[str, Any]], str]] = {}
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT expiry_date, strike, option_type, trade_date, option_symbol, candles_json
            FROM fib916_candles_cache
            WHERE underlying = ? AND resolution = ?
            """,
            (underlying, str(resolution)),
        ).fetchall()
        for r in rows:
            key = (str(r["expiry_date"]), int(r["strike"]), str(r["option_type"]).upper(), str(r["trade_date"]))
            out[key] = (json.loads(r["candles_json"]), str(r["option_symbol"] or ""))
    return out


def get_cached_expired_contracts(underlying: str, expiry_date: str) -> list[dict[str, Any]] | None:
    """Return cached expired contracts list for (underlying, expiry_date), or None."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT contracts_json FROM expired_contracts_cache WHERE underlying = ? AND expiry_date = ?",
            (underlying, expiry_date),
        ).fetchone()
        return json.loads(row["contracts_json"]) if row else None


def save_cached_expired_contracts(
    underlying: str, expiry_date: str, contracts: list[dict[str, Any]]
) -> None:
    """Persist expired contracts list for (underlying, expiry_date) in SQLite."""
    if not contracts:
        return
    now_iso = datetime.now(timezone.utc).isoformat()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO expired_contracts_cache (
                underlying, expiry_date, contracts_json, created_at
            ) VALUES (?, ?, ?, ?)
            """,
            (underlying, expiry_date, json.dumps(contracts), now_iso),
        )


def get_cached_scanned_days(underlying: str, start_date: str, end_date: str) -> dict[str, dict[str, Any]]:
    """Return {trade_date: day_dict} for already-scanned Spot days in [start_date, end_date]."""
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT trade_date, day_json FROM scanned_spot_days_cache
            WHERE underlying = ? AND trade_date >= ? AND trade_date <= ?
            """,
            (underlying, start_date, end_date),
        ).fetchall()
        return {str(r["trade_date"]): json.loads(r["day_json"]) for r in rows}


def save_cached_scanned_days(underlying: str, days: list[dict[str, Any]]) -> None:
    """Persist scanned Spot day summaries in SQLite so repeat 1-year scans are instant."""
    if not days:
        return
    now_iso = datetime.now(timezone.utc).isoformat()
    with get_conn() as conn:
        conn.executemany(
            """
            INSERT OR REPLACE INTO scanned_spot_days_cache (
                underlying, trade_date, day_json, created_at
            ) VALUES (?, ?, ?, ?)
            """,
            [(underlying, str(d["date"]), json.dumps(d), now_iso) for d in days],
        )


def get_db_stats() -> dict[str, Any]:
    """Return active database mode and cached table row counts."""
    with get_conn() as conn:
        opt_days = int(conn.execute("SELECT COUNT(*) AS cnt FROM expired_fno_daily_cache").fetchone()["cnt"])
        spot_days = int(conn.execute("SELECT COUNT(*) AS cnt FROM scanned_spot_days_cache").fetchone()["cnt"])
        expiries = int(conn.execute("SELECT COUNT(*) AS cnt FROM expired_contracts_cache").fetchone()["cnt"])
    return {
        "db_mode": get_db_mode(),
        "cached_option_days": opt_days,
        "scanned_spot_days": spot_days,
        "cached_expiries": expiries,
    }


def import_sqlite_file(sqlite_path: str) -> dict[str, Any]:
    """Read cached tables from an uploaded local .db file and upsert into the active DB."""
    src = sqlite3.connect(sqlite_path)
    src.row_factory = sqlite3.Row
    now_iso = datetime.now(timezone.utc).isoformat()
    imported_option_days = 0
    imported_spot_days = 0
    imported_expiries = 0
    try:
        tables = {
            r["name"]
            for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }

        with get_conn() as dst:
            if "expired_fno_daily_cache" in tables:
                raw_rows = src.execute("SELECT * FROM expired_fno_daily_cache").fetchall()
                clean_rows: list[tuple[str, str, str, str, str]] = []
                for r in raw_rows:
                    keys = set(r.keys())
                    opt_sym = str(r["option_symbol"] or "").strip() if "option_symbol" in keys else ""
                    t_date = str(r["trade_date"] or "").strip() if "trade_date" in keys else ""
                    if not opt_sym or not t_date:
                        continue
                    res = str((r["resolution"] if "resolution" in keys else None) or "5").strip() or "5"
                    c_json = str((r["candles_json"] if "candles_json" in keys else None) or "[]")
                    c_at = str((r["created_at"] if "created_at" in keys else None) or now_iso)
                    clean_rows.append((opt_sym, res, t_date, c_json, c_at))
                for i in range(0, len(clean_rows), 100):
                    dst.executemany(
                        """
                        INSERT OR REPLACE INTO expired_fno_daily_cache (
                            option_symbol, resolution, trade_date, candles_json, created_at
                        ) VALUES (?, ?, ?, ?, ?)
                        """,
                        clean_rows[i : i + 100],
                    )
                imported_option_days = len(clean_rows)

            if "scanned_spot_days_cache" in tables:
                raw_rows = src.execute("SELECT * FROM scanned_spot_days_cache").fetchall()
                clean_spot: list[tuple[str, str, str, str]] = []
                for r in raw_rows:
                    keys = set(r.keys())
                    und = str(r["underlying"] or "").strip() if "underlying" in keys else ""
                    t_date = str(r["trade_date"] or "").strip() if "trade_date" in keys else ""
                    if not und or not t_date:
                        continue
                    d_json = str((r["day_json"] if "day_json" in keys else None) or "{}")
                    c_at = str((r["created_at"] if "created_at" in keys else None) or now_iso)
                    clean_spot.append((und, t_date, d_json, c_at))
                for i in range(0, len(clean_spot), 100):
                    dst.executemany(
                        """
                        INSERT OR REPLACE INTO scanned_spot_days_cache (
                            underlying, trade_date, day_json, created_at
                        ) VALUES (?, ?, ?, ?)
                        """,
                        clean_spot[i : i + 100],
                    )
                imported_spot_days = len(clean_spot)

            if "expired_contracts_cache" in tables:
                raw_rows = src.execute("SELECT * FROM expired_contracts_cache").fetchall()
                clean_exp: list[tuple[str, str, str, str]] = []
                for r in raw_rows:
                    keys = set(r.keys())
                    und = str(r["underlying"] or "").strip() if "underlying" in keys else ""
                    e_date = str(r["expiry_date"] or "").strip() if "expiry_date" in keys else ""
                    if not und or not e_date:
                        continue
                    c_json = str((r["contracts_json"] if "contracts_json" in keys else None) or "[]")
                    c_at = str((r["created_at"] if "created_at" in keys else None) or now_iso)
                    clean_exp.append((und, e_date, c_json, c_at))
                for i in range(0, len(clean_exp), 100):
                    dst.executemany(
                        """
                        INSERT OR REPLACE INTO expired_contracts_cache (
                            underlying, expiry_date, contracts_json, created_at
                        ) VALUES (?, ?, ?, ?)
                        """,
                        clean_exp[i : i + 100],
                    )
                imported_expiries = len(clean_exp)
    finally:
        src.close()

    return {
        "db_mode": get_db_mode(),
        "imported_option_days": imported_option_days,
        "imported_spot_days": imported_spot_days,
        "imported_expiries": imported_expiries,
        "stats": get_db_stats(),
    }


def import_cache_batch(table: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Upsert a JSON batch of cache rows into the active DB (Turso Cloud or local SQLite)."""
    now_iso = datetime.now(timezone.utc).isoformat()
    if table == "expired_fno_daily_cache":
        sql = """
            INSERT OR REPLACE INTO expired_fno_daily_cache (
                option_symbol, resolution, trade_date, candles_json, created_at
            ) VALUES (?, ?, ?, ?, ?)
        """
        mapped = [
            (
                str(r.get("option_symbol") or "").strip(),
                str(r.get("resolution") or "5").strip() or "5",
                str(r.get("trade_date") or "").strip(),
                str(r.get("candles_json") or "[]"),
                str(r.get("created_at") or now_iso),
            )
            for r in rows
            if str(r.get("option_symbol") or "").strip() and str(r.get("trade_date") or "").strip()
        ]
    elif table == "scanned_spot_days_cache":
        sql = """
            INSERT OR REPLACE INTO scanned_spot_days_cache (
                underlying, trade_date, day_json, created_at
            ) VALUES (?, ?, ?, ?)
        """
        mapped = [
            (
                str(r.get("underlying") or "").strip(),
                str(r.get("trade_date") or "").strip(),
                str(r.get("day_json") or "{}"),
                str(r.get("created_at") or now_iso),
            )
            for r in rows
            if str(r.get("underlying") or "").strip() and str(r.get("trade_date") or "").strip()
        ]
    elif table == "expired_contracts_cache":
        sql = """
            INSERT OR REPLACE INTO expired_contracts_cache (
                underlying, expiry_date, contracts_json, created_at
            ) VALUES (?, ?, ?, ?)
        """
        mapped = [
            (
                str(r.get("underlying") or "").strip(),
                str(r.get("expiry_date") or "").strip(),
                str(r.get("contracts_json") or "[]"),
                str(r.get("created_at") or now_iso),
            )
            for r in rows
            if str(r.get("underlying") or "").strip() and str(r.get("expiry_date") or "").strip()
        ]
    else:
        raise ValueError(f"Unsupported cache table: {table}")

    if mapped:
        with get_conn() as conn:
            conn.executemany(sql, mapped)
    return {"table": table, "upserted": len(mapped), "db_mode": get_db_mode()}


def get_cached_underlying_5m(symbol: str, start_date: str, end_date: str) -> list[list[Any]]:
    """Return cached [epoch, open, high, low, close, volume] rows for symbol in [start_date, end_date]."""
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT candles_json FROM underlying_5m_cache
            WHERE symbol = ? AND trade_date >= ? AND trade_date <= ?
            ORDER BY trade_date ASC
            """,
            (symbol, start_date, end_date),
        ).fetchall()
    candles: list[list[Any]] = []
    for r in rows:
        try:
            candles.extend(json.loads(r["candles_json"]))
        except Exception:
            continue
    return candles


def save_cached_underlying_5m(symbol: str, grouped_by_date: dict[str, list[list[Any]]]) -> None:
    """Persist 5m underlying candles grouped by YYYY-MM-DD in SQLite/Turso."""
    if not grouped_by_date:
        return
    now_iso = datetime.now(timezone.utc).isoformat()
    items = [
        (symbol, d_str, json.dumps(rows), now_iso)
        for d_str, rows in grouped_by_date.items()
        if rows
    ]
    if not items:
        return
    with get_conn() as conn:
        for i in range(0, len(items), 100):
            conn.executemany(
                """
                INSERT OR REPLACE INTO underlying_5m_cache (
                    symbol, trade_date, candles_json, created_at
                ) VALUES (?, ?, ?, ?)
                """,
                items[i : i + 100],
            )
