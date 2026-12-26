"""Diagnostic Phase Engine & Trader Prajwal Trade-Comparison Module.

Preserves AG_CURRENT (strategy_engine.py) completely untouched as a reference version.
Audits and isolates:
1. Historical Futures rollover integrity (single contract per session, cont_flag=0 vs cont_flag=1).
2. Removal of bfill() look-ahead and explicit EMA warmup readiness.
3. Next-bar open fill execution (never assuming signal candle close fill).
4. Zero synthetic option prices: excludes missing option data with recorded reasons.
5. Separate Futures-point performance vs. Actual Option-premium P&L.
6. Manual Trader Prajwal trade-example comparison against generated signals.
"""

from __future__ import annotations

import time as time_mod
from collections import Counter
from datetime import date, datetime, timedelta
from typing import Any

import numpy as np
import pandas as pd

from database import get_cached_option_candles, get_fyers_config
from fyers_service import (
    _build_fyers_client,
    fetch_option_candles_for_signal,
    fetch_spot_5m_candles,
)
from instrument_master import (
    IST,
    build_monthly_futures_schedule,
    get_instrument_spec,
    resolve_active_futures_contract,
)
from strategy_engine import StrategyConfig, compute_indicators, run_backtest


def fetch_single_contract_futures_series(
    start_date: str,
    end_date: str,
    underlying_root: str = "NIFTY",
) -> tuple[pd.DataFrame, list[dict[str, Any]]]:
    """Fetch 5-minute Futures candles per individual monthly contract (cont_flag='0')
    so no VWAP session ever mixes different Futures contracts.
    """
    cfg = get_fyers_config()
    if not cfg.get("app_id") or not cfg.get("access_token"):
        return pd.DataFrame(), []

    client = _build_fyers_client(cfg["app_id"], cfg["access_token"])
    s_dt = datetime.strptime(start_date, "%Y-%m-%d").date()
    e_dt = datetime.strptime(end_date, "%Y-%m-%d").date()
    schedule = build_monthly_futures_schedule(s_dt, e_dt, underlying_root=underlying_root)

    frames: list[pd.DataFrame] = []
    audit_log: list[dict[str, Any]] = []

    for seg in schedule:
        sym = seg["symbol"]
        resp = client.history(
            data={
                "symbol": sym,
                "resolution": "5",
                "date_format": "1",
                "range_from": seg["start_date"],
                "range_to": seg["end_date"],
                "cont_flag": "0",
            }
        )
        candles = resp.get("candles", []) if isinstance(resp, dict) and resp.get("s") == "ok" else []
        audit_log.append(
            {
                "symbol": sym,
                "range_from": seg["start_date"],
                "range_to": seg["end_date"],
                "status": resp.get("s") if isinstance(resp, dict) else "error",
                "candles_count": len(candles),
            }
        )
        if candles:
            cdf = pd.DataFrame(candles, columns=["epoch", "open", "high", "low", "close", "volume"])
            cdf["timestamp"] = pd.to_datetime(cdf["epoch"], unit="s", utc=True).dt.tz_convert(IST)
            cdf["contract_symbol"] = sym
            frames.append(cdf[["timestamp", "open", "high", "low", "close", "volume", "contract_symbol"]])
        time_mod.sleep(1.3)

    if not frames:
        return pd.DataFrame(), audit_log

    out = (
        pd.concat(frames, ignore_index=True)
        .drop_duplicates("timestamp")
        .sort_values("timestamp")
        .reset_index(drop=True)
    )
    return out, audit_log


def compute_indicators_no_lookahead(df: pd.DataFrame) -> pd.DataFrame:
    """Compute AG_CURRENT indicators WITHOUT .bfill() look-ahead and with explicit EMA warmup flags."""
    ind = compute_indicators(df)
    if ind.empty:
        return ind

    # Recompute 15m EMAs strictly without .bfill()
    df_15m = (
        ind.set_index("timestamp")["close"]
        .resample("15min", label="right", closed="left")
        .last()
        .dropna()
    )
    ema_20_15m = df_15m.ewm(span=20, min_periods=20, adjust=False).mean()
    ema_50_15m = df_15m.ewm(span=50, min_periods=50, adjust=False).mean()

    ind["ema_20_15m_clean"] = ema_20_15m.reindex(ind["timestamp"], method="ffill").values
    ind["ema_50_15m_clean"] = ema_50_15m.reindex(ind["timestamp"], method="ffill").values
    ind["ema_200_clean"] = ind["close"].ewm(span=200, min_periods=200, adjust=False).mean()

    ind["ema_20_15m_ready"] = ind["ema_20_15m_clean"].notna()
    ind["ema_200_ready"] = np.arange(len(ind)) >= 500
    ind["bfill_contaminated"] = ~ind["ema_20_15m_ready"]
    return ind


def run_diagnostic_audit(
    start_date: str = "2026-12-01",
    end_date: str = "2026-12-23",
    underlying: str = "NSE:NIFTY26DECFUT",
) -> dict[str, Any]:
    """Run side-by-side diagnostic audit: AG_CURRENT vs AG_DIAGNOSTIC (corrected assumptions)."""
    spec = get_instrument_spec(underlying) or resolve_active_futures_contract("NIFTY")
    lot_size = spec.lot_size if spec else 65
    tick_size = spec.tick_size if spec else 0.1

    # 1. Fetch single-contract Futures (cont_flag=0) for exact active contract window
    fut_single, rollover_log = fetch_single_contract_futures_series(start_date, end_date, "NIFTY")
    spot_df = fetch_spot_5m_candles("NSE:NIFTY50-INDEX", start_date=start_date, end_date=end_date)

    if fut_single.empty:
        return {"error": "No single-contract Futures candles returned from Fyers.", "rollover_log": rollover_log}

    # Verify zero contract mixing within any VWAP session
    contracts_per_day = fut_single.groupby(fut_single["timestamp"].dt.strftime("%Y-%m-%d"))["contract_symbol"].nunique()
    mixed_days = int((contracts_per_day > 1).sum())

    # 2. Run AG_CURRENT unchanged as reference
    cfg = StrategyConfig(
        underlying=underlying,
        capital=100_000.0,
        max_trades_per_day=1,
        risk_per_trade_pct=1.0,
        risk_reward_ratio=1.5,
        lot_size=lot_size,
    )
    fyers_client = _build_fyers_client(get_fyers_config()["app_id"], get_fyers_config()["access_token"])
    opt_cache_mem: dict[tuple[str, str], tuple[str, pd.DataFrame, str]] = {}

    def _opt_fetcher(trade_date: str, atm_strike: int, side: str, fut_day_df):
        key = (trade_date, f"{atm_strike}{side}")
        if key in opt_cache_mem:
            return opt_cache_mem[key]
        sym, odf, src = fetch_option_candles_for_signal(
            trade_date=trade_date,
            atm_spot_strike=atm_strike,
            side=side,
            futures_day_df=fut_day_df,
            spot_symbol="NSE:NIFTY50-INDEX",
            fyers=fyers_client,
        )
        opt_cache_mem[key] = (sym, odf, src)
        return sym, odf, src

    ag_ref = run_backtest(fut_single, cfg, option_fetcher=_opt_fetcher, spot_df=spot_df)

    # 3. Run AG_DIAGNOSTIC: no bfill, next-bar open fill, zero synthetic option prices, separate Fut vs Opt PnL
    ind = compute_indicators_no_lookahead(fut_single)
    spot_lookup: dict[tuple[str, str], float] = {}
    if not spot_df.empty:
        for _, sr in spot_df.iterrows():
            ts = pd.to_datetime(sr["timestamp"])
            if ts.tzinfo is None:
                ts = ts.tz_localize(IST)
            else:
                ts = ts.tz_convert(IST)
            spot_lookup[(ts.strftime("%Y-%m-%d"), ts.strftime("%H:%M"))] = float(sr["close"])

    bfill_contaminated_signals = int(
        ((ind["signal_ce"] | ind["signal_pe"]) & ind["bfill_contaminated"]).sum()
    )

    diag_trades: list[dict[str, Any]] = []
    excluded_trades: list[dict[str, Any]] = []
    exclusion_reasons = Counter()

    for d_str, day_df in ind.groupby("date_str", sort=True):
        day_df = day_df.reset_index(drop=True)
        day_taken = False
        for i in range(len(day_df) - 1):  # need i+1 for next-bar open fill
            if day_taken:
                break
            row = day_df.iloc[i]
            if row["bfill_contaminated"]:
                continue
            sig_ce = bool(row["signal_ce"])
            sig_pe = bool(row["signal_pe"])
            if not sig_ce and not sig_pe:
                continue

            side = "CE" if sig_ce else "PE"
            next_bar = day_df.iloc[i + 1]
            sig_close = float(row["close"])
            fut_fill = float(next_bar["open"])
            fill_slippage_fut = round(fut_fill - sig_close, 2)
            t_fill = str(next_bar["time_str"])

            spot_px = spot_lookup.get((d_str, str(row["time_str"])), sig_close)
            atm_strike = int(round(spot_px / 50.0) * 50)

            opt_sym, opt_df, opt_src = _opt_fetcher(d_str, atm_strike, side, day_df)
            if opt_src == "SIMULATED_OPTION" or opt_df.empty:
                reason = "NO_FYERS_OPTION_DATA"
                exclusion_reasons[reason] += 1
                excluded_trades.append({
                    "date": d_str,
                    "signal_time": str(row["time_str"]),
                    "side": side,
                    "atm_strike": atm_strike,
                    "option_symbol": opt_sym,
                    "excluded_reason": reason,
                })
                continue

            opt_match = opt_df[opt_df["time_str"] == t_fill]
            if opt_match.empty:
                reason = "NO_OPTION_BAR_AT_NEXT_OPEN"
                exclusion_reasons[reason] += 1
                excluded_trades.append({
                    "date": d_str,
                    "signal_time": str(row["time_str"]),
                    "side": side,
                    "atm_strike": atm_strike,
                    "option_symbol": opt_sym,
                    "excluded_reason": reason,
                })
                continue

            # Track Futures-point PnL and Option-premium PnL separately from bar i+1 onward
            opt_idx = opt_match.index[0]
            opt_entry = float(opt_match.iloc[0]["open"])
            opt_sl = round(opt_entry - min(max(8.0, opt_entry * 0.15), (1000.0 / lot_size)), 2)
            opt_risk = max(1.0, opt_entry - opt_sl)
            opt_target = round(opt_entry + 1.5 * opt_risk, 2)

            fut_risk = max(10.0, abs(fut_fill - float(row["vwap"])))
            fut_sl = fut_fill - fut_risk if side == "CE" else fut_fill + fut_risk
            fut_target = fut_fill + 1.5 * fut_risk if side == "CE" else fut_fill - 1.5 * fut_risk

            opt_exit = float(opt_df.iloc[-1]["close"])
            opt_reason = "EOD 15:15"
            for j in range(opt_idx, len(opt_df)):
                orow = opt_df.iloc[j]
                if orow["time_str"] >= "15:15":
                    opt_exit = float(orow["close"])
                    opt_reason = "EOD 15:15"
                    break
                if float(orow["low"]) <= opt_sl:
                    opt_exit = opt_sl
                    opt_reason = "Option SL Hit"
                    break
                if float(orow["high"]) >= opt_target:
                    opt_exit = opt_target
                    opt_reason = "Option 1:1.5 Target Hit"
                    break

            fut_exit = float(day_df.iloc[-1]["close"])
            for j in range(i + 1, len(day_df)):
                frow = day_df.iloc[j]
                if frow["time_str"] >= "15:15":
                    fut_exit = float(frow["close"])
                    break
                if (side == "CE" and float(frow["low"]) <= fut_sl) or (side == "PE" and float(frow["high"]) >= fut_sl):
                    fut_exit = fut_sl
                    break
                if (side == "CE" and float(frow["high"]) >= fut_target) or (side == "PE" and float(frow["low"]) <= fut_target):
                    fut_exit = fut_target
                    break

            fut_pts = round((fut_exit - fut_fill) if side == "CE" else (fut_fill - fut_exit), 2)
            opt_net_pnl = round((opt_exit - opt_entry) * lot_size - 65.0, 2)
            day_taken = True

            diag_trades.append({
                "date": d_str,
                "signal_time": str(row["time_str"]),
                "fill_time": t_fill,
                "side": side,
                "option_symbol": opt_sym,
                "option_source": opt_src,
                "fut_signal_close": sig_close,
                "fut_next_open_fill": fut_fill,
                "fut_fill_slippage": fill_slippage_fut,
                "fut_pts": fut_pts,
                "opt_entry_open": round(opt_entry, 2),
                "opt_exit": round(opt_exit, 2),
                "opt_reason": opt_reason,
                "opt_net_pnl": opt_net_pnl,
            })

    opt_wins = [t for t in diag_trades if t["opt_net_pnl"] > 0]
    opt_losses = [t for t in diag_trades if t["opt_net_pnl"] <= 0]
    fut_wins = [t for t in diag_trades if t["fut_pts"] > 0]

    return {
        "data_integrity": {
            "rollover_schedule": rollover_log,
            "mixed_contract_days": mixed_days,
            "instrument_master_lot_size": lot_size,
            "instrument_master_tick_size": tick_size,
            "bfill_contaminated_signals": bfill_contaminated_signals,
            "total_5m_futures_bars": len(fut_single),
            "total_5m_spot_bars": len(spot_df),
        },
        "ag_current_reference": ag_ref["summary"],
        "ag_diagnostic_corrected": {
            "included_option_trades": len(diag_trades),
            "excluded_trades_count": len(excluded_trades),
            "exclusion_reasons": dict(exclusion_reasons),
            "futures_performance": {
                "total_fut_pts": round(sum(t["fut_pts"] for t in diag_trades), 2),
                "fut_win_rate_pct": round(len(fut_wins) / max(1, len(diag_trades)) * 100, 2),
                "avg_fill_slippage_pts": round(
                    sum(t["fut_fill_slippage"] for t in diag_trades) / max(1, len(diag_trades)), 2
                ),
            },
            "actual_option_performance": {
                "wins": len(opt_wins),
                "losses": len(opt_losses),
                "win_rate_pct": round(len(opt_wins) / max(1, len(diag_trades)) * 100, 2),
                "net_pnl_inr": round(sum(t["opt_net_pnl"] for t in diag_trades), 2),
            },
            "trades": diag_trades,
            "excluded": excluded_trades,
        },
    }


def compare_prajwal_trades(
    examples: list[dict[str, Any]],
    signals_df: pd.DataFrame,
) -> list[dict[str, Any]]:
    """Compare manually supplied Trader Prajwal trade examples against generated signals.

    Each example dict may contain:
      date (YYYY-MM-DD), entry_time (HH:MM), side ('CE'|'PE'),
      option_strike (int, optional), option_entry (float, optional),
      option_sl (float, optional), option_exit (float, optional), notes (str, optional).
    """
    results: list[dict[str, Any]] = []
    if signals_df.empty:
        return [{"error": "signals_df is empty"} for _ in examples]

    for ex in examples:
        d_str = str(ex.get("date", ""))
        t_str = str(ex.get("entry_time", ""))
        side = str(ex.get("side", "")).upper()

        day_df = signals_df[signals_df["date_str"] == d_str]
        if day_df.empty:
            results.append({**ex, "match_status": "NO_MARKET_DATA", "diagnostics": "Date not in dataset"})
            continue

        bar = day_df[day_df["time_str"] == t_str]
        if bar.empty:
            results.append({**ex, "match_status": "NO_CANDLE_AT_TIME", "diagnostics": f"No bar at {t_str}"})
            continue

        r = bar.iloc[0]
        sig_col = "signal_ce" if side == "CE" else "signal_pe"
        triggered = bool(r[sig_col])

        rejection_reasons: list[str] = []
        if not triggered:
            if side == "CE" and str(r.get("premarket_bias")) == "BEARISH":
                rejection_reasons.append("premarket_bias=BEARISH")
            if side == "PE" and str(r.get("premarket_bias")) == "BULLISH":
                rejection_reasons.append("premarket_bias=BULLISH")
            if side == "CE" and float(r["close"]) <= float(r["vwap"]):
                rejection_reasons.append("close <= vwap")
            if side == "PE" and float(r["close"]) >= float(r["vwap"]):
                rejection_reasons.append("close >= vwap")
            body = abs(float(r["close"]) - float(r["open"]))
            rng = max(1e-6, float(r["high"]) - float(r["low"]))
            if body / rng < 0.55:
                rejection_reasons.append(f"body_pct={round(body / rng, 2)} < 0.55")
            if rng < 12.0:
                rejection_reasons.append(f"range={round(rng, 2)} < 12.0")

        results.append({
            "date": d_str,
            "entry_time": t_str,
            "prajwal_side": side,
            "bot_signal_triggered": triggered,
            "match_status": "MATCHED" if triggered else "REJECTED",
            "rejection_reasons": rejection_reasons,
            "bar_close": round(float(r["close"]), 2),
            "bar_vwap": round(float(r["vwap"]), 2),
            "premarket_bias": str(r.get("premarket_bias", "")),
            "prajwal_notes": ex.get("notes", ""),
        })

    return results
