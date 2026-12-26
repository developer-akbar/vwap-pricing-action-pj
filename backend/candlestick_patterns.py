"""8 Classic Candlestick Reversal Patterns + Next-Candle Confirmation Engine.

Implements Steve Nison & Thomas Bulkowski institutional definitions for:
1. Hammer (Bullish)          5. Bullish Engulfing (Bullish)
2. Hanging Man (Bearish)     6. Bearish Engulfing (Bearish)
3. Inverted Hammer (Bullish) 7. Morning Star (Bullish)
4. Shooting Star (Bearish)   8. Evening Star (Bearish)
"""

from __future__ import annotations

from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

IST = ZoneInfo("Asia/Kolkata")


def detect_8_candlestick_patterns(
    df: pd.DataFrame,
    ema_len: int = 13,
    swing_lookback: int = 6,
    confirm_bars: int = 2,
    rr_ratio: float = 1.5,
) -> dict[str, Any]:
    """Detect all 8 candlestick reversal patterns and next-candle confirmed entries."""
    if df.empty:
        return {"patterns": [], "confirmed_signals": []}

    out = df.copy()
    out["timestamp"] = pd.to_datetime(out["timestamp"])
    if out["timestamp"].dt.tz is None:
        out["timestamp"] = out["timestamp"].dt.tz_localize(IST)
    else:
        out["timestamp"] = out["timestamp"].dt.tz_convert(IST)
    out = out.sort_values("timestamp").reset_index(drop=True)

    o = out["open"].astype(float)
    h = out["high"].astype(float)
    l = out["low"].astype(float)
    c = out["close"].astype(float)

    rng = (h - l).clip(lower=1e-6)
    body = (c - o).abs()
    eff_body = body.clip(lower=rng * 0.05)
    upper_wick = h - pd.concat([o, c], axis=1).max(axis=1)
    lower_wick = pd.concat([o, c], axis=1).min(axis=1) - l
    is_green = c > o
    is_red = c < o

    ema_trend = c.ewm(span=ema_len, adjust=False).mean()
    recent_low = l.rolling(swing_lookback, min_periods=1).min()
    recent_high = h.rolling(swing_lookback, min_periods=1).max()
    in_downtrend = (c < ema_trend) | (l <= recent_low)
    in_uptrend = (c > ema_trend) | (h >= recent_high)

    small_body = body <= 0.35 * rng
    hammer_shape = (lower_wick >= 2.0 * eff_body) & (upper_wick <= body * 0.5) & small_body
    star_shape = (upper_wick >= 2.0 * eff_body) & (lower_wick <= body * 0.5) & small_body

    is_hammer = in_downtrend & hammer_shape
    is_hanging_man = in_uptrend & hammer_shape
    is_inv_hammer = in_downtrend & star_shape
    is_shooting_star = in_uptrend & star_shape

    is_bull_engulf = (
        in_downtrend.shift(1, fill_value=False)
        & (c.shift(1) < o.shift(1))
        & is_green
        & (body > body.shift(1))
        & (o <= c.shift(1))
        & (c >= o.shift(1))
    )
    is_bear_engulf = (
        in_uptrend.shift(1, fill_value=False)
        & (c.shift(1) > o.shift(1))
        & is_red
        & (body > body.shift(1))
        & (o >= c.shift(1))
        & (c <= o.shift(1))
    )

    long_first_red = (c.shift(2) < o.shift(2)) & (body.shift(2) >= 0.50 * rng.shift(2))
    long_first_green = (c.shift(2) > o.shift(2)) & (body.shift(2) >= 0.50 * rng.shift(2))
    small_mid_star = body.shift(1) <= 0.35 * body.shift(2)
    mid_bar1 = (o.shift(2) + c.shift(2)) / 2.0

    is_morning_star = (
        in_downtrend.shift(2, fill_value=False)
        & long_first_red
        & small_mid_star
        & is_green
        & (c >= mid_bar1)
    )
    is_evening_star = (
        in_uptrend.shift(2, fill_value=False)
        & long_first_green
        & small_mid_star
        & is_red
        & (c <= mid_bar1)
    )

    patterns: list[dict[str, Any]] = []
    confirmed_signals: list[dict[str, Any]] = []

    pend_bull: dict[str, Any] | None = None
    pend_bear: dict[str, Any] | None = None

    for i in range(len(out)):
        ts = int(out.at[i, "timestamp"].timestamp())
        t_str = out.at[i, "timestamp"].strftime("%H:%M")
        d_str = out.at[i, "timestamp"].strftime("%Y-%m-%d")
        ci = float(c.iloc[i])
        oi = float(o.iloc[i])
        hi = float(h.iloc[i])
        li = float(l.iloc[i])
        ri = float(rng.iloc[i])

        # Check pending confirmations first
        bull_confirmed_here = False
        if pend_bull is not None:
            pend_bull["age"] += 1
            if ci > oi and ci > pend_bull["high"]:
                risk = max(ci - pend_bull["low"], ri * 0.5)
                confirmed_signals.append(
                    {
                        "time": ts,
                        "date": d_str,
                        "time_str": t_str,
                        "side": "CALL",
                        "pattern": pend_bull["name"],
                        "entry": round(ci, 2),
                        "sl": round(ci - risk, 2),
                        "target": round(ci + rr_ratio * risk, 2),
                    }
                )
                bull_confirmed_here = True
                pend_bull = None
            elif pend_bull["age"] >= confirm_bars or ci < pend_bull["low"]:
                pend_bull = None

        bear_confirmed_here = False
        if pend_bear is not None:
            pend_bear["age"] += 1
            if ci < oi and ci < pend_bear["low"]:
                risk = max(pend_bear["high"] - ci, ri * 0.5)
                confirmed_signals.append(
                    {
                        "time": ts,
                        "date": d_str,
                        "time_str": t_str,
                        "side": "PUT",
                        "pattern": pend_bear["name"],
                        "entry": round(ci, 2),
                        "sl": round(ci + risk, 2),
                        "target": round(ci - rr_ratio * risk, 2),
                    }
                )
                bear_confirmed_here = True
                pend_bear = None
            elif pend_bear["age"] >= confirm_bars or ci > pend_bear["high"]:
                pend_bear = None

        bull_name = (
            "Morning Star" if bool(is_morning_star.iloc[i])
            else "Bullish Engulfing" if bool(is_bull_engulf.iloc[i])
            else "Hammer" if bool(is_hammer.iloc[i])
            else "Inverted Hammer" if bool(is_inv_hammer.iloc[i])
            else ""
        )
        bear_name = (
            "Evening Star" if bool(is_evening_star.iloc[i])
            else "Bearish Engulfing" if bool(is_bear_engulf.iloc[i])
            else "Shooting Star" if bool(is_shooting_star.iloc[i])
            else "Hanging Man" if bool(is_hanging_man.iloc[i])
            else ""
        )

        if bull_name:
            patterns.append(
                {"time": ts, "date": d_str, "time_str": t_str, "bias": "BULLISH", "name": bull_name, "price": round(li, 2)}
            )
            if not bull_confirmed_here:
                pend_bull = {"name": bull_name, "high": hi, "low": li, "age": 0}

        if bear_name:
            patterns.append(
                {"time": ts, "date": d_str, "time_str": t_str, "bias": "BEARISH", "name": bear_name, "price": round(hi, 2)}
            )
            if not bear_confirmed_here:
                pend_bear = {"name": bear_name, "high": hi, "low": li, "age": 0}

    return {"patterns": patterns, "confirmed_signals": confirmed_signals}


def _compute_rsi(series: pd.Series, length: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1.0 / length, adjust=False, min_periods=length).mean()
    avg_loss = loss.ewm(alpha=1.0 / length, adjust=False, min_periods=length).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    return rsi.fillna(50.0)


def run_8_pattern_v2_backtest(
    df: pd.DataFrame,
    config: Any,
    option_fetcher: Any = None,
    spot_df: pd.DataFrame | None = None,
    progress_cb: Any = None,
) -> dict[str, Any]:
    """Backtest the 8-Candlestick Reversal V2 (Filtered + Confirmed) strategy."""
    from datetime import time as dt_time
    from strategy_engine import (
        EOD_EXIT_TIME,
        _build_summary,
        _empty_summary,
        compute_indicators,
        simulate_option_5m_candles,
    )

    ind = compute_indicators(df)
    if ind.empty:
        return {
            "summary": _empty_summary(config),
            "equity_curve": [],
            "monthly_pnl": [],
            "trades": [],
        }

    # Add V2 indicators: 18-bar swing, 13/50 EMA slope, RSI(14), and 8 patterns
    o = ind["open"].astype(float)
    h = ind["high"].astype(float)
    l = ind["low"].astype(float)
    c = ind["close"].astype(float)
    rng = (h - l).clip(lower=1e-6)
    body = (c - o).abs()
    eff_body = body.clip(lower=rng * 0.05)
    upper_wick = h - pd.concat([o, c], axis=1).max(axis=1)
    lower_wick = pd.concat([o, c], axis=1).min(axis=1) - l
    is_green = c > o
    is_red = c < o

    ema13 = c.ewm(span=13, adjust=False).mean()
    ema50 = c.ewm(span=50, adjust=False).mean()
    rsi14 = _compute_rsi(c, 14)
    recent_low = l.rolling(18, min_periods=1).min()
    recent_high = h.rolling(18, min_periods=1).max()

    in_downtrend = (l <= recent_low) | (c < ema13)
    in_uptrend = (h >= recent_high) | (c > ema13)

    ema13_rising = ema13 > ema13.shift(1)
    ema13_falling = ema13 < ema13.shift(1)
    bull_entry_ok = (~(ema13 < ema50) & ema13_falling | (c > ema50)) & (rsi14 <= 65.0)
    bear_entry_ok = (~(ema13 > ema50) & ema13_rising | (c < ema50)) & (rsi14 >= 35.0)

    small_body = body <= 0.35 * rng
    hammer_shape = (lower_wick >= 2.0 * eff_body) & (upper_wick <= body * 0.5) & small_body
    star_shape = (upper_wick >= 2.0 * eff_body) & (lower_wick <= body * 0.5) & small_body

    is_hammer = in_downtrend & hammer_shape
    is_hanging_man = in_uptrend & hammer_shape
    is_inv_hammer = in_downtrend & star_shape
    is_shooting_star = in_uptrend & star_shape

    is_bull_engulf = (
        in_downtrend.shift(1, fill_value=False)
        & (c.shift(1) < o.shift(1))
        & is_green
        & (body > body.shift(1))
        & (o <= c.shift(1))
        & (c >= o.shift(1))
    )
    is_bear_engulf = (
        in_uptrend.shift(1, fill_value=False)
        & (c.shift(1) > o.shift(1))
        & is_red
        & (body > body.shift(1))
        & (o >= c.shift(1))
        & (c <= o.shift(1))
    )

    long_first_red = (c.shift(2) < o.shift(2)) & (body.shift(2) >= 0.50 * rng.shift(2))
    long_first_green = (c.shift(2) > o.shift(2)) & (body.shift(2) >= 0.50 * rng.shift(2))
    small_mid_star = body.shift(1) <= 0.35 * body.shift(2)
    mid_bar1 = (o.shift(2) + c.shift(2)) / 2.0

    is_morning_star = (
        in_downtrend.shift(2, fill_value=False) & long_first_red & small_mid_star & is_green & (c >= mid_bar1)
    )
    is_evening_star = (
        in_uptrend.shift(2, fill_value=False) & long_first_green & small_mid_star & is_red & (c <= mid_bar1)
    )

    ind["v2_bull_pat"] = [
        "Morning Star" if bool(is_morning_star.iloc[k])
        else "Bullish Engulfing" if bool(is_bull_engulf.iloc[k])
        else "Hammer" if bool(is_hammer.iloc[k])
        else "Inverted Hammer" if bool(is_inv_hammer.iloc[k])
        else ""
        for k in range(len(ind))
    ]
    ind["v2_bear_pat"] = [
        "Evening Star" if bool(is_evening_star.iloc[k])
        else "Bearish Engulfing" if bool(is_bear_engulf.iloc[k])
        else "Shooting Star" if bool(is_shooting_star.iloc[k])
        else "Hanging Man" if bool(is_hanging_man.iloc[k])
        else ""
        for k in range(len(ind))
    ]
    ind["v2_bull_ok"] = bull_entry_ok
    ind["v2_bear_ok"] = bear_entry_ok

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
        open_pos: dict[str, Any] | None = None
        pend_bull: dict[str, Any] | None = None
        pend_bear: dict[str, Any] | None = None

        for i in range(len(day_df)):
            row = day_df.iloc[i]
            t_obj = row["time_obj"]
            t_str = row["time_str"]
            ci = float(row["close"])
            oi = float(row["open"])
            hi = float(row["high"])
            li = float(row["low"])

            # Manage open Option position
            if open_pos is not None:
                opt_df: pd.DataFrame = open_pos["opt_df"]
                opt_match = opt_df[opt_df["time_str"] == t_str]
                if opt_match.empty:
                    opt_high = open_pos["last_opt_close"]
                    opt_low = opt_high
                    opt_close = opt_high
                else:
                    orow = opt_match.iloc[0]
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
                    exit_reason = "Option SL Hit"
                    option_exit = option_sl
                elif opt_high >= option_target:
                    exit_reason = f"Option 1:{config.risk_reward_ratio:g} Target Hit"
                    option_exit = option_target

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
                            "sl_method": "8-Pattern V2 SL",
                            "sl_points": open_pos["sl_points"],
                            "target_points": open_pos["target_points"],
                            "exit_time": t_str,
                            "exit_ts": int(row["timestamp"].timestamp()),
                            "exit_spot": round(ci, 2),
                            "exit_reason": exit_reason,
                            "lot_size": config.lot_size,
                            "gross_pnl": round(gross_pnl, 2),
                            "costs": config.round_trip_cost,
                            "net_pnl": net_pnl,
                        }
                    )
                    open_pos = None
                    continue

            # Check confirmation on pending patterns
            confirmed_side = None
            confirmed_pat = ""
            if pend_bull is not None:
                pend_bull["age"] += 1
                if ci > oi and ci > pend_bull["high"] and bool(row["v2_bull_ok"]):
                    confirmed_side = "CE"
                    confirmed_pat = pend_bull["name"]
                    pend_bull = None
                elif pend_bull["age"] >= 2 or ci < pend_bull["low"]:
                    pend_bull = None

            if confirmed_side is None and pend_bear is not None:
                pend_bear["age"] += 1
                if ci < oi and ci < pend_bear["low"] and bool(row["v2_bear_ok"]):
                    confirmed_side = "PE"
                    confirmed_pat = pend_bear["name"]
                    pend_bear = None
                elif pend_bear["age"] >= 2 or ci > pend_bear["high"]:
                    pend_bear = None

            # Arm new patterns on this bar
            if row["v2_bull_pat"] and confirmed_side != "CE":
                pend_bull = {"name": str(row["v2_bull_pat"]), "high": hi, "low": li, "age": 0}
            if row["v2_bear_pat"] and confirmed_side != "PE":
                pend_bear = {"name": str(row["v2_bear_pat"]), "high": hi, "low": li, "age": 0}

            if (
                open_pos is None
                and confirmed_side is not None
                and dt_time(9, 20) <= t_obj <= dt_time(14, 45)
                and day_trades_count < config.max_trades_per_day
                and day_pnl > -max_daily_loss_rupees
            ):
                atm_ref = spot_lookup.get((date_str, t_str), ci)
                atm_strike = int(round(atm_ref / strike_step) * strike_step)
                if option_fetcher is not None:
                    option_symbol, opt_df, opt_src = option_fetcher(date_str, atm_strike, confirmed_side, day_df)
                else:
                    opt_df = simulate_option_5m_candles(day_df, atm_strike, confirmed_side)
                    option_symbol = f"NSE:NIFTY{date_str[2:4]}{atm_strike}{confirmed_side}"
                    opt_src = "SIMULATED_OPTION"

                opt_match = opt_df[opt_df["time_str"] == t_str]
                if opt_match.empty:
                    continue

                opt_idx = opt_match.index[0]
                opt_entry = float(opt_match.iloc[0]["close"])
                prev_opt_low = float(opt_df.iloc[max(0, opt_idx - 1)]["low"])
                raw_sl = min(float(opt_match.iloc[0]["low"]), prev_opt_low) - 1.5
                opt_sl = min(raw_sl, opt_entry - 8.0)
                max_sl_pts = (config.capital * (config.risk_per_trade_pct / 100.0)) / max(1, config.lot_size)
                opt_sl = round(max(1.0, max(opt_sl, opt_entry - max_sl_pts)), 2)
                sl_pts = round(max(1.0, opt_entry - opt_sl), 2)
                opt_target = round(opt_entry + config.risk_reward_ratio * sl_pts, 2)
                tgt_pts = round(opt_target - opt_entry, 2)

                fut_risk = max(ci * 0.0012, rng.iloc[i] * 0.8)
                sl_spot = ci - fut_risk if confirmed_side == "CE" else ci + fut_risk
                target_spot = (
                    ci + config.risk_reward_ratio * fut_risk
                    if confirmed_side == "CE"
                    else ci - config.risk_reward_ratio * fut_risk
                )

                day_trades_count += 1
                open_pos = {
                    "side": confirmed_side,
                    "option_symbol": option_symbol,
                    "atm_strike": atm_strike,
                    "option_data_source": opt_src,
                    "opt_df": opt_df,
                    "last_opt_close": opt_entry,
                    "trigger_setup": f"8-Pattern V2: {confirmed_pat}",
                    "gap_pct": float(row["gap_pct"]),
                    "gap_type": str(row["gap_type"]),
                    "entry_time": t_str,
                    "entry_ts": int(row["timestamp"].timestamp()),
                    "entry_spot": ci,
                    "sl_spot": sl_spot,
                    "target_spot": target_spot,
                    "option_entry": opt_entry,
                    "option_sl": opt_sl,
                    "option_target": opt_target,
                    "sl_points": sl_pts,
                    "target_points": tgt_pts,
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

    monthly_map: dict[str, float] = {}
    for d_str, pnl_val in daily_pnl_map.items():
        m_key = d_str[:7]
        monthly_map[m_key] = monthly_map.get(m_key, 0.0) + pnl_val
    monthly_pnl = [{"month": m, "pnl": round(v, 2)} for m, v in sorted(monthly_map.items())]
    summary = _build_summary(config, trades, equity, max_drawdown, max_drawdown_pct, len(daily_pnl_map))
    return {
        "summary": summary,
        "equity_curve": equity_curve,
        "monthly_pnl": monthly_pnl,
        "trades": trades,
    }
