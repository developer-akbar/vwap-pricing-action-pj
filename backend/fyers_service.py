"""Fyers API v3 integration & live/paper scanner service."""

from __future__ import annotations

import calendar
import tempfile
import time as time_mod
from datetime import date, datetime, time, timedelta
from typing import Any

import pandas as pd
import requests

from database import (
    close_live_trade,
    get_cached_option_candles,
    get_cached_underlying_5m,
    get_fyers_config,
    get_open_live_trades,
    insert_live_trade,
    list_live_trades,
    save_cached_option_candles,
    save_cached_underlying_5m,
    save_fyers_token,
    update_live_trade_trailing_sl,
)
from strategy_engine import (
    IST,
    StrategyConfig,
    compute_indicators,
    compute_option_indicators,
    generate_synthetic_1y_data,
    get_default_lot_size,
    simulate_option_5m_candles,
)

try:
    from fyers_apiv3 import fyersModel
except ImportError:  # pragma: no cover
    fyersModel = None


def _last_tuesday_of_month(year: int, month: int) -> date:
    """Return the last Tuesday of the given year and month (NSE monthly expiry)."""
    last_day = calendar.monthrange(year, month)[1]
    d = date(year, month, last_day)
    # Tuesday is weekday() == 1
    offset = (d.weekday() - 1) % 7
    return d - timedelta(days=offset)


def get_current_nifty_futures_symbol(ref_date: date | None = None) -> str:
    """Resolve the active current-month Nifty Futures symbol with automatic monthly rollover.

    Rolls over to the next month's contract after the last Tuesday of the month:
    e.g., NSE:NIFTY26DECFUT through Dec 29, 2026 -> NSE:NIFTY27JANFUT on Dec 30, 2026.
    """
    today = ref_date or datetime.now(IST).date()
    expiry = _last_tuesday_of_month(today.year, today.month)
    if today > expiry:
        if today.month == 12:
            target_year, target_month = today.year + 1, 1
        else:
            target_year, target_month = today.year, today.month + 1
    else:
        target_year, target_month = today.year, today.month

    yy = f"{target_year % 100:02d}"
    mmm = calendar.month_abbr[target_month].upper()
    return f"NSE:NIFTY{yy}{mmm}FUT"


def _build_session_model(app_id: str, secret_key: str, redirect_uri: str):
    if fyersModel is None:
        raise RuntimeError("fyers-apiv3 package is not installed.")
    return fyersModel.SessionModel(
        client_id=app_id,
        secret_key=secret_key,
        redirect_uri=redirect_uri,
        response_type="code",
        grant_type="authorization_code",
    )


def _build_fyers_client(app_id: str, access_token: str):
    if fyersModel is None:
        raise RuntimeError("fyers-apiv3 package is not installed.")
    return fyersModel.FyersModel(
        client_id=app_id,
        is_async=False,
        token=access_token,
        log_path=tempfile.gettempdir().rstrip("/\\") + "/",
    )


def generate_login_url(app_id: str, secret_key: str, redirect_uri: str) -> str:
    """Generate the Fyers OAuth v3 login URL."""
    session = _build_session_model(app_id, secret_key, redirect_uri)
    return session.generate_authcode()


def exchange_auth_code(auth_code: str) -> dict[str, Any]:
    """Exchange Fyers auth_code for daily access_token and persist it."""
    cfg = get_fyers_config()
    if not cfg.get("app_id") or not cfg.get("secret_key"):
        raise ValueError("Fyers App ID and Secret Key must be saved first.")

    session = _build_session_model(
        cfg["app_id"],
        cfg["secret_key"],
        cfg["redirect_uri"],
    )
    session.set_token(auth_code.strip())
    resp = session.generate_token()
    if not isinstance(resp, dict) or not resp.get("access_token"):
        raise RuntimeError(f"Fyers token exchange failed: {resp}")

    access_token = resp["access_token"]
    profile_name = None
    try:
        client = _build_fyers_client(cfg["app_id"], access_token)
        prof = client.get_profile()
        if isinstance(prof, dict) and prof.get("s") == "ok":
            profile_name = prof.get("data", {}).get("name")
    except Exception:
        pass

    updated = save_fyers_token(access_token, profile_name=profile_name)
    return {
        "connected": True,
        "profile_name": updated.get("profile_name"),
        "token_updated_at": updated.get("token_updated_at"),
    }


def test_fyers_connection() -> dict[str, Any]:
    """Verify the stored Fyers access_token by calling get_profile()."""
    cfg = get_fyers_config()
    if not cfg.get("app_id") or not cfg.get("access_token"):
        return {
            "connected": False,
            "message": "No Fyers credentials or access token configured. Using Demo Synthetic Data.",
        }

    try:
        client = _build_fyers_client(cfg["app_id"], cfg["access_token"])
        prof = client.get_profile()
        if isinstance(prof, dict) and prof.get("s") == "ok":
            data = prof.get("data", {})
            name = data.get("name") or data.get("fy_id") or "Fyers User"
            save_fyers_token(cfg["access_token"], profile_name=name)
            return {
                "connected": True,
                "profile_name": name,
                "fy_id": data.get("fy_id"),
                "message": "Connected to Fyers API v3",
            }
        return {
            "connected": False,
            "message": f"Fyers profile check failed: {prof.get('message', prof)}",
        }
    except Exception as exc:
        return {"connected": False, "message": str(exc)}


def fetch_1y_historical_candles(
    underlying: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    progress_cb: Any = None,
) -> tuple[pd.DataFrame, str]:
    """Fetch 5-minute historical candles from SQLite/Turso cache or FYERS (<=80d chunks), else synthetic fallback."""
    if not underlying:
        underlying = get_current_nifty_futures_symbol()

    end_dt = (
        datetime.strptime(end_date, "%Y-%m-%d").date()
        if end_date
        else datetime.now(IST).date()
    )
    start_dt = (
        datetime.strptime(start_date, "%Y-%m-%d").date()
        if start_date
        else end_dt - timedelta(days=365)
    )
    start_str = start_dt.strftime("%Y-%m-%d")
    end_str = end_dt.strftime("%Y-%m-%d")

    cached_rows = get_cached_underlying_5m(underlying, start_str, end_str)
    cfg = get_fyers_config()
    has_token = bool(cfg.get("app_id") and cfg.get("access_token"))

    # Use cached real candles if available (0 API calls), unless FYERS is connected and cache is sparse (<150 bars for >=10d)
    total_days = max(1, (end_dt - start_dt).days + 1)
    min_expected_bars = 150 if total_days >= 10 else 20
    if len(cached_rows) >= min_expected_bars or (cached_rows and not has_token):
        df = pd.DataFrame(
            cached_rows,
            columns=["epoch", "open", "high", "low", "close", "volume"],
        )
        df["timestamp"] = pd.to_datetime(df["epoch"], unit="s", utc=True).dt.tz_convert(IST)
        df = df[["timestamp", "open", "high", "low", "close", "volume"]].drop_duplicates("timestamp").sort_values("timestamp").reset_index(drop=True)
        return df, "FYERS_CACHED"

    if not has_token:
        df = generate_synthetic_1y_data(underlying=underlying)
        return df, "DEMO_SYNTHETIC"

    try:
        client = _build_fyers_client(cfg["app_id"], cfg["access_token"])
        total_chunks = max(1, (total_days + 79) // 80)
        all_candles: list[list[Any]] = []
        chunk_start = start_dt
        chunk_idx = 0
        while chunk_start <= end_dt:
            chunk_idx += 1
            if progress_cb is not None:
                progress_cb(chunk_idx, total_chunks)
            chunk_end = min(chunk_start + timedelta(days=79), end_dt)
            payload = {
                "symbol": underlying,
                "resolution": "5",
                "date_format": "1",
                "range_from": chunk_start.strftime("%Y-%m-%d"),
                "range_to": chunk_end.strftime("%Y-%m-%d"),
                "cont_flag": "1",
            }
            resp = client.history(data=payload)
            if isinstance(resp, dict) and resp.get("s") == "ok" and resp.get("candles"):
                all_candles.extend(resp["candles"])
            elif isinstance(resp, dict) and resp.get("s") == "error":
                raise RuntimeError(resp.get("message", "Fyers history error"))

            chunk_start = chunk_end + timedelta(days=1)
            if chunk_start <= end_dt:
                time_mod.sleep(1.0)

        if not all_candles:
            df = generate_synthetic_1y_data(underlying=underlying)
            return df, "DEMO_SYNTHETIC"

        df = pd.DataFrame(
            all_candles,
            columns=["epoch", "open", "high", "low", "close", "volume"],
        )
        df["timestamp"] = pd.to_datetime(df["epoch"], unit="s", utc=True).dt.tz_convert(IST)
        df = df[["timestamp", "open", "high", "low", "close", "volume"]].drop_duplicates("timestamp").sort_values("timestamp").reset_index(drop=True)

        # Cache by IST trade_date so repeat runs make 0 API calls
        grouped: dict[str, list[list[Any]]] = {}
        for c_row in all_candles:
            d_str = datetime.fromtimestamp(int(c_row[0]), tz=IST).strftime("%Y-%m-%d")
            grouped.setdefault(d_str, []).append(c_row)
        save_cached_underlying_5m(underlying, grouped)
        return df, "FYERS_LIVE"
    except Exception:
        if cached_rows:
            df = pd.DataFrame(
                cached_rows,
                columns=["epoch", "open", "high", "low", "close", "volume"],
            )
            df["timestamp"] = pd.to_datetime(df["epoch"], unit="s", utc=True).dt.tz_convert(IST)
            df = df[["timestamp", "open", "high", "low", "close", "volume"]].drop_duplicates("timestamp").sort_values("timestamp").reset_index(drop=True)
            return df, "FYERS_CACHED"
        df = generate_synthetic_1y_data(underlying=underlying)
        return df, "DEMO_SYNTHETIC"


def resolve_atm_option_symbol(underlying: str, spot_price: float, side: str) -> tuple[str, float]:
    """Resolve active weekly ATM CE/PE symbol via fyers.optionchain() or synthesize realistic symbol.

    Decouples Futures signal underlying (e.g. NSE:NIFTY26DECFUT) from option-chain underlying
    (NSE:NIFTY50-INDEX) so weekly CE/PE strikes resolve cleanly without Fyers API errors.
    """
    cfg = get_fyers_config()
    upper = underlying.upper()
    is_bank = "BANK" in upper
    strike_step = 100 if is_bank else 50
    atm_strike = int(round(spot_price / strike_step) * strike_step)
    optionchain_symbol = "NSE:BANKNIFTY-INDEX" if is_bank else "NSE:NIFTY50-INDEX"

    if cfg.get("app_id") and cfg.get("access_token"):
        try:
            client = _build_fyers_client(cfg["app_id"], cfg["access_token"])
            resp = client.optionchain(
                data={"symbol": optionchain_symbol, "strikecount": 3, "timestamp": ""}
            )
            if isinstance(resp, dict) and resp.get("s") == "ok":
                chains = resp.get("data", {}).get("optionsChain", [])
                for item in chains:
                    if (
                        int(item.get("strike_price", 0)) == atm_strike
                        and item.get("option_type") == side
                    ):
                        return str(item["symbol"]), float(item.get("ltp", 145.0))
        except Exception:
            pass

    prefix = "BANKNIFTY" if is_bank else "NIFTY"
    now_ist = datetime.now(IST)
    yy = now_ist.strftime("%y")
    mon = now_ist.strftime("%b").upper()
    est_ltp = round(165.0 if "BANK" in prefix else 128.0, 2)
    return f"NSE:{prefix}{yy}{mon}{atm_strike}{side}", est_ltp


fetch_one_year_data = fetch_1y_historical_candles
get_active_atm_option_symbol = resolve_atm_option_symbol


def get_fyers_client_if_connected():
    """Return an authenticated FyersModel client if credentials & token exist, else None."""
    cfg = get_fyers_config()
    if cfg.get("app_id") and cfg.get("access_token") and fyersModel is not None:
        return _build_fyers_client(cfg["app_id"], cfg["access_token"])
    return None


def resolve_option_symbol_for_date(
    fyers: Any,
    trade_date: str,
    atm_strike: int,
    side: str,
    optionchain_cache: dict[tuple[int, str], str] | None = None,
) -> str:
    """Resolve the Fyers option symbol for a given date, ATM strike, and side (CE/PE).

    Queries fyers.optionchain(symbol="NSE:NIFTY50-INDEX", strikecount=5) for active expiries
    and falls back to monthly {YY}{MMM}{STRIKE}{SIDE} formatting for historical dates.
    """
    dt = datetime.strptime(trade_date, "%Y-%m-%d").date()
    today_ist = datetime.now(IST).date()

    # For active/recent dates within 7 days of today, query live optionchain
    if fyers is not None and abs((today_ist - dt).days) <= 7:
        if optionchain_cache is not None and (atm_strike, side) in optionchain_cache:
            return optionchain_cache[(atm_strike, side)]
        try:
            resp = fyers.optionchain(
                data={"symbol": "NSE:NIFTY50-INDEX", "strikecount": 5, "timestamp": ""}
            )
            if isinstance(resp, dict) and resp.get("s") == "ok":
                chains = resp.get("data", {}).get("optionsChain", [])
                for item in chains:
                    s_price = item.get("strike_price")
                    o_type = item.get("option_type")
                    sym = item.get("symbol")
                    if s_price and o_type in ("CE", "PE") and sym and optionchain_cache is not None:
                        optionchain_cache[(int(s_price), str(o_type))] = str(sym)
                if optionchain_cache is not None and (atm_strike, side) in optionchain_cache:
                    return optionchain_cache[(atm_strike, side)]
        except Exception:
            pass

    yy = dt.strftime("%y")
    mmm = dt.strftime("%b").upper()
    return f"NSE:NIFTY{yy}{mmm}{atm_strike}{side}"


def fetch_option_5m_candles(
    fyers: Any,
    option_symbol: str,
    trade_date: str,
    futures_day_df: pd.DataFrame,
    atm_strike: int,
    side: str,
) -> tuple[pd.DataFrame, str]:
    """Fetch 5-minute historical OHLCV candles for an option symbol from Fyers,
    computing Option intraday VWAP & 5/13 EMA, or falling back to Gamma-adjusted simulation.
    """
    if fyers is not None:
        dt = datetime.strptime(trade_date, "%Y-%m-%d").date()
        yy = dt.strftime("%y")
        mmm = dt.strftime("%b").upper()
        candidates = [option_symbol]
        monthly_sym = f"NSE:NIFTY{yy}{mmm}{atm_strike}{side}"
        if monthly_sym not in candidates:
            candidates.append(monthly_sym)

        for sym in candidates:
            try:
                resp = fyers.history(
                    data={
                        "symbol": sym,
                        "resolution": "5",
                        "date_format": "1",
                        "range_from": trade_date,
                        "range_to": trade_date,
                        "cont_flag": "1",
                    }
                )
                if isinstance(resp, dict) and resp.get("s") == "ok" and resp.get("candles"):
                    odf = pd.DataFrame(
                        resp["candles"],
                        columns=["epoch", "open", "high", "low", "close", "volume"],
                    )
                    odf["timestamp"] = pd.to_datetime(
                        odf["epoch"], unit="s", utc=True
                    ).dt.tz_convert(IST)
                    odf = (
                        odf[["timestamp", "open", "high", "low", "close", "volume"]]
                        .drop_duplicates("timestamp")
                        .reset_index(drop=True)
                    )
                    return compute_option_indicators(odf), "FYERS_OPTION"
            except Exception:
                continue

    sim_df = simulate_option_5m_candles(futures_day_df, atm_strike=atm_strike, side=side)
    return sim_df, "SIMULATED_OPTION"


# ---------------------------------------------------------------------------
# Fyers v3 Expired F&O Data APIs & Spot Alignment
# ---------------------------------------------------------------------------

_EXPIRED_BASE = "https://api-t1.fyers.in/data/history/fno/expired"
_EXPIRY_CALENDAR_CACHE: dict[str, list[str]] = {}
_EXPIRY_CONTRACTS_CACHE: dict[tuple[str, str], list[dict[str, Any]]] = {}


def _fyers_auth_headers() -> dict[str, str] | None:
    cfg = get_fyers_config()
    if not cfg.get("app_id") or not cfg.get("access_token"):
        return None
    return {"Authorization": f"{cfg['app_id']}:{cfg['access_token']}"}


def get_expired_expiry_dates(
    symbol: str = "NSE:NIFTY50-INDEX",
    from_date: str | None = None,
    to_date: str | None = None,
) -> list[str]:
    """Fetch and cache expired F&O expiry dates from Fyers /data/history/fno/expired/expiry-dates."""
    headers = _fyers_auth_headers()
    if not headers:
        return []

    end_d = to_date or datetime.now(IST).date().strftime("%Y-%m-%d")
    start_d = from_date or (datetime.now(IST).date() - timedelta(days=380)).strftime("%Y-%m-%d")
    cache_key = f"{symbol}:{start_d}:{end_d}"
    if cache_key in _EXPIRY_CALENDAR_CACHE:
        return _EXPIRY_CALENDAR_CACHE[cache_key]

    try:
        resp = requests.get(
            f"{_EXPIRED_BASE}/expiry-dates",
            params={"symbol": symbol, "from_date": start_d, "to_date": end_d},
            headers=headers,
            timeout=15,
        )
        time_mod.sleep(1.3)
        data = resp.json()
        if isinstance(data, dict) and data.get("s") == "ok":
            raw_dates = data.get("data", {}).get("expiry_dates") or data.get("data", [])
            dates: list[str] = []
            for item in raw_dates:
                if isinstance(item, str):
                    dates.append(item[:10])
                elif isinstance(item, dict) and item.get("date"):
                    dates.append(str(item["date"])[:10])
            dates = sorted(set(dates))
            _EXPIRY_CALENDAR_CACHE[cache_key] = dates
            return dates
    except Exception:
        pass
    return []


def get_expired_contracts(
    symbol: str = "NSE:NIFTY50-INDEX",
    expiry_date: str = "",
) -> list[dict[str, Any]]:
    """Fetch and cache expired option contracts for an expiry from /underlying-symbols."""
    if not expiry_date:
        return []
    cache_key = (symbol, expiry_date)
    if cache_key in _EXPIRY_CONTRACTS_CACHE:
        return _EXPIRY_CONTRACTS_CACHE[cache_key]

    headers = _fyers_auth_headers()
    if not headers:
        return []

    try:
        resp = requests.get(
            f"{_EXPIRED_BASE}/underlying-symbols",
            params={"symbol": symbol, "expiry_date": expiry_date},
            headers=headers,
            timeout=15,
        )
        time_mod.sleep(1.3)
        data = resp.json()
        if isinstance(data, dict) and data.get("s") == "ok":
            contracts = data.get("data", {}).get("contracts", {})
            options = contracts.get("options", []) if isinstance(contracts, dict) else []
            normalized: list[dict[str, Any]] = []
            for item in options:
                if isinstance(item, dict):
                    normalized.append(item)
                elif isinstance(item, str):
                    normalized.append({"symbol": item})
            _EXPIRY_CONTRACTS_CACHE[cache_key] = normalized
            return normalized
    except Exception:
        pass
    return []


def get_expired_option_candles(
    option_symbol: str,
    range_from: str,
    range_to: str,
    resolution: str = "5",
) -> pd.DataFrame:
    """Fetch 5-minute expired option OHLCV + OI candles from /data/history/fno/expired/candles."""
    headers = _fyers_auth_headers()
    if not headers:
        return pd.DataFrame()

    try:
        resp = requests.get(
            f"{_EXPIRED_BASE}/candles",
            params={
                "symbol": option_symbol,
                "resolution": resolution,
                "date_format": "1",
                "range_from": range_from,
                "range_to": range_to,
                "include_oi": "1",
                "include_greeks": "1",
            },
            headers=headers,
            timeout=15,
        )
        time_mod.sleep(1.3)
        data = resp.json()
        if not isinstance(data, dict) or data.get("s") != "ok":
            return pd.DataFrame()
        candles = data.get("candles") or data.get("data", {}).get("candles") or []
        if not candles:
            return pd.DataFrame()

        cols = ["epoch", "open", "high", "low", "close", "volume"]
        if len(candles[0]) >= 7:
            cols.append("oi")
            extra_cols = [f"extra_{k}" for k in range(7, len(candles[0]))]
            cols.extend(extra_cols)
        odf = pd.DataFrame(candles, columns=cols)
        odf["timestamp"] = pd.to_datetime(odf["epoch"], unit="s", utc=True).dt.tz_convert(IST)
        keep = ["timestamp", "open", "high", "low", "close", "volume"] + (
            ["oi"] if "oi" in odf.columns else []
        )
        odf = odf[keep].drop_duplicates("timestamp").reset_index(drop=True)
        return compute_option_indicators(odf)
    except Exception:
        return pd.DataFrame()


def fetch_spot_5m_candles(
    spot_symbol: str = "NSE:NIFTY50-INDEX",
    start_date: str | None = None,
    end_date: str | None = None,
    progress_cb: Any = None,
) -> pd.DataFrame:
    """Fetch 5-minute Nifty 50 Spot candles for accurate ATM strike calculation."""
    df, _ = fetch_1y_historical_candles(
        underlying=spot_symbol,
        start_date=start_date,
        end_date=end_date,
        progress_cb=progress_cb,
    )
    return df


def _df_to_cache_records(opt_df: pd.DataFrame) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for _, r in opt_df.iterrows():
        records.append(
            {
                "time": int(r["timestamp"].timestamp()),
                "time_str": str(r["time_str"]),
                "open": round(float(r["open"]), 2),
                "high": round(float(r["high"]), 2),
                "low": round(float(r["low"]), 2),
                "close": round(float(r["close"]), 2),
                "volume": int(r["volume"]),
                "vwap": round(float(r["vwap"]), 2),
                "ema_5": round(float(r["ema_5"]), 2),
                "ema_13": round(float(r["ema_13"]), 2),
            }
        )
    return records


def _cache_records_to_df(records: list[dict[str, Any]]) -> pd.DataFrame:
    if not records:
        return pd.DataFrame()
    df = pd.DataFrame(records)
    df["timestamp"] = pd.to_datetime(df["time"], unit="s", utc=True).dt.tz_convert(IST)
    df["date"] = df["timestamp"].dt.date
    df["date_str"] = df["timestamp"].dt.strftime("%Y-%m-%d")
    df["time_obj"] = df["timestamp"].dt.time
    return df


def _match_expired_option_symbol(
    contracts: list[dict[str, Any]],
    atm_strike: int,
    side: str,
) -> str | None:
    strike_tag = f"{atm_strike}{side}"
    for c in contracts:
        sym = str(c.get("symbol") or c.get("ex_symbol") or "")
        if not sym:
            continue
        c_strike = c.get("strike_price") or c.get("strike")
        c_type = str(c.get("option_type") or c.get("opt_type") or "").upper()
        if c_strike is not None and int(float(c_strike)) == atm_strike and c_type == side:
            return sym
        if sym.upper().endswith(strike_tag):
            return sym
    return None


def fetch_option_candles_for_signal(
    trade_date: str,
    atm_spot_strike: int,
    side: str,
    futures_day_df: pd.DataFrame,
    spot_symbol: str = "NSE:NIFTY50-INDEX",
    fyers: Any = None,
    optionchain_cache: dict[tuple[int, str], str] | None = None,
) -> tuple[str, pd.DataFrame, str]:
    """Resolve and load 5m Option candles from SQLite cache, Fyers Expired API, or Active OptionChain.

    Falls back to Gamma-adjusted simulation only if Fyers is disconnected or returns no_data.
    """
    if fyers is None:
        fyers = get_fyers_client_if_connected()

    # 1. Check Expired F&O calendar if Fyers is connected
    expiry_dates = get_expired_expiry_dates(symbol=spot_symbol) if fyers is not None else []
    latest_expired = expiry_dates[-1] if expiry_dates else ""

    resolved_symbol: str | None = None
    is_expired_date = bool(latest_expired and trade_date <= latest_expired)

    if is_expired_date:
        target_expiry = next((d for d in expiry_dates if d >= trade_date), latest_expired)
        contracts = get_expired_contracts(symbol=spot_symbol, expiry_date=target_expiry)
        resolved_symbol = _match_expired_option_symbol(contracts, atm_spot_strike, side)

    if not resolved_symbol:
        resolved_symbol = resolve_option_symbol_for_date(
            fyers,
            trade_date,
            atm_spot_strike,
            side,
            optionchain_cache=optionchain_cache,
        )

    # 2. Check SQLite option_candles_cache first
    cached = get_cached_option_candles(resolved_symbol, trade_date)
    if cached is not None and cached.get("candles"):
        cdf = _cache_records_to_df(cached["candles"])
        if not cdf.empty:
            return resolved_symbol, cdf, cached["data_source"]

    # 3. Fetch from Fyers Expired F&O API (entire weekly span in 1 call) or Active history()
    if fyers is not None:
        if is_expired_date:
            exp_dt = datetime.strptime(target_expiry, "%Y-%m-%d").date()
            span_start = (exp_dt - timedelta(days=6)).strftime("%Y-%m-%d")
            span_df = get_expired_option_candles(resolved_symbol, span_start, target_expiry, resolution="5")
            if not span_df.empty:
                day_slice = pd.DataFrame()
                for d_str, g_df in span_df.groupby("date_str"):
                    g_clean = g_df.reset_index(drop=True)
                    save_cached_option_candles(
                        resolved_symbol, str(d_str), "FYERS_EXPIRED_OPTION", _df_to_cache_records(g_clean)
                    )
                    if str(d_str) == trade_date:
                        day_slice = g_clean
                if not day_slice.empty:
                    return resolved_symbol, day_slice, "FYERS_EXPIRED_OPTION"

        opt_df, src = fetch_option_5m_candles(
            fyers, resolved_symbol, trade_date, futures_day_df, atm_spot_strike, side
        )
        if src == "FYERS_OPTION" and not opt_df.empty:
            save_cached_option_candles(
                resolved_symbol, trade_date, "FYERS_OPTION", _df_to_cache_records(opt_df)
            )
            return resolved_symbol, opt_df, "FYERS_OPTION"

    # 4. Graceful fallback to Gamma-adjusted simulation (only if Fyers unavailable or no_data)
    sim_df = simulate_option_5m_candles(futures_day_df, atm_strike=atm_spot_strike, side=side)
    return resolved_symbol, sim_df, "SIMULATED_OPTION"


def place_fyers_intraday_order(symbol: str, qty: int, side_int: int = 1) -> str | None:
    """Place an INTRADAY MARKET order via fyers.place_order(). side_int: 1=BUY, -1=SELL."""
    cfg = get_fyers_config()
    if not cfg.get("app_id") or not cfg.get("access_token"):
        return None
    client = _build_fyers_client(cfg["app_id"], cfg["access_token"])
    resp = client.place_order(
        data={
            "symbol": symbol,
            "qty": qty,
            "type": 2,  # MARKET
            "side": side_int,
            "productType": "INTRADAY",
            "limitPrice": 0,
            "stopPrice": 0,
            "validity": "DAY",
            "disclosedQty": 0,
            "offlineOrder": False,
        }
    )
    if isinstance(resp, dict) and resp.get("s") == "ok":
        return str(resp.get("id"))
    raise RuntimeError(f"Fyers order failed: {resp}")


def _fetch_recent_5m_candles(symbol: str, days: int = 4) -> tuple[pd.DataFrame, str]:
    """Fetch recent 5m candles from Fyers (single chunk, no rate-limit sleep) or fallback to synthetic."""
    end_dt = datetime.now(IST).date()
    start_dt = end_dt - timedelta(days=days)
    df, src = fetch_1y_historical_candles(
        underlying=symbol,
        start_date=start_dt.strftime("%Y-%m-%d"),
        end_date=end_dt.strftime("%Y-%m-%d"),
    )
    if df is not None and not df.empty:
        df = df.sort_values("timestamp").reset_index(drop=True)
    return df, src


def _format_tv_option_symbol(fyers_symbol: str, underlying: str, atm_strike: int, side: str) -> str:
    """Convert FYERS option symbol (e.g. NSE:NIFTY26D2925500PE) to TradingView style (NIFTY29DEC25500PE)."""
    import re
    clean = fyers_symbol.split(":")[-1] if ":" in fyers_symbol else fyers_symbol
    # Match weekly format like NIFTY26D2925500PE or NIFTY26O0625500CE
    m_wk = re.match(r"^(NIFTY|BANKNIFTY|SENSEX)(\d{2})([A-Z])(\d{2})(\d+)(CE|PE)$", clean)
    month_map = {
        "1": "JAN", "2": "FEB", "3": "MAR", "4": "APR", "5": "MAY", "6": "JUN",
        "7": "JUL", "8": "AUG", "9": "SEP", "O": "OCT", "N": "NOV", "D": "DEC",
        "J": "JAN", "F": "FEB", "M": "MAR", "A": "APR",
    }
    if m_wk:
        root, _yy, m_code, dd, strike, opt_type = m_wk.groups()
        mmm = month_map.get(m_code, "DEC")
        return f"{root}{dd}{mmm}{strike}{opt_type}"
    m_mo = re.match(r"^(NIFTY|BANKNIFTY|SENSEX)(\d{2}[A-Z]{3}\d+(?:CE|PE))$", clean)
    if m_mo:
        return clean
    upper = underlying.upper()
    root = "BANKNIFTY" if "BANK" in upper else "SENSEX" if "SENSEX" in upper else "NIFTY"
    now_ist = datetime.now(IST)
    return f"{root}{now_ist.strftime('%d%b').upper()}{atm_strike}{side}"


def _compute_intraday_vwap_series(df: pd.DataFrame) -> pd.Series:
    """Compute session-anchored intraday VWAP (09:15 IST reset) using volume or H-L proxy."""
    if df.empty:
        return pd.Series(dtype=float)
    hlc3 = (df["high"].astype(float) + df["low"].astype(float) + df["close"].astype(float)) / 3.0
    vol = df["volume"].astype(float)
    rng = (df["high"].astype(float) - df["low"].astype(float)).clip(lower=0.05)
    eff_vol = vol.where(vol > 0, rng)
    dates = df["timestamp"].dt.date
    tpv = hlc3 * eff_vol
    cum_tpv = tpv.groupby(dates).cumsum()
    cum_vol = eff_vol.groupby(dates).cumsum()
    return (cum_tpv / cum_vol.replace(0, 1.0)).fillna(hlc3)


def _evaluate_v5_live_copilot(
    underlying: str,
    fut_df: pd.DataFrame,
    data_source: str,
    max_trades_per_day: int,
    stop_after_first_win: bool,
    today_trades: list[dict[str, Any]],
) -> dict[str, Any]:
    """Evaluate the validated 1-lot V5 two-chart Co-Pilot state on live Futures + ATM Option."""
    now_ist = datetime.now(IST)
    lot_size = get_default_lot_size(underlying)
    upper = underlying.upper()
    is_bank = "BANK" in upper
    is_sensex = "SENSEX" in upper
    strike_step = 100 if (is_bank or is_sensex) else 50
    spot_symbol = "NSE:BANKNIFTY-INDEX" if is_bank else "BSE:SENSEX-INDEX" if is_sensex else "NSE:NIFTY50-INDEX"

    fut_work = fut_df.copy()
    fut_work["fut_vwap"] = _compute_intraday_vwap_series(fut_work)
    latest_date = fut_work["timestamp"].dt.date.max()
    day_fut = fut_work[fut_work["timestamp"].dt.date == latest_date].copy().reset_index(drop=True)

    # 1. Morning Futures VWAP BIAS (09:20 - 09:50 IST) with reclaim/rejection flip
    morning_bias = "WAITING"
    breakout_time: str | None = None
    flip_count = 0
    last_dir: str | None = None
    for _, row in day_fut.iterrows():
        t = row["timestamp"].time()
        if t < time(9, 20) or t > time(9, 50):
            continue
        c = float(row["close"])
        o = float(row["open"])
        v = float(row["fut_vwap"])
        if c > v and c > o:
            if last_dir == "PUT":
                flip_count += 1
            last_dir = "CALL"
            breakout_time = row["timestamp"].strftime("%H:%M")
        elif c < v and c < o:
            if last_dir == "CALL":
                flip_count += 1
            last_dir = "PUT"
            breakout_time = row["timestamp"].strftime("%H:%M")

    is_today_session = latest_date == now_ist.date()
    past_bias_window = (not is_today_session) or (now_ist.time() >= time(9, 50))
    if flip_count >= 2:
        morning_bias = "NEUTRAL"
    elif last_dir in ("CALL", "PUT"):
        morning_bias = last_dir
    elif past_bias_window:
        morning_bias = "NEUTRAL"
    else:
        morning_bias = "WAITING"

    if morning_bias == "CALL":
        bias_badge = "CALL (Buy ATM CE)"
    elif morning_bias == "PUT":
        bias_badge = "PUT (Buy ATM PE)"
    elif morning_bias == "NEUTRAL":
        bias_badge = "NEUTRAL / CHOPPY (Skip Today)"
    else:
        bias_badge = "Waiting for 09:20–09:50 Breakout"

    latest_fut = day_fut.iloc[-1]
    fut_ltp = round(float(latest_fut["close"]), 2)
    fut_vwap = round(float(latest_fut["fut_vwap"]), 2)
    fut_vwap_side = "ABOVE" if fut_ltp > fut_vwap else "BELOW"

    # 2. Morning Spot 09:15 Open -> Auto-ATM Strike
    morning_spot_open = fut_ltp
    if data_source == "FYERS_LIVE":
        try:
            spot_df, spot_src = _fetch_recent_5m_candles(spot_symbol, days=3)
            if spot_src == "FYERS_LIVE" and not spot_df.empty:
                day_spot = spot_df[spot_df["timestamp"].dt.date == latest_date]
                if not day_spot.empty:
                    morning_spot_open = round(float(day_spot.iloc[0]["open"]), 2)
        except Exception:
            pass
    elif not day_fut.empty:
        morning_spot_open = round(float(day_fut.iloc[0]["open"]), 2)

    atm_strike = int(round(morning_spot_open / strike_step) * strike_step)
    if morning_bias == "NEUTRAL":
        target_side = "SKIP"
        opt_fyers_symbol = "SKIP"
        opt_tv_symbol = "SKIP"
        opt_chain_ltp = 0.0
    else:
        target_side = "PE" if morning_bias == "PUT" else "CE"
        opt_fyers_symbol, opt_chain_ltp = resolve_atm_option_symbol(underlying, morning_spot_open, target_side)
        opt_tv_symbol = _format_tv_option_symbol(opt_fyers_symbol, underlying, atm_strike, target_side)

    # 3. Live V5 Option Entry Scanner (09:19 - 11:30 IST)
    opt_ltp = round(opt_chain_ltp, 2)
    opt_vwap = opt_ltp
    opt_rsi = 50.0
    opt_atr = 10.0
    setup_type = "None"
    checks = {
        "futures_vwap_side": False,
        "option_vwap_cut": False,
        "body_min_40": False,
        "close_top_40": False,
        "atr_rsi_guard": True,
        "in_v5_window": time(9, 19) <= now_ist.time() <= time(11, 30),
    }
    v5_signal_active = False
    if opt_ltp > 0 and morning_bias not in ("NEUTRAL", "WAITING"):
        entry_price = opt_ltp
        sl_price = round(max(1.0, opt_ltp - 15.0), 2)
        risk_pts = round(entry_price - sl_price, 2)
        be_level = round(entry_price + risk_pts, 2)
        target_price = round(entry_price + 1.3 * risk_pts, 2)
    else:
        entry_price = 0.0
        sl_price = 0.0
        risk_pts = 0.0
        be_level = 0.0
        target_price = 0.0

    if data_source == "FYERS_LIVE" and morning_bias != "NEUTRAL" and "NSE:" in opt_fyers_symbol:
        try:
            opt_df, opt_src = _fetch_recent_5m_candles(opt_fyers_symbol, days=3)
            if opt_src == "FYERS_LIVE" and len(opt_df) >= 15:
                opt_df["opt_vwap"] = _compute_intraday_vwap_series(opt_df)
                tr = pd.concat(
                    [
                        opt_df["high"] - opt_df["low"],
                        (opt_df["high"] - opt_df["close"].shift(1)).abs(),
                        (opt_df["low"] - opt_df["close"].shift(1)).abs(),
                    ],
                    axis=1,
                ).max(axis=1)
                opt_df["opt_atr"] = tr.rolling(14, min_periods=1).mean()
                delta = opt_df["close"].diff()
                gain = delta.clip(lower=0.0).rolling(14, min_periods=1).mean()
                loss = (-delta.clip(upper=0.0)).rolling(14, min_periods=1).mean()
                rs = gain / loss.replace(0, 1e-6)
                opt_df["opt_rsi"] = 100.0 - (100.0 / (1.0 + rs))

                last_opt = opt_df.iloc[-1]
                o_o = float(last_opt["open"])
                o_h = float(last_opt["high"])
                o_l = float(last_opt["low"])
                o_c = float(last_opt["close"])
                o_v = float(last_opt["opt_vwap"])
                o_atr = max(float(last_opt["opt_atr"]), 1.0)
                o_rsi = float(last_opt["opt_rsi"])
                rng = max(o_h - o_l, 0.05)

                opt_ltp = round(o_c, 2)
                opt_vwap = round(o_v, 2)
                opt_atr = round(o_atr, 2)
                opt_rsi = round(o_rsi, 2)

                vwap_cut = o_o <= o_v and o_c > o_v
                wick_cut = o_l < o_v and o_c > o_v
                fut_side_ok = (target_side == "CE" and fut_ltp > fut_vwap) or (
                    target_side == "PE" and fut_ltp < fut_vwap
                )
                body_ok = o_c > o_o and ((o_c - o_o) / rng) >= 0.40
                close_top_ok = ((o_h - o_c) / rng) <= 0.40
                atr_rsi_ok = (o_c - o_v) <= 2.8 * o_atr and o_rsi <= 75.0

                checks["futures_vwap_side"] = fut_side_ok
                checks["option_vwap_cut"] = vwap_cut or wick_cut
                checks["body_min_40"] = body_ok
                checks["close_top_40"] = close_top_ok
                checks["atr_rsi_guard"] = atr_rsi_ok
                setup_type = "VWAP Cut" if vwap_cut else ("VWAP Wick Cut" if wick_cut else "None")

                raw_sl = min(o_l, o_v) - 1.0
                risk_pts = round(min(max(o_c - raw_sl, 6.0), 21.0), 2)
                entry_price = round(o_c, 2)
                sl_price = round(max(1.0, entry_price - risk_pts), 2)
                be_level = round(entry_price + risk_pts, 2)
                target_price = round(entry_price + 1.3 * risk_pts, 2)

                v5_signal_active = (
                    morning_bias in ("CALL", "PUT")
                    and checks["in_v5_window"]
                    and fut_side_ok
                    and (vwap_cut or wick_cut)
                    and body_ok
                    and close_top_ok
                    and atr_rsi_ok
                )
        except Exception:
            pass

    trades_today = len(today_trades)
    won_today = any(
        str(t.get("status")) != "OPEN" and float(t.get("net_pnl") or 0.0) > 0.0
        for t in today_trades
    )
    done_for_today = (stop_after_first_win and won_today) or (trades_today >= max_trades_per_day)

    if done_for_today:
        v5_signal_active = False

    return {
        "session_date": str(latest_date),
        "data_source": data_source,
        "morning_bias": morning_bias,
        "bias_badge": bias_badge,
        "breakout_time": breakout_time,
        "futures_ltp": fut_ltp,
        "futures_vwap": fut_vwap,
        "futures_vwap_side": fut_vwap_side,
        "morning_spot_open": morning_spot_open,
        "atm_strike": atm_strike,
        "option_side": target_side,
        "opt_fyers_symbol": opt_fyers_symbol,
        "opt_tv_symbol": opt_tv_symbol,
        "opt_ltp": opt_ltp,
        "opt_vwap": opt_vwap,
        "opt_atr": opt_atr,
        "opt_rsi": opt_rsi,
        "setup_type": setup_type,
        "checks": checks,
        "v5_signal_active": v5_signal_active,
        "entry_price": entry_price,
        "sl_price": sl_price,
        "risk_pts": risk_pts,
        "be_level": be_level,
        "target_price": target_price,
        "lot_size": lot_size,
        "risk_inr": round(risk_pts * lot_size, 2),
        "reward_inr": round(1.3 * risk_pts * lot_size, 2),
        "trades_today": trades_today,
        "max_trades_per_day": max_trades_per_day,
        "stop_after_first_win": stop_after_first_win,
        "won_today": won_today,
        "done_for_today": done_for_today,
    }


def evaluate_live_scanner_tick(
    underlying: str,
    mode: str,
    config: StrategyConfig | None = None,
    stop_after_first_win: bool = True,
) -> dict[str, Any]:
    """Evaluate the latest 5-minute candle and manage paper/live positions + V5 Co-Pilot."""
    if config is None:
        config = StrategyConfig(
            underlying=underlying,
            lot_size=get_default_lot_size(underlying),
            risk_reward_ratio=1.3,
        )

    # Fetch live recent 5m Futures/Spot candles from FYERS when connected, else synthetic fallback
    df, data_source = _fetch_recent_5m_candles(symbol=underlying, days=4)
    ind = compute_indicators(df)
    latest = ind.iloc[-1]
    prev = ind.iloc[-2] if len(ind) >= 2 else latest

    spot = float(latest["close"])
    vwap = float(latest["vwap"])
    ema13 = float(latest["ema_13"])
    ema50 = float(latest["ema_50"])
    ema200 = float(latest["ema_200"])
    stoch_k = float(latest["stoch_k"])
    stoch_d = float(latest["stoch_d"])
    now_ist = datetime.now(IST)
    now_str = now_ist.strftime("%Y-%m-%d %H:%M:%S")

    open_trades = get_open_live_trades()
    action_taken = "HOLD"

    # Manage open position if any
    for pos in open_trades:
        if pos["underlying"] != underlying:
            continue
        side = pos["side"]
        entry_spot = float(pos["entry_spot"])
        trail_sl = float(pos["trailing_sl_spot"])
        target_spot = float(pos["target_spot"])
        risk_pts = abs(entry_spot - float(pos["sl_spot"]))

        exit_reason = None
        if side == "CE":
            if spot <= trail_sl:
                exit_reason = "Trailing SL"
            elif spot >= target_spot:
                exit_reason = f"1:{config.risk_reward_ratio:g} Target"
            elif spot >= entry_spot + (1.2 * risk_pts):
                new_sl = max(trail_sl, ema13)
                if new_sl > trail_sl:
                    update_live_trade_trailing_sl(pos["id"], round(new_sl, 2))
        else:
            if spot >= trail_sl:
                exit_reason = "Trailing SL"
            elif spot <= target_spot:
                exit_reason = f"1:{config.risk_reward_ratio:g} Target"
            elif spot <= entry_spot - (1.2 * risk_pts):
                new_sl = min(trail_sl, ema13)
                if new_sl < trail_sl:
                    update_live_trade_trailing_sl(pos["id"], round(new_sl, 2))

        if exit_reason:
            spot_move = (spot - entry_spot) if side == "CE" else (entry_spot - spot)
            net_pnl = round(spot_move * config.atm_delta * pos["qty"] - config.round_trip_cost, 2)
            exit_opt = max(5.0, round(float(pos["entry_option_price"]) + spot_move * config.atm_delta, 2))
            if mode == "LIVE":
                try:
                    place_fyers_intraday_order(pos["option_symbol"], int(pos["qty"]), side_int=-1)
                except Exception:
                    pass
            close_live_trade(pos["id"], now_str, round(spot, 2), exit_opt, exit_reason, net_pnl)
            action_taken = f"EXIT_{side} ({exit_reason})"

    # Evaluate V5 Live Co-Pilot state & discipline rules
    open_trades_after = [t for t in get_open_live_trades() if t["underlying"] == underlying]
    today_prefix = now_ist.strftime("%Y-%m-%d")
    today_trades = [
        t for t in list_live_trades(limit=50)
        if str(t.get("entry_time", "")).startswith(today_prefix)
    ]
    v5_copilot = _evaluate_v5_live_copilot(
        underlying=underlying,
        fut_df=df,
        data_source=data_source,
        max_trades_per_day=config.max_trades_per_day,
        stop_after_first_win=stop_after_first_win,
        today_trades=today_trades,
    )

    first_bar_ready = (latest["time_obj"] != time(9, 15)) or (now_ist.time() >= time(9, 19))
    if (
        not open_trades_after
        and not v5_copilot["done_for_today"]
        and first_bar_ready
        and v5_copilot["v5_signal_active"]
    ):
        side = v5_copilot["option_side"]
        opt_sym = v5_copilot["opt_fyers_symbol"]
        opt_ltp = v5_copilot["entry_price"]
        risk_pts = max(spot * 0.0015, abs(spot - vwap))
        sl_spot = round(spot - risk_pts if side == "CE" else spot + risk_pts, 2)
        target_spot = round(
            spot + risk_pts * config.risk_reward_ratio
            if side == "CE"
            else spot - risk_pts * config.risk_reward_ratio,
            2,
        )
        order_id = f"PAPER-{int(now_ist.timestamp())}"
        if mode == "LIVE":
            try:
                order_id = place_fyers_intraday_order(opt_sym, config.lot_size, side_int=1) or order_id
            except Exception as exc:
                order_id = f"ERR-{exc}"

        insert_live_trade(
            {
                "mode": mode,
                "underlying": underlying,
                "option_symbol": opt_sym,
                "side": side,
                "trigger_setup": f"V5 {v5_copilot['setup_type']}",
                "entry_time": now_str,
                "entry_spot": round(spot, 2),
                "entry_option_price": opt_ltp,
                "sl_spot": sl_spot,
                "target_spot": target_spot,
                "trailing_sl_spot": sl_spot,
                "qty": config.lot_size,
                "status": "OPEN",
                "order_id": order_id,
            }
        )
        action_taken = f"ENTRY_{side} (V5)"

    vwap_dist = round(((spot - vwap) / vwap) * 100.0, 3)
    raw_vol = int(latest["volume"])
    eff_vol = round(float(latest["eff_volume"]), 2)
    vwap_source = "True Volume" if raw_vol > 0 else "Range Proxy (H-L)"
    is_market_hours = (
        now_ist.weekday() < 5
        and time(9, 15) <= now_ist.time() <= time(15, 30)
    )
    return {
        "timestamp": now_str,
        "underlying": underlying,
        "mode": mode,
        "spot": round(spot, 2),
        "prev_spot": round(float(prev["close"]), 2),
        "volume": raw_vol,
        "eff_volume": eff_vol,
        "vwap_source": vwap_source,
        "is_market_hours": is_market_hours,
        "vwap": round(vwap, 2),
        "vwap_relation": "ABOVE" if spot > vwap else "BELOW",
        "vwap_distance_pct": vwap_dist,
        "ema_13": round(ema13, 2),
        "ema_50": round(ema50, 2),
        "ema_200": round(ema200, 2),
        "stoch_k": round(stoch_k, 2),
        "stoch_d": round(stoch_d, 2),
        "stoch_cross": "BULLISH" if stoch_k > stoch_d else "BEARISH",
        "pa_pattern": str(latest["pa_pattern"]),
        "premarket_bias": str(latest.get("premarket_bias", "NEUTRAL")),
        "signal_ce": bool(v5_copilot["v5_signal_active"] and v5_copilot["option_side"] == "CE"),
        "signal_pe": bool(v5_copilot["v5_signal_active"] and v5_copilot["option_side"] == "PE"),
        "action_taken": action_taken,
        "open_positions": [t for t in get_open_live_trades() if t["underlying"] == underlying],
        "v5_copilot": v5_copilot,
    }


def square_off_all_positions(underlying: str | None, mode: str) -> list[dict[str, Any]]:
    """Emergency square-off for all open positions."""
    open_trades = get_open_live_trades()
    now_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")
    closed: list[dict[str, Any]] = []

    for pos in open_trades:
        if underlying and pos["underlying"] != underlying:
            continue
        if mode == "LIVE":
            try:
                place_fyers_intraday_order(pos["option_symbol"], int(pos["qty"]), side_int=-1)
            except Exception:
                pass
        entry_spot = float(pos["entry_spot"])
        close_live_trade(
            pos["id"],
            now_str,
            entry_spot,
            float(pos["entry_option_price"]),
            "Emergency Square-Off",
            -65.0,
        )
        closed.append(pos)
    return closed


_LIVE_HEADER_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}


def get_live_header_quotes() -> dict[str, Any]:
    """Fetch NIFTY 50, SENSEX, and active NIFTY FUT in a single fyers.quotes() call with 3s cache."""
    now_mono = time_mod.monotonic()
    if _LIVE_HEADER_CACHE["data"] is not None and (now_mono - float(_LIVE_HEADER_CACHE["ts"])) < 3.0:
        return _LIVE_HEADER_CACHE["data"]

    now_ist = datetime.now(IST)
    is_market_hours = now_ist.weekday() < 5 and time(9, 15) <= now_ist.time() <= time(15, 30)
    fut_symbol = get_current_nifty_futures_symbol(now_ist.date())
    targets = [
        ("NSE:NIFTY50-INDEX", "NIFTY 50"),
        ("BSE:SENSEX-INDEX", "SENSEX"),
        (fut_symbol, "NIFTY FUT"),
    ]
    quote_map: dict[str, dict[str, Any]] = {}
    data_source = "OFFLINE_FALLBACK"

    client = get_fyers_client_if_connected()
    if client is not None:
        try:
            resp = client.quotes(data={"symbols": ",".join(sym for sym, _ in targets)})
            if isinstance(resp, dict) and resp.get("s") == "ok":
                for item in resp.get("d", []) or []:
                    sym = str(item.get("n") or item.get("v", {}).get("symbol") or "")
                    v = item.get("v") or {}
                    lp = float(v.get("lp") or 0.0)
                    ch = float(v.get("ch") or 0.0)
                    chp = float(v.get("chp") or 0.0)
                    if sym and lp > 0:
                        quote_map[sym] = {"ltp": round(lp, 2), "change": round(ch, 2), "change_pct": round(chp, 2)}
                if quote_map:
                    data_source = "FYERS_LIVE"
        except Exception:
            pass

    items: list[dict[str, Any]] = []
    for sym, label in targets:
        q = quote_map.get(sym)
        if q is None:
            prev_items = (_LIVE_HEADER_CACHE.get("data") or {}).get("items", [])
            prev_match = next((x for x in prev_items if x.get("symbol") == sym), None)
            q = {
                "ltp": prev_match["ltp"] if prev_match else 0.0,
                "change": prev_match["change"] if prev_match else 0.0,
                "change_pct": prev_match["change_pct"] if prev_match else 0.0,
            }
        items.append({"symbol": sym, "label": label, **q})

    result = {
        "items": items,
        "is_market_hours": is_market_hours,
        "data_source": data_source,
        "updated_at": now_ist.strftime("%H:%M:%S IST"),
    }
    _LIVE_HEADER_CACHE["ts"] = now_mono
    _LIVE_HEADER_CACHE["data"] = result
    return result
