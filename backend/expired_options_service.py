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
import threading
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
    get_cached_fib916_all_for_underlying,
    get_cached_fib916_candles,
    get_cached_fib916_entry,
    get_cached_scanned_days,
    get_fyers_daily_usage,
    increment_fyers_daily_usage,
    list_cached_expired_daily_keys,
    list_cached_fib916_keys,
    save_cached_expired_contracts,
    save_cached_expired_daily,
    save_cached_expired_fno,
    save_cached_fib916_candles,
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
    from_cache = True
    if cache_key in _CONTRACTS_CACHE:
        parsed_all = _CONTRACTS_CACHE[cache_key]
    else:
        db_cached = get_cached_expired_contracts(symbol, expiry_date)
        if db_cached is not None:
            parsed_all = db_cached
            _CONTRACTS_CACHE[cache_key] = parsed_all
        else:
            from_cache = False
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
            increment_fyers_daily_usage(_today_ist_str(), 1)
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
    return {"symbol": symbol, "expiry_date": expiry_date, "contracts": parsed, "from_cache": from_cache}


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
    start_m = int(params.get("start_min", 20))
    end_h = int(params.get("end_hour", 11))
    end_m = int(params.get("end_min", 30))
    start_t = dt_time(start_h, start_m)
    end_t = dt_time(end_h, end_m)
    eod_t = dt_time(15, 15)
    fill_on_next_open = bool(params.get("fill_on_next_open", True))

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
        pending_signal: dict[str, Any] | None = None
        prev_bar_ts: int | None = None

        for i in range(len(day_df)):
            row = day_df.iloc[i]
            orig_idx = int(row["index"])
            ts_dt = pd.Timestamp(row["timestamp"]).tz_convert(IST)
            t_val = ts_dt.time()
            t_str = ts_dt.strftime("%H:%M")
            bar_ts = int(ts_dt.timestamp())
            next_slot = prev_bar_ts is not None and (bar_ts - prev_bar_ts) == 300
            prev_bar_ts = bar_ts

            op = float(row["open"])
            hi = float(row["high"])
            lo = float(row["low"])
            cl = float(row["close"])
            vol_val = float(row.get("volume", 0.0) or 0.0)
            vwap_val = float(row["opt_vwap"])

            # 0. Fill pending setup from previous bar close at this bar's open (Pine V5 execution)
            if fill_on_next_open and pending_signal is not None:
                sig = pending_signal
                pending_signal = None
                fill_risk = float(sig["risk"])
                if next_slot and vol_val > 0 and op > fill_risk and open_pos is None and not stopped_for_day:
                    entry_px = round(op, 2)
                    sl_px = round(max(1.0, entry_px - fill_risk), 2)
                    risk_pts = round(max(1.0, entry_px - sl_px), 2)
                    tp_px = round(entry_px + rr_ratio * risk_pts, 2)
                    trades_today += 1
                    open_pos = {
                        "setup": sig["setup"],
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

            # 1. Manage open position (Open gap precedence -> Stop -> Target -> EOD -> BE lock)
            if open_pos is not None:
                exit_price: float | None = None
                exit_reason: str | None = None

                if op <= open_pos["sl_price"]:
                    exit_price = round(op, 2)
                    exit_reason = "STOP GAP"
                elif op >= open_pos["target_price"]:
                    exit_price = open_pos["target_price"]
                    exit_reason = "TP HIT"
                elif lo <= open_pos["sl_price"]:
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
            if cl <= capped_risk:
                continue

            setup = (
                "VWAP Cut"
                if bool(row["vwap_cut_up"])
                else "VWAP Wick Cut"
                if bool(row["vwap_wick_cut_up"])
                else "VWAP Bounce"
            )

            if fill_on_next_open:
                pending_signal = {"risk": capped_risk, "setup": setup}
            else:
                entry_px = round(cl, 2)
                sl_px = round(max(1.0, cl - capped_risk), 2)
                risk_pts = round(max(1.0, entry_px - sl_px), 2)
                tp_px = round(entry_px + rr_ratio * risk_pts, 2)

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
                "include_oi": 0,
                "include_greeks": 0,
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

    now = datetime.now(IST)
    yesterday = now.date() - timedelta(days=1)
    max_end = now.date() if resolution == "1" and now.time() >= dt_time(15, 30) else yesterday
    if resolution == "1" and end_dt > max_end:
        raise ValueError("Choose a completed date. Today becomes available after 15:30 IST.")
    end_dt = min(end_dt, max_end)
    if start_dt > end_dt:
        raise ValueError("Start date must be on or before the end date.")

    start_str = start_dt.strftime("%Y-%m-%d")
    end_str = end_dt.strftime("%Y-%m-%d")
    strike_step = 100 if "SENSEX" in underlying.upper() else 50
    cache_scope = f"{underlying}|{direction_mode}|{strike_offset}|v4_fib916_histfut"
    cached_keys = list_cached_expired_daily_keys(resolution)
    fib_cached_keys = list_cached_fib916_keys(underlying, resolution) if resolution == "1" else set()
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
            if resolution == "1":
                if (exp_s, ce_s, "CE", dt_s) not in fib_cached_keys and dt_s > "2026-12-29" and exp_s == "2026-12-31":
                    if ("2027-01-05", ce_s, "CE", dt_s) in fib_cached_keys:
                        exp_s = "2027-01-05"
                        d_copy["expiry_date"] = exp_s
                d_copy["ce_cached"] = (exp_s, ce_s, "CE", dt_s) in fib_cached_keys
                d_copy["pe_cached"] = (exp_s, pe_s, "PE", dt_s) in fib_cached_keys
            else:
                d_copy["ce_cached"] = bool(ce_sym and (ce_sym, dt_s) in cached_keys)
                d_copy["pe_cached"] = bool(pe_sym and (pe_sym, dt_s) in cached_keys)
            out.append(d_copy)
        return out

    # Check SQLite scanned_spot_days_cache first so repeat 1-year scans are instant
    cached_days_map = get_cached_scanned_days(cache_scope, start_str, end_str)
    if cached_days_map:
        min_c = min(cached_days_map.keys())
        max_c = max(cached_days_map.keys())
        if (resolution != "1" or max_c == end_str) and min_c <= (start_dt + timedelta(days=4)).strftime("%Y-%m-%d") and max_c >= (end_dt - timedelta(days=4)).strftime("%Y-%m-%d"):
            ordered = [cached_days_map[k] for k in sorted(cached_days_map.keys())]
            return {
                "underlying": underlying,
                "resolution": resolution,
                "days": _refresh_cache_flags(ordered),
                "quota": get_expired_quota_status(),
            }

    # Fetch 5m Spot (for 09:15 ATM & V11) AND historical monthly 5m Futures with real volume (0 Expired Quota)
    warmup_start = (start_dt - timedelta(days=12)).strftime("%Y-%m-%d")
    spot_df = _fetch_spot_for_v11(underlying, warmup_start, end_str)

    # Resolve historical monthly futures contracts covering [start_dt, end_dt]
    fut_by_date: dict[str, pd.DataFrame] = {}
    fut_sym_by_date: dict[str, str] = {}
    month_buckets: dict[str, tuple[str, str]] = {}
    cur_d = start_dt
    while cur_d <= end_dt:
        nifty_f = get_current_nifty_futures_symbol(cur_d)
        f_sym = nifty_f.replace("NSE:NIFTY", "BSE:SENSEX") if "SENSEX" in underlying.upper() else nifty_f
        ds = cur_d.strftime("%Y-%m-%d")
        fut_sym_by_date[ds] = f_sym
        if f_sym not in month_buckets:
            month_buckets[f_sym] = (ds, ds)
        else:
            month_buckets[f_sym] = (month_buckets[f_sym][0], ds)
        cur_d += timedelta(days=1)

    for f_sym, (b_start, b_end) in month_buckets.items():
        fdf_part = _fetch_spot_for_v11(f_sym, b_start, b_end)
        if not fdf_part.empty and (fdf_part["volume"] > 0).any():
            fdf_part["date_str"] = fdf_part["timestamp"].dt.strftime("%Y-%m-%d")
            fdf_part["time_obj"] = fdf_part["timestamp"].dt.time
            fdf_part["time_str"] = fdf_part["timestamp"].dt.strftime("%H:%M")
            fdf_part["rng"] = (fdf_part["high"] - fdf_part["low"]).clip(lower=1e-4)
            fdf_part["eff_vol"] = fdf_part["volume"].where(fdf_part["volume"] > 0, fdf_part["rng"])
            fdf_part["hlc3"] = (fdf_part["high"] + fdf_part["low"] + fdf_part["close"]) / 3.0
            fdf_part["tpv"] = fdf_part["hlc3"] * fdf_part["eff_vol"]
            fdf_part["fut_vwap"] = (
                fdf_part.groupby("date_str")["tpv"].cumsum()
                / fdf_part.groupby("date_str")["eff_vol"].cumsum()
            )
            for fd_str, fg in fdf_part.groupby("date_str"):
                fut_by_date[str(fd_str)] = fg.sort_values("timestamp").reset_index(drop=True)

    # Fetch expiries covering [start_dt, end_dt + 45d] so nearest listed expiry >= session is found even beyond range_to
    # Expired history excludes today. A same-day scan uses the active chain only.
    expiry_dates = []
    if start_dt <= yesterday:
        exp_range_to = min(end_dt + timedelta(days=45), yesterday).isoformat()
        expiry_dates = fetch_expiry_dates_v3(
            symbol=underlying, range_from=start_str, range_to=exp_range_to
        )["expiry_dates"]
    today_str = _today_ist_str()
    active_exp_iso, active_sym_map = (
        _fetch_active_optionchain_map(fyers, underlying)
        if end_dt >= (datetime.now(IST).date() - timedelta(days=7))
        else (None, {})
    )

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
            if resolution == "1" and date_str == today_str and day_df.iloc[0]["time_obj"] != dt_time(9, 15):
                raise ValueError("Today’s 09:15 IST opening candle is unavailable. Retry later.")
            spot_open = round(float(day_df.iloc[0]["open"]), 2)
            breakout_time: str | None = None
            breakout_spot = spot_open

            if direction_mode == "PJ_SPOT_PLAN":
                r0 = day_df.iloc[0]
                so, sh, sl_p, sc = float(r0["open"]), float(r0["high"]), float(r0["low"]), float(r0["close"])
                b0 = (sc - so) / (sh - sl_p) if sh > sl_p else 0.0
                p0 = (2.0 * sc - sh - sl_p) / (sh - sl_p) if sh > sl_p else 0.0
                score = 0.6 * p0 + 0.4 * b0
                if abs(b0) < 0.10 and abs(p0) < 0.60:
                    spot_bias = "NEUTRAL"
                elif score >= 0.30:
                    spot_bias = "CALL"
                    breakout_time = str(r0["time_str"])
                    breakout_spot = round(sc, 2)
                elif score <= -0.30:
                    spot_bias = "PUT"
                    breakout_time = str(r0["time_str"])
                    breakout_spot = round(sc, 2)
                else:
                    spot_bias = "NEUTRAL"
            elif direction_mode == "PJ_FUT_WATCH":
                src_df = fut_by_date.get(str(date_str))
                spot_bias = "NEUTRAL"
                if src_df is not None and not src_df.empty:
                    # Merge spot 5m bars by timestamp for bmag & gRatio
                    spot_by_t = {str(sr["time_str"]): sr for _, sr in day_df.iterrows()}
                    strength = None
                    last_delta = None
                    for idx_m in range(len(src_df)):
                        mr = src_df.iloc[idx_m]
                        mt = mr["time_obj"]
                        if mt < dt_time(9, 15) or mt > dt_time(9, 45):
                            continue
                        fh, fl, fc, fv = float(mr["high"]), float(mr["low"]), float(mr["close"]), float(mr["fut_vwap"])
                        delta = fc - fv
                        fpress = (2.0 * fc - fh - fl) / (fh - fl) if fh > fl else 0.0
                        conf = abs(fpress)
                        sr = spot_by_t.get(str(mr["time_str"]), mr)
                        so, sh, sl_p, sc = float(sr["open"]), float(sr["high"]), float(sr["low"]), float(sr["close"])
                        bmag = (sc - so) / (sh - sl_p) if sh > sl_p else 0.0
                        if mt == dt_time(9, 15):
                            strength = conf
                            small_body = abs(bmag) < 0.10 and conf < 0.80
                            extended = abs(bmag) > 0.70 and conf < 0.95
                            if conf >= 0.10 and not small_body and not extended and delta != 0:
                                spot_bias = "CALL" if delta > 0 else "PUT"
                                breakout_time = str(mr["time_str"])
                                breakout_spot = round(fc, 2)
                                break
                        else:
                            follow = (
                                (last_delta is not None and delta * last_delta < 0)
                                or (conf > 0.50 and (strength or 0.0) < 0.10)
                            ) and (bmag * delta > 0)
                            if delta != 0 and follow:
                                spot_bias = "CALL" if delta > 0 else "PUT"
                                breakout_time = str(mr["time_str"])
                                breakout_spot = round(fc, 2)
                                break
                        last_delta = delta
            elif direction_mode == "VWAP_MORNING_BO":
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

            ce_symbol = active_sym_map.get((ce_strike, "CE")) if (is_active_contract and active_exp == active_exp_iso) else None
            pe_symbol = active_sym_map.get((pe_strike, "PE")) if (is_active_contract and active_exp == active_exp_iso) else None
            bias_source = (
                f"FUTURES:{fut_sym_by_date.get(str(date_str), '')}"
                if str(date_str) in fut_by_date
                else f"SPOT:{underlying}"
            )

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
                "bias_source": bias_source,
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


def _tick_round(val: float, tick: float = 0.05) -> float:
    """Round price to the nearest NSE/BSE option tick (0.05)."""
    return round(round(float(val) / tick) * tick, 2)


def _get_historical_lot_size(underlying: str, trade_date: str) -> int:
    """Return historical exchange lot size for the given underlying and session date."""
    u = underlying.upper()
    if "SENSEX" in u:
        return 10 if trade_date < "2025-01-01" else 20
    if trade_date < "2024-04-26":
        return 50
    if trade_date < "2024-11-20":
        return 25
    if trade_date < "2025-12-31":
        return 75
    return 65


def _match_exact_strike_symbol(contracts: list[dict[str, Any]], strike: int, opt_type: str) -> str | None:
    """Match an exact strike contract without snapping to neighboring strikes."""
    for c in contracts:
        if c.get("option_type") == opt_type and c.get("strike") is not None:
            if int(round(float(c["strike"]))) == int(strike):
                return str(c["symbol"])
    return None


def _validate_1m_session(
    recs: list[dict[str, Any]],
    trade_date: str,
) -> dict[str, Any]:
    """Validate 1m option session in IST: 09:15 bar, duplicates, and minute-by-minute continuity."""
    by_ts: dict[int, dict[str, Any]] = {}
    by_hhmm: dict[int, dict[str, Any]] = {}
    raw_count = 0
    for r in recs:
        ts = int(r["time"])
        dt_ist = datetime.fromtimestamp(ts, tz=IST)
        if dt_ist.strftime("%Y-%m-%d") != trade_date:
            continue
        raw_count += 1
        hhmm = dt_ist.hour * 100 + dt_ist.minute
        item = {**r, "_hhmm": hhmm, "_dt": dt_ist, "_ts": ts}
        by_ts[ts] = item
        by_hhmm[hhmm] = item

    duplicates = max(0, raw_count - len(by_ts))
    bar_915 = by_hhmm.get(915)
    sorted_ts = sorted(by_ts.keys())
    max_hhmm = by_ts[sorted_ts[-1]]["_hhmm"] if sorted_ts else 0

    def has_contiguous_range(end_hhmm: int) -> bool:
        if not bar_915 or not sorted_ts:
            return False
        t0 = bar_915["_ts"]
        end_h, end_m = divmod(end_hhmm, 100)
        t_end_dt = bar_915["_dt"].replace(hour=end_h, minute=end_m, second=0, microsecond=0)
        t_end = int(t_end_dt.timestamp())
        cur = t0
        while cur <= t_end:
            if cur not in by_ts:
                return False
            cur += 60
        return True

    return {
        "bar_915": bar_915,
        "by_ts": by_ts,
        "by_hhmm": by_hhmm,
        "sorted_ts": sorted_ts,
        "duplicates": duplicates,
        "max_hhmm": max_hhmm,
        "has_contiguous_range": has_contiguous_range,
    }


def _compute_guided_bias_timeline(
    fut_bars: list[dict[str, Any]],
) -> list[tuple[int, str]]:
    """Build causal (known_ts, bias) timeline using only closed 5m futures bars."""
    if not fut_bars:
        return []
    ordered = sorted(fut_bars, key=lambda b: int(b["ts"]))
    cum_tpv = 0.0
    cum_vol = 0.0
    prev_c = None
    prev_v = None
    cur_bias = "NEUTRAL"
    flips = 0
    timeline: list[tuple[int, str]] = []

    for b in ordered:
        ts = int(b["ts"])
        dt_ist = datetime.fromtimestamp(ts, tz=IST)
        hhmm = dt_ist.hour * 100 + dt_ist.minute
        mo = float(b["open"])
        mh = float(b["high"])
        ml = float(b["low"])
        mc = float(b["close"])
        mv_raw = float(b.get("volume", 0.0))
        mrng = max(mh - ml, 1e-4)
        eff_vol = mv_raw if mv_raw > 0 else mrng
        hlc3 = (mh + ml + mc) / 3.0
        cum_tpv += hlc3 * eff_vol
        cum_vol += eff_vol
        mv = cum_tpv / cum_vol if cum_vol > 0 else mc

        if 920 <= hhmm <= 950:
            mbody = abs(mc - mo)
            pc = prev_c if prev_c is not None else mo
            pv = prev_v if prev_v is not None else mv
            known_ts = ts + 300
            if cur_bias == "NEUTRAL":
                bull_bo = (mc > mv) and (mc > mo) and (mo <= mv or ml <= mv or pc <= pv or mbody >= 0.45 * mrng)
                bear_bo = (mc < mv) and (mc < mo) and (mo >= mv or mh >= mv or pc >= pv or mbody >= 0.45 * mrng)
                if bull_bo:
                    cur_bias = "CALL"
                    timeline.append((known_ts, cur_bias))
                elif bear_bo:
                    cur_bias = "PUT"
                    timeline.append((known_ts, cur_bias))
            elif cur_bias == "CALL":
                if (mc < mv) and (mc < mo) and (mbody >= 0.40 * mrng):
                    flips += 1
                    cur_bias = "NEUTRAL" if flips >= 2 else "PUT"
                    timeline.append((known_ts, cur_bias))
            elif cur_bias == "PUT":
                if (mc > mv) and (mc > mo) and (mbody >= 0.40 * mrng):
                    flips += 1
                    cur_bias = "NEUTRAL" if flips >= 2 else "CALL"
                    timeline.append((known_ts, cur_bias))
        prev_c = mc
        prev_v = mv
    return timeline


def _fetch_fib916_candles_strict(
    underlying: str,
    expiry_date: str,
    strike: int,
    opt_type: str,
    trade_date: str,
    max_uncached_remaining: int | None = None,
) -> tuple[list[dict[str, Any]], str | None, bool, dict[str, int]]:
    """Strict 1m candle loader keyed by (underlying, expiry, strike, side, 1, trade_date)."""
    stats = {"contracts_api": 0, "candles_api": 0, "no_data": 0, "retries": 0}
    cached, cached_sym = get_cached_fib916_entry(underlying, expiry_date, strike, opt_type, "1", trade_date)
    if cached is not None:
        return cached, cached_sym, True, stats

    today_str = _today_ist_str()
    is_active = expiry_date >= today_str
    option_symbol: str | None = None

    if is_active:
        f_cli = get_fyers_client_if_connected()
        if f_cli is None:
            raise ValueError("Fyers API is not connected. Please connect your Fyers token in Fyers & Manual first.")
        chain_expiry, active_map = _fetch_active_optionchain_map(f_cli, underlying)
        if chain_expiry != expiry_date:
            raise ValueError("Active chain expiry changed. Rescan before downloading candles.")
        option_symbol = active_map.get((int(strike), opt_type.upper()))
    else:
        if max_uncached_remaining is not None and max_uncached_remaining <= 0:
            return [], None, False, stats
        c_res = fetch_expired_contracts_v3(underlying, expiry_date, "ALL")
        if not c_res.get("from_cache", True):
            stats["contracts_api"] += 1
        option_symbol = _match_exact_strike_symbol(c_res["contracts"], int(strike), opt_type.upper())

    if not option_symbol:
        return [], None, False, stats

    if not is_active and max_uncached_remaining is not None and (stats["contracts_api"] >= max_uncached_remaining):
        return [], option_symbol, False, stats

    fyers = get_fyers_client_if_connected()
    if fyers is None:
        raise ValueError("Fyers API is not connected. Please connect your Fyers token in Fyers & Manual first.")

    if is_active:
        time.sleep(0.25)
        resp = fyers.history(
            {
                "symbol": option_symbol,
                "resolution": "1",
                "date_format": "1",
                "range_from": trade_date,
                "range_to": trade_date,
                "cont_flag": "1",
            }
        )
        if not isinstance(resp, dict):
            raise ValueError(f"Unexpected history() response for active {option_symbol} ({trade_date}): {resp}")
        if resp.get("s") == "no_data":
            stats["no_data"] += 1
            return [], option_symbol, False, stats
        if resp.get("s") != "ok":
            raise ValueError(f"Fyers history() failed for active {option_symbol} ({trade_date}): {resp}")
        records = _candles_to_records(resp.get("candles") or [])
        unique: dict[int, dict[str, Any]] = {}
        for row in records:
            ts = row["time"]
            if ts in unique and unique[ts] != row:
                raise ValueError(f"Conflicting FYERS candles at {ts}. Retry preparation later.")
            unique[ts] = row
        records = [unique[t] for t in sorted(unique)]
        if trade_date == today_str:
            start = int(datetime.strptime(trade_date, "%Y-%m-%d").replace(tzinfo=IST, hour=9, minute=15).timestamp())
            expected = range(start, start + 375 * 60, 60)
            records = [r for r in records if start <= r["time"] < expected.stop]
            if datetime.now(IST).time() < dt_time(15, 30) or sorted(r["time"] for r in records) != list(expected):
                raise ValueError("Today’s 09:15–15:29 IST candles are incomplete. Retry preparation later.")
        if records:
            save_cached_fib916_candles(underlying, expiry_date, strike, opt_type, "1", trade_date, records, option_symbol)
        return records, option_symbol, False, stats

    resp = None
    for attempt in range(3):
        time.sleep(0.30)
        resp = fyers.fno_historical_data(
            {
                "symbol": option_symbol,
                "resolution": "1",
                "date_format": "1",
                "range_from": trade_date,
                "range_to": trade_date,
                "include_oi": 0,
                "include_greeks": 0,
            }
        )
        increment_fyers_daily_usage(today_str, 1)
        stats["candles_api"] += 1
        if isinstance(resp, dict) and (
            resp.get("code") in (-429, 429) or "rate limit" in str(resp.get("message", "")).lower()
        ):
            if attempt < 2:
                stats["retries"] += 1
                time.sleep(3.0)
                continue
        break

    if not isinstance(resp, dict):
        raise ValueError(f"Unexpected fno_historical_data response for {option_symbol} ({trade_date}): {resp}")
    if resp.get("s") == "no_data":
        stats["no_data"] += 1
        return [], option_symbol, False, stats
    if resp.get("s") != "ok":
        raise ValueError(f"Fyers fno_historical_data failed for {option_symbol} ({trade_date}): {resp}")

    records = _candles_to_records(resp.get("candles") or [])
    if records:
        save_cached_fib916_candles(underlying, expiry_date, strike, opt_type, "1", trade_date, records, option_symbol)
    return records, option_symbol, False, stats


def _compute_fib_916_levels(bar_0915: dict[str, Any], fib_ext: float = 1.618) -> dict[str, Any]:
    """Compute 916 Fibonacci Entry, SL, and Target from the 09:15 1m candle with 0.05 tick rounding."""
    h1 = float(bar_0915["high"])
    l1 = float(bar_0915["low"])
    rng = max(0.05, h1 - l1)
    entry = _tick_round(h1 + 0.55)
    if rng < 30.0:
        sl = _tick_round(l1)
        target = _tick_round(l1 + fib_ext * rng)
        setup = f"916 Fib {fib_ext:g}"
    elif rng <= 60.0:
        sl = _tick_round(max(0.05, entry - 30.0))
        target = _tick_round(l1 + fib_ext * rng)
        setup = f"916 Max30 Fib {fib_ext:g}"
    else:
        sl = _tick_round(max(0.05, entry - 30.0))
        target = _tick_round(entry + 45.0)
        setup = "916 Max30 1:1.5R"
    return {
        "h1": round(h1, 2),
        "l1": round(l1, 2),
        "range": round(rng, 2),
        "entry": entry,
        "sl": sl,
        "target": target,
        "setup": setup,
    }


def _target_miss(bars, start, end, fill, target, stop, reason):
    # The exit minute's high may be after the stop. Report bounds in premium points.
    best = max([fill, float(bars[end]["open"])] +
               [float(b["high"]) for t, b in bars.items() if start <= t < end])
    possible = best
    if reason == "TP HIT":
        return 0.0, 0.0
    if reason == "EOD EXIT":
        best = possible = max(best, float(bars[end]["high"]))
    elif start == end or float(bars[end]["open"]) > stop:
        possible = max(best, float(bars[end]["high"]))
    return round(max(0, target - possible), 2), round(max(0, target - best), 2)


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
    skip_neutral_days: bool = False,
    side_mode: str | None = None,
    cap_sl_25_v3b: bool = False,
    entry_mode: str = "TOUCH",
    fib_ext: float = 1.618,
    allow_simultaneous_touch: bool = False,
    sim_mode: str = "REALISTIC",
    brokerage_per_order: float = 0.0,
    taxes_pct: float = 0.0,
    slippage_pts: float = 0.0,
    guided_fut_bars: list[dict[str, Any]] | None = None,
    guided_source: str = "",
    bias_source: str = "",
    include_candles: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None, dict[str, Any]]:
    """916 Fib 1m simulator with strict validation, causal guided bias, ambiguity & realistic fill handling."""
    resolved_side_mode = (side_mode or ("V11_GUIDED" if skip_neutral_days else "BOTH")).upper()
    resolved_sim_mode = sim_mode.upper()
    src_label = guided_source or bias_source or ("BOTH_LEGS" if resolved_side_mode == "BOTH" else "STATIC_BIAS")

    def _status(st: str, reason: str, **extra: Any) -> dict[str, Any]:
        return {
            "date": trade_date,
            "expiry_date": expiry_date,
            "status": st,
            "reason": reason,
            "ce_symbol": ce_sym,
            "pe_symbol": pe_sym,
            "bias_source": src_label,
            "sim_mode": resolved_sim_mode,
            **extra,
        }

    ce_val = _validate_1m_session(ce_records, trade_date) if ce_records else None
    pe_val = _validate_1m_session(pe_records, trade_date) if pe_records else None

    if resolved_side_mode == "BOTH":
        if not ce_val or not pe_val or not ce_val["bar_915"] or not pe_val["bar_915"]:
            return [], None, _status("INCOMPLETE", "MISSING_LEG_OR_0915")
        if ce_val["duplicates"] > 0 or pe_val["duplicates"] > 0:
            return [], None, _status("INCOMPLETE", "DUPLICATE_TIMESTAMPS")
    else:
        if not guided_fut_bars:
            return [], None, _status("INCOMPLETE", "MISSING_GUIDED_FUTURES", bias_source="UNAVAILABLE")
        if (not ce_val or not ce_val["bar_915"]) and (not pe_val or not pe_val["bar_915"]):
            return [], None, _status("INCOMPLETE", "MISSING_LEG_OR_0915")

    ce_lvl = _compute_fib_916_levels(ce_val["bar_915"], fib_ext=fib_ext) if (ce_val and ce_val["bar_915"]) else None
    pe_lvl = _compute_fib_916_levels(pe_val["bar_915"], fib_ext=fib_ext) if (pe_val and pe_val["bar_915"]) else None

    bias_timeline = _compute_guided_bias_timeline(guided_fut_bars) if guided_fut_bars is not None else []

    def _bias_at(ts: int) -> str:
        if resolved_side_mode == "BOTH":
            return "BOTH"
        if guided_fut_bars is not None:
            b_val = "NEUTRAL"
            for known_ts, b_str in bias_timeline:
                if known_ts <= ts:
                    b_val = b_str
                else:
                    break
            return b_val
        return "NEUTRAL"

    all_ts = sorted(
        set(ce_val["by_ts"].keys() if ce_val else [])
        | set(pe_val["by_ts"].keys() if pe_val else [])
    )

    winner_side: str | None = None
    entry_ts: int = 0
    entry_bar: dict[str, Any] | None = None

    for ts in all_ts:
        bar_c = ce_val["by_ts"].get(ts) if ce_val else None
        bar_p = pe_val["by_ts"].get(ts) if pe_val else None
        hhmm = (bar_c or bar_p)["_hhmm"]
        if hhmm < 916 or hhmm > cutoff_hhmm:
            continue

        cur_b = _bias_at(ts)
        allow_c = (resolved_side_mode == "BOTH") or (cur_b == "CALL")
        allow_p = (resolved_side_mode == "BOTH") or (cur_b == "PUT")

        if resolved_side_mode == "BOTH" and (bar_c is None or bar_p is None):
            return [], None, _status("INCOMPLETE", "GAP_BEFORE_DECISION")

        if entry_mode.upper() == "TOUCH":
            ce_hit = allow_c and ce_lvl is not None and bar_c is not None and float(bar_c["high"]) >= ce_lvl["entry"]
            pe_hit = allow_p and pe_lvl is not None and bar_p is not None and float(bar_p["high"]) >= pe_lvl["entry"]
        else:
            ce_hit = allow_c and ce_lvl is not None and bar_c is not None and float(bar_c["close"]) > ce_lvl["h1"]
            pe_hit = allow_p and pe_lvl is not None and bar_p is not None and float(bar_p["close"]) > pe_lvl["h1"]

        if ce_hit and pe_hit:
            if not allow_simultaneous_touch:
                return [], None, _status("AMBIGUOUS_SIMULTANEOUS_TOUCH", f"BOTH_HIT_AT_{hhmm}")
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

    if not winner_side or entry_bar is None:
        if resolved_side_mode == "BOTH":
            if not ce_val["has_contiguous_range"](cutoff_hhmm) or not pe_val["has_contiguous_range"](cutoff_hhmm):
                return [], None, _status("INCOMPLETE", "GAPS_BEFORE_CUTOFF")
        preview_sym = ce_sym or pe_sym
        preview_recs = ce_records if ce_sym and ce_records else pe_records
        preview_side = "CE" if (ce_sym and ce_records) else "PE"
        preview_strike = strike_ce if preview_side == "CE" else strike_pe
        if preview_sym and preview_recs:
            if include_candles:
                df_ind = compute_v4_option_indicators(preview_recs, {})
                candles_out = _df_to_chart_candles(df_ind) if not df_ind.empty else []
                c_cnt = len(candles_out)
            else:
                candles_out = []
                c_cnt = len(preview_recs)
            return [], {
                "symbol": str(preview_sym),
                "ce_symbol": ce_sym,
                "pe_symbol": pe_sym,
                "date": trade_date,
                "expiry_date": expiry_date,
                "strike": preview_strike,
                "option_type": preview_side,
                "candle_count": c_cnt,
                "trade_count": 0,
                "gross_pnl": 0.0,
                "costs_rs": 0.0,
                "net_pnl": 0.0,
                "candles": candles_out,
                "trades": [],
            }, _status("NO_SIGNAL", "NO_BREAKOUT_BEFORE_CUTOFF")
        return [], None, _status("NO_SIGNAL", "NO_BREAKOUT_BEFORE_CUTOFF")

    lvl = ce_lvl if winner_side == "CE" else pe_lvl
    w_sym = str(ce_sym if winner_side == "CE" else pe_sym)
    w_strike = strike_ce if winner_side == "CE" else strike_pe
    w_val = ce_val if winner_side == "CE" else pe_val
    w_records = ce_records if winner_side == "CE" else pe_records
    w_map = w_val["by_ts"]

    if not w_val["has_contiguous_range"](entry_bar["_hhmm"]):
        return [], None, _status("INCOMPLETE", "GAP_BEFORE_ENTRY")

    trigger_px = float(lvl["entry"])
    if resolved_sim_mode == "REALISTIC" and float(entry_bar["open"]) > trigger_px:
        entry_px = _tick_round(float(entry_bar["open"]))
    else:
        entry_px = _tick_round(trigger_px)

    rng = float(lvl["range"])
    l1 = float(lvl["l1"])

    if cap_sl_25_v3b:
        raw_sl = l1 if rng <= 35.0 else (entry_px - 0.50 * rng)
        risk_amt = min(max(entry_px - raw_sl, 6.0), 25.0)
        original_sl = _tick_round(max(1.0, entry_px - risk_amt))
        tp_px = _tick_round(entry_px + 1.3 * risk_amt)
        setup_label = "916 V3b 1.3R+BE"
    else:
        if rng < 30.0:
            original_sl = _tick_round(l1)
            tp_px = _tick_round(l1 + fib_ext * rng)
            setup_label = f"916 Fib {fib_ext:g}"
        elif rng <= 60.0:
            original_sl = _tick_round(max(0.05, trigger_px - 30.0))
            tp_px = _tick_round(l1 + fib_ext * rng)
            setup_label = f"916 Max30 Fib {fib_ext:g}"
        else:
            original_sl = _tick_round(max(0.05, trigger_px - 30.0))
            tp_px = _tick_round(trigger_px + 45.0)
            setup_label = "916 Max30 1:1.5R"
        risk_amt = max(1.0, entry_px - original_sl)

    if tp_px <= entry_px:
        return [], None, _status("TARGET_BELOW_FILL", f"TARGET_{tp_px}_LE_FILL_{entry_px}")

    sl_px = original_sl
    be_locked = False
    exit_px = entry_px
    exit_ts = entry_ts
    exit_reason = "EOD EXIT"
    closed_cleanly = False

    if resolved_sim_mode == "REALISTIC":
        eb_lo = float(entry_bar["low"])
        eb_hi = float(entry_bar["high"])
        if eb_lo <= sl_px and eb_hi >= tp_px:
            return [], None, _status("AMBIGUOUS_ENTRY_BAR", f"SL_AND_TP_ON_ENTRY_BAR_{entry_bar['_hhmm']}")
        if eb_lo <= sl_px:
            exit_px = sl_px
            exit_ts = entry_ts
            exit_reason = "SL HIT"
            closed_cleanly = True
        elif eb_hi >= tp_px:
            # The buy trigger is below the target and this bar never touched SL.
            exit_px = tp_px
            exit_ts = entry_ts
            exit_reason = "TP HIT"
            closed_cleanly = True

    if not closed_cleanly:
        post_ts = [t for t in w_val["sorted_ts"] if t > entry_ts and w_map[t]["_hhmm"] <= 1500]
        prev_t = entry_ts
        for t in post_ts:
            if t - prev_t != 60:
                return [], None, _status("INCOMPLETE", "GAP_DURING_TRADE")
            prev_t = t
            b = w_map[t]
            op = float(b["open"])
            hi = float(b["high"])
            lo = float(b["low"])

            if resolved_sim_mode == "REALISTIC":
                if op <= sl_px:
                    exit_px = _tick_round(op)
                    exit_ts = t
                    exit_reason = "BE HIT" if be_locked else "SL HIT"
                    closed_cleanly = True
                    break
                # Both opening gap checks precede intrabar extremes.
                if op >= tp_px:
                    exit_px = _tick_round(op)
                    exit_ts = t
                    exit_reason = "TP HIT"
                    closed_cleanly = True
                    break
                if lo <= sl_px:
                    exit_px = sl_px
                    exit_ts = t
                    exit_reason = "BE HIT" if be_locked else "SL HIT"
                    closed_cleanly = True
                    break
                if hi >= tp_px:
                    exit_px = tp_px
                    exit_ts = t
                    exit_reason = "TP HIT"
                    closed_cleanly = True
                    break
            else:
                if lo <= sl_px:
                    exit_px = sl_px
                    exit_ts = t
                    exit_reason = "BE HIT" if be_locked else "SL HIT"
                    closed_cleanly = True
                    break
                if hi >= tp_px:
                    exit_px = tp_px
                    exit_ts = t
                    exit_reason = "TP HIT"
                    closed_cleanly = True
                    break

            if cap_sl_25_v3b and not be_locked and hi >= entry_px + risk_amt:
                be_locked = True
                sl_px = _tick_round(entry_px + 1.0)
            exit_px = _tick_round(float(b["close"]))
            exit_ts = t
            if b["_hhmm"] == 1500:
                exit_reason = "EOD EXIT"
                closed_cleanly = True
                break

        if not closed_cleanly:
            return [], None, _status("INCOMPLETE", "TRUNCATED_SESSION")

    gross_pts = round(exit_px - entry_px, 2)
    gross_pnl = round(gross_pts * lot_size, 2)
    turnover = (entry_px + exit_px) * lot_size
    costs_rs = round((2.0 * brokerage_per_order) + (turnover * (taxes_pct / 100.0)) + (slippage_pts * lot_size), 2)
    net_pnl = round(gross_pnl - costs_rs, 2)
    net_pts = round(net_pnl / lot_size, 2) if lot_size > 0 else gross_pts
    miss_min, miss_max = (_target_miss(w_map, entry_ts, exit_ts, entry_px, tp_px, sl_px, exit_reason)
                          if net_pnl < 0 else (None, None))
    trigger_time_str = datetime.fromtimestamp(entry_ts, tz=IST).strftime("%H:%M")

    trades_out = [
        {
            "target_miss_min": miss_min,
            "target_miss_max": miss_max,
            "option_symbol": w_sym,
            "ce_symbol": ce_sym,
            "pe_symbol": pe_sym,
            "date": trade_date,
            "expiry_date": expiry_date,
            "strike": w_strike,
            "option_type": winner_side,
            "setup": setup_label,
            "sim_mode": resolved_sim_mode,
            "bias_source": src_label,
            "entry_ts": entry_ts,
            "entry_time": trigger_time_str,
            "trigger_time": trigger_time_str,
            "entry_price": round(entry_px, 2),
            "original_sl": round(original_sl, 2),
            "sl_price": round(sl_px, 2),
            "target_price": round(tp_px, 2),
            "exit_ts": exit_ts,
            "exit_time": datetime.fromtimestamp(exit_ts, tz=IST).strftime("%H:%M"),
            "exit_price": round(exit_px, 2),
            "exit_reason": exit_reason,
            "lot_size": lot_size,
            "gross_points": gross_pts,
            "gross_pnl": gross_pnl,
            "costs_rs": costs_rs,
            "net_points": net_pts,
            "net_pnl": net_pnl,
            "points": net_pts,
            "pnl": net_pnl,
        }
    ]

    if include_candles:
        df_ind = compute_v4_option_indicators(w_records, {})
        candles_out = _df_to_chart_candles(df_ind) if not df_ind.empty else []
        c_cnt = len(candles_out)
    else:
        candles_out = []
        c_cnt = len(w_records)
    contract_obj = {
        "symbol": w_sym,
        "ce_symbol": ce_sym,
        "pe_symbol": pe_sym,
        "date": trade_date,
        "expiry_date": expiry_date,
        "strike": w_strike,
        "option_type": winner_side,
        "candle_count": c_cnt,
        "trade_count": len(trades_out),
        "gross_pnl": gross_pnl,
        "costs_rs": costs_rs,
        "net_pnl": net_pnl,
        "candles": candles_out,
        "trades": trades_out,
    }
    return trades_out, contract_obj, _status("TRADED", exit_reason, side=winner_side, trigger_time=trigger_time_str)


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
    params.setdefault("start_min", 20)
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
        lot_override = params.get("lot_size_override")
        cutoff_hhmm = int(params.get("end_hour", 11)) * 100 + int(params.get("end_min", 30))
        cap_sl_25_v3b = bool(params.get("fib_cap_sl_25", False))
        skip_0dte_expiry = bool(params.get("skip_0dte_expiry", False))
        entry_mode = str(params.get("fib_entry_mode", "TOUCH")).upper()
        fib_ext = float(params.get("fib_ext", 1.618))
        sim_mode = str(params.get("sim_mode", "REALISTIC")).upper()
        allow_simultaneous = bool(params.get("allow_simultaneous_touch", False))
        brokerage_per_order = float(params.get("brokerage_per_order", 0.0))
        taxes_pct = float(params.get("taxes_pct", 0.0))
        slippage_pts = float(params.get("slippage_pts", 0.0))
        cached_only = bool(params.get("cached_only", False))
        include_candles = bool(params.get("include_candles", len(days) <= 10))
        fib_side_mode = "BOTH" if (side_mode.upper() == "BOTH" or not skip_neutral_days) else "V11_GUIDED"

        bulk_fib_cache = get_cached_fib916_all_for_underlying(underlying, "1") if cached_only else {}

        fib_trades: list[dict[str, Any]] = []
        fib_contracts: list[dict[str, Any]] = []
        day_statuses: list[dict[str, Any]] = []
        skip_summary: dict[str, int] = {}
        fib_cache_hits = 0
        fib_api_calls = 0
        contracts_api_calls = 0
        candles_api_calls = 0
        no_data_calls = 0
        retry_calls = 0
        fib_skipped = 0
        fib_no_data = 0

        guided_fut_by_date: dict[str, tuple[list[dict[str, Any]], str]] = {}
        if fib_side_mode == "V11_GUIDED":
            buckets: dict[str, tuple[str, str]] = {}
            for d_obj in days:
                td = str(d_obj["date"])
                dt_d = datetime.strptime(td, "%Y-%m-%d").date()
                nf = get_current_nifty_futures_symbol(dt_d)
                fs = nf.replace("NSE:NIFTY", "BSE:SENSEX") if "SENSEX" in underlying.upper() else nf
                if fs not in buckets:
                    buckets[fs] = (td, td)
                else:
                    buckets[fs] = (min(buckets[fs][0], td), max(buckets[fs][1], td))
            for fs, (b0, b1) in buckets.items():
                fdf = _fetch_spot_for_v11(fs, b0, b1)
                if not fdf.empty and (fdf["volume"] > 0).any():
                    fdf["ds"] = fdf["timestamp"].dt.strftime("%Y-%m-%d")
                    for ds_k, fg in fdf.groupby("ds"):
                        bars_k = [
                            {
                                "ts": int(r["timestamp"].timestamp()),
                                "open": float(r["open"]),
                                "high": float(r["high"]),
                                "low": float(r["low"]),
                                "close": float(r["close"]),
                                "volume": float(r["volume"]),
                            }
                            for _, r in fg.sort_values("timestamp").iterrows()
                        ]
                        guided_fut_by_date[str(ds_k)] = (bars_k, f"FUTURES:{fs}")

        for d_obj in days:
            trade_date = str(d_obj["date"])
            expiry_date = str(d_obj["expiry_date"])
            if skip_0dte_expiry and trade_date == expiry_date:
                skip_summary["SKIPPED_0DTE"] = skip_summary.get("SKIPPED_0DTE", 0) + 1
                day_statuses.append({"date": trade_date, "expiry_date": expiry_date, "status": "SKIPPED_0DTE", "reason": "0DTE_EXCLUDED"})
                continue

            d_bias = str(d_obj.get("spot_bias", "NEUTRAL")).upper()
            strike_ce = _safe_float(d_obj.get("ce_strike")) or _safe_float(d_obj.get("atm_strike"))
            strike_pe = _safe_float(d_obj.get("pe_strike")) or _safe_float(d_obj.get("atm_strike"))
            if strike_ce is None or strike_pe is None:
                skip_summary["MISSING_STRIKE"] = skip_summary.get("MISSING_STRIKE", 0) + 1
                day_statuses.append({"date": trade_date, "expiry_date": expiry_date, "status": "INCOMPLETE", "reason": "MISSING_STRIKE"})
                continue

            ce_recs: list[dict[str, Any]] = []
            pe_recs: list[dict[str, Any]] = []
            ce_sym: str | None = str(d_obj.get("ce_symbol")) if d_obj.get("ce_symbol") else None
            pe_sym: str | None = str(d_obj.get("pe_symbol")) if d_obj.get("pe_symbol") else None
            day_from_cache = True
            quota_blocked = False
            missing_contract = False

            legs_to_fetch = [("CE", int(round(strike_ce))), ("PE", int(round(strike_pe)))]
            for opt_side, opt_strike in legs_to_fetch:
                if cached_only:
                    cached_hit = bulk_fib_cache.get((expiry_date, opt_strike, opt_side, trade_date))
                    if cached_hit is not None:
                        recs, resolved_sym = cached_hit
                        fc = True
                    else:
                        recs, resolved_sym, fc = [], None, False
                    st_counts = {"contracts_api": 0, "candles_api": 0, "no_data": 0, "retries": 0}
                else:
                    rem = (max_uncached_calls - fib_api_calls) if max_uncached_calls is not None else None
                    recs, resolved_sym, fc, st_counts = _fetch_fib916_candles_strict(
                        underlying=underlying,
                        expiry_date=expiry_date,
                        strike=opt_strike,
                        opt_type=opt_side,
                        trade_date=trade_date,
                        max_uncached_remaining=rem,
                    )
                contracts_api_calls += st_counts["contracts_api"]
                candles_api_calls += st_counts["candles_api"]
                no_data_calls += st_counts["no_data"]
                retry_calls += st_counts["retries"]
                leg_api = st_counts["contracts_api"] + st_counts["candles_api"]
                fib_api_calls += leg_api
                if fc:
                    fib_cache_hits += 1
                elif leg_api > 0:
                    day_from_cache = False

                if opt_side == "CE":
                    if resolved_sym:
                        ce_sym = resolved_sym
                    ce_recs = recs
                else:
                    if resolved_sym:
                        pe_sym = resolved_sym
                    pe_recs = recs

                if not recs:
                    if cached_only:
                        missing_contract = True
                    elif rem is not None and rem <= 0 and not fc:
                        quota_blocked = True
                    elif not resolved_sym:
                        missing_contract = True
                    else:
                        fib_no_data += 1

            if quota_blocked:
                fib_skipped += 1
                skip_summary["QUOTA_CAP"] = skip_summary.get("QUOTA_CAP", 0) + 1
                day_statuses.append({"date": trade_date, "expiry_date": expiry_date, "status": "QUOTA_CAP", "reason": "BATCH_LIMIT_REACHED"})
                continue

            if fib_side_mode == "BOTH" and missing_contract:
                skip_summary["MISSING_EXACT_CONTRACT"] = skip_summary.get("MISSING_EXACT_CONTRACT", 0) + 1
                day_statuses.append({"date": trade_date, "expiry_date": expiry_date, "status": "INCOMPLETE", "reason": "MISSING_EXACT_CONTRACT", "ce_symbol": ce_sym, "pe_symbol": pe_sym})
                continue

            lot_for_day = int(lot_override) if lot_override is not None else _get_historical_lot_size(underlying, trade_date)
            gf_bars, gf_src = guided_fut_by_date.get(trade_date, (None, str(d_obj.get("bias_source") or f"SPOT:{underlying}")))

            t_list, c_obj, d_stat = _simulate_fib_916_day(
                trade_date=trade_date,
                expiry_date=expiry_date,
                strike_ce=strike_ce,
                strike_pe=strike_pe,
                ce_sym=ce_sym,
                pe_sym=pe_sym,
                ce_records=ce_recs,
                pe_records=pe_recs,
                lot_size=lot_for_day,
                cutoff_hhmm=cutoff_hhmm,
                spot_bias=d_bias,
                skip_neutral_days=skip_neutral_days,
                side_mode=fib_side_mode,
                cap_sl_25_v3b=cap_sl_25_v3b,
                entry_mode=entry_mode,
                fib_ext=fib_ext,
                allow_simultaneous_touch=allow_simultaneous,
                sim_mode=sim_mode,
                brokerage_per_order=brokerage_per_order,
                taxes_pct=taxes_pct,
                slippage_pts=slippage_pts,
                guided_fut_bars=gf_bars,
                guided_source=gf_src if fib_side_mode == "V11_GUIDED" else "BOTH_LEGS",
                bias_source=str(d_obj.get("bias_source") or ""),
                include_candles=include_candles,
            )
            day_statuses.append(d_stat)
            st_key = d_stat["status"]
            skip_summary[st_key] = skip_summary.get(st_key, 0) + 1
            fib_trades.extend(t_list)
            if c_obj is not None:
                c_obj["from_cache"] = day_from_cache
                fib_contracts.append(c_obj)

        fib_trades.sort(key=lambda t: (t["entry_ts"], t["option_symbol"]))
        tot_t = len(fib_trades)
        w_t = [t for t in fib_trades if t["net_pnl"] > 0]
        l_t = [t for t in fib_trades if t["net_pnl"] < 0]
        wr = round((len(w_t) / tot_t) * 100.0, 2) if tot_t > 0 else 0.0
        n_pts = round(sum(t["net_points"] for t in fib_trades), 2)
        n_pnl = round(sum(t["net_pnl"] for t in fib_trades), 2)
        g_pts = round(sum(t["gross_points"] for t in fib_trades), 2)
        g_pnl_tot = round(sum(t["gross_pnl"] for t in fib_trades), 2)
        tot_costs = round(sum(t["costs_rs"] for t in fib_trades), 2)
        g_prof = sum(t["net_pnl"] for t in w_t)
        g_loss = abs(sum(t["net_pnl"] for t in l_t))
        pf = round(g_prof / g_loss, 2) if g_loss > 0 else (99.9 if g_prof > 0 else 0.0)
        c_p = 0.0
        pk = 0.0
        m_dd = 0.0
        for t in fib_trades:
            c_p += t["net_pnl"]
            pk = max(pk, c_p)
            m_dd = max(m_dd, pk - c_p)

        return {
            "summary": {
                "total_trades": tot_t,
                "winning_trades": len(w_t),
                "losing_trades": len(l_t),
                "win_rate": wr,
                "gross_points": g_pts,
                "gross_pnl": g_pnl_tot,
                "total_costs": tot_costs,
                "net_points": n_pts,
                "net_pnl": n_pnl,
                "max_drawdown": round(m_dd, 2),
                "profit_factor": pf,
                "contracts_tested": len(fib_contracts),
                "cache_hits": fib_cache_hits,
                "api_calls": fib_api_calls,
                "skipped_due_to_batch_limit": fib_skipped,
                "no_data_count": fib_no_data,
                "ambiguous_count": skip_summary.get("AMBIGUOUS_SIMULTANEOUS_TOUCH", 0) + skip_summary.get("AMBIGUOUS_ENTRY_BAR", 0),
                "incomplete_count": skip_summary.get("INCOMPLETE", 0),
            },
            "applied_settings": {
                "strategy_id": "FIB_916",
                "side_mode": fib_side_mode,
                "sim_mode": sim_mode,
                "exit_mode": "V3b" if cap_sl_25_v3b else f"V2 Fib {fib_ext:g}",
                "fib_ext": fib_ext,
                "cutoff_hhmm": cutoff_hhmm,
                "allow_simultaneous_touch": allow_simultaneous,
                "skip_0dte_expiry": skip_0dte_expiry,
                "brokerage_per_order": brokerage_per_order,
                "taxes_pct": taxes_pct,
                "slippage_pts": slippage_pts,
                "cached_only": cached_only,
                "include_candles": include_candles,
                "lot_size": "HISTORICAL" if lot_override is None else int(lot_override),
            },
            "skip_summary": skip_summary,
            "day_statuses": day_statuses,
            "quota_reconciliation": {
                "contracts_api_calls": contracts_api_calls,
                "candles_api_calls": candles_api_calls,
                "no_data_calls": no_data_calls,
                "retry_calls": retry_calls,
                "total_api_calls": fib_api_calls,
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


def get_fib916_chart_candles(payload: dict[str, Any]) -> dict[str, Any]:
    """Load detailed 1m chart candles + indicators on demand from fib916_candles_cache (0 API calls)."""
    underlying = str(payload.get("underlying", "NSE:NIFTY50-INDEX"))
    expiry_date = str(payload["expiry_date"])
    strike = int(round(float(payload["strike"])))
    opt_type = str(payload["option_type"]).upper()
    trade_date = str(payload["date"])

    recs, sym = get_cached_fib916_entry(underlying, expiry_date, strike, opt_type, "1", trade_date)
    if not recs:
        raise ValueError(f"Cached 1m candles not found for {underlying} {expiry_date} {strike}{opt_type} on {trade_date}.")
    df_ind = compute_v4_option_indicators(recs, {})
    candles_out = _df_to_chart_candles(df_ind) if not df_ind.empty else []
    return {
        "symbol": sym or "",
        "date": trade_date,
        "expiry_date": expiry_date,
        "strike": strike,
        "option_type": opt_type,
        "candles": candles_out,
    }


# ---------------------------------------------------------------------------
# Background Prepare-Data Job Manager for FIB_916 (Pause / Resume / Cancel / Retry)
# ---------------------------------------------------------------------------

_PREPARE_LOCK = threading.Lock()
_PREPARE_JOB: dict[str, Any] = {
    "job_id": None,
    "status": "IDLE",
    "underlying": "NSE:NIFTY50-INDEX",
    "total_sessions": 0,
    "total_contracts": 0,
    "completed_contracts": 0,
    "progress_pct": 0.0,
    "current_date": None,
    "api_calls": 0,
    "cache_hits": 0,
    "retries": 0,
    "failed_contracts": [],
    "started_at": 0.0,
    "elapsed_sec": 0.0,
    "eta_sec": None,
    "pause_requested": False,
    "cancel_requested": False,
    "error": None,
    "updated_cache_keys": [],
}


def _snapshot_prepare_job() -> dict[str, Any]:
    with _PREPARE_LOCK:
        st = dict(_PREPARE_JOB)
        st["failed_contracts"] = list(_PREPARE_JOB["failed_contracts"])
        st["updated_cache_keys"] = list(_PREPARE_JOB["updated_cache_keys"])
        if st["status"] in ("RUNNING", "PAUSED") and st["started_at"] > 0:
            elapsed = max(0.0, time.time() - st["started_at"])
            st["elapsed_sec"] = round(elapsed, 1)
            done = st["completed_contracts"]
            tot = st["total_contracts"]
            st["progress_pct"] = round((done / tot) * 100.0, 1) if tot > 0 else 100.0
            if done > 0 and tot > done and st["status"] == "RUNNING":
                rate = elapsed / done
                st["eta_sec"] = round(rate * (tot - done), 1)
            else:
                st["eta_sec"] = 0.0 if done >= tot else None
        return st


def _run_prepare_worker(underlying: str, queue_items: list[dict[str, Any]]) -> None:
    try:
        for item in queue_items:
            while True:
                with _PREPARE_LOCK:
                    if _PREPARE_JOB["cancel_requested"]:
                        _PREPARE_JOB["status"] = "CANCELLED"
                        return
                    if not _PREPARE_JOB["pause_requested"]:
                        _PREPARE_JOB["status"] = "RUNNING"
                        _PREPARE_JOB["current_date"] = item["date"]
                        break
                    _PREPARE_JOB["status"] = "PAUSED"
                time.sleep(0.25)

            td = str(item["date"])
            exp = str(item["expiry_date"])
            strike = int(item["strike"])
            side = str(item["side"]).upper()
            try:
                recs, sym, fc, st_counts = _fetch_fib916_candles_strict(
                    underlying=underlying,
                    expiry_date=exp,
                    strike=strike,
                    opt_type=side,
                    trade_date=td,
                    max_uncached_remaining=None,
                )
                with _PREPARE_LOCK:
                    _PREPARE_JOB["api_calls"] += st_counts["contracts_api"] + st_counts["candles_api"]
                    _PREPARE_JOB["retries"] += st_counts["retries"]
                    if fc:
                        _PREPARE_JOB["cache_hits"] += 1
                    if recs:
                        _PREPARE_JOB["updated_cache_keys"].append(f"{td}|{side}")
                    else:
                        _PREPARE_JOB["failed_contracts"].append(
                            {"date": td, "expiry_date": exp, "strike": strike, "side": side, "reason": "NO_DATA_OR_MISSING_SYMBOL", "symbol": sym}
                        )
            except Exception as exc:
                with _PREPARE_LOCK:
                    _PREPARE_JOB["failed_contracts"].append(
                        {"date": td, "expiry_date": exp, "strike": strike, "side": side, "reason": str(exc)}
                    )
            finally:
                with _PREPARE_LOCK:
                    _PREPARE_JOB["completed_contracts"] += 1
                    done = _PREPARE_JOB["completed_contracts"]
                    tot = _PREPARE_JOB["total_contracts"]
                    _PREPARE_JOB["progress_pct"] = round((done / tot) * 100.0, 1) if tot > 0 else 100.0

        with _PREPARE_LOCK:
            if not _PREPARE_JOB["cancel_requested"]:
                _PREPARE_JOB["status"] = "COMPLETED"
                _PREPARE_JOB["elapsed_sec"] = round(max(0.0, time.time() - _PREPARE_JOB["started_at"]), 1)
                _PREPARE_JOB["eta_sec"] = 0.0
    except Exception as exc:
        with _PREPARE_LOCK:
            _PREPARE_JOB["status"] = "FAILED"
            _PREPARE_JOB["error"] = str(exc)


def start_fib916_prepare_job(underlying: str, days: list[dict[str, Any]]) -> dict[str, Any]:
    with _PREPARE_LOCK:
        if _PREPARE_JOB["status"] in ("RUNNING", "PAUSED"):
            raise ValueError("A FIB_916 data preparation job is already running or paused.")

        cached_keys = list_cached_fib916_keys(underlying, "1")
        queue_items: list[dict[str, Any]] = []
        for d in days:
            td = str(d["date"])
            exp = str(d["expiry_date"])
            ce_s = int(round(float(d.get("ce_strike") or d["atm_strike"])))
            pe_s = int(round(float(d.get("pe_strike") or d["atm_strike"])))
            if (exp, ce_s, "CE", td) not in cached_keys:
                queue_items.append({"date": td, "expiry_date": exp, "strike": ce_s, "side": "CE"})
            if (exp, pe_s, "PE", td) not in cached_keys:
                queue_items.append({"date": td, "expiry_date": exp, "strike": pe_s, "side": "PE"})

        _PREPARE_JOB.update(
            {
                "job_id": f"prep_{int(time.time())}",
                "status": "RUNNING" if queue_items else "COMPLETED",
                "underlying": underlying,
                "total_sessions": len(days),
                "total_contracts": len(queue_items),
                "completed_contracts": 0,
                "progress_pct": 0.0 if queue_items else 100.0,
                "current_date": queue_items[0]["date"] if queue_items else None,
                "api_calls": 0,
                "cache_hits": 0,
                "retries": 0,
                "failed_contracts": [],
                "started_at": time.time(),
                "elapsed_sec": 0.0,
                "eta_sec": None if queue_items else 0.0,
                "pause_requested": False,
                "cancel_requested": False,
                "error": None,
                "updated_cache_keys": [],
            }
        )

    if queue_items:
        t = threading.Thread(target=_run_prepare_worker, args=(underlying, queue_items), daemon=True)
        t.start()
    return _snapshot_prepare_job()


def get_fib916_prepare_status() -> dict[str, Any]:
    return _snapshot_prepare_job()


def pause_fib916_prepare_job() -> dict[str, Any]:
    with _PREPARE_LOCK:
        if _PREPARE_JOB["status"] == "RUNNING":
            _PREPARE_JOB["pause_requested"] = True
    return _snapshot_prepare_job()


def resume_fib916_prepare_job() -> dict[str, Any]:
    with _PREPARE_LOCK:
        if _PREPARE_JOB["status"] in ("RUNNING", "PAUSED"):
            _PREPARE_JOB["pause_requested"] = False
            _PREPARE_JOB["status"] = "RUNNING"
    return _snapshot_prepare_job()


def cancel_fib916_prepare_job() -> dict[str, Any]:
    with _PREPARE_LOCK:
        if _PREPARE_JOB["status"] in ("RUNNING", "PAUSED"):
            _PREPARE_JOB["cancel_requested"] = True
            _PREPARE_JOB["pause_requested"] = False
    return _snapshot_prepare_job()


def retry_fib916_prepare_failed() -> dict[str, Any]:
    with _PREPARE_LOCK:
        if _PREPARE_JOB["status"] in ("RUNNING", "PAUSED"):
            raise ValueError("Cannot retry while a job is active.")
        failed = list(_PREPARE_JOB["failed_contracts"])
        if not failed:
            return _snapshot_prepare_job()
        underlying = str(_PREPARE_JOB["underlying"])
        _PREPARE_JOB.update(
            {
                "job_id": f"retry_{int(time.time())}",
                "status": "RUNNING",
                "total_contracts": len(failed),
                "completed_contracts": 0,
                "progress_pct": 0.0,
                "current_date": failed[0]["date"],
                "failed_contracts": [],
                "started_at": time.time(),
                "elapsed_sec": 0.0,
                "eta_sec": None,
                "pause_requested": False,
                "cancel_requested": False,
                "error": None,
            }
        )
    t = threading.Thread(target=_run_prepare_worker, args=(underlying, failed), daemon=True)
    t.start()
    return _snapshot_prepare_job()
