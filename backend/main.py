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
    compute_v4_option_indicators,
    fetch_expired_contracts_v3,
    fetch_expiry_dates_v3,
    get_expired_quota_status,
    get_fib916_chart_candles,
    get_fib916_prepare_status,
    pause_fib916_prepare_job,
    resume_fib916_prepare_job,
    retry_fib916_prepare_failed,
    cancel_fib916_prepare_job,
    start_fib916_prepare_job,
    run_expired_batch_backtest,
    run_expired_options_backtest,
    scan_trading_days_v3,
)
from option_vwap_v4 import run_option_vwap_v4_backtest
from database import (
    get_cached_expired_daily,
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
from class7_service import (
    get_class7_chart_candles,
    get_class7_prepare_status,
    retry_class7_prepare_failed,
    run_class7_backtest,
    scan_class7_days,
    start_class7_prepare_job,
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
    strategy_id: str = Field(default="OPTION_VWAP_V5", pattern="^(AG_VWAP_PA|CANDLE_8_V2|OPTION_VWAP_V4|OPTION_VWAP_V5)$")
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


def _get_git_commit_short() -> str:
    try:
        import subprocess
        out = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=os.path.dirname(os.path.abspath(__file__)),
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
        return out.decode("utf-8").strip() or "unknown"
    except Exception:
        return "unknown"


_BACKEND_GIT_COMMIT = _get_git_commit_short()
_FIB916_SCHEMA_VERSION = "2026-01-fib916-v2"


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "timestamp": datetime.now(IST).isoformat(),
        "git_commit": _BACKEND_GIT_COMMIT,
        "fib916_schema_version": _FIB916_SCHEMA_VERSION,
    }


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

    if req.strategy_id == "OPTION_VWAP_V5":
        _set_prog(15, "Loading cached scanned days (0 API calls)...")
        spot_idx = "BSE:SENSEX-INDEX" if "SENSEX" in req.underlying.upper() else "NSE:NIFTY50-INDEX"
        scan_from = req.start_date or "2026-01-01"
        scan_to = req.end_date or datetime.now(IST).strftime("%Y-%m-%d")
        scan_res = scan_trading_days_v3(
            spot_idx,
            scan_from,
            scan_to,
            direction_mode="VWAP_MORNING_BO",
            strike_offset=0,
        )
        cached_days = [
            d for d in (scan_res.get("days") or [])
            if d.get("ce_cached") or d.get("pe_cached") or d.get("is_active")
        ]
        _set_prog(45, f"Running PJ Option VWAP V5 on {len(cached_days)} cached days...")
        batch = run_expired_batch_backtest(
            {
                "underlying": spot_idx,
                "resolution": "5",
                "days": cached_days,
                "side_mode": "V11_GUIDED",
                "plan_mode": "PRIME",
                "skip_neutral_days": True,
                "max_uncached_calls": 0,
                "params": {
                    "start_hour": 9,
                    "start_min": 19,
                    "end_hour": 11,
                    "end_min": 30,
                    "max_trades_per_day": 2,
                    "stop_after_first_win": True,
                    "rr_ratio": 1.3,
                    "be_trigger_r": 1.0,
                    "vwap_body_pct": 0.40,
                    "close_top_pct": 0.40,
                    "min_sl_pts": 6.0,
                    "max_sl_pts": 21.0,
                    "allow_wick_vwap_cut": True,
                    "require_futures_vwap": True,
                    "futures_vwap_mode": "SIDE",
                    "require_spot_or_breakout": False,
                    "book_partial_at_1r": False,
                    "lock_half_r_at_1r": False,
                    "lot_size": req.lot_size,
                },
            }
        )
        b_trades = batch.get("trades") or []
        b_sum = batch.get("summary") or {}
        sorted_trades = sorted(b_trades, key=lambda t: f"{t.get('date', '')} {t.get('entry_time', '')}")

        eq = float(req.capital)
        peak = eq
        max_dd = 0.0
        daily_map: dict[str, float] = {}
        monthly_map: dict[str, float] = {}
        mapped_trades: list[dict[str, Any]] = []

        for idx_t, t in enumerate(sorted_trades, start=1):
            pnl = float(t.get("pnl") or 0.0)
            d_str = str(t.get("date") or "")
            e_time_str = str(t.get("entry_time") or "09:19")
            x_time_str = str(t.get("exit_time") or "15:15")
            try:
                e_ts = int(datetime.strptime(f"{d_str} {e_time_str[:5]}", "%Y-%m-%d %H:%M").replace(tzinfo=IST).timestamp())
            except Exception:
                e_ts = 0
            try:
                x_ts = int(datetime.strptime(f"{d_str} {x_time_str[:5]}", "%Y-%m-%d %H:%M").replace(tzinfo=IST).timestamp())
            except Exception:
                x_ts = e_ts
            daily_map[d_str] = daily_map.get(d_str, 0.0) + pnl
            ym = d_str[:7]
            if ym:
                monthly_map[ym] = monthly_map.get(ym, 0.0) + pnl
            mapped_trades.append(
                {
                    "id": idx_t,
                    "date": d_str,
                    "side": str(t.get("option_type") or "CE"),
                    "option_symbol": str(t.get("option_symbol") or ""),
                    "option_strike_label": f"{t.get('strike')} {t.get('option_type')}" if t.get("strike") else f"BUY {t.get('option_type', 'CE')}",
                    "option_data_source": "EXPIRED_FNO_CACHE",
                    "trigger_setup": f"V5 {t.get('setup', 'VWAP Cut')}",
                    "gap_pct": 0.0,
                    "gap_type": "V5 Real Opt",
                    "entry_time": f"{d_str} {e_time_str}",
                    "entry_ts": e_ts,
                    "entry_spot": float(t.get("entry_price") or 0.0),
                    "entry_option_price": float(t.get("entry_price") or 0.0),
                    "option_entry": float(t.get("entry_price") or 0.0),
                    "option_sl": float(t.get("sl_price") or 0.0),
                    "option_target": float(t.get("target_price") or 0.0),
                    "option_exit": float(t.get("exit_price") or 0.0),
                    "sl_spot": float(t.get("sl_price") or 0.0),
                    "trailing_sl_spot": float(t.get("sl_price") or 0.0),
                    "target_spot": float(t.get("target_price") or 0.0),
                    "exit_time": f"{d_str} {x_time_str}",
                    "exit_ts": x_ts,
                    "exit_spot": float(t.get("exit_price") or 0.0),
                    "exit_option_price": float(t.get("exit_price") or 0.0),
                    "exit_reason": str(t.get("exit_reason") or ""),
                    "lot_size": req.lot_size,
                    "gross_pnl": round(pnl, 2),
                    "costs": 0.0,
                    "net_pnl": round(pnl, 2),
                    "sl_method": "V5 Option SL [6,21]",
                }
            )

        equity_curve: list[dict[str, Any]] = []
        for d_str in sorted(daily_map.keys()):
            dpnl = round(daily_map[d_str], 2)
            eq = round(eq + dpnl, 2)
            peak = max(peak, eq)
            dd = round(peak - eq, 2)
            max_dd = max(max_dd, dd)
            equity_curve.append({"date": d_str, "equity": eq, "daily_pnl": dpnl, "drawdown": dd})

        monthly_pnl = [{"month": m, "pnl": round(v, 2)} for m, v in sorted(monthly_map.items())]
        net_pnl = round(float(b_sum.get("net_pnl") or 0.0), 2)
        final_cap = round(float(req.capital) + net_pnl, 2)
        trading_days = len(daily_map)
        summary = {
            "initial_capital": round(float(req.capital), 2),
            "final_capital": final_cap,
            "net_pnl": net_pnl,
            "net_pnl_pct": round((net_pnl / float(req.capital)) * 100.0, 2) if req.capital else 0.0,
            "win_rate": float(b_sum.get("win_rate") or 0.0),
            "profit_factor": float(b_sum.get("profit_factor") or 0.0),
            "max_drawdown": round(float(b_sum.get("max_drawdown") or max_dd), 2),
            "max_drawdown_pct": round((float(b_sum.get("max_drawdown") or max_dd) / float(req.capital)) * 100.0, 2) if req.capital else 0.0,
            "total_trades": int(b_sum.get("total_trades") or len(mapped_trades)),
            "winning_trades": int(b_sum.get("winning_trades") or 0),
            "losing_trades": int(b_sum.get("losing_trades") or 0),
            "avg_daily_pnl": round(net_pnl / max(1, trading_days), 2),
            "trading_days": trading_days,
        }
        data_source = "REAL_CACHED_OPTIONS"
        run_id = save_backtest_run(
            underlying=req.underlying,
            data_source=data_source,
            params=req.model_dump(),
            summary=summary,
            equity_curve=equity_curve,
            monthly_pnl=monthly_pnl,
            trades=mapped_trades,
        )
        _set_prog(100, "Backtest completed")
        return {
            "run_id": run_id,
            "underlying": req.underlying,
            "data_source": data_source,
            "params": req.model_dump(),
            "summary": summary,
            "equity_curve": equity_curve,
            "monthly_pnl": monthly_pnl,
            "trades": mapped_trades,
        }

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
    elif req.strategy_id == "AG_VWAP_PA":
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
    else:
        raise HTTPException(status_code=400, detail=f"Unsupported strategy_id: {req.strategy_id}")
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
                    exp_daily = get_cached_expired_daily(option_symbol, "5", date)
                    if exp_daily:
                        opt_df = compute_v4_option_indicators(exp_daily, {})
                        if not opt_df.empty:
                            opt_df["ema_5"] = opt_df["close"].ewm(span=5, adjust=False).mean()
                            opt_df["ema_13"] = opt_df["close"].ewm(span=13, adjust=False).mean()
                            option_data_source = "EXPIRED_FNO_CACHE"
                            for _, orow in opt_df.iterrows():
                                option_candles.append(
                                    {
                                        "time": int(orow["timestamp"].timestamp()),
                                        "time_str": orow["timestamp"].strftime("%H:%M"),
                                        "open": round(float(orow["open"]), 2),
                                        "high": round(float(orow["high"]), 2),
                                        "low": round(float(orow["low"]), 2),
                                        "close": round(float(orow["close"]), 2),
                                        "volume": int(orow.get("volume", 0) or 0),
                                        "vwap": round(float(orow.get("opt_vwap", orow["close"])), 2),
                                        "ema_5": round(float(orow["ema_5"]), 2),
                                        "ema_13": round(float(orow["ema_13"]), 2),
                                    }
                                )
                    if not option_candles:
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
    strategy_id: str = "OPTION_VWAP_V5"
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


class Fib916ChartRequest(BaseModel):
    underlying: str = "NSE:NIFTY50-INDEX"
    date: str
    expiry_date: str
    strike: float
    option_type: str


@app.post("/api/expired-bt/fib916-chart")
def expired_bt_fib916_chart(req: Fib916ChartRequest) -> dict[str, Any]:
    try:
        return get_fib916_chart_candles(req.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


class PrepareDataRequest(BaseModel):
    underlying: str = "NSE:NIFTY50-INDEX"
    days: list[dict[str, Any]]


@app.post("/api/expired-bt/prepare-data/start")
def expired_bt_prepare_start(req: PrepareDataRequest) -> dict[str, Any]:
    try:
        return start_fib916_prepare_job(req.underlying, req.days)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/api/expired-bt/prepare-data/status")
def expired_bt_prepare_status() -> dict[str, Any]:
    return get_fib916_prepare_status()


@app.post("/api/expired-bt/prepare-data/pause")
def expired_bt_prepare_pause() -> dict[str, Any]:
    return pause_fib916_prepare_job()


@app.post("/api/expired-bt/prepare-data/resume")
def expired_bt_prepare_resume() -> dict[str, Any]:
    return resume_fib916_prepare_job()


@app.post("/api/expired-bt/prepare-data/cancel")
def expired_bt_prepare_cancel() -> dict[str, Any]:
    return cancel_fib916_prepare_job()


@app.post("/api/expired-bt/prepare-data/retry-failed")
def expired_bt_prepare_retry() -> dict[str, Any]:
    try:
        return retry_fib916_prepare_failed()
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


# ---------------------------------------------------------------------------
# 916 Fibonacci - Class 7 Endpoints (Independent)
# ---------------------------------------------------------------------------


@app.post("/api/class7/scan-days")
def class7_scan_days(payload: dict[str, Any]) -> dict[str, Any]:
    try:
        return scan_class7_days(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/class7/run")
def class7_run(payload: dict[str, Any]) -> dict[str, Any]:
    try:
        return run_class7_backtest(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/class7/chart")
def class7_chart(payload: dict[str, Any]) -> dict[str, Any]:
    try:
        return get_class7_chart_candles(payload)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/class7/prepare-data/start")
def class7_prepare_start(payload: dict[str, Any]) -> dict[str, Any]:
    try:
        return start_class7_prepare_job(payload)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/api/class7/prepare-data/status")
def class7_prepare_status() -> dict[str, Any]:
    return get_class7_prepare_status()


@app.post("/api/class7/prepare-data/retry-failed")
def class7_prepare_retry() -> dict[str, Any]:
    try:
        return retry_class7_prepare_failed()
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
