"""Resumable Historical Expired Option Data Collector (Jan-Dec 2026).

Uses isolated single-contract monthly Futures (Jan-Nov 2026 via Expired F&O API,
Dec 2026 via cont_flag=0) to generate the historical signal list, then fetches
actual expired option candles ONLY for required signal dates and ATM strikes.
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import datetime
from typing import Any

import pandas as pd

from database import get_fyers_config
from diagnostic_engine import compute_indicators_no_lookahead, fetch_single_contract_futures_series
from expired_fno_client import ExpiredFnoClient, IST, _get_diag_conn
from fyers_service import _build_fyers_client, fetch_spot_5m_candles


def init_option_collector_tables() -> None:
    with _get_diag_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS expired_contracts_cache (
                expiry_date TEXT PRIMARY KEY,
                contracts_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS expired_option_candles_cache (
                option_symbol TEXT NOT NULL,
                trade_date TEXT NOT NULL,
                status TEXT NOT NULL,
                candles_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (option_symbol, trade_date)
            );
            """
        )


init_option_collector_tables()


def get_cached_contracts(client: ExpiredFnoClient, expiry_date: str) -> list[str]:
    with _get_diag_conn() as conn:
        row = conn.execute(
            "SELECT contracts_json FROM expired_contracts_cache WHERE expiry_date = ?",
            (expiry_date,),
        ).fetchone()
        if row:
            return json.loads(row["contracts_json"])

    res = client.get_expired_contracts("NSE:NIFTY50-INDEX", expiry_date)
    opts = [
        (x.get("symbol") if isinstance(x, dict) else str(x))
        for x in res.get("options", [])
    ]
    opts = [s for s in opts if s]
    if opts:
        with _get_diag_conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO expired_contracts_cache (expiry_date, contracts_json, created_at) VALUES (?, ?, ?)",
                (expiry_date, json.dumps(opts), datetime.now(IST).isoformat()),
            )
    return opts


def collect_all() -> dict[str, Any]:
    cfg = get_fyers_config()
    client = ExpiredFnoClient(cfg["app_id"], cfg["access_token"], min_interval_sec=1.3, max_retries=3)

    # 1. Ensure all Jan-Nov 2026 isolated monthly Futures are cached (including NOVFUT)
    fut_res = client.fetch_jan_nov_2026_futures()
    frames: list[pd.DataFrame] = []
    for mc in fut_res["monthly_contracts"]:
        if mc["status"] != "ok" or not mc["symbol"]:
            continue
        c_res = client.get_expired_candles(mc["symbol"], mc["range_from"], mc["range_to"], resolution="5", include_oi=True)
        candles = c_res.get("candles", [])
        if candles:
            cols = ["epoch", "open", "high", "low", "close", "volume"] + (["oi"] if len(candles[0]) >= 7 else [])
            cdf = pd.DataFrame([r[: len(cols)] for r in candles], columns=cols)
            cdf["timestamp"] = pd.to_datetime(cdf["epoch"], unit="s", utc=True).dt.tz_convert(IST)
            cdf["contract_symbol"] = mc["symbol"]
            frames.append(cdf[["timestamp", "open", "high", "low", "close", "volume", "contract_symbol"]])

    # Add Dec 2026 active contract (cont_flag=0)
    dec_fut, _ = fetch_single_contract_futures_series("2026-11-24", "2026-12-23", "NIFTY")
    if not dec_fut.empty:
        frames.append(dec_fut)

    all_fut = pd.concat(frames, ignore_index=True).drop_duplicates("timestamp").sort_values("timestamp").reset_index(drop=True)
    spot_df = fetch_spot_5m_candles("NSE:NIFTY50-INDEX", start_date="2026-01-01", end_date="2026-12-23")

    spot_map: dict[tuple[str, str], float] = {}
    for _, sr in spot_df.iterrows():
        ts = pd.to_datetime(sr["timestamp"])
        ts = ts.tz_localize(IST) if ts.tzinfo is None else ts.tz_convert(IST)
        spot_map[(ts.strftime("%Y-%m-%d"), ts.strftime("%H:%M"))] = float(sr["close"])

    # 2. Generate historical signal list on isolated Futures
    ind = compute_indicators_no_lookahead(all_fut)
    signals: list[dict[str, Any]] = []
    for d_str, day_df in ind.groupby("date_str", sort=True):
        day_df = day_df.reset_index(drop=True)
        for i in range(len(day_df) - 1):
            row = day_df.iloc[i]
            if row["bfill_contaminated"]:
                continue
            if bool(row["signal_ce"]) or bool(row["signal_pe"]):
                side = "CE" if bool(row["signal_ce"]) else "PE"
                t_str = str(row["time_str"])
                spot_px = spot_map.get((d_str, t_str), float(row["close"]))
                atm_strike = int(round(spot_px / 50.0) * 50)
                signals.append({
                    "date": d_str,
                    "time": t_str,
                    "side": side,
                    "spot_px": round(spot_px, 2),
                    "atm_strike": atm_strike,
                })
                break  # 1 signal/day per AG_CURRENT

    # 3. Fetch expired option candles ONLY for Jan-Nov 2026 signal dates (Dec 2026 already cached)
    opt_expiries = client.get_expiry_dates("NSE:NIFTY50-INDEX", "2026-01-01", "2026-11-30", instrument_type="options")

    status_counts = Counter()
    missing_no_data: list[dict[str, Any]] = []
    failed_errors: list[dict[str, Any]] = []
    fetched_ok = 0

    for sig in signals:
        d_str = sig["date"]
        if d_str >= "2026-12-01":
            status_counts["dec_active_already_cached"] += 1
            continue

        # Nearest valid expiry; on expiry day, roll to next available expiry
        valid_exps = [e for e in opt_expiries if e > d_str]
        if not valid_exps:
            valid_exps = [e for e in opt_expiries if e >= d_str]
        if not valid_exps:
            status_counts["no_expiry_found"] += 1
            failed_errors.append({**sig, "reason": "NO_EXPIRY_FOUND"})
            continue

        target_exp = valid_exps[0]
        contracts = get_cached_contracts(client, target_exp)
        tag = f"{sig['atm_strike']}{sig['side']}"
        matched = next((s for s in contracts if s.upper().endswith(tag)), None)
        if not matched:
            status_counts["contract_not_in_expiry"] += 1
            failed_errors.append({**sig, "expiry": target_exp, "reason": "CONTRACT_NOT_FOUND"})
            continue

        # Check resumable cache
        with _get_diag_conn() as conn:
            row = conn.execute(
                "SELECT status, candles_json FROM expired_option_candles_cache WHERE option_symbol = ? AND trade_date = ?",
                (matched, d_str),
            ).fetchone()
            if row:
                st = row["status"]
                status_counts[f"cached_{st}"] += 1
                if st == "ok":
                    fetched_ok += 1
                elif st == "no_data":
                    missing_no_data.append({**sig, "symbol": matched, "expiry": target_exp})
                else:
                    failed_errors.append({**sig, "symbol": matched, "expiry": target_exp, "reason": st})
                continue

        cand_res = client.get_expired_candles(
            matched, d_str, d_str, resolution="5", include_oi=True, include_greeks=True, use_cache=False
        )
        st = str(cand_res.get("s", "error"))
        candles = cand_res.get("candles", [])
        with _get_diag_conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO expired_option_candles_cache (option_symbol, trade_date, status, candles_json, created_at) VALUES (?, ?, ?, ?, ?)",
                (matched, d_str, st, json.dumps(candles), datetime.now(IST).isoformat()),
            )

        status_counts[f"live_{st}"] += 1
        if st == "ok" and candles:
            fetched_ok += 1
        elif st == "no_data" or (st == "ok" and not candles):
            missing_no_data.append({**sig, "symbol": matched, "expiry": target_exp})
        else:
            failed_errors.append({**sig, "symbol": matched, "expiry": target_exp, "reason": cand_res.get("message", st)})

    return {
        "futures_months": fut_res["monthly_contracts"],
        "total_futures_bars": len(all_fut),
        "total_signals_generated": len(signals),
        "jan_nov_signals": sum(1 for s in signals if s["date"] < "2026-12-01"),
        "dec_signals": sum(1 for s in signals if s["date"] >= "2026-12-01"),
        "jan_nov_fetched_ok": fetched_ok,
        "status_breakdown": dict(status_counts),
        "missing_no_data_count": len(missing_no_data),
        "missing_no_data": missing_no_data,
        "failed_errors_count": len(failed_errors),
        "failed_errors": failed_errors,
        "api_stats": dict(client.stats),
    }


if __name__ == "__main__":
    out = collect_all()
    print(json.dumps(out, indent=2))
