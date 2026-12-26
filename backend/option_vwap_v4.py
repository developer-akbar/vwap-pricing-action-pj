"""Prajwal Option VWAP V11 Buyer V4 — Python Backtest Engine.

Mirrors `Prajwal_Option_VWAP_V11_Buyer_V4.pine` on historical 5m Spot + Option data:
- Spot V11 Swing Structure on 5m / 15m / 30m (zero lookahead).
- Morning Free (09:15-10:15 IST) + V11 HTF Alignment (10:15-14:45 IST).
- Pure Option Intraday VWAP Cut / Wick-Cut entry (no EMA bounce).
- Adaptive 6-25 pt Option SL, +1.0R Breakeven Lock (+1 pt), and configurable R:R Target.
"""

from __future__ import annotations

from datetime import time as dt_time
from typing import Any

import numpy as np
import pandas as pd


def _compute_v11_bias_series(ohlc: pd.DataFrame, swing_bars: int = 2, atr_mult: float = 1.25) -> pd.Series:
    """Replicate V11 swing-structure bias (+1 Bullish, -1 Bearish, 0 Neutral) on a DataFrame."""
    if ohlc.empty:
        return pd.Series(dtype="int64")

    h_s = ohlc["high"].astype(float)
    l_s = ohlc["low"].astype(float)
    c_s = ohlc["close"].astype(float)
    o_s = ohlc["open"].astype(float)

    prev_c = c_s.shift(1)
    tr = pd.concat(
        [
            h_s - l_s,
            (h_s - prev_c).abs(),
            (l_s - prev_c).abs(),
        ],
        axis=1,
    ).max(axis=1)
    atr14 = tr.ewm(alpha=1.0 / 14.0, adjust=False).mean()

    seek = 0
    extreme: float | None = None
    pos: int | None = None
    delta: float | None = None
    counter: float | None = None
    counter_bar: int | None = None
    counter_size: float | None = None
    last_h: float | None = None
    last_l: float | None = None
    old_h: float | None = None
    old_l: float | None = None
    armed_h = False
    armed_l = False
    bias = 0

    out = [0] * len(ohlc)
    for i in range(len(ohlc)):
        step_size = float(atr14.iloc[i - 1]) * atr_mult if i > 0 and not np.isnan(atr14.iloc[i - 1]) else 0.0
        hi = float(h_s.iloc[i])
        lo = float(l_s.iloc[i])
        cl = float(c_s.iloc[i])
        op = float(o_s.iloc[i])

        if step_size > 0:
            if seek == 0:
                seek = 1 if cl >= op else -1
            if extreme is None or (hi > extreme if seek == 1 else lo < extreme):
                pos = i
                extreme = hi if seek == 1 else lo
                delta = step_size
                counter = None
            elif counter is None or (lo < counter if seek == 1 else hi > counter):
                counter = lo if seek == 1 else hi
                counter_bar = i
                counter_size = step_size

            if pos is not None and delta is not None and (i - pos >= swing_bars) and ((extreme - cl) * seek >= delta):
                if seek == 1:
                    old_h = last_h
                    last_h = extreme
                    armed_h = True
                else:
                    old_l = last_l
                    last_l = extreme
                    armed_l = True
                seek = -seek
                extreme = counter
                pos = counter_bar
                delta = counter_size
                counter = None

            if bias == 0 and old_h is not None and old_l is not None and last_h is not None and last_l is not None:
                if last_h > old_h and last_l > old_l:
                    bias = 1
                elif last_h < old_h and last_l < old_l:
                    bias = -1

            if armed_h and last_h is not None and cl > last_h:
                bias = 1
                armed_h = False
            elif armed_l and last_l is not None and cl < last_l:
                bias = -1
                armed_l = False

        out[i] = 0 if (last_h is None or last_l is None) else bias

    return pd.Series(out, index=ohlc.index, dtype="int64")


def _build_spot_bias_lookup(spot_df: pd.DataFrame) -> dict[int, tuple[int, int, int, float, float]]:
    """Return {unix_ts: (spot5_bias, spot15_bias, spot30_bias, spot_open, spot_close)} with zero lookahead."""
    from strategy_engine import IST

    sdf = spot_df.copy()
    sdf["timestamp"] = pd.to_datetime(sdf["timestamp"])
    if sdf["timestamp"].dt.tz is None:
        sdf["timestamp"] = sdf["timestamp"].dt.tz_localize(IST)
    else:
        sdf["timestamp"] = sdf["timestamp"].dt.tz_convert(IST)
    sdf = sdf.sort_values("timestamp").drop_duplicates(subset=["timestamp"]).reset_index(drop=True)

    s5_bias = _compute_v11_bias_series(sdf)
    sdf["bias5_closed"] = s5_bias.shift(1).fillna(0).astype(int)

    sdf_idx = sdf.set_index("timestamp")
    agg = {"open": "first", "high": "max", "low": "min", "close": "last"}

    df15 = sdf_idx.resample("15min", offset="15min").agg(agg).dropna()
    df15["bias15_closed"] = _compute_v11_bias_series(df15).shift(1).fillna(0).astype(int)

    df30 = sdf_idx.resample("30min", offset="15min").agg(agg).dropna()
    df30["bias30_closed"] = _compute_v11_bias_series(df30).shift(1).fillna(0).astype(int)

    # Align closed 15m / 30m bias onto 5m bars via merge_asof (backward = only already-closed HTF bars)
    b15 = df15[["bias15_closed"]].reset_index()
    b30 = df30[["bias30_closed"]].reset_index()
    merged = pd.merge_asof(sdf, b15, on="timestamp", direction="backward")
    merged = pd.merge_asof(merged, b30, on="timestamp", direction="backward")
    merged["bias15_closed"] = merged["bias15_closed"].fillna(0).astype(int)
    merged["bias30_closed"] = merged["bias30_closed"].fillna(0).astype(int)

    lookup: dict[int, tuple[int, int, int, float, float]] = {}
    for _, r in merged.iterrows():
        ts = int(r["timestamp"].timestamp())
        lookup[ts] = (
            int(r["bias5_closed"]),
            int(r["bias15_closed"]),
            int(r["bias30_closed"]),
            float(r["open"]),
            float(r["close"]),
        )
    return lookup


def _enrich_option_v4_indicators(opt_df: pd.DataFrame) -> pd.DataFrame:
    """Compute Option VWAP, ATR(14), and RSI(14) on 5m Option candles."""
    from strategy_engine import compute_option_indicators

    odf = compute_option_indicators(opt_df)
    if odf.empty:
        return odf

    h = odf["high"].astype(float)
    l = odf["low"].astype(float)
    c = odf["close"].astype(float)
    prev_c = c.shift(1)

    tr = pd.concat([h - l, (h - prev_c).abs(), (l - prev_c).abs()], axis=1).max(axis=1)
    odf["opt_atr"] = tr.ewm(alpha=1.0 / 14.0, adjust=False).mean().fillna(0.0)

    delta = c.diff()
    gain = delta.clip(lower=0.0).ewm(alpha=1.0 / 14.0, adjust=False).mean()
    loss = (-delta.clip(upper=0.0)).ewm(alpha=1.0 / 14.0, adjust=False).mean()
    rs = gain / loss.replace(0.0, np.nan)
    odf["opt_rsi"] = (100.0 - (100.0 / (1.0 + rs))).fillna(50.0)
    return odf


def run_option_vwap_v4_backtest(
    df: pd.DataFrame,
    config: Any,
    option_fetcher: Any = None,
    spot_df: pd.DataFrame | None = None,
    progress_cb: Any = None,
) -> dict[str, Any]:
    """Backtest Prajwal Option VWAP V11 Buyer V4 (Pure VWAP Cut + Morning Free + BE Lock)."""
    from strategy_engine import (
        EOD_EXIT_TIME,
        IST,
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

    spot_src = spot_df if (spot_df is not None and not spot_df.empty) else ind
    spot_lookup = _build_spot_bias_lookup(spot_src)

    equity = config.capital
    peak_equity = equity
    max_drawdown = 0.0
    max_drawdown_pct = 0.0
    trades: list[dict[str, Any]] = []
    equity_curve: list[dict[str, Any]] = []
    daily_pnl_map: dict[str, float] = {}
    max_daily_loss_rupees = config.capital * (config.max_daily_loss_pct / 100.0)
    strike_step = 100 if "BANK" in config.underlying.upper() else 50

    grouped = list(ind.groupby("date_str", sort=True))
    total_days = len(grouped)

    for day_idx, (date_str, day_df) in enumerate(grouped):
        if progress_cb and (day_idx % 3 == 0 or day_idx == total_days - 1):
            progress_cb(day_idx + 1, total_days)

        day_df = day_df.reset_index(drop=True)
        day_pnl = 0.0
        day_trades_count = 0
        open_pos: dict[str, Any] | None = None
        day_opt_cache: dict[tuple[int, str], tuple[str, pd.DataFrame, str]] = {}

        def _get_day_option(atm_strike: int, side: str) -> tuple[str, pd.DataFrame, str]:
            key = (atm_strike, side)
            if key in day_opt_cache:
                return day_opt_cache[key]
            if option_fetcher is not None:
                opt_sym, odf, opt_src = option_fetcher(date_str, atm_strike, side, day_df)
            else:
                opt_sym = f"SIM:{date_str}_{atm_strike}{side}"
                odf = simulate_option_5m_candles(day_df, atm_strike, side)
                opt_src = "Simulated"
            odf_enriched = _enrich_option_v4_indicators(odf)
            day_opt_cache[key] = (opt_sym, odf_enriched, opt_src)
            return day_opt_cache[key]

        for i in range(len(day_df)):
            row = day_df.iloc[i]
            ts_dt = row["timestamp"]
            t_val = ts_dt.time()
            t_str = ts_dt.strftime("%H:%M")
            bar_ts = int(ts_dt.timestamp())
            fut_close = float(row["close"])

            # 1. Manage open position on actual Option 5m bar
            if open_pos is not None:
                opt_df = open_pos["opt_df"]
                opt_match = opt_df[opt_df["time_str"] == t_str]
                if not opt_match.empty:
                    orow = opt_match.iloc[0]
                    opt_hi = float(orow["high"])
                    opt_lo = float(orow["low"])
                    opt_cl = float(orow["close"])
                    open_pos["last_opt_close"] = opt_cl
                else:
                    opt_hi = open_pos["last_opt_close"]
                    opt_lo = open_pos["last_opt_close"]
                    opt_cl = open_pos["last_opt_close"]

                exit_reason: str | None = None
                opt_exit_price: float | None = None

                # Conservative: check SL/BE before TP on same candle
                if opt_lo <= open_pos["option_sl"]:
                    opt_exit_price = open_pos["option_sl"]
                    exit_reason = "Breakeven (+1 pt)" if open_pos["be_locked"] else "Option SL Hit"
                elif opt_hi >= open_pos["option_target"]:
                    opt_exit_price = open_pos["option_target"]
                    exit_reason = f"Option 1:{config.risk_reward_ratio:g} Target"
                elif t_val >= EOD_EXIT_TIME:
                    opt_exit_price = opt_cl
                    exit_reason = "EOD 15:15 Exit"
                elif not open_pos["be_locked"] and opt_hi >= open_pos["option_entry"] + open_pos["sl_points"]:
                    open_pos["be_locked"] = True
                    open_pos["option_sl"] = round(open_pos["option_entry"] + 1.0, 2)

                if exit_reason is not None and opt_exit_price is not None:
                    opt_pts = opt_exit_price - open_pos["option_entry"]
                    gross_pnl = opt_pts * config.lot_size
                    net_pnl = gross_pnl - config.round_trip_cost
                    day_pnl += net_pnl
                    equity += net_pnl
                    peak_equity = max(peak_equity, equity)
                    dd = peak_equity - equity
                    max_drawdown = max(max_drawdown, dd)
                    max_drawdown_pct = max(max_drawdown_pct, (dd / peak_equity) * 100.0 if peak_equity > 0 else 0.0)

                    trades.append(
                        {
                            "date": date_str,
                            "side": open_pos["side"],
                            "option_symbol": open_pos["option_symbol"],
                            "atm_strike": open_pos["atm_strike"],
                            "option_data_source": open_pos["option_data_source"],
                            "setup": open_pos["trigger_setup"],
                            "gap_pct": open_pos["gap_pct"],
                            "gap_type": open_pos["gap_type"],
                            "entry_time": open_pos["entry_time"],
                            "entry_ts": open_pos["entry_ts"],
                            "entry_spot": round(open_pos["entry_spot"], 2),
                            "sl_spot": round(open_pos["sl_spot"], 2),
                            "target_spot": round(open_pos["target_spot"], 2),
                            "option_entry": round(open_pos["option_entry"], 2),
                            "option_sl": round(open_pos["option_sl"], 2),
                            "option_target": round(open_pos["option_target"], 2),
                            "option_exit": round(opt_exit_price, 2),
                            "sl_method": "Option VWAP/Low SL",
                            "sl_points": open_pos["sl_points"],
                            "target_points": open_pos["target_points"],
                            "exit_time": t_str,
                            "exit_ts": bar_ts,
                            "exit_spot": round(fut_close, 2),
                            "exit_reason": exit_reason,
                            "option_points": round(opt_pts, 2),
                            "gross_pnl": round(gross_pnl, 2),
                            "charges": round(config.round_trip_cost, 2),
                            "net_pnl": round(net_pnl, 2),
                            "equity_after": round(equity, 2),
                        }
                    )
                    open_pos = None
                    continue

            # 2. Entry scan: 09:15 to 14:45 IST, flat, daily loss & max trades respected
            if (
                open_pos is not None
                or t_val < dt_time(9, 15)
                or t_val > dt_time(14, 45)
                or day_trades_count >= config.max_trades_per_day
                or day_pnl <= -max_daily_loss_rupees
            ):
                continue

            s5, s15, s30, spot_o, spot_c = spot_lookup.get(
                bar_ts, (0, 0, 0, float(row["open"]), fut_close)
            )
            htf_bias = 1 if (s15 + s30) > 0 else (-1 if (s15 + s30) < 0 else 0)
            early_bias = s15 if (s15 != 0 and s15 == s5) else 0
            spot_bias = htf_bias if htf_bias != 0 else early_bias
            micro_conflict = (s5 != 0) and (spot_bias != 0) and (s5 * spot_bias < 0)

            is_morning = t_val < dt_time(10, 15)
            candidate_sides: list[str] = []
            if is_morning:
                # Morning Free: prioritize side matching current Spot bar direction, then fallback
                if spot_c >= spot_o:
                    candidate_sides = ["CE"]
                else:
                    candidate_sides = ["PE"]
            else:
                if not micro_conflict and spot_bias == 1:
                    candidate_sides = ["CE"]
                elif not micro_conflict and spot_bias == -1:
                    candidate_sides = ["PE"]

            if not candidate_sides:
                continue

            atm_strike = int(round(spot_c / strike_step) * strike_step)

            for side in candidate_sides:
                opt_sym, odf, opt_src = _get_day_option(atm_strike, side)
                omatch = odf[odf["time_str"] == t_str]
                if omatch.empty:
                    continue
                orow = omatch.iloc[0]
                opt_o = float(orow["open"])
                opt_h = float(orow["high"])
                opt_l = float(orow["low"])
                opt_c = float(orow["close"])
                opt_vwap = float(orow["vwap"])
                opt_atr = float(orow["opt_atr"])
                opt_rsi = float(orow["opt_rsi"])

                if opt_c <= opt_o:
                    continue

                rng = max(opt_h - opt_l, 0.05)
                body = abs(opt_c - opt_o)
                vwap_cut = (opt_o <= opt_vwap) and (opt_c > opt_vwap)
                vwap_wick_cut = (opt_l < opt_vwap) and (opt_c > opt_vwap)
                if not (vwap_cut or vwap_wick_cut):
                    continue

                strong_close = (opt_h - opt_c) <= 0.35 * rng
                strong_bull = (body >= 0.35 * rng) or (strong_close and body >= 0.20 * rng)
                if not strong_bull:
                    continue

                if opt_atr > 0 and (opt_c - opt_vwap) > 2.8 * opt_atr:
                    continue
                if opt_rsi > 75.0:
                    continue

                # Trigger! Compute V4 Option SL (6-25 pts) & Target
                raw_sl = min(opt_l, opt_vwap) - 1.0
                raw_risk = opt_c - raw_sl
                capped_risk = min(max(raw_risk, 6.0), 25.0)

                opt_entry = round(opt_c, 2)
                opt_sl = round(max(1.0, opt_entry - capped_risk), 2)
                sl_pts = round(max(1.0, opt_entry - opt_sl), 2)
                opt_target = round(opt_entry + config.risk_reward_ratio * sl_pts, 2)
                tgt_pts = round(opt_target - opt_entry, 2)

                fut_risk = max(fut_close * 0.0012, float(row["high"]) - float(row["low"]))
                sl_spot = fut_close - fut_risk if side == "CE" else fut_close + fut_risk
                target_spot = (
                    fut_close + config.risk_reward_ratio * fut_risk
                    if side == "CE"
                    else fut_close - config.risk_reward_ratio * fut_risk
                )

                setup_tag = "V4: VWAP Cut" if vwap_cut else "V4: VWAP Wick Cut"
                if is_morning:
                    setup_tag += " (Morning)"

                day_trades_count += 1
                open_pos = {
                    "side": side,
                    "option_symbol": opt_sym,
                    "atm_strike": atm_strike,
                    "option_data_source": opt_src,
                    "opt_df": odf,
                    "last_opt_close": opt_entry,
                    "trigger_setup": setup_tag,
                    "gap_pct": float(row["gap_pct"]),
                    "gap_type": str(row["gap_type"]),
                    "entry_time": t_str,
                    "entry_ts": bar_ts,
                    "entry_spot": fut_close,
                    "sl_spot": sl_spot,
                    "target_spot": target_spot,
                    "option_entry": opt_entry,
                    "option_sl": opt_sl,
                    "option_target": opt_target,
                    "sl_points": sl_pts,
                    "target_points": tgt_pts,
                    "be_locked": False,
                }
                break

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
