"""FastAPI entry point for PJ VWAP & Price Action Algo Studio."""

from __future__ import annotations

import csv
import gzip
import io
import os
import tempfile
import threading
import uuid
from datetime import datetime
from typing import Any

from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from candlestick_patterns import detect_8_candlestick_patterns, run_8_pattern_v2_backtest
from expired_options_service import (
    fetch_expired_contracts_v3,
    fetch_expiry_dates_v3,
    get_expired_quota_status,
    run_expired_batch_backtest,
    run_expired_options_backtest,
    scan_trading_days_v3,
)
from option_vwap_v4 import run_option_vwap_v4_backtest
from database import (
    get_cached_option_candles,
    get_db_stats,
    get_fyers_config,
    get_latest_backtest_run,
    get_open_live_trades,
    import_cache_batch,
    import_sqlite_file,
    init_db,
    list_live_trades,
    save_backtest_run,
    update_fyers_credentials,
)
from fyers_service import (
    evaluate_live_scanner_tick,
    exchange_auth_code,
    fetch_1y_historical_candles,
    fetch_option_5m_candles,
    fetch_option_candles_for_signal,
    fetch_spot_5m_candles,
    generate_login_url,
    get_current_nifty_futures_symbol,
    get_fyers_client_if_connected,
    get_live_header_quotes,
    resolve_option_symbol_for_date,
    square_off_all_positions,
    test_fyers_connection,
)
from strategy_engine import (
    IST,
    StrategyConfig,
    compute_indicators,
    generate_synthetic_1y_data,
    get_default_lot_size,
    run_backtest,
)

init_db()

app = FastAPI(
    title="AK Algo — VWAP & Price Action Studio",
    version="1.0.0",
)


@app.middleware("http")
async def app_pin_middleware(request: Request, call_next):
    app_pin = os.getenv("APP_ACCESS_PIN", "").strip()
    if (
        app_pin
        and request.method != "OPTIONS"
        and request.url.path.startswith("/api/")
        and request.url.path not in ("/api/health", "/api/fyers/callback")
    ):
        provided = request.headers.get("X-App-Pin", "").strip()
        if provided != app_pin:
            return JSONResponse(status_code=401, content={"detail": "Invalid or missing Access PIN"})
    return await call_next(request)


_cors_env = os.getenv("CORS_ORIGINS", "http://127.0.0.1:5173,http://localhost:5173")
_cors_origins = [o.strip() for o in _cors_env.split(",") if o.strip()]

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# In-memory cache of the latest computed indicator DataFrame for instant day-chart rendering
_CANDLE_CACHE: dict[str, Any] = {}
_OPTION_CANDLE_CACHE: dict[tuple[str, str], tuple[Any, str]] = {}
_BACKTEST_JOB: dict[str, Any] = {
    "status": "idle",
    "percent": 0,
    "message": "",
    "job_id": None,
    "run_id": None,
}
_SCANNER_STATE: dict[str, str] = {
    "mode": "PAPER",
    "underlying": get_current_nifty_futures_symbol(),
}


class BacktestRequest(BaseModel):
    underlying: str = Field(default_factory=get_current_nifty_futures_symbol)
    capital: float = Field(default=100_000.0, gt=0)
    max_trades_per_day: int = Field(default=1, ge=1, le=5)
    max_daily_loss_pct: float = Field(default=2.0, gt=0, le=20)
    risk_per_trade_pct: float = Field(default=1.0, gt=0, le=10)
    risk_reward_ratio: float = Field(default=1.5, gt=0.5, le=10)
    lot_size: int = Field(default=65, ge=1)
    atm_delta: float = Field(default=0.50, gt=0.1, le=1.0)
    round_trip_cost: float = Field(default=65.0, ge=0)
    strategy_id: str = Field(default="AG_VWAP_PA", pattern="^(AG_VWAP_PA|CANDLE_8_V2|OPTION_VWAP_V4)$")
    start_date: str | None = None
    end_date: str | None = None


class FyersCredentialsRequest(BaseModel):
    app_id: str
    secret_key: str
    redirect_uri: str = "http://127.0.0.1:8000/api/fyers/callback"


class FyersTokenRequest(BaseModel):
    auth_code: str


class ScannerModeRequest(BaseModel):
    mode: str = Field(pattern="^(PAPER|LIVE)$")
    underlying: str = Field(default_factory=get_current_nifty_futures_symbol)


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"status": "ok", "timestamp": datetime.now(IST).isoformat()}


# ---------------------------------------------------------------------------
# Fyers API v3 Endpoints
# ---------------------------------------------------------------------------

@app.get("/api/fyers/status")
def fyers_status() -> dict[str, Any]:
    cfg = get_fyers_config()
    has_creds = bool(cfg.get("app_id") and cfg.get("secret_key"))
    has_token = bool(cfg.get("access_token"))
    return {
        "has_credentials": has_creds,
        "has_token": has_token,
        "app_id": cfg.get("app_id", ""),
        "redirect_uri": cfg.get("redirect_uri", ""),
        "profile_name": cfg.get("profile_name"),
        "token_updated_at": cfg.get("token_updated_at"),
        "active_nifty_futures": get_current_nifty_futures_symbol(),
    }


@app.post("/api/fyers/credentials")
def save_credentials(req: FyersCredentialsRequest) -> dict[str, Any]:
    updated = update_fyers_credentials(req.app_id, req.secret_key, req.redirect_uri)
    return {"saved": True, "app_id": updated["app_id"], "redirect_uri": updated["redirect_uri"]}


@app.post("/api/fyers/login-url")
def get_fyers_login_url(req: FyersCredentialsRequest | None = None) -> dict[str, Any]:
    if req is not None:
        update_fyers_credentials(req.app_id, req.secret_key, req.redirect_uri)
    cfg = get_fyers_config()
    if not cfg.get("app_id") or not cfg.get("secret_key"):
        raise HTTPException(status_code=400, detail="App ID and Secret Key are required.")
    try:
        url = generate_login_url(cfg["app_id"], cfg["secret_key"], cfg["redirect_uri"])
        return {"login_url": url}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/fyers/exchange-token")
def fyers_exchange_token(req: FyersTokenRequest) -> dict[str, Any]:
    try:
        return exchange_auth_code(req.auth_code)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/fyers/test")
def fyers_test() -> dict[str, Any]:
    return test_fyers_connection()


@app.get("/api/fyers/callback")
def fyers_oauth_callback(auth_code: str = Query(default="")) -> dict[str, Any]:
    if not auth_code:
        return {"message": "No auth_code received in callback query."}
    try:
        res = exchange_auth_code(auth_code)
        return {"message": "Fyers token saved successfully. You may close this tab.", **res}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# ---------------------------------------------------------------------------
# Backtest Engine Endpoints
# ---------------------------------------------------------------------------

def _execute_backtest_sync(req: BacktestRequest, job_id: str | None = None) -> dict[str, Any]:
    def _set_prog(pct: int, msg: str) -> None:
        if job_id is not None:
            _BACKTEST_JOB["percent"] = max(0, min(100, pct))
            _BACKTEST_JOB["message"] = msg

    _set_prog(5, "Fetching Futures data...")
    df, data_source = fetch_1y_historical_candles(
        underlying=req.underlying,
        start_date=req.start_date,
        end_date=req.end_date,
        progress_cb=lambda c, tot: _set_prog(
            5 + int((c / max(1, tot)) * 20),
            f"Fetching Futures data ({c}/{tot})...",
        ),
    )
    config = StrategyConfig(
        underlying=req.underlying,
        capital=req.capital,
        max_trades_per_day=req.max_trades_per_day,
        max_daily_loss_pct=req.max_daily_loss_pct,
        risk_per_trade_pct=req.risk_per_trade_pct,
        risk_reward_ratio=req.risk_reward_ratio,
        lot_size=req.lot_size,
        atm_delta=req.atm_delta,
        round_trip_cost=req.round_trip_cost,
    )

    _set_prog(28, "Computing VWAP & Price Action indicators...")
    ind_df = compute_indicators(df)
    _CANDLE_CACHE[req.underlying] = ind_df

    spot_symbol = "NSE:BANKNIFTY-INDEX" if "BANK" in req.underlying.upper() else "NSE:NIFTY50-INDEX"
    if req.underlying == spot_symbol:
        spot_df = df
    else:
        _set_prog(32, "Fetching Nifty 50 Spot alignment...")
        spot_df = fetch_spot_5m_candles(
            spot_symbol=spot_symbol,
            start_date=req.start_date,
            end_date=req.end_date,
            progress_cb=lambda c, tot: _set_prog(
                32 + int((c / max(1, tot)) * 18),
                f"Fetching Spot alignment ({c}/{tot})...",
            ),
        )

    fyers_client = get_fyers_client_if_connected()
    optionchain_cache: dict[tuple[int, str], str] = {}
    opt_fetch_count = {"n": 0}

    def _option_fetcher(trade_date: str, atm_strike: int, side: str, fut_day_df):
        opt_fetch_count["n"] += 1
        opt_sym, odf, osrc = fetch_option_candles_for_signal(
            trade_date=trade_date,
            atm_spot_strike=atm_strike,
            side=side,
            futures_day_df=fut_day_df,
            spot_symbol=spot_symbol,
            fyers=fyers_client,
            optionchain_cache=optionchain_cache,
        )
        _OPTION_CANDLE_CACHE[(trade_date, opt_sym)] = (odf, osrc)
        return opt_sym, odf, osrc

    if req.strategy_id == "CANDLE_8_V2":
        result = run_8_pattern_v2_backtest(
            df,
            config,
            option_fetcher=_option_fetcher,
            spot_df=spot_df,
            progress_cb=lambda d, tot: _set_prog(
                52 + int((d / max(1, tot)) * 45),
                f"Scanning 8-Candle V2 (Day {d}/{tot}, {opt_fetch_count['n']} contracts)...",
            ),
        )
    elif req.strategy_id == "OPTION_VWAP_V4":
        result = run_option_vwap_v4_backtest(
            df,
            config,
            option_fetcher=_option_fetcher,
            spot_df=spot_df,
            progress_cb=lambda d, tot: _set_prog(
                52 + int((d / max(1, tot)) * 45),
                f"Scanning Option VWAP V4 (Day {d}/{tot}, {opt_fetch_count['n']} contracts)...",
            ),
        )
    else:
        result = run_backtest(
            df,
            config,
            option_fetcher=_option_fetcher,
            spot_df=spot_df,
            progress_cb=lambda d, tot: _set_prog(
                52 + int((d / max(1, tot)) * 45),
                f"Scanning & Fetching Options (Day {d}/{tot}, {opt_fetch_count['n']} contracts)...",
            ),
        )
    run_id = save_backtest_run(
        underlying=req.underlying,
        data_source=data_source,
        params=req.model_dump(),
        summary=result["summary"],
        equity_curve=result["equity_curve"],
        monthly_pnl=result["monthly_pnl"],
        trades=result["trades"],
    )
    _set_prog(100, "Backtest completed")
    return {
        "run_id": run_id,
        "underlying": req.underlying,
        "data_source": data_source,
        "params": req.model_dump(),
        **result,
    }


@app.post("/api/backtest/run")
def run_backtest_endpoint(req: BacktestRequest) -> dict[str, Any]:
    job_id = str(uuid.uuid4())[:8]
    _BACKTEST_JOB.update(
        {
            "status": "running",
            "percent": 2,
            "message": "Starting backtest...",
            "job_id": job_id,
            "run_id": None,
        }
    )

    def _worker() -> None:
        try:
            res = _execute_backtest_sync(req, job_id=job_id)
            _BACKTEST_JOB.update(
                {
                    "status": "completed",
                    "percent": 100,
                    "message": f"Completed ({res['summary']['total_trades']} trades)",
                    "job_id": job_id,
                    "run_id": res["run_id"],
                }
            )
        except Exception as exc:
            _BACKTEST_JOB.update(
                {
                    "status": "error",
                    "percent": 0,
                    "message": str(exc),
                    "job_id": job_id,
                }
            )

    threading.Thread(target=_worker, daemon=True).start()
    return {"status": "running", "job_id": job_id}


@app.get("/api/backtest/progress")
def get_backtest_progress() -> dict[str, Any]:
    return dict(_BACKTEST_JOB)


@app.get("/api/backtest/latest")
def get_latest_backtest() -> dict[str, Any]:
    latest = get_latest_backtest_run()
    if latest is not None:
        return latest

    # Auto-run initial backtest synchronously so first load is populated immediately
    default_req = BacktestRequest()
    return _execute_backtest_sync(default_req)


@app.get("/api/backtest/day-candles")
def get_day_candles(
    date: str = Query(..., description="YYYY-MM-DD"),
    underlying: str | None = Query(default=None),
) -> dict[str, Any]:
    if not underlying:
        underlying = get_current_nifty_futures_symbol()
    ind_df = _CANDLE_CACHE.get(underlying)
    if ind_df is None:
        df, _ = fetch_1y_historical_candles(underlying=underlying)
        ind_df = compute_indicators(df)
        _CANDLE_CACHE[underlying] = ind_df

    day_df = ind_df[ind_df["date_str"] == date]
    if day_df.empty:
        # Fallback: return the latest available day in dataset
        last_date = str(ind_df["date_str"].iloc[-1])
        day_df = ind_df[ind_df["date_str"] == last_date]
        date = last_date

    candles = []
    for _, r in day_df.iterrows():
        ts = int(r["timestamp"].timestamp())
        candles.append(
            {
                "time": ts,
                "time_str": r["time_str"],
                "open": round(float(r["open"]), 2),
                "high": round(float(r["high"]), 2),
                "low": round(float(r["low"]), 2),
                "close": round(float(r["close"]), 2),
                "volume": int(r["volume"]),
                "vwap": round(float(r["vwap"]), 2),
                "ema_13": round(float(r["ema_13"]), 2),
                "ema_50": round(float(r["ema_50"]), 2),
                "ema_200": round(float(r["ema_200"]), 2),
                "stoch_k": round(float(r["stoch_k"]), 2),
                "stoch_d": round(float(r["stoch_d"]), 2),
                "pa_pattern": str(r["pa_pattern"]),
                "signal_ce": bool(r["signal_ce"]),
                "signal_pe": bool(r["signal_pe"]),
                "gap_pct": round(float(r["gap_pct"]), 2),
                "gap_type": str(r["gap_type"]),
            }
        )

    latest_run = get_latest_backtest_run()
    day_trades = []
    if latest_run:
        day_trades = [t for t in latest_run["trades"] if t["date"] == date]

    option_candles = []
    option_symbol = None
    option_strike_label = None
    option_data_source = None

    if day_trades:
        t0 = day_trades[0]
        option_symbol = t0.get("option_symbol")
        option_strike_label = t0.get("option_strike_label")
        option_data_source = t0.get("option_data_source")
        if option_symbol:
            cached_mem = _OPTION_CANDLE_CACHE.get((date, option_symbol))
            if cached_mem is not None:
                opt_df, option_data_source = cached_mem
                for _, orow in opt_df.iterrows():
                    option_candles.append(
                        {
                            "time": int(orow["timestamp"].timestamp()),
                            "time_str": orow["time_str"],
                            "open": round(float(orow["open"]), 2),
                            "high": round(float(orow["high"]), 2),
                            "low": round(float(orow["low"]), 2),
                            "close": round(float(orow["close"]), 2),
                            "volume": int(orow["volume"]),
                            "vwap": round(float(orow["vwap"]), 2),
                            "ema_5": round(float(orow["ema_5"]), 2),
                            "ema_13": round(float(orow["ema_13"]), 2),
                        }
                    )
            else:
                cached_db = get_cached_option_candles(option_symbol, date)
                if cached_db is not None and cached_db.get("candles"):
                    option_data_source = cached_db["data_source"]
                    option_candles = cached_db["candles"]
                else:
                    fyers_client = get_fyers_client_if_connected()
                    atm_strike = int(t0.get("atm_strike") or round(t0["entry_spot"] / 50) * 50)
                    _, opt_df, option_data_source = fetch_option_candles_for_signal(
                        trade_date=date,
                        atm_spot_strike=atm_strike,
                        side=t0["side"],
                        futures_day_df=day_df,
                        fyers=fyers_client,
                    )
                    _OPTION_CANDLE_CACHE[(date, option_symbol)] = (opt_df, option_data_source)
                    for _, orow in opt_df.iterrows():
                        option_candles.append(
                            {
                                "time": int(orow["timestamp"].timestamp()),
                                "time_str": orow["time_str"],
                                "open": round(float(orow["open"]), 2),
                                "high": round(float(orow["high"]), 2),
                                "low": round(float(orow["low"]), 2),
                                "close": round(float(orow["close"]), 2),
                                "volume": int(orow["volume"]),
                                "vwap": round(float(orow["vwap"]), 2),
                                "ema_5": round(float(orow["ema_5"]), 2),
                                "ema_13": round(float(orow["ema_13"]), 2),
                            }
                        )

    pattern_analysis = detect_8_candlestick_patterns(day_df)

    return {
        "date": date,
        "underlying": underlying,
        "gap_pct": candles[0]["gap_pct"] if candles else 0.0,
        "gap_type": candles[0]["gap_type"] if candles else "Flat",
        "candles": candles,
        "trades": day_trades,
        "option_symbol": option_symbol,
        "option_strike_label": option_strike_label,
        "option_data_source": option_data_source,
        "option_candles": option_candles,
        "candlestick_patterns": pattern_analysis,
    }


@app.get("/api/backtest/export/csv")
def export_backtest_csv() -> StreamingResponse:
    latest = get_latest_backtest_run()
    if not latest:
        raise HTTPException(status_code=404, detail="No backtest run found.")

    output = io.StringIO()
    trades = latest["trades"]
    fieldnames = [
        "id",
        "date",
        "side",
        "option_strike_label",
        "option_symbol",
        "trigger_setup",
        "gap_pct",
        "gap_type",
        "entry_time",
        "entry_spot",
        "option_entry",
        "option_sl",
        "option_target",
        "exit_time",
        "exit_spot",
        "option_exit",
        "exit_reason",
        "lot_size",
        "gross_pnl",
        "costs",
        "net_pnl",
    ]
    writer = csv.DictWriter(output, fieldnames=fieldnames)
    writer.writeheader()
    for t in trades:
        writer.writerow({k: t.get(k, "") for k in fieldnames})

    output.seek(0)
    filename = f"pj_backtest_{latest['underlying'].replace(':', '_')}.csv"
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/backtest/export/xlsx")
def export_backtest_xlsx() -> StreamingResponse:
    latest = get_latest_backtest_run()
    if not latest:
        raise HTTPException(status_code=404, detail="No backtest run found.")

    try:
        import openpyxl
        from openpyxl.styles import Font, PatternFill
    except ImportError:
        return export_backtest_csv()

    wb = openpyxl.Workbook()
    ws_sum = wb.active
    ws_sum.title = "Summary"
    header_fill = PatternFill(start_color="111827", end_color="111827", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)

    ws_sum.append(["Metric", "Value"])
    for cell in ws_sum[1]:
        cell.fill = header_fill
        cell.font = header_font

    for k, v in latest["summary"].items():
        ws_sum.append([k.replace("_", " ").title(), v])

    ws_trades = wb.create_sheet("Trades")
    cols = [
        "ID", "Date", "Side", "Setup Trigger", "Gap %", "Gap Type",
        "Entry Time", "Entry Spot", "SL Spot", "Trailing SL", "Target Spot",
        "Exit Time", "Exit Spot", "Exit Reason", "Lot Size",
        "Gross PnL", "Costs", "Net PnL",
    ]
    ws_trades.append(cols)
    for cell in ws_trades[1]:
        cell.fill = header_fill
        cell.font = header_font

    for t in latest["trades"]:
        ws_trades.append([
            t.get("id"), t.get("date"), t.get("side"), t.get("trigger_setup"),
            t.get("gap_pct"), t.get("gap_type"), t.get("entry_time"),
            t.get("entry_spot"), t.get("sl_spot"), t.get("trailing_sl_spot"),
            t.get("target_spot"), t.get("exit_time"), t.get("exit_spot"),
            t.get("exit_reason"), t.get("lot_size"), t.get("gross_pnl"),
            t.get("costs"), t.get("net_pnl"),
        ])

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    filename = f"pj_backtest_{latest['underlying'].replace(':', '_')}.xlsx"
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ---------------------------------------------------------------------------
# Live / Paper Scanner Endpoints
# ---------------------------------------------------------------------------

@app.get("/api/market/live-header")
def market_live_header() -> dict[str, Any]:
    """Return live NIFTY 50, SENSEX, and active NIFTY FUT quotes in 1 fyers.quotes() call."""
    return get_live_header_quotes()


@app.get("/api/admin/db/stats")
def admin_db_stats() -> dict[str, Any]:
    """Return active database mode (LOCAL_SQLITE or TURSO_CLOUD) and cached table counts."""
    return get_db_stats()


@app.post("/api/admin/db/import-sqlite")
async def admin_db_import_sqlite(file: UploadFile = File(...)) -> dict[str, Any]:
    """Upload a local pj_algo.db (or gzipped .db.gz) SQLite file and upsert its cached tables."""
    if not file.filename or not file.filename.endswith((".db", ".sqlite", ".sqlite3", ".gz")):
        raise HTTPException(status_code=400, detail="Please upload a valid .db / .sqlite / .db.gz file.")
    tmp_path = ""
    try:
        content = await file.read()
        if content[:2] == b"\x1f\x8b" or file.filename.endswith(".gz"):
            content = gzip.decompress(content)
        with tempfile.NamedTemporaryFile(delete=False, suffix=".db") as tmp:
            tmp.write(content)
            tmp_path = tmp.name
        return import_sqlite_file(tmp_path)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Failed to import SQLite cache: {exc}") from exc
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


class DbImportBatchRequest(BaseModel):
    table: str
    rows: list[dict[str, Any]]


@app.post("/api/admin/db/import-batch")
def admin_db_import_batch(req: DbImportBatchRequest) -> dict[str, Any]:
    """Upsert a JSON batch of cached rows into the active DB (chunk-safe for Vercel 4.5MB limit)."""
    try:
        return import_cache_batch(req.table, req.rows)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/scanner/status")
def scanner_status(
    underlying: str | None = Query(default=None),
    max_trades_per_day: int = Query(default=2, ge=1, le=5),
    stop_after_first_win: bool = Query(default=True),
) -> dict[str, Any]:
    if not underlying:
        underlying = get_current_nifty_futures_symbol()
    _SCANNER_STATE["underlying"] = underlying
    cfg = StrategyConfig(
        underlying=underlying,
        max_trades_per_day=max_trades_per_day,
        lot_size=get_default_lot_size(underlying),
        risk_reward_ratio=1.3,
    )
    tick = evaluate_live_scanner_tick(
        underlying=underlying,
        mode=_SCANNER_STATE["mode"],
        config=cfg,
        stop_after_first_win=stop_after_first_win,
    )
    all_trades = list_live_trades(limit=50)
    today_str = datetime.now(IST).strftime("%Y-%m-%d")
    today_trades = [t for t in all_trades if str(t["entry_time"]).startswith(today_str)]
    today_pnl = round(sum(float(t.get("net_pnl") or 0.0) for t in today_trades), 2)
    return {
        **tick,
        "daily_trade_count": len(today_trades),
        "max_trades_per_day": max_trades_per_day,
        "stop_after_first_win": stop_after_first_win,
        "daily_pnl": today_pnl,
        "daily_loss_limit": 2000.0,
        "recent_trades": all_trades,
    }


@app.post("/api/scanner/tick")
def scanner_tick(
    underlying: str | None = Query(default=None),
    max_trades_per_day: int = Query(default=2, ge=1, le=5),
    stop_after_first_win: bool = Query(default=True),
) -> dict[str, Any]:
    return scanner_status(
        underlying=underlying,
        max_trades_per_day=max_trades_per_day,
        stop_after_first_win=stop_after_first_win,
    )


@app.post("/api/scanner/mode")
def set_scanner_mode(req: ScannerModeRequest) -> dict[str, Any]:
    _SCANNER_STATE["mode"] = req.mode
    _SCANNER_STATE["underlying"] = req.underlying
    return {"mode": _SCANNER_STATE["mode"], "underlying": _SCANNER_STATE["underlying"]}


@app.post("/api/scanner/square-off")
def emergency_square_off(underlying: str | None = Query(default=None)) -> dict[str, Any]:
    closed = square_off_all_positions(underlying=underlying, mode=_SCANNER_STATE["mode"])
    return {"squared_off_count": len(closed), "closed": closed}


@app.get("/api/scanner/trades")
def get_scanner_trades() -> dict[str, Any]:
    return {"trades": list_live_trades(limit=100), "open": get_open_live_trades()}


# ---------------------------------------------------------------------------
# Expired Options Backtester Endpoints (fyers-apiv3 Expired F&O + V4 Pine Port)
# ---------------------------------------------------------------------------

class ExpiredContractSelection(BaseModel):
    symbol: str
    expiry_date: str
    range_from: str
    range_to: str
    strike: float | None = None
    option_type: str | None = None


class ExpiredBacktestRequest(BaseModel):
    underlying: str = "NSE:NIFTY50-INDEX"
    resolution: str = "5"
    contracts: list[ExpiredContractSelection]
    params: dict[str, Any] = Field(default_factory=dict)


@app.get("/api/expired-bt/quota")
def expired_bt_quota() -> dict[str, Any]:
    return get_expired_quota_status()


@app.get("/api/expired-bt/expiries")
def expired_bt_expiries(
    symbol: str = Query(default="NSE:NIFTY50-INDEX"),
    range_from: str = Query(...),
    range_to: str = Query(...),
) -> dict[str, Any]:
    try:
        return fetch_expiry_dates_v3(symbol=symbol, range_from=range_from, range_to=range_to)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/expired-bt/contracts")
def expired_bt_contracts(
    symbol: str = Query(default="NSE:NIFTY50-INDEX"),
    expiry_date: str = Query(...),
    option_type: str = Query(default="ALL"),
) -> dict[str, Any]:
    try:
        return fetch_expired_contracts_v3(
            symbol=symbol,
            expiry_date=expiry_date,
            option_type=option_type,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/expired-bt/run")
def expired_bt_run(req: ExpiredBacktestRequest) -> dict[str, Any]:
    try:
        return run_expired_options_backtest(req.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class ScanTradingDaysRequest(BaseModel):
    underlying: str = "NSE:NIFTY50-INDEX"
    range_from: str
    range_to: str
    resolution: str = "5"
    direction_mode: str = "VWAP_MORNING_BO"
    strike_offset: int = 0


class ExpiredBatchBacktestRequest(BaseModel):
    underlying: str = "NSE:NIFTY50-INDEX"
    resolution: str = "5"
    side_mode: str = "V11_GUIDED"
    plan_mode: str = "PRIME"
    skip_neutral_days: bool = True
    max_uncached_calls: int | None = None
    days: list[dict[str, Any]]
    params: dict[str, Any] = Field(default_factory=dict)


@app.post("/api/expired-bt/scan-days")
def expired_bt_scan_days(req: ScanTradingDaysRequest) -> dict[str, Any]:
    try:
        return scan_trading_days_v3(
            underlying=req.underlying,
            range_from=req.range_from,
            range_to=req.range_to,
            resolution=req.resolution,
            direction_mode=req.direction_mode,
            strike_offset=req.strike_offset,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/expired-bt/run-batch")
def expired_bt_run_batch(req: ExpiredBatchBacktestRequest) -> dict[str, Any]:
    try:
        return run_expired_batch_backtest(req.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
