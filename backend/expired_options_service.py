"""Expired Options Backtester Service (FYERS API v3 + Pine Script V4 Port).

Uses fyers-apiv3 SDK methods:
- fyers.expiry_dates()
- fyers.history_underlying_symbols()
- fyers.fno_historical_data() with date_format=1, include_oi=1, include_greeks=1

Caches fetched candles in SQLite (`expired_fno_cache`) and tracks daily
intraday requests against FYERS Standard plan's 10 requests/day limit.
"""

from __future__ import annotations

import re
import time
from datetime import datetime, time as dt_time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from database import (
    get_cached_expired_contracts,
    get_cached_expired_daily,
    get_cached_expired_fno,
    get_cached_scanned_days,
    get_fyers_daily_usage,
    increment_fyers_daily_usage,
    list_cached_expired_daily_keys,
    save_cached_expired_contracts,
    save_cached_expired_daily,
    save_cached_expired_fno,
    save_cached_scanned_days,
)
from fyers_service import get_current_nifty_futures_symbol, get_fyers_client_if_connected
from option_vwap_v4 import _build_spot_bias_lookup

IST = ZoneInfo("Asia/Kolkata")
FYERS_EXPIRED_DAILY_LIMIT = 10
_CONTRACTS_CACHE: dict[tuple[str, str], list[dict[str, Any]]] = {}


def _today_ist_str() -> str:
    return datetime.now(IST).strftime("%Y-%m-%d")


def get_expired_quota_status() -> dict[str, Any]:
    """Return today's uncached expired F&O request count vs Standard plan limit."""
    today_str = _today_ist_str()
    used = get_fyers_daily_usage(today_str)
    return {
        "date": today_str,
        "used": used,
        "limit": FYERS_EXPIRED_DAILY_LIMIT,
        "remaining": max(0, FYERS_EXPIRED_DAILY_LIMIT - used),
        "warning": used >= 8,
    }


def fetch_expiry_dates_v3(symbol: str, range_from: str, range_to: str) -> dict[str, Any]:
    """Fetch historical option expiry dates via fyers.expiry_dates() with <=365d chunking."""
    fyers = get_fyers_client_if_connected()
    if fyers is None:
        raise ValueError("Fyers API is not connected. Please connect your Fyers token in Fyers & Manual first.")

    try:
        start_dt = datetime.strptime(str(range_from).strip()[:10], "%Y-%m-%d").date()
        end_dt = datetime.strptime(str(range_to).strip()[:10], "%Y-%m-%d").date()
    except ValueError as exc:
        raise ValueError("Dates must be formatted as YYYY-MM-DD.") from exc

    # FYERS /expiry-dates rejects today or any future date in range_to
    max_allowed_end = datetime.now(IST).date() - timedelta(days=1)
    if end_dt > max_allowed_end:
        end_dt = max_allowed_end
    if start_dt > end_dt:
        start_dt = end_dt - timedelta(days=30)

    all_dates: set[str] = set()
    chunk_start = start_dt
    while chunk_start <= end_dt:
        chunk_end = min(chunk_start + timedelta(days=364), end_dt)
        resp = fyers.expiry_dates(
            {
                "symbol": symbol,
                "range_from": chunk_start.strftime("%Y-%m-%d"),
                "range_to": chunk_end.strftime("%Y-%m-%d"),
                "date_format": "1",
            }
        )
        if not isinstance(resp, dict) or resp.get("s") != "ok":
            msg = resp.get("message") if isinstance(resp, dict) else str(resp)
            err_data = resp.get("data") if isinstance(resp, dict) else None
            detail = f"{msg} | details={err_data}" if err_data else str(msg)
            raise ValueError(f"Fyers expiry_dates failed: {detail}")

        raw_data = resp.get("data") or {}
        exp_obj = raw_data.get("expiry_dates") if isinstance(raw_data, dict) else raw_data
        if isinstance(exp_obj, dict):
            raw_dates = exp_obj.get("options") or []
        elif isinstance(exp_obj, list):
            raw_dates = exp_obj
        else:
            raw_dates = []

        for d in raw_dates:
            if d:
                all_dates.add(str(d)[:10])

        chunk_start = chunk_end + timedelta(days=1)

    return {"symbol": symbol, "expiry_dates": sorted(all_dates)}


def _parse_contract_item(item: Any) -> dict[str, Any] | None:
    """Normalize a contract item from fyers.history_underlying_symbols()."""
    if isinstance(item, dict):
        sym = str(item.get("symbol") or item.get("fyToken") or item.get("ex_sym") or "")
        opt_type = str(item.get("option_type") or item.get("opt_type") or "").upper()
        strike_raw = item.get("strike_price") or item.get("strike")
        strike = float(strike_raw) if strike_raw not in (None, "") else None
    else:
        sym = str(item)
        opt_type = ""
        strike = None

    if not sym:
        return None

    if not opt_type:
        if sym.upper().endswith("CE"):
            opt_type = "CE"
        elif sym.upper().endswith("PE"):
            opt_type = "PE"
        else:
            return None

    if strike is None:
        m = re.search(r"(\d+(?:\.\d+)?)(?:CE|PE)$", sym.upper())
        if m:
            # Fyers option symbols encode strike right before CE/PE (e.g. NIFTY26D2925400CE)
            tail = m.group(1)
            # Strip YY + M + DD / YY + MMM prefix digits if regex grabbed expiry digits
            if len(tail) > 5:
                tail = tail[-5:]
            try:
                strike = float(tail)
            except ValueError:
                strike = None

    return {
        "symbol": sym,
        "option_type": opt_type,
        "strike": strike,
    }


def fetch_expired_contracts_v3(
    symbol: str,
    expiry_date: str,
    option_type: str = "ALL",
) -> dict[str, Any]:
    """Fetch expired option contracts for an expiry via SQLite cache or fyers.history_underlying_symbols()."""
    cache_key = (symbol, expiry_date)
    if cache_key in _CONTRACTS_CACHE:
        parsed_all = _CONTRACTS_CACHE[cache_key]
    else:
        db_cached = get_cached_expired_contracts(symbol, expiry_date)
        if db_cached is not None:
            parsed_all = db_cached
            _CONTRACTS_CACHE[cache_key] = parsed_all
        else:
            fyers = get_fyers_client_if_connected()
            if fyers is None:
                raise ValueError("Fyers API is not connected. Please connect your Fyers token in Fyers & Manual first.")

            time.sleep(0.25)
            resp = fyers.history_underlying_symbols(
                {
                    "symbol": symbol,
                    "expiry_date": expiry_date,
                }
            )
            if not isinstance(resp, dict) or resp.get("s") != "ok":
                raise ValueError(f"Fyers history_underlying_symbols failed: {resp}")

            data = resp.get("data") or {}
            contracts_obj = data.get("contracts") if isinstance(data, dict) else {}
            raw_opts = contracts_obj.get("options") if isinstance(contracts_obj, dict) else []
            if not raw_opts and isinstance(data, dict):
                raw_opts = data.get("options") or data.get("symbols") or []

            parsed_all = []
            for item in raw_opts or []:
                c = _parse_contract_item(item)
                if c:
                    parsed_all.append(c)
            parsed_all.sort(key=lambda x: ((x["strike"] or 0.0), x["option_type"], x["symbol"]))
            _CONTRACTS_CACHE[cache_key] = parsed_all
            save_cached_expired_contracts(symbol, expiry_date, parsed_all)

    parsed = [
        c for c in parsed_all
        if option_type not in ("CE", "PE") or c["option_type"] == option_type
    ]
    return {"symbol": symbol, "expiry_date": expiry_date, "contracts": parsed}


def _safe_float(val: Any) -> float | None:
    if val is None or val == "" or (isinstance(val, float) and np.isnan(val)):
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _candles_to_records(raw_candles: list[Any]) -> list[dict[str, Any]]:
    """Convert FYERS fno_historical_data candles into IST-normalized dicts with safe null OI/Greeks."""
    records: list[dict[str, Any]] = []
    for row in raw_candles:
        if isinstance(row, dict):
            epoch = int(row.get("timestamp") or row.get("t") or 0)
            o = _safe_float(row.get("open") or row.get("o"))
            h = _safe_float(row.get("high") or row.get("h"))
            l = _safe_float(row.get("low") or row.get("l"))
            c = _safe_float(row.get("close") or row.get("c"))
            v = _safe_float(row.get("volume") or row.get("v")) or 0.0
            oi = _safe_float(row.get("oi"))
            iv = _safe_float(row.get("iv"))
            delta = _safe_float(row.get("delta"))
            gamma = _safe_float(row.get("gamma"))
            theta = _safe_float(row.get("theta"))
            vega = _safe_float(row.get("vega"))
        elif isinstance(row, (list, tuple)) and len(row) >= 6:
            epoch = int(row[0])
            o = _safe_float(row[1])
            h = _safe_float(row[2])
            l = _safe_float(row[3])
            c = _safe_float(row[4])
            v = _safe_float(row[5]) or 0.0
            oi = _safe_float(row[6]) if len(row) > 6 else None
            # Handle optional greeks array or dict at index 7+
            iv = delta = gamma = theta = vega = None
            if len(row) > 7 and isinstance(row[7], dict):
                g = row[7]
                iv = _safe_float(g.get("iv"))
                delta = _safe_float(g.get("delta"))
                gamma = _safe_float(g.get("gamma"))
                theta = _safe_float(g.get("theta"))
                vega = _safe_float(g.get("vega"))
            elif len(row) >= 12:
                iv = _safe_float(row[7])
                delta = _safe_float(row[8])
                gamma = _safe_float(row[9])
                theta = _safe_float(row[10])
                vega = _safe_float(row[11])
        else:
            continue

        if o is None or h is None or l is None or c is None or epoch <= 0:
            continue

        dt_ist = datetime.fromtimestamp(epoch, tz=IST)
        records.append(
            {
                "time": epoch,
                "timestamp": dt_ist.isoformat(),
                "date": dt_ist.strftime("%Y-%m-%d"),
                "time_str": dt_ist.strftime("%H:%M"),
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": v,
                "oi": oi,
                "iv": iv,
                "delta": delta,
                "gamma": gamma,
                "theta": theta,
                "vega": vega,
            }
        )

    records.sort(key=lambda r: r["time"])
    return records


def fetch_expired_candles_cached(
    option_symbol: str,
    resolution: str,
    range_from: str,
    range_to: str,
) -> tuple[list[dict[str, Any]], bool]:
    """Load expired contract candles from SQLite cache or fyers.fno_historical_data()."""
    cached = get_cached_expired_fno(option_symbol, resolution, range_from, range_to)
    if cached is not None:
        return cached, True

    fyers = get_fyers_client_if_connected()
    if fyers is None:
        raise ValueError("Fyers API is not connected. Please connect your Fyers token in Fyers & Manual first.")

    time.sleep(0.4)
    resp = fyers.fno_historical_data(
        {
            "symbol": option_symbol,
            "resolution": resolution,
            "date_format": "1",
            "range_from": range_from,
            "range_to": range_to,
            "include_oi": 1,
            "include_greeks": 1,
        }
    )
    increment_fyers_daily_usage(_today_ist_str(), 1)

    if not isinstance(resp, dict):
        raise ValueError(f"Unexpected fno_historical_data response for {option_symbol}: {resp}")

    status = resp.get("s")
    if status == "no_data":
        return [], False
    if status != "ok":
        raise ValueError(f"Fyers fno_historical_data failed for {option_symbol}: {resp.get('message', resp)}")

    records = _candles_to_records(resp.get("candles") or [])
    if records:
        save_cached_expired_fno(option_symbol, resolution, range_from, range_to, records)
    return records, False


def _fetch_spot_for_v11(underlying: str, range_from: str, range_to: str) -> pd.DataFrame:
    """Fetch 5m Spot candles for V11 bias via standard fyers.history() in <=80d chunks."""
    fyers = get_fyers_client_if_connected()
    if fyers is None:
        return pd.DataFrame()

    start_dt = datetime.strptime(range_from[:10], "%Y-%m-%d").date()
    end_dt = datetime.strptime(range_to[:10], "%Y-%m-%d").date()
    rows = []
    cur = start_dt
    while cur <= end_dt:
        nxt = min(cur + timedelta(days=79), end_dt)
        resp = fyers.history(
            {
                "symbol": underlying,
                "resolution": "5",
                "date_format": "1",
                "range_from": cur.strftime("%Y-%m-%d"),
                "range_to": nxt.strftime("%Y-%m-%d"),
                "cont_flag": "1",
            }
        )
        if isinstance(resp, dict) and resp.get("s") == "ok":
            for c in resp.get("candles") or []:
                dt_ist = datetime.fromtimestamp(int(c[0]), tz=IST)
                rows.append(
                    {
                        "timestamp": dt_ist,
                        "open": float(c[1]),
                        "high": float(c[2]),
                        "low": float(c[3]),
                        "close": float(c[4]),
                        "volume": float(c[5]) if len(c) > 5 else 0.0,
                    }
                )
        cur = nxt + timedelta(days=1)
        if cur <= end_dt:
            time.sleep(0.3)

    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows).sort_values("timestamp").drop_duplicates(subset=["timestamp"]).reset_index(drop=True)
    return df


def compute_v4_option_indicators(
    records: list[dict[str, Any]],
    params: dict[str, Any],
) -> pd.DataFrame:
    """Vectorized Python/pandas port of PJ_Option_VWAP_V11_Buyer_V4.pine."""
    if not records:
        return pd.DataFrame()

    df = pd.DataFrame(records).copy()
    if "time" in df.columns:
        df["timestamp"] = pd.to_datetime(df["time"].astype("int64"), unit="s", utc=True).dt.tz_convert(IST)
    else:
        df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True).dt.tz_convert(IST)

    df = df.sort_values("timestamp").drop_duplicates(subset=["timestamp"]).reset_index(drop=True)
    df["date"] = df["timestamp"].dt.date
    df["date_str"] = df["timestamp"].dt.strftime("%Y-%m-%d")
    df["time_str"] = df["timestamp"].dt.strftime("%H:%M")

    o = df["open"].astype(float)
    h = df["high"].astype(float)
    l = df["low"].astype(float)
    c = df["close"].astype(float)
    v = df["volume"].astype(float)

    rng = (h - l).clip(lower=0.05)
    body = (c - o).abs()
    is_green = c > o

    # Session-anchored Intraday VWAP resetting daily at 09:15 IST
    hlc3 = (h + l + c) / 3.0
    eff_vol = v.where(v > 0, rng)
    df["tpv"] = hlc3 * eff_vol
    df["eff_vol"] = eff_vol
    cum_tpv = df.groupby("date")["tpv"].cumsum()
    cum_vol = df.groupby("date")["eff_vol"].cumsum()
    df["opt_vwap"] = (cum_tpv / cum_vol.replace(0.0, np.nan)).fillna(hlc3)

    # Reference EMA
    ema_len = int(params.get("opt_ema_len", 9))
    df["opt_ema"] = c.ewm(span=ema_len, adjust=False).mean()

    # Wilder ATR(14) and RSI(14)
    prev_c = c.shift(1)
    tr = pd.concat([h - l, (h - prev_c).abs(), (l - prev_c).abs()], axis=1).max(axis=1)
    df["opt_atr"] = tr.ewm(alpha=1.0 / 14.0, adjust=False).mean().fillna(0.0)

    delta = c.diff()
    gain = delta.clip(lower=0.0).ewm(alpha=1.0 / 14.0, adjust=False).mean()
    loss = (-delta.clip(upper=0.0)).ewm(alpha=1.0 / 14.0, adjust=False).mean()
    rs = gain / loss.replace(0.0, np.nan)
    df["opt_rsi"] = (100.0 - (100.0 / (1.0 + rs))).fillna(50.0)

    # Vectorized Pine Script V4 entry conditions
    vwap_body_pct = float(params.get("vwap_body_pct", 0.40))
    close_top_pct = float(params.get("close_top_pct", 0.40))
    allow_wick_cut = bool(params.get("allow_wick_vwap_cut", True))
    allow_vwap_bounce = bool(params.get("allow_vwap_bounce", False))
    vwap_bounce_tol_pct = float(params.get("vwap_bounce_tol_pct", 0.5))
    max_extend_atr = float(params.get("max_extend_atr", 2.8))
    use_rsi_filter = bool(params.get("use_rsi_filter", True))
    rsi_max_buy = float(params.get("rsi_max_buy", 75.0))
    require_rising_ema = bool(params.get("require_rising_ema", False))

    df["vwap_cut_up"] = (o <= df["opt_vwap"]) & (c > df["opt_vwap"])
    df["vwap_wick_cut_up"] = allow_wick_cut & (l < df["opt_vwap"]) & (c > df["opt_vwap"])
    df["vwap_bounce_up"] = (
        allow_vwap_bounce
        & (c > df["opt_vwap"])
        & (l <= df["opt_vwap"] * (1.0 + vwap_bounce_tol_pct / 100.0))
    )
    df["ema_slope_ok"] = (~require_rising_ema) | (df["opt_ema"] > df["opt_ema"].shift(1).fillna(df["opt_ema"]))
    strong_close = (h - c) <= (close_top_pct * rng)
    df["strong_bull_bar"] = is_green & ((body >= vwap_body_pct * rng) | (strong_close & (body >= 0.20 * rng)))
    df["not_extended"] = (df["opt_atr"] <= 0) | ((c - df["opt_vwap"]) <= max_extend_atr * df["opt_atr"])
    df["rsi_ok"] = (~use_rsi_filter) | (df["opt_rsi"] <= rsi_max_buy)

    df["raw_v4_signal"] = (
        df["ema_slope_ok"]
        & (df["vwap_cut_up"] | df["vwap_wick_cut_up"] | df["vwap_bounce_up"])
        & df["strong_bull_bar"]
        & df["not_extended"]
        & df["rsi_ok"]
    )
    return df


def _build_spot_zone_lookup(
    spot_df: pd.DataFrame, v11_bars: int = 2, zone_tol_atr: float = 0.20
) -> dict[int, tuple[bool, bool]]:
    """Port V5 15m Spot Support Reclaim / Resistance Rejection zone filter (zero lookahead)."""
    if spot_df.empty:
        return {}

    sdf = spot_df.copy()
    sdf["timestamp"] = pd.to_datetime(sdf["timestamp"])
    if sdf["timestamp"].dt.tz is None:
        sdf["timestamp"] = sdf["timestamp"].dt.tz_localize(IST)
    else:
        sdf["timestamp"] = sdf["timestamp"].dt.tz_convert(IST)
    sdf = sdf.sort_values("timestamp").drop_duplicates(subset=["timestamp"]).reset_index(drop=True)

    sdf_idx = sdf.set_index("timestamp")
    df15 = (
        sdf_idx.resample("15min", offset="15min")
        .agg({"open": "first", "high": "max", "low": "min", "close": "last"})
        .dropna()
    )
    if df15.empty:
        return {}

    h15 = df15["high"].astype(float)
    l15 = df15["low"].astype(float)
    c15 = df15["close"].astype(float)
    prev_c15 = c15.shift(1)
    tr15 = pd.concat([h15 - l15, (h15 - prev_c15).abs(), (l15 - prev_c15).abs()], axis=1).max(axis=1)
    atr15 = tr15.ewm(alpha=1.0 / 14.0, adjust=False).mean()

    # Pivot low / high with left=v11_bars, right=v11_bars (confirmed only after right bars close)
    sup_vals: list[float] = []
    res_vals: list[float] = []
    last_sup = float("nan")
    last_res = float("nan")
    for i in range(len(df15)):
        # A pivot at idx_p = i - v11_bars is confirmed when bar i closes
        idx_p = i - v11_bars
        if idx_p >= v11_bars:
            win_l = l15.iloc[idx_p - v11_bars : idx_p + v11_bars + 1]
            win_h = h15.iloc[idx_p - v11_bars : idx_p + v11_bars + 1]
            if float(l15.iloc[idx_p]) == float(win_l.min()):
                last_sup = float(l15.iloc[idx_p])
            if float(h15.iloc[idx_p]) == float(win_h.max()):
                last_res = float(h15.iloc[idx_p])
        sup_vals.append(last_sup)
        res_vals.append(last_res)

    df15["sup"] = pd.Series(sup_vals, index=df15.index).shift(1)
    df15["res"] = pd.Series(res_vals, index=df15.index).shift(1)
    df15["atr15"] = atr15.shift(1)

    z15 = df15[["sup", "res", "atr15"]].reset_index()
    merged = pd.merge_asof(sdf, z15, on="timestamp", direction="backward")

    out: dict[int, tuple[bool, bool]] = {}
    for _, r in merged.iterrows():
        sup = r["sup"]
        res = r["res"]
        a15 = r["atr15"]
        if pd.isna(sup) or pd.isna(res) or pd.isna(a15):
            continue
        radius = zone_tol_atr * float(a15)
        sl = float(r["low"])
        sh = float(r["high"])
        sc = float(r["close"])
        held = (sl <= float(sup) + radius) and (sh >= float(sup) - radius) and (sc > float(sup))
        rejected = (sh >= float(res) - radius) and (sl <= float(res) + radius) and (sc < float(res))
        ce_ok = held and not rejected
        pe_ok = rejected and not held
        out[int(r["timestamp"].timestamp())] = (ce_ok, pe_ok)
    return out


def backtest_single_expired_contract(
    df: pd.DataFrame,
    option_symbol: str,
    expiry_date: str,
    strike: float | None,
    option_type: str,
    params: dict[str, Any],
    spot_lookup: dict[int, tuple[int, int, int, float, float]] | None = None,
    spot_or_map: dict[str, tuple[float, float]] | None = None,
    breakout_time_map: dict[str, str] | None = None,
    fut_vwap_lookup: dict[int, tuple[float, float, float, float, float]] | None = None,
    spot_zone_lookup: dict[int, tuple[bool, bool]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Simulate V4 trades on one expired option contract and annotate candles."""
    if df.empty:
        return [], []

    start_h = int(params.get("start_hour", 9))
    start_m = int(params.get("start_min", 19))
    end_h = int(params.get("end_hour", 11))
    end_m = int(params.get("end_min", 30))
    start_t = dt_time(start_h, start_m)
    end_t = dt_time(end_h, end_m)
    eod_t = dt_time(15, 15)

    max_trades_day = int(params.get("max_trades_per_day", 2))
    stop_after_first_win = bool(params.get("stop_after_first_win", True))
    if stop_after_first_win:
        max_trades_day = min(max_trades_day, 2)
    rr_ratio = float(params.get("rr_ratio", 1.3))
    book_partial_at_1r = bool(params.get("book_partial_at_1r", False))
    lock_half_r_at_1r = bool(params.get("lock_half_r_at_1r", False))
    be_target_frac = float(params.get("be_target_frac", 0.0))
    if "be_trigger_r" in params:
        be_trigger_r = float(params["be_trigger_r"])
    elif "use_breakeven" in params and not bool(params["use_breakeven"]):
        be_trigger_r = 0.0
    else:
        be_trigger_r = 1.0
    min_sl_pts = float(params.get("min_sl_pts", 6.0))
    max_sl_pts = float(params.get("max_sl_pts", 21.0))
    sl_buffer = float(params.get("sl_buffer", 1.0))
    lot_size = int(params.get("lot_size", 65))
    if strategy_id == "FIB_916":
        lot_size = int(params.get("lot_size", 65))
        cutoff_hhmm = int(params.get("end_hour", 11)) * 100 + int(params.get("end_min", 30))
        cap_sl_25_v3b = bool(params.get("fib_cap_sl_25", False))
        skip_0dte_expiry = bool(params.get("skip_0dte_expiry", False))
        entry_mode = str(params.get("fib_entry_mode", "CLOSE")).upper()
        fib_trades: list[dict[str, Any]] = []
        fib_contracts: list[dict[str, Any]] = []
        fib_cache_hits = 0
        fib_api_calls = 0
        fib_skipped = 0
        fib_no_data = 0
        active_map_fib: dict[tuple[int, str], str] | None = None

        for d_obj in days:
            trade_date = str(d_obj["date"])
            expiry_date = str(d_obj["expiry_date"])
            if skip_0dte_expiry and trade_date == expiry_date:
                continue
            d_bias = str(d_obj.get("spot_bias", "NEUTRAL")).upper()
            if d_bias == "NEUTRAL" and skip_neutral_days:
                continue

            want_ce = d_bias == "CALL" or (d_bias == "NEUTRAL" and not skip_neutral_days)
            want_pe = d_bias == "PUT" or (d_bias == "NEUTRAL" and not skip_neutral_days)

            strike_ce = _safe_float(d_obj.get("ce_strike")) or _safe_float(d_obj.get("atm_strike"))
            strike_pe = _safe_float(d_obj.get("pe_strike")) or _safe_float(d_obj.get("atm_strike"))
            ce_sym = (str(d_obj.get("ce_symbol")) if d_obj.get("ce_symbol") else None) if want_ce else None
            pe_sym = (str(d_obj.get("pe_symbol")) if d_obj.get("pe_symbol") else None) if want_pe else None
            is_active_c = bool(d_obj.get("is_active")) or (expiry_date >= _today_ist_str())

            if ((want_ce and not ce_sym) or (want_pe and not pe_sym)) and (strike_ce is not None or strike_pe is not None):
                if is_active_c:
                    if active_map_fib is None:
                        f_cli = get_fyers_client_if_connected()
                        _, active_map_fib = _fetch_active_optionchain_map(f_cli, underlying) if f_cli else (None, {})
                    if want_ce and not ce_sym and strike_ce is not None:
                        ce_sym = active_map_fib.get((int(round(strike_ce)), "CE"))
                    if want_pe and not pe_sym and strike_pe is not None:
                        pe_sym = active_map_fib.get((int(round(strike_pe)), "PE"))
                else:
                    if max_uncached_calls is not None and fib_api_calls >= max_uncached_calls:
                        fib_skipped += 1
                        continue
                    c_res = fetch_expired_contracts_v3(underlying, expiry_date, "ALL")
                    if want_ce and not ce_sym and strike_ce is not None:
                        ce_sym = _match_strike_symbol(c_res["contracts"], int(round(strike_ce)), "CE")
                    if want_pe and not pe_sym and strike_pe is not None:
                        pe_sym = _match_strike_symbol(c_res["contracts"], int(round(strike_pe)), "PE")

            ce_recs: list[dict[str, Any]] = []
            pe_recs: list[dict[str, Any]] = []
            day_from_cache = True
            for sym_item, target_list in [(ce_sym, ce_recs), (pe_sym, pe_recs)]:
                if not sym_item:
                    continue
                is_c = get_cached_expired_daily(sym_item, "1", trade_date) is not None
                if not is_c and not is_active_c and max_uncached_calls is not None and fib_api_calls >= max_uncached_calls:
                    fib_skipped += 1
                    continue
                recs, fc, u_api = fetch_expired_daily_candles_cached(sym_item, "1", trade_date, expiry_date=expiry_date)
                if not recs:
                    fib_no_data += 1
                    continue
                target_list.extend(recs)
                if fc:
                    fib_cache_hits += 1
                elif u_api:
                    fib_api_calls += 1
                    day_from_cache = False

            t_list, c_obj = _simulate_fib_916_day(
                trade_date=trade_date,
                expiry_date=expiry_date,
                strike_ce=strike_ce,
                strike_pe=strike_pe,
                ce_sym=ce_sym,
                pe_sym=pe_sym,
                ce_records=ce_recs,
                pe_records=pe_recs,
                lot_size=lot_size,
                cutoff_hhmm=cutoff_hhmm,
                spot_bias=d_bias,
                skip_neutral_days=skip_neutral_days,
                cap_sl_25_v3b=cap_sl_25_v3b,
                entry_mode=entry_mode,
            )
            fib_trades.extend(t_list)
            if c_obj is not None:
                c_obj["from_cache"] = day_from_cache
                fib_contracts.append(c_obj)

        fib_trades.sort(key=lambda t: (t["entry_ts"], t["option_symbol"]))
        tot_t = len(fib_trades)
        w_t = [t for t in fib_trades if t["pnl"] > 0]
        l_t = [t for t in fib_trades if t["pnl"] < 0]
        wr = round((len(w_t) / tot_t) * 100.0, 2) if tot_t > 0 else 0.0
        n_pts = round(sum(t["points"] for t in fib_trades), 2)
        n_pnl = round(sum(t["pnl"] for t in fib_trades), 2)
        g_prof = sum(t["pnl"] for t in w_t)
        g_loss = abs(sum(t["pnl"] for t in l_t))
        pf = round(g_prof / g_loss, 2) if g_loss > 0 else (99.9 if g_prof > 0 else 0.0)
        c_p = 0.0
        pk = 0.0
        m_dd = 0.0
        for t in fib_trades:
            c_p += t["pnl"]
            pk = max(pk, c_p)
            m_dd = max(m_dd, pk - c_p)

        return {
            "summary": {
                "total_trades": tot_t,
                "winning_trades": len(w_t),
                "losing_trades": len(l_t),
                "win_rate": wr,
                "net_points": n_pts,
                "net_pnl": n_pnl,
                "max_drawdown": round(m_dd, 2),
                "profit_factor": pf,
                "contracts_tested": len(fib_contracts),
                "cache_hits": fib_cache_hits,
                "api_calls": fib_api_calls,
                "skipped_due_to_batch_limit": fib_skipped,
                "no_data_count": fib_no_data,
            },
            "setup_breakdown": _build_setup_breakdown(fib_trades),
            "quota": get_expired_quota_status(),
            "contracts": fib_contracts,
            "trades": fib_trades,
        }

    spot_bias_mode = str(params.get("spot_bias_mode", "Morning Free + V11 HTF"))
    require_spot_or_breakout = bool(params.get("require_spot_or_breakout", False))
    require_futures_vwap = bool(params.get("require_futures_vwap", True))
    futures_vwap_mode = str(params.get("futures_vwap_mode", "SIDE"))
    use_spot_zone = bool(params.get("use_spot_zone", False))

    trades: list[dict[str, Any]] = []
    markers_by_idx: dict[int, dict[str, Any]] = {}

    for date_str, day_df in df.groupby("date_str", sort=True):
        day_df = day_df.reset_index()
        trades_today = 0
        stopped_for_day = False
        open_pos: dict[str, Any] | None = None

        for i in range(len(day_df)):
            row = day_df.iloc[i]
            orig_idx = int(row["index"])
            ts_dt = pd.Timestamp(row["timestamp"]).tz_convert(IST)
            t_val = ts_dt.time()
            t_str = ts_dt.strftime("%H:%M")
            bar_ts = int(ts_dt.timestamp())

            hi = float(row["high"])
            lo = float(row["low"])
            cl = float(row["close"])
            vwap_val = float(row["opt_vwap"])

            # 1. Manage open position
            if open_pos is not None:
                exit_price: float | None = None
                exit_reason: str | None = None

                if lo <= open_pos["sl_price"]:
                    exit_price = open_pos["sl_price"]
                    exit_reason = (
                        "LOCK +0.5R"
                        if open_pos.get("half_r_locked")
                        else ("BE HIT" if open_pos["be_locked"] else "SL HIT")
                    )
                elif hi >= open_pos["target_price"]:
                    exit_price = open_pos["target_price"]
                    exit_reason = "TP HIT"
                elif t_val >= eod_t or i == len(day_df) - 1:
                    exit_price = cl
                    exit_reason = "EOD 15:15"
                elif (
                    book_partial_at_1r
                    and not open_pos.get("partial_booked")
                    and hi >= open_pos["entry_price"] + open_pos["risk"]
                ):
                    open_pos["partial_booked"] = True
                    open_pos["be_locked"] = True
                    open_pos["sl_price"] = round(open_pos["entry_price"] + 1.0, 2)
                elif (
                    not book_partial_at_1r
                    and lock_half_r_at_1r
                    and not open_pos["be_locked"]
                    and hi >= open_pos["entry_price"] + open_pos["risk"]
                ):
                    open_pos["be_locked"] = True
                    open_pos["half_r_locked"] = True
                    open_pos["sl_price"] = round(open_pos["entry_price"] + 0.5 * open_pos["risk"], 2)
                elif (
                    not book_partial_at_1r
                    and not lock_half_r_at_1r
                    and be_target_frac > 0
                    and not open_pos["be_locked"]
                    and cl >= open_pos["entry_price"] + be_target_frac * (open_pos["target_price"] - open_pos["entry_price"])
                ):
                    open_pos["be_locked"] = True
                    open_pos["sl_price"] = round(open_pos["entry_price"], 2)
                elif (
                    not book_partial_at_1r
                    and not lock_half_r_at_1r
                    and be_target_frac <= 0
                    and be_trigger_r > 0
                    and not open_pos["be_locked"]
                    and hi >= open_pos["entry_price"] + be_trigger_r * open_pos["risk"]
                ):
                    open_pos["be_locked"] = True
                    open_pos["sl_price"] = round(open_pos["entry_price"] + 1.0, 2)

                if exit_reason is not None and exit_price is not None:
                    rem_pts = exit_price - open_pos["entry_price"]
                    if open_pos.get("partial_booked"):
                        pts = round(0.80 * open_pos["risk"] + 0.20 * rem_pts, 2)
                        exit_reason = f"Partial 1R + {exit_reason}"
                    else:
                        pts = round(rem_pts, 2)
                    pnl = round(pts * lot_size, 2)
                    trades.append(
                        {
                            "expiry_date": expiry_date,
                            "option_symbol": option_symbol,
                            "strike": strike,
                            "option_type": option_type,
                            "date": date_str,
                            "setup": open_pos["setup"],
                            "entry_time": open_pos["entry_time"],
                            "entry_ts": open_pos["entry_ts"],
                            "entry_price": open_pos["entry_price"],
                            "sl_price": open_pos["sl_price"],
                            "target_price": open_pos["target_price"],
                            "exit_time": f"{date_str} {t_str}",
                            "exit_ts": bar_ts,
                            "exit_price": round(exit_price, 2),
                            "exit_reason": exit_reason,
                            "points": pts,
                            "lot_size": lot_size,
                            "pnl": pnl,
                        }
                    )
                    markers_by_idx[orig_idx] = {
                        "marker_type": exit_reason,
                        "marker_price": round(exit_price, 2),
                    }
                    if stop_after_first_win and pts > 0:
                        stopped_for_day = True
                    open_pos = None
                    continue

            # 2. Check new entry
            if open_pos is not None or stopped_for_day or trades_today >= max_trades_day:
                continue
            if t_val < start_t or t_val > end_t:
                continue
            if breakout_time_map and date_str in breakout_time_map and breakout_time_map[date_str]:
                try:
                    bh, bm = map(int, breakout_time_map[date_str].split(":"))
                    if t_val < dt_time(bh, bm):
                        continue
                except Exception:
                    pass
            if not bool(row["raw_v4_signal"]):
                continue

            # Left Chart (Futures): Real-volume Futures VWAP directional confirmation
            if require_futures_vwap and fut_vwap_lookup and bar_ts in fut_vwap_lookup:
                fut_o, fut_h, fut_l, fut_c, fut_v = fut_vwap_lookup[bar_ts]
                if futures_vwap_mode == "STRICT_CROSS":
                    if option_type == "CE" and not (fut_l <= fut_v and fut_c > fut_v):
                        continue
                    if option_type == "PE" and not (fut_h >= fut_v and fut_c < fut_v):
                        continue
                else:
                    if option_type == "CE" and not (fut_c > fut_v and fut_c > fut_o):
                        continue
                    if option_type == "PE" and not (fut_c < fut_v and fut_c < fut_o):
                        continue

            # V5 Optional 15m Spot Support Reclaim / Resistance Rejection Zone Filter
            if use_spot_zone and spot_zone_lookup:
                ce_ok, pe_ok = spot_zone_lookup.get(bar_ts, (False, False))
                if option_type == "CE" and not ce_ok:
                    continue
                if option_type == "PE" and not pe_ok:
                    continue

            # Optional Spot 15m Opening Range Breakout (09:15-09:30 IST)
            if require_spot_or_breakout and spot_or_map and date_str in spot_or_map and spot_lookup and bar_ts in spot_lookup:
                if t_val < dt_time(9, 30):
                    continue
                or_high, or_low = spot_or_map[date_str]
                spot_c = spot_lookup[bar_ts][4]
                if option_type == "PE" and not (spot_c < or_low):
                    continue
                if option_type == "CE" and not (spot_c > or_high):
                    continue

            # Optional Spot V11 Bias Gate
            if spot_bias_mode != "OFF (Option Chart Only)" and spot_lookup:
                s5, s15, s30, _, _ = spot_lookup.get(bar_ts, (0, 0, 0, 0.0, 0.0))
                htf_bias = 1 if (s15 + s30) > 0 else (-1 if (s15 + s30) < 0 else 0)
                early_bias = s15 if (s15 != 0 and s15 == s5) else 0
                spot_bias = htf_bias if htf_bias != 0 else early_bias
                micro_conflict = (s5 != 0) and (spot_bias != 0) and (s5 * spot_bias < 0)
                strict_ok = (not micro_conflict) and (
                    (option_type == "CE" and spot_bias == 1) or (option_type == "PE" and spot_bias == -1)
                )
                is_morning = t_val < dt_time(10, 15)
                if spot_bias_mode == "Strict V11 Spot Bias" and not strict_ok:
                    continue
                if spot_bias_mode == "Morning Free + V11 HTF" and (not is_morning) and (not strict_ok):
                    continue

            raw_sl = min(lo, vwap_val) - sl_buffer
            raw_risk = cl - raw_sl
            capped_risk = min(max(raw_risk, min_sl_pts), max_sl_pts)
            entry_px = round(cl, 2)
            sl_px = round(max(1.0, cl - capped_risk), 2)
            risk_pts = round(max(1.0, entry_px - sl_px), 2)
            tp_px = round(entry_px + rr_ratio * risk_pts, 2)

            setup = (
                "VWAP Cut"
                if bool(row["vwap_cut_up"])
                else "VWAP Wick Cut"
                if bool(row["vwap_wick_cut_up"])
                else "VWAP Bounce"
            )

            trades_today += 1
            open_pos = {
                "setup": setup,
                "entry_time": f"{date_str} {t_str}",
                "entry_ts": bar_ts,
                "entry_price": entry_px,
                "sl_price": sl_px,
                "target_price": tp_px,
                "risk": risk_pts,
                "be_locked": False,
            }
            markers_by_idx[orig_idx] = {
                "marker_type": f"BUY {option_type}",
                "marker_price": entry_px,
            }

    candle_list: list[dict[str, Any]] = []
    for idx in range(len(df)):
        r = df.iloc[idx]
        m = markers_by_idx.get(idx)
        candle_list.append(
            {
                "time": int(r["time"]),
                "timestamp": r["timestamp"].isoformat(),
                "date": str(r["date_str"]),
                "time_str": str(r["time_str"]),
                "open": round(float(r["open"]), 2),
                "high": round(float(r["high"]), 2),
                "low": round(float(r["low"]), 2),
                "close": round(float(r["close"]), 2),
                "volume": float(r["volume"]),
                "oi": _safe_float(r.get("oi")),
                "iv": _safe_float(r.get("iv")),
                "delta": _safe_float(r.get("delta")),
                "gamma": _safe_float(r.get("gamma")),
                "theta": _safe_float(r.get("theta")),
                "vega": _safe_float(r.get("vega")),
                "opt_vwap": round(float(r["opt_vwap"]), 2),
                "opt_ema": round(float(r["opt_ema"]), 2),
                "opt_atr": round(float(r["opt_atr"]), 2),
                "opt_rsi": round(float(r["opt_rsi"]), 2),
                "signal_buy": bool(r["raw_v4_signal"]),
                "marker_type": m["marker_type"] if m else None,
                "marker_price": m["marker_price"] if m else None,
            }
        )

    return candle_list, trades


def run_expired_options_backtest(payload: dict[str, Any]) -> dict[str, Any]:
    """Run V4 backtest across one or more selected expired option contracts."""
    underlying = str(payload.get("underlying", "NSE:NIFTY50-INDEX"))
    resolution = str(payload.get("resolution", "5"))
    contracts = payload.get("contracts") or []
    params = payload.get("params") or {}
    spot_bias_mode = str(params.get("spot_bias_mode", "OFF (Option Chart Only)"))

    if not contracts:
        raise ValueError("Select at least one expired option contract to backtest.")

    # Optional Spot V11 bias lookup if user enabled Spot Bias
    spot_lookup: dict[int, tuple[int, int, int, float, float]] | None = None
    if spot_bias_mode != "OFF (Option Chart Only)":
        all_from = min(str(c["range_from"]) for c in contracts)
        all_to = max(str(c["range_to"]) for c in contracts)
        spot_from = (datetime.strptime(all_from, "%Y-%m-%d").date() - timedelta(days=10)).strftime("%Y-%m-%d")
        spot_df = _fetch_spot_for_v11(underlying, spot_from, all_to)
        if not spot_df.empty:
            spot_lookup = _build_spot_bias_lookup(spot_df)

    all_trades: list[dict[str, Any]] = []
    contract_results: list[dict[str, Any]] = []
    cache_hits = 0
    api_calls = 0

    for item in contracts:
        opt_sym = str(item["symbol"])
        expiry_date = str(item["expiry_date"])
        range_from = str(item["range_from"])
        range_to = str(item["range_to"])
        strike = _safe_float(item.get("strike"))
        opt_type = str(item.get("option_type") or ("PE" if opt_sym.upper().endswith("PE") else "CE"))

        records, from_cache = fetch_expired_candles_cached(opt_sym, resolution, range_from, range_to)
        if from_cache:
            cache_hits += 1
        else:
            api_calls += 1

        df_ind = compute_v4_option_indicators(records, params)
        candles_out, trades_out = backtest_single_expired_contract(
            df_ind,
            option_symbol=opt_sym,
            expiry_date=expiry_date,
            strike=strike,
            option_type=opt_type,
            params=params,
            spot_lookup=spot_lookup,
            spot_or_map=spot_or_map,
            breakout_time_map=breakout_time_map,
            fut_vwap_lookup=fut_vwap_lookup,
            spot_zone_lookup=spot_zone_lookup,
        )
        all_trades.extend(trades_out)
        contract_results.append(
            {
                "symbol": opt_sym,
                "expiry_date": expiry_date,
                "strike": strike,
                "option_type": opt_type,
                "from_cache": from_cache,
                "candle_count": len(candles_out),
                "trade_count": len(trades_out),
                "candles": candles_out,
                "trades": trades_out,
            }
        )

    all_trades.sort(key=lambda t: (t["entry_ts"], t["option_symbol"]))

    total_trades = len(all_trades)
    wins = [t for t in all_trades if t["pnl"] > 0]
    losses = [t for t in all_trades if t["pnl"] < 0]
    win_rate = round((len(wins) / total_trades) * 100.0, 2) if total_trades > 0 else 0.0
    net_points = round(sum(t["points"] for t in all_trades), 2)
    net_pnl = round(sum(t["pnl"] for t in all_trades), 2)
    gross_profit = sum(t["pnl"] for t in wins)
    gross_loss = abs(sum(t["pnl"] for t in losses))
    profit_factor = round(gross_profit / gross_loss, 2) if gross_loss > 0 else (99.9 if gross_profit > 0 else 0.0)

    cum_pnl = 0.0
    peak = 0.0
    max_dd = 0.0
    for t in all_trades:
        cum_pnl += t["pnl"]
        peak = max(peak, cum_pnl)
        max_dd = max(max_dd, peak - cum_pnl)

    return {
        "summary": {
            "total_trades": total_trades,
            "winning_trades": len(wins),
            "losing_trades": len(losses),
            "win_rate": win_rate,
            "net_points": net_points,
            "net_pnl": net_pnl,
            "max_drawdown": round(max_dd, 2),
            "profit_factor": profit_factor,
            "contracts_tested": len(contract_results),
            "cache_hits": cache_hits,
            "api_calls": api_calls,
        },
        "quota": get_expired_quota_status(),
        "contracts": contract_results,
        "trades": all_trades,
    }


def _fetch_active_optionchain_map(fyers: Any, underlying: str) -> tuple[str | None, dict[tuple[int, str], str]]:
    """Fetch current active weekly/monthly expiry date (YYYY-MM-DD) and strike->symbol map."""
    try:
        resp = fyers.optionchain({"symbol": underlying, "strikecount": 40, "timestamp": ""})
        if not isinstance(resp, dict) or resp.get("s") != "ok":
            return None, {}
        data = resp.get("data") or {}
        exp_list = data.get("expiryData") or []
        active_exp_iso: str | None = None
        if exp_list and isinstance(exp_list[0], dict) and exp_list[0].get("date"):
            raw_d = str(exp_list[0]["date"]).strip()
            try:
                active_exp_iso = datetime.strptime(raw_d, "%d-%m-%Y").strftime("%Y-%m-%d")
            except ValueError:
                active_exp_iso = raw_d[:10]

        sym_map: dict[tuple[int, str], str] = {}
        for item in data.get("optionsChain") or []:
            sp = item.get("strike_price")
            ot = item.get("option_type")
            sym = item.get("symbol")
            if sp is not None and float(sp) > 0 and ot in ("CE", "PE") and sym:
                sym_map[(int(round(float(sp))), str(ot))] = str(sym)
        return active_exp_iso, sym_map
    except Exception:
        return None, {}


def fetch_expired_daily_candles_cached(
    option_symbol: str,
    resolution: str,
    trade_date: str,
    expiry_date: str | None = None,
) -> tuple[list[dict[str, Any]], bool, bool]:
    """Load full-day option candles (09:15-15:30 IST).

    For active/unexpired contracts (expiry_date >= today), uses standard fyers.history()
    with 0 Expired F&O quota impact. Returns (records, from_cache, used_expired_api).
    """
    cached = get_cached_expired_daily(option_symbol, resolution, trade_date)
    if cached is not None:
        return cached, True, False

    fyers = get_fyers_client_if_connected()
    if fyers is None:
        raise ValueError("Fyers API is not connected. Please connect your Fyers token in Fyers & Manual first.")

    today_str = _today_ist_str()
    is_active = bool(expiry_date and expiry_date >= today_str)

    if is_active:
        time.sleep(0.25)
        resp = fyers.history(
            {
                "symbol": option_symbol,
                "resolution": resolution,
                "date_format": "1",
                "range_from": trade_date,
                "range_to": trade_date,
                "cont_flag": "1",
            }
        )
        if not isinstance(resp, dict):
            raise ValueError(f"Unexpected history() response for active {option_symbol} ({trade_date}): {resp}")
        status = resp.get("s")
        if status == "no_data":
            return [], False, False
        if status != "ok":
            raise ValueError(
                f"Fyers history() failed for active {option_symbol} ({trade_date}): {resp.get('message', resp)}"
            )
        records = _candles_to_records(resp.get("candles") or [])
        if records:
            save_cached_expired_daily(option_symbol, resolution, trade_date, records)
        return records, False, False

    # Safe 0.30s throttle (~180-200 reqs/min, comfortably below FYERS Prime 500 reqs/min)
    # with automatic 3.0s backoff retry on -429 rate-limit responses.
    resp: Any = None
    for attempt in range(3):
        time.sleep(0.30)
        resp = fyers.fno_historical_data(
            {
                "symbol": option_symbol,
                "resolution": resolution,
                "date_format": "1",
                "range_from": trade_date,
                "range_to": trade_date,
                "include_oi": 1,
                "include_greeks": 1,
            }
        )
        increment_fyers_daily_usage(today_str, 1)
        if isinstance(resp, dict) and (
            resp.get("code") in (-429, 429) or "rate limit" in str(resp.get("message", "")).lower()
        ):
            if attempt < 2:
                time.sleep(3.0)
                continue
        break

    if not isinstance(resp, dict):
        raise ValueError(f"Unexpected fno_historical_data response for {option_symbol} ({trade_date}): {resp}")

    status = resp.get("s")
    if status == "no_data":
        return [], False, True
    if status != "ok":
        raise ValueError(
            f"Fyers fno_historical_data failed for {option_symbol} ({trade_date}): {resp}"
        )

    records = _candles_to_records(resp.get("candles") or [])
    if records:
        save_cached_expired_daily(option_symbol, resolution, trade_date, records)
    return records, False, True


def _match_strike_symbol(contracts: list[dict[str, Any]], strike: int, opt_type: str) -> str | None:
    matching = [c for c in contracts if c["option_type"] == opt_type and c["strike"] is not None]
    if not matching:
        return None
    for c in matching:
        if int(round(c["strike"])) == strike:
            return c["symbol"]
    # Snap to nearest available strike if exact ATM strike is missing
    nearest = min(matching, key=lambda c: abs(float(c["strike"]) - strike))
    return nearest["symbol"]


def _fetch_spot_daily_1d(underlying: str, range_from: str, range_to: str) -> pd.DataFrame:
    """Fetch Daily (1D) Spot candles for dates earlier than Fyers 5m retention (~9.5 months)."""
    fyers = get_fyers_client_if_connected()
    if fyers is None:
        return pd.DataFrame()
    resp = fyers.history(
        {
            "symbol": underlying,
            "resolution": "1D",
            "date_format": "1",
            "range_from": range_from,
            "range_to": range_to,
            "cont_flag": "1",
        }
    )
    if not isinstance(resp, dict) or resp.get("s") != "ok":
        return pd.DataFrame()
    rows = []
    for c in resp.get("candles") or []:
        dt_ist = datetime.fromtimestamp(int(c[0]), tz=IST)
        rows.append(
            {
                "date_str": dt_ist.strftime("%Y-%m-%d"),
                "open": float(c[1]),
                "high": float(c[2]),
                "low": float(c[3]),
                "close": float(c[4]),
            }
        )
    return pd.DataFrame(rows)


def scan_trading_days_v3(
    underlying: str,
    range_from: str,
    range_to: str,
    resolution: str = "5",
    direction_mode: str = "VWAP_MORNING_BO",
    strike_offset: int = 0,
) -> dict[str, Any]:
    """Step 1: Scan Spot Morning VWAP Breakout / V11 Bias -> ATM/ITM/OTM Strike (0 Expired Quota)."""
    fyers = get_fyers_client_if_connected()
    if fyers is None:
        raise ValueError("Fyers API is not connected. Please connect your Fyers token in Fyers & Manual first.")

    try:
        start_dt = datetime.strptime(str(range_from).strip()[:10], "%Y-%m-%d").date()
        end_dt = datetime.strptime(str(range_to).strip()[:10], "%Y-%m-%d").date()
    except ValueError as exc:
        raise ValueError("Dates must be formatted as YYYY-MM-DD.") from exc

    max_end = datetime.now(IST).date() - timedelta(days=1)
    if end_dt > max_end:
        end_dt = max_end
    if start_dt > end_dt:
        start_dt = end_dt - timedelta(days=30)

    start_str = start_dt.strftime("%Y-%m-%d")
    end_str = end_dt.strftime("%Y-%m-%d")
    strike_step = 100 if "SENSEX" in underlying.upper() else 50
    cache_scope = f"{underlying}|{direction_mode}|{strike_offset}|v3_fut"
    cached_keys = list_cached_expired_daily_keys(resolution)
    cached_by_date_suffix: dict[tuple[str, str], str] = {}
    for sym_c, dt_c in cached_keys:
        if sym_c.endswith("CE") or sym_c.endswith("PE"):
            cached_by_date_suffix[(dt_c, sym_c[-7:])] = sym_c

    def _refresh_cache_flags(day_list: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for d in day_list:
            d_copy = dict(d)
            dt_s = str(d_copy["date"])
            ce_s = int(d_copy.get("ce_strike") or d_copy["atm_strike"])
            pe_s = int(d_copy.get("pe_strike") or d_copy["atm_strike"])
            exp_s = str(d_copy["expiry_date"])
            if not d_copy.get("ce_symbol") or not d_copy.get("pe_symbol"):
                c_list = get_cached_expired_contracts(underlying, exp_s)
                if c_list:
                    d_copy["ce_symbol"] = _match_strike_symbol(c_list, ce_s, "CE")
                    d_copy["pe_symbol"] = _match_strike_symbol(c_list, pe_s, "PE")
            ce_sym = d_copy.get("ce_symbol") or cached_by_date_suffix.get((dt_s, f"{ce_s}CE"))
            pe_sym = d_copy.get("pe_symbol") or cached_by_date_suffix.get((dt_s, f"{pe_s}PE"))
            if ce_sym and not d_copy.get("ce_symbol"):
                d_copy["ce_symbol"] = ce_sym
            if pe_sym and not d_copy.get("pe_symbol"):
                d_copy["pe_symbol"] = pe_sym
            d_copy["ce_cached"] = bool(ce_sym and (ce_sym, dt_s) in cached_keys)
            d_copy["pe_cached"] = bool(pe_sym and (pe_sym, dt_s) in cached_keys)
            out.append(d_copy)
        return out

    # Check SQLite scanned_spot_days_cache first so repeat 1-year scans are instant
    cached_days_map = get_cached_scanned_days(cache_scope, start_str, end_str)
    if cached_days_map:
        min_c = min(cached_days_map.keys())
        max_c = max(cached_days_map.keys())
        if min_c <= (start_dt + timedelta(days=4)).strftime("%Y-%m-%d") and max_c >= (end_dt - timedelta(days=4)).strftime("%Y-%m-%d"):
            ordered = [cached_days_map[k] for k in sorted(cached_days_map.keys())]
            return {
                "underlying": underlying,
                "resolution": resolution,
                "days": _refresh_cache_flags(ordered),
                "quota": get_expired_quota_status(),
            }

    # Fetch 5m Spot (for 09:15 ATM & V11) AND 5m Futures with real volume (0 Expired Quota)
    warmup_start = (start_dt - timedelta(days=12)).strftime("%Y-%m-%d")
    spot_df = _fetch_spot_for_v11(underlying, warmup_start, end_str)
    nifty_fut_sym = get_current_nifty_futures_symbol()
    if "SENSEX" in underlying.upper():
        fut_sym = nifty_fut_sym.replace("NSE:NIFTY", "BSE:SENSEX")
    else:
        fut_sym = nifty_fut_sym
    fut_df = _fetch_spot_for_v11(fut_sym, warmup_start, end_str)

    fut_by_date: dict[str, pd.DataFrame] = {}
    if not fut_df.empty and (fut_df["volume"] > 0).any():
        fut_df["date_str"] = fut_df["timestamp"].dt.strftime("%Y-%m-%d")
        fut_df["time_obj"] = fut_df["timestamp"].dt.time
        fut_df["time_str"] = fut_df["timestamp"].dt.strftime("%H:%M")
        fut_df["rng"] = (fut_df["high"] - fut_df["low"]).clip(lower=1e-4)
        fut_df["eff_vol"] = fut_df["volume"].where(fut_df["volume"] > 0, fut_df["rng"])
        fut_df["hlc3"] = (fut_df["high"] + fut_df["low"] + fut_df["close"]) / 3.0
        fut_df["tpv"] = fut_df["hlc3"] * fut_df["eff_vol"]
        fut_df["fut_vwap"] = (
            fut_df.groupby("date_str")["tpv"].cumsum()
            / fut_df.groupby("date_str")["eff_vol"].cumsum()
        )
        for fd_str, fg in fut_df.groupby("date_str"):
            fut_by_date[str(fd_str)] = fg.sort_values("timestamp").reset_index(drop=True)

    # Fetch expiries covering [start_dt, end_dt]
    exp_res = fetch_expiry_dates_v3(
        symbol=underlying,
        range_from=start_str,
        range_to=end_str,
    )
    expiry_dates = exp_res["expiry_dates"]
    active_exp_iso, active_sym_map = _fetch_active_optionchain_map(fyers, underlying)
    today_str = _today_ist_str()

    if not expiry_dates and not active_exp_iso:
        raise ValueError(f"No expired or active weekly option dates found for {underlying} in that range.")

    days_by_date: dict[str, dict[str, Any]] = {}
    earliest_5m_date: str | None = None

    if not spot_df.empty:
        spot_lookup = _build_spot_bias_lookup(spot_df)
        spot_df["date_str"] = spot_df["timestamp"].dt.strftime("%Y-%m-%d")
        spot_df["time_obj"] = spot_df["timestamp"].dt.time
        spot_df["time_str"] = spot_df["timestamp"].dt.strftime("%H:%M")
        # Session-anchored Spot VWAP resetting daily at 09:15 IST (range as volume proxy)
        spot_df["rng"] = (spot_df["high"] - spot_df["low"]).clip(lower=1e-4)
        spot_df["hlc3"] = (spot_df["high"] + spot_df["low"] + spot_df["close"]) / 3.0
        spot_df["tpv"] = spot_df["hlc3"] * spot_df["rng"]
        spot_df["spot_vwap"] = spot_df.groupby("date_str")["tpv"].cumsum() / spot_df.groupby("date_str")["rng"].cumsum()
        earliest_5m_date = str(spot_df["date_str"].min())

        target_days = spot_df[(spot_df["date_str"] >= start_str) & (spot_df["date_str"] <= end_str)]
        for date_str, day_df in target_days.groupby("date_str", sort=True):
            active_exp = next((e for e in expiry_dates if e >= date_str), None)
            is_active_contract = False
            if active_exp is None and active_exp_iso and active_exp_iso >= date_str:
                active_exp = active_exp_iso
                is_active_contract = True
            elif active_exp is not None and active_exp >= today_str:
                is_active_contract = True
            if active_exp is None:
                continue

            day_df = day_df.sort_values("timestamp").reset_index(drop=True)
            spot_open = round(float(day_df.iloc[0]["open"]), 2)
            breakout_time: str | None = None
            breakout_spot = spot_open

            if direction_mode == "VWAP_MORNING_BO":
                # Use real-volume Futures VWAP when available, else fallback to Spot VWAP
                src_df = fut_by_date.get(str(date_str))
                vwap_col = "fut_vwap" if src_df is not None else "spot_vwap"
                if src_df is None:
                    src_df = day_df

                spot_bias = "NEUTRAL"
                flips = 0
                for idx_m in range(len(src_df)):
                    mr = src_df.iloc[idx_m]
                    mt = mr["time_obj"]
                    if mt < dt_time(9, 20):
                        continue
                    if mt > dt_time(9, 50):
                        break
                    mo = float(mr["open"])
                    mh = float(mr["high"])
                    ml = float(mr["low"])
                    mc = float(mr["close"])
                    mv = float(mr[vwap_col])
                    mrng = max(mh - ml, 1e-4)
                    mbody = abs(mc - mo)
                    prev_c = float(src_df.iloc[idx_m - 1]["close"]) if idx_m > 0 else mo
                    prev_v = float(src_df.iloc[idx_m - 1][vwap_col]) if idx_m > 0 else mv

                    if spot_bias == "NEUTRAL":
                        bull_bo = (mc > mv) and (mc > mo) and (
                            mo <= mv or ml <= mv or prev_c <= prev_v or mbody >= 0.45 * mrng
                        )
                        bear_bo = (mc < mv) and (mc < mo) and (
                            mo >= mv or mh >= mv or prev_c >= prev_v or mbody >= 0.45 * mrng
                        )
                        if bull_bo:
                            spot_bias = "CALL"
                            breakout_time = str(mr["time_str"])
                            breakout_spot = round(mc, 2)
                        elif bear_bo:
                            spot_bias = "PUT"
                            breakout_time = str(mr["time_str"])
                            breakout_spot = round(mc, 2)
                    elif spot_bias == "CALL":
                        # Check for decisive VWAP Rejection Flip (close back below Futures VWAP)
                        if (mc < mv) and (mc < mo) and (mbody >= 0.40 * mrng):
                            flips += 1
                            if flips >= 2:
                                spot_bias = "NEUTRAL"
                                break
                            spot_bias = "PUT"
                            breakout_time = str(mr["time_str"])
                            breakout_spot = round(mc, 2)
                    elif spot_bias == "PUT":
                        # Check for decisive VWAP Reclaim Flip (close back above Futures VWAP)
                        if (mc > mv) and (mc > mo) and (mbody >= 0.40 * mrng):
                            flips += 1
                            if flips >= 2:
                                spot_bias = "NEUTRAL"
                                break
                            spot_bias = "CALL"
                            breakout_time = str(mr["time_str"])
                            breakout_spot = round(mc, 2)
            else:
                morning_df = day_df[day_df["time_obj"] <= dt_time(12, 0)]
                call_votes = 0
                put_votes = 0
                last_bias = 0
                for _, mr in morning_df.iterrows():
                    ts = int(mr["timestamp"].timestamp())
                    s5, s15, s30, _, _ = spot_lookup.get(ts, (0, 0, 0, 0.0, 0.0))
                    htf_bias = 1 if (s15 + s30) > 0 else (-1 if (s15 + s30) < 0 else 0)
                    early_bias = s15 if (s15 != 0 and s15 == s5) else 0
                    b = htf_bias if htf_bias != 0 else early_bias
                    if b == 1:
                        call_votes += 1
                    elif b == -1:
                        put_votes += 1
                    if b != 0:
                        last_bias = b

                if last_bias == 1 and call_votes > put_votes:
                    spot_bias = "CALL"
                elif last_bias == -1 and put_votes > call_votes:
                    spot_bias = "PUT"
                elif call_votes >= put_votes + 3:
                    spot_bias = "CALL"
                elif put_votes >= call_votes + 3:
                    spot_bias = "PUT"
                else:
                    spot_bias = "NEUTRAL"

            base_atm = int(round(spot_open / strike_step) * strike_step)
            ce_strike = base_atm - strike_offset * strike_step
            pe_strike = base_atm + strike_offset * strike_step
            atm_strike = ce_strike if spot_bias == "CALL" else (pe_strike if spot_bias == "PUT" else base_atm)

            ce_symbol = active_sym_map.get((ce_strike, "CE")) if is_active_contract else None
            pe_symbol = active_sym_map.get((pe_strike, "PE")) if is_active_contract else None

            days_by_date[str(date_str)] = {
                "date": str(date_str),
                "expiry_date": active_exp,
                "is_active": is_active_contract,
                "spot_open": spot_open,
                "breakout_time": breakout_time,
                "breakout_spot": breakout_spot,
                "atm_strike": atm_strike,
                "ce_strike": ce_strike,
                "pe_strike": pe_strike,
                "spot_bias": spot_bias,
                "ce_symbol": ce_symbol,
                "pe_symbol": pe_symbol,
            }

    # Recover older dates (e.g. Jan-Mar 2026) via Daily 1D Spot candles when 5m is unavailable
    if earliest_5m_date is None or start_str < earliest_5m_date:
        daily_end = (
            (datetime.strptime(earliest_5m_date, "%Y-%m-%d").date() - timedelta(days=1)).strftime("%Y-%m-%d")
            if earliest_5m_date
            else end_str
        )
        if start_str <= daily_end:
            daily_df = _fetch_spot_daily_1d(underlying, start_str, daily_end)
            for _, dr in daily_df.iterrows():
                date_str = str(dr["date_str"])
                if date_str in days_by_date or date_str < start_str or date_str > end_str:
                    continue
                active_exp = next((e for e in expiry_dates if e >= date_str), None)
                if active_exp is None:
                    continue
                spot_open = round(float(dr["open"]), 2)
                base_atm = int(round(spot_open / strike_step) * strike_step)
                ce_strike = base_atm - strike_offset * strike_step
                pe_strike = base_atm + strike_offset * strike_step
                days_by_date[date_str] = {
                    "date": date_str,
                    "expiry_date": active_exp,
                    "is_active": bool(active_exp >= today_str),
                    "spot_open": spot_open,
                    "breakout_time": None,
                    "breakout_spot": spot_open,
                    "atm_strike": base_atm,
                    "ce_strike": ce_strike,
                    "pe_strike": pe_strike,
                    "spot_bias": "NEUTRAL",
                    "ce_symbol": None,
                    "pe_symbol": None,
                }

    if not days_by_date:
        raise ValueError(f"No Spot trading days found for {underlying} between {start_str} and {end_str}.")

    ordered_days = [days_by_date[k] for k in sorted(days_by_date.keys())]
    save_cached_scanned_days(cache_scope, ordered_days)

    return {
        "underlying": underlying,
        "resolution": resolution,
        "days": _refresh_cache_flags(ordered_days),
        "quota": get_expired_quota_status(),
    }


def _compute_fib_916_levels(bar_0915: dict[str, Any]) -> dict[str, Any]:
    """Compute 916 Fibonacci Entry, SL, and Target from the 09:15 1m candle."""
    h1 = float(bar_0915["high"])
    l1 = float(bar_0915["low"])
    rng = max(0.05, h1 - l1)
    entry = round(h1 + 1.0, 2)
    if rng <= 60.0:
        sl = round(l1, 2)
        target = round(l1 + 1.618 * rng, 2)
        setup = "916 Fib 1.618"
    else:
        risk = 0.50 * rng
        sl = round(max(0.05, entry - risk), 2)
        target = round(entry + 1.5 * risk, 2)
        setup = "916 50% 1:1.5R"
    return {
        "h1": round(h1, 2),
        "l1": round(l1, 2),
        "range": round(rng, 2),
        "entry": entry,
        "sl": sl,
        "target": target,
        "setup": setup,
    }


def _simulate_fib_916_day(
    *,
    trade_date: str,
    expiry_date: str,
    strike_ce: float | None,
    strike_pe: float | None,
    ce_sym: str | None,
    pe_sym: str | None,
    ce_records: list[dict[str, Any]],
    pe_records: list[dict[str, Any]],
    lot_size: int,
    cutoff_hhmm: int = 1130,
    spot_bias: str = "NEUTRAL",
    skip_neutral_days: bool = True,
    cap_sl_25_v3b: bool = False,
    entry_mode: str = "CLOSE",
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """916 Fib V2/V3b: 1m close > H1 breakout (>=09:16 IST) gated by Morning Futures VWAP Bias."""
    bias = spot_bias.upper()
    if bias == "NEUTRAL" and skip_neutral_days:
        return [], None

    allow_ce = bias == "CALL" or (bias == "NEUTRAL" and not skip_neutral_days)
    allow_pe = bias == "PUT" or (bias == "NEUTRAL" and not skip_neutral_days)

    def _prep(recs: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, dict[int, dict[str, Any]]]:
        bar_915 = None
        by_ts: dict[int, dict[str, Any]] = {}
        for r in recs:
            ts = int(r["time"])
            dt_ist = datetime.fromtimestamp(ts, tz=IST)
            if dt_ist.strftime("%Y-%m-%d") != trade_date:
                continue
            hhmm = dt_ist.hour * 100 + dt_ist.minute
            item = {**r, "_hhmm": hhmm, "_dt": dt_ist}
            by_ts[ts] = item
            if hhmm == 915 and bar_915 is None:
                bar_915 = item
        return bar_915, by_ts

    ce_915, ce_map = _prep(ce_records) if allow_ce else (None, {})
    pe_915, pe_map = _prep(pe_records) if allow_pe else (None, {})

    ce_lvl = _compute_fib_916_levels(ce_915) if ce_915 else None
    pe_lvl = _compute_fib_916_levels(pe_915) if pe_915 else None

    all_ts = sorted(set(ce_map.keys()) | set(pe_map.keys()))
    winner_side: str | None = None
    entry_ts: int = 0
    entry_bar: dict[str, Any] | None = None

    for ts in all_ts:
        bar_c = ce_map.get(ts)
        bar_p = pe_map.get(ts)
        hhmm = (bar_c or bar_p)["_hhmm"]
        if hhmm < 916 or hhmm > cutoff_hhmm:
            continue
        if entry_mode.upper() == "TOUCH":
            ce_hit = ce_lvl is not None and bar_c is not None and float(bar_c["high"]) >= ce_lvl["entry"]
            pe_hit = pe_lvl is not None and bar_p is not None and float(bar_p["high"]) >= pe_lvl["entry"]
        else:
            ce_hit = ce_lvl is not None and bar_c is not None and float(bar_c["close"]) > ce_lvl["h1"]
            pe_hit = pe_lvl is not None and bar_p is not None and float(bar_p["close"]) > pe_lvl["h1"]
        if ce_hit and pe_hit:
            ce_pct = (float(bar_c["close"]) - ce_lvl["h1"]) / max(0.05, ce_lvl["range"])
            pe_pct = (float(bar_p["close"]) - pe_lvl["h1"]) / max(0.05, pe_lvl["range"])
            winner_side = "CE" if ce_pct >= pe_pct else "PE"
            entry_ts = ts
            entry_bar = bar_c if winner_side == "CE" else bar_p
            break
        elif ce_hit:
            winner_side = "CE"
            entry_ts = ts
            entry_bar = bar_c
            break
        elif pe_hit:
            winner_side = "PE"
            entry_ts = ts
            entry_bar = bar_p
            break

    trades_out: list[dict[str, Any]] = []
    if winner_side and entry_bar is not None:
        lvl = ce_lvl if winner_side == "CE" else pe_lvl
        w_sym = str(ce_sym if winner_side == "CE" else pe_sym)
        w_strike = strike_ce if winner_side == "CE" else strike_pe
        w_map = ce_map if winner_side == "CE" else pe_map
        w_records = ce_records if winner_side == "CE" else pe_records

        entry_px = round(float(lvl["entry"]), 2)
        rng = float(lvl["range"])
        l1 = float(lvl["l1"])

        if cap_sl_25_v3b:
            raw_sl = l1 if rng <= 35.0 else (entry_px - 0.50 * rng)
            risk_amt = min(max(entry_px - raw_sl, 6.0), 25.0)
            sl_px = round(max(1.0, entry_px - risk_amt), 2)
            tp_px = round(entry_px + 1.3 * risk_amt, 2)
            setup_label = "916 V3b 1.3R+BE"
        else:
            if rng <= 60.0:
                sl_px = round(l1, 2)
                tp_px = round(l1 + 1.618 * rng, 2)
                setup_label = "916 V2 Fib 1.618"
            else:
                risk_amt = 0.50 * rng
                sl_px = round(max(0.05, entry_px - risk_amt), 2)
                tp_px = round(entry_px + 1.5 * risk_amt, 2)
                setup_label = "916 V2 50% 1.5R"
            risk_amt = max(1.0, entry_px - sl_px)

        be_locked = False
        exit_px = entry_px
        exit_ts = entry_ts
        exit_reason = "EOD EXIT"

        post_ts = [t for t in sorted(w_map.keys()) if t > entry_ts and w_map[t]["_hhmm"] <= 1515]
        if not post_ts:
            post_ts = [t for t in sorted(w_map.keys()) if t >= entry_ts]

        for t in post_ts:
            b = w_map[t]
            hi = float(b["high"])
            lo = float(b["low"])
            if lo <= sl_px:
                exit_px = sl_px
                exit_ts = t
                exit_reason = "BE HIT" if be_locked else "SL HIT"
                break
            if hi >= tp_px:
                exit_px = tp_px
                exit_ts = t
                exit_reason = "TP HIT"
                break
            if cap_sl_25_v3b and not be_locked and hi >= entry_px + risk_amt:
                be_locked = True
                sl_px = round(entry_px + 1.0, 2)
            exit_px = float(b["close"])
            exit_ts = t

        pts = round(exit_px - entry_px, 2)
        pnl = round(pts * lot_size, 2)
        trades_out.append(
            {
                "option_symbol": w_sym,
                "date": trade_date,
                "expiry_date": expiry_date,
                "strike": w_strike,
                "option_type": winner_side,
                "setup": setup_label,
                "entry_ts": entry_ts,
                "entry_time": datetime.fromtimestamp(entry_ts, tz=IST).strftime("%H:%M"),
                "entry_price": round(entry_px, 2),
                "sl_price": round(sl_px, 2),
                "target_price": round(tp_px, 2),
                "exit_ts": exit_ts,
                "exit_time": datetime.fromtimestamp(exit_ts, tz=IST).strftime("%H:%M"),
                "exit_price": round(exit_px, 2),
                "exit_reason": exit_reason,
                "points": pts,
                "pnl": pnl,
            }
        )

        df_ind = compute_v4_option_indicators(w_records, {})
        candles_out = _df_to_chart_candles(df_ind) if not df_ind.empty else []
        contract_obj = {
            "symbol": w_sym,
            "date": trade_date,
            "expiry_date": expiry_date,
            "strike": w_strike,
            "option_type": winner_side,
            "candle_count": len(candles_out),
            "trade_count": len(trades_out),
            "candles": candles_out,
            "trades": trades_out,
        }
        return trades_out, contract_obj

    # No entry triggered: return CE (or PE) chart preview if available
    preview_sym = ce_sym or pe_sym
    preview_recs = ce_records if ce_sym and ce_records else pe_records
    preview_side = "CE" if (ce_sym and ce_records) else "PE"
    preview_strike = strike_ce if preview_side == "CE" else strike_pe
    if preview_sym and preview_recs:
        df_ind = compute_v4_option_indicators(preview_recs, {})
        candles_out = _df_to_chart_candles(df_ind) if not df_ind.empty else []
        return [], {
            "symbol": str(preview_sym),
            "date": trade_date,
            "expiry_date": expiry_date,
            "strike": preview_strike,
            "option_type": preview_side,
            "candle_count": len(candles_out),
            "trade_count": 0,
            "candles": candles_out,
            "trades": [],
        }
    return [], None


def _df_to_chart_candles(df_ind: pd.DataFrame) -> list[dict[str, Any]]:
    """Convert indicator DataFrame into chart-ready candle dicts matching ExpiredCandlePoint."""
    out: list[dict[str, Any]] = []
    for _, r in df_ind.iterrows():
        ts_obj = r["timestamp"]
        out.append(
            {
                "time": int(ts_obj.timestamp()),
                "timestamp": ts_obj.isoformat(),
                "date": ts_obj.strftime("%Y-%m-%d"),
                "time_str": ts_obj.strftime("%H:%M"),
                "open": round(float(r["open"]), 2),
                "high": round(float(r["high"]), 2),
                "low": round(float(r["low"]), 2),
                "close": round(float(r["close"]), 2),
                "volume": int(r.get("volume", 0) or 0),
                "opt_vwap": round(float(r.get("opt_vwap", r["close"])), 2),
                "opt_ema": round(float(r.get("opt_ema", r["close"])), 2),
                "opt_atr": round(float(r.get("opt_atr", 0.0) or 0.0), 2),
                "opt_rsi": round(float(r.get("opt_rsi", 50.0) or 50.0), 2),
                "signal_buy": False,
                "marker_type": None,
                "marker_price": None,
            }
        )
    return out


def run_expired_batch_backtest(payload: dict[str, Any]) -> dict[str, Any]:
    """Step 2 & 3: Quota-safe batch backtest on Auto-ATM single-day contracts (V5 5m or 916 Fib 1m)."""
    underlying = str(payload.get("underlying", "NSE:NIFTY50-INDEX"))
    resolution = str(payload.get("resolution", "5"))
    days = payload.get("days") or []
    side_mode = str(payload.get("side_mode", "V11_GUIDED"))
    plan_mode = str(payload.get("plan_mode", "PRIME")).upper()
    skip_neutral_days = bool(payload.get("skip_neutral_days", True))
    max_uncached_calls = payload.get("max_uncached_calls")
    if max_uncached_calls is not None:
        max_uncached_calls = int(max_uncached_calls)
    elif plan_mode == "STANDARD":
        max_uncached_calls = 10
    params = dict(payload.get("params") or {})
    strategy_id = str(payload.get("strategy_id") or params.get("strategy_id") or "OPTION_VWAP_V5").upper()
    if strategy_id == "FIB_916":
        resolution = "1"
    # Enforce updated 1-lot + Futures VWAP confirmation defaults if not overridden
    params.setdefault("start_hour", 9)
    params.setdefault("start_min", 19)
    params.setdefault("end_hour", 11)
    params.setdefault("end_min", 30)
    params.setdefault("max_trades_per_day", 2)
    params.setdefault("rr_ratio", 1.3)
    params.setdefault("vwap_body_pct", 0.40)
    params.setdefault("close_top_pct", 0.40)
    params.setdefault("min_sl_pts", 6.0)
    params.setdefault("max_sl_pts", 21.0)
    params.setdefault("allow_wick_vwap_cut", True)
    params.setdefault("be_trigger_r", 1.0)
    params.setdefault("book_partial_at_1r", False)
    params.setdefault("lock_half_r_at_1r", False)
    params.setdefault("stop_after_first_win", True)
    params.setdefault("spot_bias_mode", "Morning Free + V11 HTF")
    params.setdefault("require_spot_or_breakout", False)
    params.setdefault("require_futures_vwap", True)

    if not days:
        raise ValueError("Select at least one trading day from Step 1 to backtest.")

    if strategy_id == "FIB_916":
        lot_size = int(params.get("lot_size", 65))
        cutoff_hhmm = int(params.get("end_hour", 11)) * 100 + int(params.get("end_min", 30))
        cap_sl_25_v3b = bool(params.get("fib_cap_sl_25", False))
        skip_0dte_expiry = bool(params.get("skip_0dte_expiry", False))
        entry_mode = str(params.get("fib_entry_mode", "CLOSE")).upper()
        fib_trades: list[dict[str, Any]] = []
        fib_contracts: list[dict[str, Any]] = []
        fib_cache_hits = 0
        fib_api_calls = 0
        fib_skipped = 0
        fib_no_data = 0
        active_map_fib: dict[tuple[int, str], str] | None = None

        for d_obj in days:
            trade_date = str(d_obj["date"])
            expiry_date = str(d_obj["expiry_date"])
            if skip_0dte_expiry and trade_date == expiry_date:
                continue
            d_bias = str(d_obj.get("spot_bias", "NEUTRAL")).upper()
            if d_bias == "NEUTRAL" and skip_neutral_days:
                continue

            want_ce = d_bias == "CALL" or (d_bias == "NEUTRAL" and not skip_neutral_days)
            want_pe = d_bias == "PUT" or (d_bias == "NEUTRAL" and not skip_neutral_days)

            strike_ce = _safe_float(d_obj.get("ce_strike")) or _safe_float(d_obj.get("atm_strike"))
            strike_pe = _safe_float(d_obj.get("pe_strike")) or _safe_float(d_obj.get("atm_strike"))
            ce_sym = (str(d_obj.get("ce_symbol")) if d_obj.get("ce_symbol") else None) if want_ce else None
            pe_sym = (str(d_obj.get("pe_symbol")) if d_obj.get("pe_symbol") else None) if want_pe else None
            is_active_c = bool(d_obj.get("is_active")) or (expiry_date >= _today_ist_str())

            if ((want_ce and not ce_sym) or (want_pe and not pe_sym)) and (strike_ce is not None or strike_pe is not None):
                if is_active_c:
                    if active_map_fib is None:
                        f_cli = get_fyers_client_if_connected()
                        _, active_map_fib = _fetch_active_optionchain_map(f_cli, underlying) if f_cli else (None, {})
                    if want_ce and not ce_sym and strike_ce is not None:
                        ce_sym = active_map_fib.get((int(round(strike_ce)), "CE"))
                    if want_pe and not pe_sym and strike_pe is not None:
                        pe_sym = active_map_fib.get((int(round(strike_pe)), "PE"))
                else:
                    if max_uncached_calls is not None and fib_api_calls >= max_uncached_calls:
                        fib_skipped += 1
                        continue
                    c_res = fetch_expired_contracts_v3(underlying, expiry_date, "ALL")
                    if want_ce and not ce_sym and strike_ce is not None:
                        ce_sym = _match_strike_symbol(c_res["contracts"], int(round(strike_ce)), "CE")
                    if want_pe and not pe_sym and strike_pe is not None:
                        pe_sym = _match_strike_symbol(c_res["contracts"], int(round(strike_pe)), "PE")

            ce_recs: list[dict[str, Any]] = []
            pe_recs: list[dict[str, Any]] = []
            day_from_cache = True
            for sym_item, target_list in [(ce_sym, ce_recs), (pe_sym, pe_recs)]:
                if not sym_item:
                    continue
                is_c = get_cached_expired_daily(sym_item, "1", trade_date) is not None
                if not is_c and not is_active_c and max_uncached_calls is not None and fib_api_calls >= max_uncached_calls:
                    fib_skipped += 1
                    continue
                recs, fc, u_api = fetch_expired_daily_candles_cached(sym_item, "1", trade_date, expiry_date=expiry_date)
                if not recs:
                    fib_no_data += 1
                    continue
                target_list.extend(recs)
                if fc:
                    fib_cache_hits += 1
                elif u_api:
                    fib_api_calls += 1
                    day_from_cache = False

            t_list, c_obj = _simulate_fib_916_day(
                trade_date=trade_date,
                expiry_date=expiry_date,
                strike_ce=strike_ce,
                strike_pe=strike_pe,
                ce_sym=ce_sym,
                pe_sym=pe_sym,
                ce_records=ce_recs,
                pe_records=pe_recs,
                lot_size=lot_size,
                cutoff_hhmm=cutoff_hhmm,
                spot_bias=d_bias,
                skip_neutral_days=skip_neutral_days,
                cap_sl_25_v3b=cap_sl_25_v3b,
                entry_mode=entry_mode,
            )
            fib_trades.extend(t_list)
            if c_obj is not None:
                c_obj["from_cache"] = day_from_cache
                fib_contracts.append(c_obj)

        fib_trades.sort(key=lambda t: (t["entry_ts"], t["option_symbol"]))
        tot_t = len(fib_trades)
        w_t = [t for t in fib_trades if t["pnl"] > 0]
        l_t = [t for t in fib_trades if t["pnl"] < 0]
        wr = round((len(w_t) / tot_t) * 100.0, 2) if tot_t > 0 else 0.0
        n_pts = round(sum(t["points"] for t in fib_trades), 2)
        n_pnl = round(sum(t["pnl"] for t in fib_trades), 2)
        g_prof = sum(t["pnl"] for t in w_t)
        g_loss = abs(sum(t["pnl"] for t in l_t))
        pf = round(g_prof / g_loss, 2) if g_loss > 0 else (99.9 if g_prof > 0 else 0.0)
        c_p = 0.0
        pk = 0.0
        m_dd = 0.0
        for t in fib_trades:
            c_p += t["pnl"]
            pk = max(pk, c_p)
            m_dd = max(m_dd, pk - c_p)

        return {
            "summary": {
                "total_trades": tot_t,
                "winning_trades": len(w_t),
                "losing_trades": len(l_t),
                "win_rate": wr,
                "net_points": n_pts,
                "net_pnl": n_pnl,
                "max_drawdown": round(m_dd, 2),
                "profit_factor": pf,
                "contracts_tested": len(fib_contracts),
                "cache_hits": fib_cache_hits,
                "api_calls": fib_api_calls,
                "skipped_due_to_batch_limit": fib_skipped,
                "no_data_count": fib_no_data,
            },
            "setup_breakdown": _build_setup_breakdown(fib_trades),
            "quota": get_expired_quota_status(),
            "contracts": fib_contracts,
            "trades": fib_trades,
        }

    spot_bias_mode = str(params.get("spot_bias_mode", "Morning Free + V11 HTF"))
    require_spot_or_breakout = bool(params.get("require_spot_or_breakout", False))
    require_futures_vwap = bool(params.get("require_futures_vwap", True))
    use_spot_zone = bool(params.get("use_spot_zone", False))
    zone_tol_atr = float(params.get("zone_tol_atr", 0.20))
    spot_lookup: dict[int, tuple[int, int, int, float, float]] | None = None
    spot_or_map: dict[str, tuple[float, float]] | None = None
    spot_zone_lookup: dict[int, tuple[bool, bool]] | None = None
    fut_vwap_lookup: dict[int, tuple[float, float, float, float, float]] | None = None
    all_from = min(str(d["date"]) for d in days)
    all_to = max(str(d["date"]) for d in days)

    if spot_bias_mode != "OFF (Option Chart Only)" or require_spot_or_breakout or use_spot_zone:
        spot_from = (datetime.strptime(all_from, "%Y-%m-%d").date() - timedelta(days=12)).strftime("%Y-%m-%d")
        spot_df = _fetch_spot_for_v11(underlying, spot_from, all_to)
        if not spot_df.empty:
            spot_lookup = _build_spot_bias_lookup(spot_df)
            if use_spot_zone:
                spot_zone_lookup = _build_spot_zone_lookup(spot_df, v11_bars=2, zone_tol_atr=zone_tol_atr)
            spot_df_or = spot_df.copy()
            spot_df_or["date_str"] = spot_df_or["timestamp"].dt.strftime("%Y-%m-%d")
            spot_df_or["time_obj"] = spot_df_or["timestamp"].dt.time
            spot_or_map = {}
            for d_str, g in spot_df_or.groupby("date_str"):
                or_g = g[g["time_obj"] <= dt_time(9, 25)]
                if not or_g.empty:
                    spot_or_map[str(d_str)] = (float(or_g["high"].max()), float(or_g["low"].min()))

    if require_futures_vwap:
        nifty_fut = get_current_nifty_futures_symbol()
        fut_sym = nifty_fut.replace("NSE:NIFTY", "BSE:SENSEX") if "SENSEX" in underlying.upper() else nifty_fut
        fut_df = _fetch_spot_for_v11(fut_sym, all_from, all_to)
        if not fut_df.empty:
            fut_df["date_str"] = fut_df["timestamp"].dt.strftime("%Y-%m-%d")
            fut_df["rng"] = (fut_df["high"] - fut_df["low"]).clip(lower=1e-4)
            fut_df["eff_vol"] = fut_df["volume"].where(fut_df["volume"] > 0, fut_df["rng"])
            fut_df["hlc3"] = (fut_df["high"] + fut_df["low"] + fut_df["close"]) / 3.0
            fut_df["tpv"] = fut_df["hlc3"] * fut_df["eff_vol"]
            fut_df["fut_vwap"] = (
                fut_df.groupby("date_str")["tpv"].cumsum()
                / fut_df.groupby("date_str")["eff_vol"].cumsum()
            )
            fut_vwap_lookup = {}
            for _, fr in fut_df.iterrows():
                fut_vwap_lookup[int(fr["timestamp"].timestamp())] = (
                    float(fr["open"]),
                    float(fr["high"]),
                    float(fr["low"]),
                    float(fr["close"]),
                    float(fr["fut_vwap"]),
                )

    # Build ordered list of (day_obj, option_symbol_or_None, option_type) targets
    targets: list[tuple[dict[str, Any], str | None, str]] = []
    for d in days:
        bias = str(d.get("spot_bias", "NEUTRAL")).upper()
        ce_sym = d.get("ce_symbol")
        pe_sym = d.get("pe_symbol")
        if side_mode == "V11_GUIDED":
            if bias == "CALL":
                targets.append((d, str(ce_sym) if ce_sym else None, "CE"))
            elif bias == "PUT":
                targets.append((d, str(pe_sym) if pe_sym else None, "PE"))
            elif not skip_neutral_days:
                targets.append((d, str(ce_sym) if ce_sym else None, "CE"))
                targets.append((d, str(pe_sym) if pe_sym else None, "PE"))
        elif side_mode == "CE_ONLY":
            targets.append((d, str(ce_sym) if ce_sym else None, "CE"))
        elif side_mode == "PE_ONLY":
            targets.append((d, str(pe_sym) if pe_sym else None, "PE"))
        elif side_mode == "BOTH":
            targets.append((d, str(ce_sym) if ce_sym else None, "CE"))
            targets.append((d, str(pe_sym) if pe_sym else None, "PE"))

    all_trades: list[dict[str, Any]] = []
    contract_results: list[dict[str, Any]] = []
    cache_hits = 0
    api_calls = 0
    skipped_batch = 0
    active_sym_map_cache: dict[tuple[int, str], str] | None = None

    breakout_time_map = {
        str(d["date"]): str(d["breakout_time"])
        for d in days
        if d.get("breakout_time")
    }

    for d_obj, opt_sym, opt_type in targets:
        trade_date = str(d_obj["date"])
        expiry_date = str(d_obj["expiry_date"])
        strike = _safe_float(
            d_obj.get("ce_strike") if opt_type == "CE" else d_obj.get("pe_strike")
        ) or _safe_float(d_obj.get("atm_strike"))
        is_active_contract = bool(d_obj.get("is_active")) or (expiry_date >= _today_ist_str())

        if not opt_sym and strike is not None:
            if is_active_contract:
                if active_sym_map_cache is None:
                    fyers_cli = get_fyers_client_if_connected()
                    if fyers_cli is not None:
                        _, active_sym_map_cache = _fetch_active_optionchain_map(fyers_cli, underlying)
                    else:
                        active_sym_map_cache = {}
                opt_sym = active_sym_map_cache.get((int(round(strike)), opt_type))
            else:
                # Only resolve history_underlying_symbols() if we haven't hit the batch limit
                if max_uncached_calls is not None and api_calls >= max_uncached_calls:
                    skipped_batch += 1
                    continue
                contracts_res = fetch_expired_contracts_v3(underlying, expiry_date, "ALL")
                opt_sym = _match_strike_symbol(contracts_res["contracts"], int(round(strike)), opt_type)

        if not opt_sym:
            continue

        is_cached = get_cached_expired_daily(opt_sym, resolution, trade_date) is not None
        if (
            not is_cached
            and not is_active_contract
            and max_uncached_calls is not None
            and api_calls >= max_uncached_calls
        ):
            skipped_batch += 1
            continue

        records, from_cache, used_expired_api = fetch_expired_daily_candles_cached(
            opt_sym, resolution, trade_date, expiry_date=expiry_date
        )
        if from_cache:
            cache_hits += 1
        elif used_expired_api:
            api_calls += 1

        if not records:
            continue

        df_ind = compute_v4_option_indicators(records, params)
        candles_out, trades_out = backtest_single_expired_contract(
            df_ind,
            option_symbol=opt_sym,
            expiry_date=expiry_date,
            strike=strike,
            option_type=opt_type,
            params=params,
            spot_lookup=spot_lookup,
            spot_or_map=spot_or_map,
            breakout_time_map=breakout_time_map,
            fut_vwap_lookup=fut_vwap_lookup,
            spot_zone_lookup=spot_zone_lookup,
        )
        all_trades.extend(trades_out)
        contract_results.append(
            {
                "symbol": opt_sym,
                "date": trade_date,
                "expiry_date": expiry_date,
                "strike": strike,
                "option_type": opt_type,
                "from_cache": from_cache,
                "candle_count": len(candles_out),
                "trade_count": len(trades_out),
                "candles": candles_out,
                "trades": trades_out,
            }
        )

    all_trades.sort(key=lambda t: (t["entry_ts"], t["option_symbol"]))

    total_trades = len(all_trades)
    wins = [t for t in all_trades if t["pnl"] > 0]
    losses = [t for t in all_trades if t["pnl"] < 0]
    win_rate = round((len(wins) / total_trades) * 100.0, 2) if total_trades > 0 else 0.0
    net_points = round(sum(t["points"] for t in all_trades), 2)
    net_pnl = round(sum(t["pnl"] for t in all_trades), 2)
    gross_profit = sum(t["pnl"] for t in wins)
    gross_loss = abs(sum(t["pnl"] for t in losses))
    profit_factor = round(gross_profit / gross_loss, 2) if gross_loss > 0 else (99.9 if gross_profit > 0 else 0.0)

    cum_pnl = 0.0
    peak = 0.0
    max_dd = 0.0
    for t in all_trades:
        cum_pnl += t["pnl"]
        peak = max(peak, cum_pnl)
        max_dd = max(max_dd, peak - cum_pnl)

    return {
        "summary": {
            "total_trades": total_trades,
            "winning_trades": len(wins),
            "losing_trades": len(losses),
            "win_rate": win_rate,
            "net_points": net_points,
            "net_pnl": net_pnl,
            "max_drawdown": round(max_dd, 2),
            "profit_factor": profit_factor,
            "contracts_tested": len(contract_results),
            "cache_hits": cache_hits,
            "api_calls": api_calls,
            "skipped_due_to_batch_limit": skipped_batch,
        },
        "setup_breakdown": _build_setup_breakdown(all_trades),
        "quota": get_expired_quota_status(),
        "contracts": contract_results,
        "trades": all_trades,
    }


def _build_setup_breakdown(trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Aggregate trades, win rate, net points, and net P&L by Setup Type."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for t in trades:
        s = str(t.get("setup") or "Other")
        groups.setdefault(s, []).append(t)

    out: list[dict[str, Any]] = []
    for setup_name in ["VWAP Cut", "VWAP Wick Cut", "VWAP Bounce"]:
        rows = groups.pop(setup_name, [])
        if not rows:
            continue
        wins = sum(1 for r in rows if r["pnl"] > 0)
        losses = sum(1 for r in rows if r["pnl"] < 0)
        out.append(
            {
                "setup": setup_name,
                "trades": len(rows),
                "wins": wins,
                "losses": losses,
                "win_rate": round((wins / len(rows)) * 100.0, 2),
                "net_points": round(sum(r["points"] for r in rows), 2),
                "net_pnl": round(sum(r["pnl"] for r in rows), 2),
            }
        )
    for setup_name, rows in sorted(groups.items()):
        wins = sum(1 for r in rows if r["pnl"] > 0)
        losses = sum(1 for r in rows if r["pnl"] < 0)
        out.append(
            {
                "setup": setup_name,
                "trades": len(rows),
                "wins": wins,
                "losses": losses,
                "win_rate": round((wins / len(rows)) * 100.0, 2),
                "net_points": round(sum(r["points"] for r in rows), 2),
                "net_pnl": round(sum(r["pnl"] for r in rows), 2),
            }
        )
    return out
