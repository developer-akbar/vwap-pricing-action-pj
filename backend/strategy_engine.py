"""Core Strategy Engine for Prajwal VWAP & Price Action Algo Studio.

Implements 5-minute IST candle indicators, price action patterns, entry signals,
risk management, trailing SL, mandatory 15:15 IST EOD square-off, and a
realistic 1-year synthetic NIFTY 50 / BANKNIFTY 5-minute dataset generator.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

IST = ZoneInfo("Asia/Kolkata")

ENTRY_START_TIME = time(9, 15)
ENTRY_END_TIME = time(14, 30)
EOD_EXIT_TIME = time(15, 15)


@dataclass
class StrategyConfig:
    """Configurable strategy and risk management parameters."""

    underlying: str = "NSE:NIFTY26DECFUT"
    capital: float = 100_000.0
    max_trades_per_day: int = 1
    max_daily_loss_pct: float = 2.0
    risk_per_trade_pct: float = 1.0
    risk_reward_ratio: float = 1.5
    lot_size: int = 65
    atm_delta: float = 0.50
    round_trip_cost: float = 65.0
    vwap_proximity_pct: float = 0.15


def get_default_lot_size(underlying: str) -> int:
    """Return default lot size for NIFTY or BANKNIFTY."""
    upper = underlying.upper()
    if "BANK" in upper:
        return 30
    return 65


def compute_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """Compute Intraday VWAP, 13/50/200 EMAs, Stochastic(14,3,3), Gap Theory, and PA patterns."""
    if df.empty:
        return df.copy()

    out = df.copy()
    out["timestamp"] = pd.to_datetime(out["timestamp"])
    if out["timestamp"].dt.tz is None:
        out["timestamp"] = out["timestamp"].dt.tz_localize(IST)
    else:
        out["timestamp"] = out["timestamp"].dt.tz_convert(IST)

    out = out.sort_values("timestamp").reset_index(drop=True)
    out["date"] = out["timestamp"].dt.date
    out["date_str"] = out["timestamp"].dt.strftime("%Y-%m-%d")
    out["time_str"] = out["timestamp"].dt.strftime("%H:%M")
    out["time_obj"] = out["timestamp"].dt.time

    # Intraday VWAP resetting daily at 09:15 IST.
    # If volume is 0 (index spot feed), use candle range (high - low) as volume proxy.
    typical_price = (out["high"] + out["low"] + out["close"]) / 3.0
    has_volume = (out["volume"] > 0).any()
    if has_volume:
        eff_vol = out["volume"].where(out["volume"] > 0, (out["high"] - out["low"]).clip(lower=1e-6))
    else:
        eff_vol = (out["high"] - out["low"]).clip(lower=1e-6)

    out["eff_volume"] = eff_vol
    out["tpv"] = typical_price * eff_vol
    out["cum_tpv"] = out.groupby("date")["tpv"].cumsum()
    out["cum_vol"] = out.groupby("date")["eff_volume"].cumsum()
    out["vwap"] = out["cum_tpv"] / out["cum_vol"].replace(0, np.nan)
    out["vwap"] = out["vwap"].fillna(typical_price)

    # EMAs (5-minute) + Closed 15-minute 20/50 EMAs (zero future lookahead)
    out["ema_13"] = out["close"].ewm(span=13, adjust=False).mean()
    out["ema_50"] = out["close"].ewm(span=50, adjust=False).mean()
    out["ema_200"] = out["close"].ewm(span=200, adjust=False).mean()

    df_15m = (
        out.set_index("timestamp")["close"]
        .resample("15min", label="right", closed="left")
        .last()
        .dropna()
    )
    ema_20_15m = df_15m.ewm(span=20, adjust=False).mean()
    ema_50_15m = df_15m.ewm(span=50, adjust=False).mean()
    out["ema_20_15m"] = (
        ema_20_15m.reindex(out["timestamp"], method="ffill")
        .bfill()
        .values
    )
    out["ema_50_15m"] = (
        ema_50_15m.reindex(out["timestamp"], method="ffill")
        .bfill()
        .values
    )

    # Stochastic Oscillator (14, 3, 3)
    low_14 = out["low"].rolling(window=14, min_periods=1).min()
    high_14 = out["high"].rolling(window=14, min_periods=1).max()
    denom = (high_14 - low_14).replace(0, np.nan)
    raw_k = ((out["close"] - low_14) / denom) * 100.0
    raw_k = raw_k.fillna(50.0)
    out["stoch_k"] = raw_k.rolling(window=3, min_periods=1).mean()
    out["stoch_d"] = out["stoch_k"].rolling(window=3, min_periods=1).mean()

    # Gap Theory & Previous Day Levels (PDH, PDL, PDC) + Pre-Market PA Trend
    daily_stats = out.groupby("date").agg(
        day_open=("open", "first"),
        day_high=("high", "max"),
        day_low=("low", "min"),
        day_close=("close", "last"),
        day_end_ema20_15m=("ema_20_15m", "last"),
    )
    daily_stats["pdh"] = daily_stats["day_high"].shift(1)
    daily_stats["pdl"] = daily_stats["day_low"].shift(1)
    daily_stats["pdc"] = daily_stats["day_close"].shift(1)
    daily_stats["pdh_prev2"] = daily_stats["day_high"].shift(2)
    daily_stats["pdl_prev2"] = daily_stats["day_low"].shift(2)
    daily_stats["prior_day_ema20_15m"] = daily_stats["day_end_ema20_15m"].shift(1)
    daily_stats["gap_pct"] = (
        (daily_stats["day_open"] - daily_stats["pdc"]) / daily_stats["pdc"]
    ) * 100.0
    daily_stats["gap_pct"] = daily_stats["gap_pct"].fillna(0.0)

    def _classify_gap(g: float) -> str:
        if g >= 0.25:
            return "Gap-Up"
        if g <= -0.25:
            return "Gap-Down"
        return "Flat"

    def _classify_premarket_bias(r: pd.Series) -> str:
        pdc = r["pdc"]
        ema20 = r["prior_day_ema20_15m"]
        pdh, pdl = r["pdh"], r["pdl"]
        pdh2, pdl2 = r["pdh_prev2"], r["pdl_prev2"]
        if pd.isna(pdc) or pd.isna(ema20):
            return "NEUTRAL"
        hh_hl = pd.notna(pdh2) and pd.notna(pdl2) and (pdh > pdh2) and (pdl > pdl2)
        lh_ll = pd.notna(pdh2) and pd.notna(pdl2) and (pdh < pdh2) and (pdl < pdl2)
        above_15m = pdc > ema20
        below_15m = pdc < ema20
        if (hh_hl and not below_15m) or (above_15m and not lh_ll):
            return "BULLISH"
        if (lh_ll and not above_15m) or (below_15m and not hh_hl):
            return "BEARISH"
        return "NEUTRAL"

    daily_stats["gap_type"] = daily_stats["gap_pct"].apply(_classify_gap)
    daily_stats["premarket_bias"] = daily_stats.apply(_classify_premarket_bias, axis=1)

    # First 15-Minute Opening Range High/Low (09:15 - 09:30 IST)
    # and 30-Minute Opening Consolidation High/Low (09:15 - 09:45 IST)
    or_mask = out["time_obj"] < time(9, 30)
    or_stats = out[or_mask].groupby("date").agg(
        or_high=("high", "max"),
        or_low=("low", "min"),
    )
    oc_mask = out["time_obj"] < time(9, 45)
    oc_stats = out[oc_mask].groupby("date").agg(
        oc_high=("high", "max"),
        oc_low=("low", "min"),
    )
    daily_stats = daily_stats.join(or_stats, how="left").join(oc_stats, how="left")
    daily_stats["or_high"] = daily_stats["or_high"].fillna(daily_stats["day_open"])
    daily_stats["or_low"] = daily_stats["or_low"].fillna(daily_stats["day_open"])
    daily_stats["oc_high"] = daily_stats["oc_high"].fillna(daily_stats["or_high"])
    daily_stats["oc_low"] = daily_stats["oc_low"].fillna(daily_stats["or_low"])

    out = out.merge(
        daily_stats[
            [
                "gap_pct",
                "gap_type",
                "premarket_bias",
                "pdh",
                "pdl",
                "pdc",
                "or_high",
                "or_low",
                "oc_high",
                "oc_low",
            ]
        ],
        left_on="date",
        right_index=True,
        how="left",
    )
    out["pdh"] = out["pdh"].fillna(out["or_high"])
    out["pdl"] = out["pdl"].fillna(out["or_low"])
    out["pdc"] = out["pdc"].fillna(out["open"])

    # Candle Anatomy & Price Action Triggers
    body = (out["close"] - out["open"]).abs()
    candle_range = (out["high"] - out["low"]).clip(lower=1e-6)
    upper_wick = out["high"] - out[["open", "close"]].max(axis=1)
    lower_wick = out[["open", "close"]].min(axis=1) - out["low"]
    avg_body_10 = body.rolling(window=10, min_periods=1).mean().shift(1).fillna(body)

    is_green = out["close"] > out["open"]
    is_red = out["close"] < out["open"]
    body_pct = body / candle_range
    close_pos = (out["close"] - out["low"]) / candle_range  # 1.0 = top, 0.0 = bottom

    # Big Bar: body > 1.5x 10-period avg body and close in top/bottom 35% of range
    out["pa_green_big_bar"] = is_green & (body > 1.5 * avg_body_10) & (close_pos >= 0.65)
    out["pa_red_big_bar"] = is_red & (body > 1.5 * avg_body_10) & (close_pos <= 0.35)
    out["pa_bull_strong_body"] = is_green & (body_pct >= 0.50)
    out["pa_bear_strong_body"] = is_red & (body_pct >= 0.50)

    # Wick Bar / Reversal Candles
    eff_body = body.clip(lower=candle_range * 0.05)
    out["pa_hammer"] = (lower_wick >= 2.0 * eff_body) & (upper_wick <= body * 0.8) & (close_pos >= 0.55)
    out["pa_shooting_star"] = (upper_wick >= 2.0 * eff_body) & (lower_wick <= body * 0.8) & (close_pos <= 0.45)

    prev_open = out["open"].shift(1)
    prev_close = out["close"].shift(1)
    prev_is_red = prev_close < prev_open
    prev_is_green = prev_close > prev_open

    out["pa_bullish_engulfing"] = (
        prev_is_red & is_green & (out["close"] >= prev_open) & (out["open"] <= prev_close)
    )
    out["pa_bearish_engulfing"] = (
        prev_is_green & is_red & (out["open"] >= prev_close) & (out["close"] <= prev_open)
    )

    # Primary pattern label
    patterns: list[str] = []
    for idx in range(len(out)):
        row_p: list[str] = []
        if out.at[idx, "pa_green_big_bar"]:
            row_p.append("Green Big Bar")
        if out.at[idx, "pa_red_big_bar"]:
            row_p.append("Red Big Bar")
        if out.at[idx, "pa_hammer"]:
            row_p.append("Hammer")
        if out.at[idx, "pa_shooting_star"]:
            row_p.append("Shooting Star")
        if out.at[idx, "pa_bullish_engulfing"]:
            row_p.append("Bullish Engulfing")
        if out.at[idx, "pa_bearish_engulfing"]:
            row_p.append("Bearish Engulfing")
        if not row_p and out.at[idx, "pa_bull_strong_body"]:
            row_p.append("Bullish Strong Body")
        if not row_p and out.at[idx, "pa_bear_strong_body"]:
            row_p.append("Bearish Strong Body")
        patterns.append(row_p[0] if row_p else "None")
    out["pa_pattern"] = patterns

    # Exact "VWAP Through the Candle Body" Breakout Rule + Trend Confirmation
    # Optional 09:15 (09:19 AM live) entry ONLY when both Trend & VWAP-Through-Body are true;
    # otherwise continues scanning 09:20 - 14:30 IST.
    in_window = (out["time_obj"] >= ENTRY_START_TIME) & (out["time_obj"] <= ENTRY_END_TIME)

    bull_trend_ok = (out["premarket_bias"] == "BULLISH") | (
        (out["premarket_bias"] != "BEARISH")
        & ((out["close"] > out["ema_20_15m"]) | (out["close"] > out["ema_200"]))
    )
    bear_trend_ok = (out["premarket_bias"] == "BEARISH") | (
        (out["premarket_bias"] != "BULLISH")
        & ((out["close"] < out["ema_20_15m"]) | (out["close"] < out["ema_200"]))
    )

    # VWAP physically cuts through the real body OR >= 60% of body closes past VWAP with wick touching VWAP
    body_safe = body.clip(lower=1e-6)
    vwap_through_bull_body = (
        ((out["open"] <= out["vwap"]) & (out["close"] > out["vwap"]))
        | (
            (out["low"] <= out["vwap"])
            & (out["close"] > out["vwap"])
            & (((out["close"] - out["vwap"]) / body_safe) >= 0.60)
        )
    )
    vwap_through_bear_body = (
        ((out["open"] >= out["vwap"]) & (out["close"] < out["vwap"]))
        | (
            (out["high"] >= out["vwap"])
            & (out["close"] < out["vwap"])
            & (((out["vwap"] - out["close"]) / body_safe) >= 0.60)
        )
    )

    good_bull_body = is_green & (body_pct >= 0.55)
    good_bear_body = is_red & (body_pct >= 0.55)

    # Require Key Level / Opening Range Breakout OR Higher-Timeframe Trend Alignment
    is_first_bar = out["time_obj"] == time(9, 15)
    or_break_ce = (~is_first_bar) & (out["close"] > out["or_high"])
    or_break_pe = (~is_first_bar) & (out["close"] < out["or_low"])
    first_bar_key_ce = (
        is_first_bar & (body_pct >= 0.65) & ((out["close"] > out["pdh"]) | (out["close"] > out["ema_200"]))
    )
    first_bar_key_pe = (
        is_first_bar & (body_pct >= 0.65) & ((out["close"] < out["pdl"]) | (out["close"] < out["ema_200"]))
    )
    htf_align_ce = (out["close"] > out["ema_20_15m"]) & (out["ema_13"] > out["ema_50"])
    htf_align_pe = (out["close"] < out["ema_20_15m"]) & (out["ema_13"] < out["ema_50"])

    # Skip dead/flat mornings (tiny range < 12 Nifty pts or below 10-bar avg volume)
    avg_vol_10 = eff_vol.rolling(window=10, min_periods=1).mean().shift(1).fillna(eff_vol)
    active_bar = (candle_range >= 12.0) & (eff_vol >= avg_vol_10)

    out["signal_ce"] = (
        in_window
        & active_bar
        & bull_trend_ok
        & vwap_through_bull_body
        & good_bull_body
        & (or_break_ce | first_bar_key_ce | htf_align_ce)
    )
    out["signal_pe"] = (
        in_window
        & active_bar
        & bear_trend_ok
        & vwap_through_bear_body
        & good_bear_body
        & (or_break_pe | first_bar_key_pe | htf_align_pe)
    )

    return out


def compute_option_indicators(opt_df: pd.DataFrame) -> pd.DataFrame:
    """Compute Option intraday VWAP (resetting at 09:15 IST), 5 EMA, and 13 EMA."""
    if opt_df.empty:
        return opt_df.copy()

    out = opt_df.copy()
    out["timestamp"] = pd.to_datetime(out["timestamp"])
    if out["timestamp"].dt.tz is None:
        out["timestamp"] = out["timestamp"].dt.tz_localize(IST)
    else:
        out["timestamp"] = out["timestamp"].dt.tz_convert(IST)

    out = out.sort_values("timestamp").reset_index(drop=True)
    out["date"] = out["timestamp"].dt.date
    out["date_str"] = out["timestamp"].dt.strftime("%Y-%m-%d")
    out["time_str"] = out["timestamp"].dt.strftime("%H:%M")
    out["time_obj"] = out["timestamp"].dt.time

    tp = (out["high"] + out["low"] + out["close"]) / 3.0
    has_vol = (out["volume"] > 0).any()
    eff_vol = (
        out["volume"].where(out["volume"] > 0, (out["high"] - out["low"]).clip(lower=1e-4))
        if has_vol
        else (out["high"] - out["low"]).clip(lower=1e-4)
    )
    out["eff_volume"] = eff_vol
    out["tpv"] = tp * eff_vol
    out["cum_tpv"] = out.groupby("date")["tpv"].cumsum()
    out["cum_vol"] = out.groupby("date")["eff_volume"].cumsum()
    out["vwap"] = (out["cum_tpv"] / out["cum_vol"].replace(0, np.nan)).fillna(tp)
    out["ema_5"] = out["close"].ewm(span=5, adjust=False).mean()
    out["ema_13"] = out["close"].ewm(span=13, adjust=False).mean()
    return out


def simulate_option_5m_candles(
    futures_day_df: pd.DataFrame,
    atm_strike: int,
    side: str,
) -> pd.DataFrame:
    """Gamma-adjusted 5-minute option OHLCV simulation fallback for expired contracts."""
    if futures_day_df.empty:
        return pd.DataFrame()

    rows: list[dict[str, Any]] = []
    base_tv = 135.0 if atm_strike < 35000 else 310.0  # NIFTY vs BANKNIFTY ATM time value
    scale = 1.0 if atm_strike < 35000 else 2.2
    n_bars = max(1, len(futures_day_df))

    def _opt_price(spot: float, bar_idx: int) -> float:
        intrinsic = max(0.0, spot - atm_strike) if side == "CE" else max(0.0, atm_strike - spot)
        moneyness = (spot - atm_strike) if side == "CE" else (atm_strike - spot)
        # Smooth time-value curve peaking at ATM + gentle intraday theta decay
        theta_decay = 1.0 - 0.12 * (bar_idx / n_bars)
        tv = base_tv * np.exp(-abs(moneyness) / (260.0 * scale)) * theta_decay
        return round(max(5.0, intrinsic + tv), 2)

    for idx, (_, r) in enumerate(futures_day_df.iterrows()):
        o_p = _opt_price(float(r["open"]), idx)
        c_p = _opt_price(float(r["close"]), idx)
        p_h = _opt_price(float(r["high"]), idx)
        p_l = _opt_price(float(r["low"]), idx)
        hi_p = round(max(o_p, c_p, p_h, p_l), 2)
        lo_p = round(max(2.0, min(o_p, c_p, p_h, p_l)), 2)
        vol = int(max(1000, float(r.get("volume", 50000)) * 0.35))
        rows.append(
            {
                "timestamp": r["timestamp"],
                "open": o_p,
                "high": hi_p,
                "low": lo_p,
                "close": c_p,
                "volume": vol,
            }
        )

    return compute_option_indicators(pd.DataFrame(rows))


def run_backtest(
    df: pd.DataFrame,
    config: StrategyConfig,
    option_fetcher: Any = None,
    spot_df: pd.DataFrame | None = None,
    progress_cb: Any = None,
) -> dict[str, Any]:
    """Run the Prajwal VWAP & Price Action backtest on 5-minute IST candles.

    Signals are detected on Nifty Futures VWAP/PA, while ATM strike is computed
    from aligned Spot prices and Entry, SL, 1:1.5 Target, and Exit are executed
    and tracked on the ATM Option Strike 5-minute chart.
    """
    ind = compute_indicators(df)
    if ind.empty:
        return {
            "summary": _empty_summary(config),
            "equity_curve": [],
            "monthly_pnl": [],
            "trades": [],
        }

    spot_lookup: dict[tuple[str, str], float] = {}
    if spot_df is not None and not spot_df.empty:
        sdf = spot_df.copy()
        sdf["timestamp"] = pd.to_datetime(sdf["timestamp"])
        if sdf["timestamp"].dt.tz is None:
            sdf["timestamp"] = sdf["timestamp"].dt.tz_localize(IST)
        else:
            sdf["timestamp"] = sdf["timestamp"].dt.tz_convert(IST)
        for _, sr in sdf.iterrows():
            spot_lookup[(sr["timestamp"].strftime("%Y-%m-%d"), sr["timestamp"].strftime("%H:%M"))] = float(
                sr["close"]
            )

    equity = config.capital
    peak_equity = equity
    max_drawdown = 0.0
    max_drawdown_pct = 0.0

    trades: list[dict[str, Any]] = []
    equity_curve: list[dict[str, Any]] = []
    daily_pnl_map: dict[str, float] = {}

    max_daily_loss_rupees = config.capital * (config.max_daily_loss_pct / 100.0)
    strike_step = 100 if "BANK" in config.underlying.upper() else 50
    trade_seq = 0

    grouped_days = list(ind.groupby("date", sort=True))
    total_days = len(grouped_days)
    for day_idx, (date_val, day_df) in enumerate(grouped_days, start=1):
        if progress_cb is not None:
            progress_cb(day_idx, total_days)
        date_str = date_val.strftime("%Y-%m-%d")
        day_df = day_df.reset_index(drop=True)
        day_trades_count = 0
        day_pnl = 0.0
        used_ce = False
        used_pe = False
        last_exit_ts = 0
        open_pos: dict[str, Any] | None = None

        for i in range(len(day_df)):
            row = day_df.iloc[i]
            t_obj = row["time_obj"]
            t_str = row["time_str"]

            # Manage open Option position using actual Option 5m candles
            if open_pos is not None:
                opt_df: pd.DataFrame = open_pos["opt_df"]
                opt_match = opt_df[opt_df["time_str"] == t_str]
                if opt_match.empty:
                    # Fallback if option bar missing
                    opt_open = open_pos["last_opt_close"]
                    opt_high = opt_open
                    opt_low = opt_open
                    opt_close = opt_open
                else:
                    orow = opt_match.iloc[0]
                    opt_open = float(orow["open"])
                    opt_high = float(orow["high"])
                    opt_low = float(orow["low"])
                    opt_close = float(orow["close"])
                    open_pos["last_opt_close"] = opt_close

                option_entry = open_pos["option_entry"]
                option_sl = open_pos["option_sl"]
                option_target = open_pos["option_target"]

                exit_reason: str | None = None
                option_exit: float | None = None

                if t_obj >= EOD_EXIT_TIME:
                    exit_reason = "EOD 15:15"
                    option_exit = opt_close
                elif opt_low <= option_sl:
                    exit_reason = (
                        "Breakeven SL Hit" if open_pos.get("breakeven_locked") else "Option SL Hit"
                    )
                    option_exit = option_sl
                elif opt_high >= option_target:
                    exit_reason = f"Option 1:{config.risk_reward_ratio:g} Target Hit"
                    option_exit = option_target
                elif (
                    not open_pos.get("breakeven_locked")
                    and opt_high >= option_entry + open_pos["sl_points"]
                ):
                    # Protect capital at +1.0R: lock SL at breakeven + ₹1
                    open_pos["option_sl"] = round(option_entry + 1.0, 2)
                    open_pos["breakeven_locked"] = True

                if exit_reason is not None and option_exit is not None:
                    gross_pnl = (option_exit - option_entry) * config.lot_size
                    net_pnl = round(gross_pnl - config.round_trip_cost, 2)

                    equity += net_pnl
                    day_pnl += net_pnl
                    peak_equity = max(peak_equity, equity)
                    dd = peak_equity - equity
                    if dd > max_drawdown:
                        max_drawdown = dd
                        max_drawdown_pct = (dd / peak_equity) * 100.0 if peak_equity > 0 else 0.0

                    trade_seq += 1
                    trades.append(
                        {
                            "id": trade_seq,
                            "date": date_str,
                            "side": open_pos["side"],
                            "option_symbol": open_pos["option_symbol"],
                            "atm_strike": open_pos["atm_strike"],
                            "option_strike_label": f"{open_pos['atm_strike']} {open_pos['side']}",
                            "option_data_source": open_pos["option_data_source"],
                            "trigger_setup": open_pos["trigger_setup"],
                            "gap_pct": round(float(open_pos["gap_pct"]), 2),
                            "gap_type": open_pos["gap_type"],
                            "entry_time": open_pos["entry_time"],
                            "entry_ts": open_pos["entry_ts"],
                            "entry_spot": round(open_pos["entry_spot"], 2),
                            "sl_spot": round(open_pos["sl_spot"], 2),
                            "trailing_sl_spot": round(open_pos["sl_spot"], 2),
                            "target_spot": round(open_pos["target_spot"], 2),
                            "option_entry": round(option_entry, 2),
                            "option_sl": round(option_sl, 2),
                            "option_target": round(option_target, 2),
                            "option_exit": round(option_exit, 2),
                            "sl_method": open_pos["sl_method"],
                            "sl_points": open_pos["sl_points"],
                            "target_points": open_pos["target_points"],
                            "exit_time": t_str,
                            "exit_ts": int(row["timestamp"].timestamp()),
                            "exit_spot": round(float(row["close"]), 2),
                            "exit_reason": exit_reason,
                            "lot_size": config.lot_size,
                            "gross_pnl": round(gross_pnl, 2),
                            "costs": config.round_trip_cost,
                            "net_pnl": net_pnl,
                        }
                    )
                    open_pos = None
                    last_exit_ts = int(row["timestamp"].timestamp())
                    continue

            # Check for new Futures trigger if flat
            cur_ts = int(row["timestamp"].timestamp())
            if (
                open_pos is None
                and day_trades_count < config.max_trades_per_day
                and day_pnl > -max_daily_loss_rupees
                and (last_exit_ts == 0 or (cur_ts - last_exit_ts) >= 1200)
            ):
                sig_ce = bool(row["signal_ce"]) and not used_ce
                sig_pe = bool(row["signal_pe"]) and not used_pe
                if not sig_ce and not sig_pe:
                    continue

                side = "CE" if sig_ce else "PE"
                entry_spot = float(row["close"])
                atm_ref_price = spot_lookup.get((date_str, t_str), entry_spot)
                atm_strike = int(round(atm_ref_price / strike_step) * strike_step)

                # Fetch or simulate actual 5-minute Option Strike candles
                if option_fetcher is not None:
                    option_symbol, opt_df, opt_src = option_fetcher(
                        date_str, atm_strike, side, day_df
                    )
                else:
                    opt_df = simulate_option_5m_candles(day_df, atm_strike, side)
                    option_symbol = f"NSE:NIFTY{date_str[2:4]}{atm_strike}{side}"
                    opt_src = "SIMULATED_OPTION"

                opt_match = opt_df[opt_df["time_str"] == t_str]
                if opt_match.empty:
                    continue

                opt_idx = opt_match.index[0]
                opt_row = opt_match.iloc[0]
                opt_entry = float(opt_row["close"])
                opt_open = float(opt_row["open"])
                opt_high = float(opt_row["high"])
                opt_low = float(opt_row["low"])
                opt_vwap = float(opt_row["vwap"])
                opt_ema13 = float(opt_row["ema_13"])

                # Dual-VWAP Confirmation: selected ATM Option must also be green & above its Option VWAP
                if not (opt_entry > opt_vwap and opt_entry > opt_open):
                    continue

                # 1. Classify Signal Candle Length on Option 5m Chart
                opt_ranges = (opt_df["high"] - opt_df["low"]).rolling(10, min_periods=1).mean()
                avg_opt_range = float(opt_ranges.loc[opt_idx])
                candle_range = max(0.01, opt_high - opt_low)

                prev_opt_idx = max(0, opt_idx - 1)
                prev_opt_low = float(opt_df.iloc[prev_opt_idx]["low"])

                # 2. Determine Raw Structural SL
                if candle_range <= 1.3 * avg_opt_range:
                    raw_sl = min(opt_low, prev_opt_low) - 1.5
                    sl_method = "Candle Low SL"
                else:
                    midpoint_50 = opt_low + 0.50 * candle_range
                    vwap_protected = midpoint_50 <= opt_vwap <= (opt_entry - 8.0)
                    ema13_protected = midpoint_50 <= opt_ema13 <= (opt_entry - 8.0)
                    if vwap_protected:
                        raw_sl = max(midpoint_50, opt_vwap - 1.0)
                    elif ema13_protected:
                        raw_sl = max(midpoint_50, opt_ema13 - 1.0)
                    else:
                        raw_sl = midpoint_50
                    sl_method = "50% Big-Bar / VWAP SL"

                # 3. Enforce 8.0-pt Noise Floor & Class 6 Rupee Risk Cap
                opt_sl = min(raw_sl, opt_entry - 8.0)
                max_sl_points = (config.capital * (config.risk_per_trade_pct / 100.0)) / max(1, config.lot_size)
                if (opt_entry - opt_sl) > max_sl_points:
                    opt_sl = opt_entry - max_sl_points
                    sl_method = "Capped Risk SL"

                option_sl = round(max(1.0, opt_sl), 2)
                final_sl_points = round(max(1.0, opt_entry - option_sl), 2)
                option_target = round(opt_entry + (config.risk_reward_ratio * final_sl_points), 2)
                target_points = round(option_target - opt_entry, 2)

                # Equivalent Adaptive Reference SL/Target for Futures Chart
                fut_ranges = (day_df["high"] - day_df["low"]).rolling(10, min_periods=1).mean()
                avg_fut_range = float(fut_ranges.iloc[i])
                fut_range = max(1.0, float(row["high"]) - float(row["low"]))
                prev_fut = day_df.iloc[i - 1] if i > 0 else row
                if side == "CE":
                    if fut_range <= 1.3 * avg_fut_range:
                        raw_fut_sl = min(float(row["low"]), float(prev_fut["low"])) - 2.0
                    else:
                        mid_fut = float(row["low"]) + 0.50 * fut_range
                        raw_fut_sl = max(mid_fut, float(row["vwap"]) - 2.0) if mid_fut <= float(row["vwap"]) <= entry_spot - 10 else mid_fut
                    fut_risk = max(entry_spot * 0.0010, entry_spot - raw_fut_sl)
                    sl_spot = entry_spot - fut_risk
                    target_spot = entry_spot + (fut_risk * config.risk_reward_ratio)
                else:
                    if fut_range <= 1.3 * avg_fut_range:
                        raw_fut_sl = max(float(row["high"]), float(prev_fut["high"])) + 2.0
                    else:
                        mid_fut = float(row["high"]) - 0.50 * fut_range
                        raw_fut_sl = min(mid_fut, float(row["vwap"]) + 2.0) if entry_spot + 10 <= float(row["vwap"]) <= mid_fut else mid_fut
                    fut_risk = max(entry_spot * 0.0010, raw_fut_sl - entry_spot)
                    sl_spot = entry_spot + fut_risk
                    target_spot = entry_spot - (fut_risk * config.risk_reward_ratio)

                if side == "CE":
                    used_ce = True
                else:
                    used_pe = True

                day_trades_count += 1
                open_pos = {
                    "side": side,
                    "option_symbol": option_symbol,
                    "atm_strike": atm_strike,
                    "option_data_source": opt_src,
                    "opt_df": opt_df,
                    "last_opt_close": opt_entry,
                    "trigger_setup": f"VWAP + {row['pa_pattern']}",
                    "gap_pct": float(row["gap_pct"]),
                    "gap_type": str(row["gap_type"]),
                    "entry_time": t_str,
                    "entry_ts": cur_ts,
                    "entry_spot": entry_spot,
                    "sl_spot": sl_spot,
                    "target_spot": target_spot,
                    "option_entry": opt_entry,
                    "option_sl": option_sl,
                    "option_target": option_target,
                    "sl_method": sl_method,
                    "sl_points": final_sl_points,
                    "target_points": target_points,
                    "breakeven_locked": False,
                }

        daily_pnl_map[date_str] = round(day_pnl, 2)
        equity_curve.append(
            {
                "date": date_str,
                "equity": round(equity, 2),
                "daily_pnl": round(day_pnl, 2),
                "drawdown": round(peak_equity - equity, 2),
            }
        )

    # Monthly P&L breakdown
    monthly_map: dict[str, float] = {}
    for d_str, pnl_val in daily_pnl_map.items():
        month_key = d_str[:7]  # YYYY-MM
        monthly_map[month_key] = monthly_map.get(month_key, 0.0) + pnl_val
    monthly_pnl = [
        {"month": m, "pnl": round(v, 2)} for m, v in sorted(monthly_map.items())
    ]

    summary = _build_summary(config, trades, equity, max_drawdown, max_drawdown_pct, len(daily_pnl_map))
    return {
        "summary": summary,
        "equity_curve": equity_curve,
        "monthly_pnl": monthly_pnl,
        "trades": trades,
    }


def _empty_summary(config: StrategyConfig) -> dict[str, Any]:
    return {
        "initial_capital": config.capital,
        "final_capital": config.capital,
        "net_pnl": 0.0,
        "net_pnl_pct": 0.0,
        "win_rate": 0.0,
        "profit_factor": 0.0,
        "max_drawdown": 0.0,
        "max_drawdown_pct": 0.0,
        "total_trades": 0,
        "winning_trades": 0,
        "losing_trades": 0,
        "avg_daily_pnl": 0.0,
        "trading_days": 0,
    }


def _build_summary(
    config: StrategyConfig,
    trades: list[dict[str, Any]],
    final_equity: float,
    max_drawdown: float,
    max_drawdown_pct: float,
    trading_days: int,
) -> dict[str, Any]:
    total_trades = len(trades)
    if total_trades == 0:
        return _empty_summary(config)

    wins = [t for t in trades if t["net_pnl"] > 0]
    losses = [t for t in trades if t["net_pnl"] <= 0]
    gross_profit = sum(t["net_pnl"] for t in wins)
    gross_loss = abs(sum(t["net_pnl"] for t in losses))
    net_pnl = final_equity - config.capital
    profit_factor = round(gross_profit / gross_loss, 2) if gross_loss > 0 else round(gross_profit, 2)

    return {
        "initial_capital": round(config.capital, 2),
        "final_capital": round(final_equity, 2),
        "net_pnl": round(net_pnl, 2),
        "net_pnl_pct": round((net_pnl / config.capital) * 100.0, 2) if config.capital > 0 else 0.0,
        "win_rate": round((len(wins) / total_trades) * 100.0, 2),
        "profit_factor": profit_factor,
        "max_drawdown": round(max_drawdown, 2),
        "max_drawdown_pct": round(max_drawdown_pct, 2),
        "total_trades": total_trades,
        "winning_trades": len(wins),
        "losing_trades": len(losses),
        "avg_daily_pnl": round(net_pnl / trading_days, 2) if trading_days > 0 else 0.0,
        "trading_days": trading_days,
    }


def generate_synthetic_1y_data(underlying: str = "NSE:NIFTY50-INDEX", days: int = 250) -> pd.DataFrame:
    """Generate a realistic 1-year 5-minute IST OHLCV dataset for NIFTY 50 or BANKNIFTY.

    Produces 75 candles/day (09:15 to 15:25 IST) with realistic intraday trends,
    VWAP pullbacks, gap opens, and Big Bar / Hammer / Engulfing candles so the
    strategy engine works immediately out of the box without a live Fyers token.
    """
    is_bank = "BANK" in underlying.upper()
    seed = 202612 if is_bank else 202601
    rng = np.random.default_rng(seed)

    base_price = 52400.0 if is_bank else 24250.0
    step_vol = 42.0 if is_bank else 16.5
    is_futures = "FUT" in underlying.upper()

    end_date = datetime.now(IST).date()
    trading_dates: list[datetime.date] = []
    cur = end_date - timedelta(days=365)
    while cur <= end_date:
        if cur.weekday() < 5:  # Mon-Fri
            trading_dates.append(cur)
        cur += timedelta(days=1)
    trading_dates = trading_dates[-days:]

    rows: list[dict[str, Any]] = []
    price = base_price

    for d_idx, t_date in enumerate(trading_dates):
        # Overnight gap
        gap_pct = float(rng.normal(0.0, 0.0038))
        price = round(price * (1.0 + gap_pct), 2)

        # Daily regime: bullish trend, bearish trend, or mean-reverting
        regime = rng.choice(["bull", "bear", "range"], p=[0.40, 0.36, 0.24])
        drift_base = 0.16 if regime == "bull" else (-0.16 if regime == "bear" else 0.0)
        prev_move = 0.0

        start_dt = datetime.combine(t_date, time(9, 15), tzinfo=IST)
        for bar_i in range(75):  # 09:15 to 15:25
            ts = start_dt + timedelta(minutes=5 * bar_i)
            open_p = price

            # Intraday U-shaped volatility with realistic AR(1) momentum persistence
            u_factor = 1.45 if (bar_i < 10 or bar_i > 64) else 0.92
            ar_term = (0.35 * prev_move) if regime != "range" else (-0.10 * prev_move)
            move = (drift_base * step_vol * 0.30) + ar_term + float(rng.normal(0, step_vol * u_factor))

            # Occasionally inject crisp momentum / reversal bars near VWAP
            if bar_i in (4, 8, 16, 28, 42, 55) and rng.random() < 0.45:
                move *= 2.0
            prev_move = move

            close_p = max(100.0, round(open_p + move, 2))
            body_hi = max(open_p, close_p)
            body_lo = min(open_p, close_p)
            wick_up = abs(float(rng.normal(0, step_vol * 0.45)))
            wick_dn = abs(float(rng.normal(0, step_vol * 0.45)))

            high_p = round(body_hi + wick_up, 2)
            low_p = round(max(50.0, body_lo - wick_dn), 2)
            vol = int(rng.integers(25000, 140000)) if is_futures else 0

            rows.append(
                {
                    "timestamp": ts,
                    "open": open_p,
                    "high": high_p,
                    "low": low_p,
                    "close": close_p,
                    "volume": vol,
                }
            )
            price = close_p

    return pd.DataFrame(rows)
