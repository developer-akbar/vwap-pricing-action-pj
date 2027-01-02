"""Independent 916 Fibonacci - Class 7 Strategy Service (NIFTY 50, 1-minute, IST).

Completely independent from expired_options_service.py FIB_916 V2/V3b logic.
Matches Class7 reference execution semantics with zero hardcoded results.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import statistics
import threading
import time
from typing import Any
from zoneinfo import ZoneInfo

from database import get_cached_fib916_all_for_underlying, get_cached_fib916_entry
from expired_options_service import _fetch_fib916_candles_strict, _get_historical_lot_size, scan_trading_days_v3

IST = ZoneInfo("Asia/Kolkata")


def class7_tick(x: float) -> float:
    """Round to nearest 0.05 option tick matching Class 7 reference semantics."""
    return round(int(float(x) * 20.0 + 0.5000001) / 20.0, 2)


def _hhmm_to_idx(hhmm: str) -> int:
    parts = hhmm.strip().split(":")
    h, m = int(parts[0]), int(parts[1])
    return (h * 60 + m) - (9 * 60 + 15)


def _idx_to_hhmm(idx: int) -> str:
    h, m = divmod(555 + idx, 60)
    return f"{h:02d}:{m:02d}"


def _records_to_idx_map(recs: list[dict[str, Any]], trade_date: str) -> dict[int, dict[str, Any]]:
    dt0 = datetime.strptime(f"{trade_date} 09:15", "%Y-%m-%d %H:%M").replace(tzinfo=IST)
    t0 = int(dt0.timestamp())
    out: dict[int, dict[str, Any]] = {}
    for r in recs:
        ts = int(r["time"])
        diff = ts - t0
        if diff % 60 != 0:
            continue
        idx = diff // 60
        if 0 <= idx < 375 and idx not in out:
            out[idx] = {
                "time": ts,
                "open": float(r["open"]),
                "high": float(r["high"]),
                "low": float(r["low"]),
                "close": float(r["close"]),
                "volume": float(r.get("volume", 0.0)),
            }
    return out


def _select_strike_for_day(
    *,
    bulk_cache: dict[tuple[str, int, str, str], tuple[list[dict[str, Any]], str]],
    expiry_date: str,
    trade_date: str,
    atm_strike: int,
    side: str,
    selection_mode: str,
    premium_threshold: float,
    itm_offset: int = 150,
) -> tuple[int | None, str | None, dict[int, dict[str, Any]] | None, float | None, str]:
    """Select ATM, Fixed ITM offset, or ITM premium-based strike using ONLY completed 09:15 candle close."""
    mode_up = selection_mode.upper()
    if mode_up == "FIXED_ITM":
        target_strike = atm_strike - itm_offset if side == "CE" else atm_strike + itm_offset
        hit = bulk_cache.get((expiry_date, target_strike, side, trade_date))
        if not hit:
            return target_strike, None, None, None, "MISSING_FIXED_ITM_CACHE"
        idx_map = _records_to_idx_map(hit[0], trade_date)
        if 0 not in idx_map:
            return target_strike, hit[1], None, None, "MISSING_0915"
        return target_strike, hit[1], idx_map, round(idx_map[0]["close"], 2), "OK"

    atm_hit = bulk_cache.get((expiry_date, atm_strike, side, trade_date))
    if mode_up == "ATM":
        if not atm_hit:
            return atm_strike, None, None, None, "MISSING_ATM_CACHE"
        idx_map = _records_to_idx_map(atm_hit[0], trade_date)
        if 0 not in idx_map:
            return atm_strike, atm_hit[1], None, None, "MISSING_0915"
        return atm_strike, atm_hit[1], idx_map, round(idx_map[0]["close"], 2), "OK"

    # Premium-based mode: retain ATM if 09:15 close >= threshold, else search ITM in 50pt steps
    if atm_hit:
        atm_map = _records_to_idx_map(atm_hit[0], trade_date)
        if 0 in atm_map and atm_map[0]["close"] >= premium_threshold:
            return atm_strike, atm_hit[1], atm_map, round(atm_map[0]["close"], 2), "OK"

    step = -50 if side == "CE" else 50
    candidates: list[tuple[int, list[dict[str, Any]], str]] = []
    for (c_exp, c_strike, c_side, c_dt), (c_recs, c_sym) in bulk_cache.items():
        if c_exp == expiry_date and c_dt == trade_date and c_side == side:
            if (side == "CE" and c_strike < atm_strike) or (side == "PE" and c_strike > atm_strike):
                if abs(c_strike - atm_strike) % 50 == 0:
                    candidates.append((c_strike, c_recs, c_sym))

    # Sort closest to ATM first (CE descending, PE ascending)
    candidates.sort(key=lambda x: abs(x[0] - atm_strike))
    for c_strike, c_recs, c_sym in candidates:
        c_map = _records_to_idx_map(c_recs, trade_date)
        if 0 in c_map and c_map[0]["close"] >= premium_threshold:
            return c_strike, c_sym, c_map, round(c_map[0]["close"], 2), "OK"

    if not atm_hit:
        return None, None, None, None, "MISSING_CACHE"
    atm_map = _records_to_idx_map(atm_hit[0], trade_date)
    if 0 not in atm_map:
        return atm_strike, atm_hit[1], None, None, "MISSING_0915"
    return None, None, None, round(atm_map[0]["close"], 2), f"NO_CACHED_STRIKE_GE_{premium_threshold:g}"


def scan_class7_days(payload: dict[str, Any]) -> dict[str, Any]:
    """Scan NIFTY trading days and resolve ATM + Premium-selected strikes from local cache."""
    underlying = "NSE:NIFTY50-INDEX"
    range_from = str(payload.get("range_from", "2026-01-01"))
    range_to = str(payload.get("range_to", "2026-12-31"))
    selection_mode = str(payload.get("selection_mode", "PREMIUM")).upper()
    premium_threshold = float(payload.get("premium_threshold", 300.0))
    itm_offset = int(payload.get("itm_offset", 150))

    scan_res = scan_trading_days_v3(
        underlying=underlying,
        range_from=range_from,
        range_to=range_to,
        resolution="1",
        direction_mode="VWAP_MORNING_BO",
        strike_offset=0,
    )
    bulk_cache = get_cached_fib916_all_for_underlying(underlying, "1")

    days_out: list[dict[str, Any]] = []
    available_thresholds: dict[str, int] = {str(t): 0 for t in (200, 250, 300, 350, 400)}

    for d in scan_res.get("days", []):
        td = str(d["date"])
        exp = str(d["expiry_date"])
        atm = int(d["atm_strike"])

        ce_s, ce_sym, _, ce_prem, ce_status = _select_strike_for_day(
            bulk_cache=bulk_cache,
            expiry_date=exp,
            trade_date=td,
            atm_strike=atm,
            side="CE",
            selection_mode=selection_mode,
            premium_threshold=premium_threshold,
            itm_offset=itm_offset,
        )
        pe_s, pe_sym, _, pe_prem, pe_status = _select_strike_for_day(
            bulk_cache=bulk_cache,
            expiry_date=exp,
            trade_date=td,
            atm_strike=atm,
            side="PE",
            selection_mode=selection_mode,
            premium_threshold=premium_threshold,
            itm_offset=itm_offset,
        )

        # Check threshold coverage across 200..400
        for th in (200, 250, 300, 350, 400):
            c_ok = _select_strike_for_day(
                bulk_cache=bulk_cache, expiry_date=exp, trade_date=td, atm_strike=atm,
                side="CE", selection_mode="PREMIUM", premium_threshold=float(th)
            )[4] == "OK"
            p_ok = _select_strike_for_day(
                bulk_cache=bulk_cache, expiry_date=exp, trade_date=td, atm_strike=atm,
                side="PE", selection_mode="PREMIUM", premium_threshold=float(th)
            )[4] == "OK"
            if c_ok and p_ok:
                available_thresholds[str(th)] += 1

        days_out.append(
            {
                "date": td,
                "expiry_date": exp,
                "spot_open": d["spot_open"],
                "atm_strike": atm,
                "ce_strike": ce_s,
                "ce_symbol": ce_sym,
                "ce_premium_0915": ce_prem,
                "ce_cached": ce_status == "OK",
                "ce_status": ce_status,
                "pe_strike": pe_s,
                "pe_symbol": pe_sym,
                "pe_premium_0915": pe_prem,
                "pe_cached": pe_status == "OK",
                "pe_status": pe_status,
            }
        )

    return {
        "underlying": underlying,
        "selection_mode": selection_mode,
        "premium_threshold": premium_threshold,
        "itm_offset": itm_offset,
        "available_thresholds": available_thresholds,
        "days": days_out,
    }


def _simulate_class7_day(
    *,
    trade_date: str,
    expiry_date: str,
    ce_strike: int | None,
    pe_strike: int | None,
    ce_sym: str | None,
    pe_sym: str | None,
    ce_map: dict[int, dict[str, Any]] | None,
    pe_map: dict[int, dict[str, Any]] | None,
    lot_size: int,
    entry_buffer: float = 1.0,
    small_thresh: float = 20.0,
    large_thresh: float = 60.0,
    fib_sl_ratio: float = 0.55,
    target_mult: float = 1.618,
    wick_sl: bool = False,
    next_minute_fills: bool = False,
    cutoff_idx: int = 135,
    exit_idx: int = 345,
    brokerage_per_order: float = 20.0,
    taxes_pct: float = 0.1,
    slippage_pts: float = 0.0,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Simulate one NIFTY session with Class 7 reference rules."""
    if not ce_map or not pe_map or 0 not in ce_map or 0 not in pe_map:
        return None, {"date": trade_date, "expiry_date": expiry_date, "status": "MISSING_DATA", "reason": "MISSING_0915_OR_LEG"}

    legs = {"CE": ce_map, "PE": pe_map}
    triggers = {k: class7_tick(a[0]["high"] + entry_buffer) for k, a in legs.items()}

    entry_i: int | None = None
    winner_side: str | None = None
    for i in range(1, cutoff_idx + 1):
        if any(i not in a for a in legs.values()):
            return None, {"date": trade_date, "expiry_date": expiry_date, "status": "MISSING_DATA", "reason": f"GAP_AT_{_idx_to_hhmm(i)}"}
        hits = [k for k, a in legs.items() if a[i]["high"] >= triggers[k]]
        if len(hits) > 1:
            return None, {"date": trade_date, "expiry_date": expiry_date, "status": "TIE", "reason": f"SIMULTANEOUS_AT_{_idx_to_hhmm(i)}"}
        if hits:
            entry_i = i
            winner_side = hits[0]
            break

    if entry_i is None or winner_side is None:
        return None, {"date": trade_date, "expiry_date": expiry_date, "status": "NO_SIGNAL", "reason": "NO_BREAKOUT_BEFORE_CUTOFF"}

    a = legs[winner_side]
    ref_bar = a[0]
    h = ref_bar["high"]
    l = ref_bar["low"]
    r = round(h - l, 2)
    base = l if r <= large_thresh else (l + r / 2.0)
    width = r if r <= large_thresh else (r / 2.0)

    trig = triggers[winner_side]
    if r <= small_thresh:
        sl = class7_tick(l)
    else:
        sl = class7_tick(h - (1.0 - fib_sl_ratio) * width)

    t1 = class7_tick(h + 0.618 * width)
    t2 = class7_tick(h + 1.618 * width)
    t3 = class7_tick(h + 2.618 * width)
    tp = class7_tick(h + (target_mult - 1.0) * width)

    i = entry_i
    if next_minute_fills:
        i += 1
        if i not in a:
            return None, {"date": trade_date, "expiry_date": expiry_date, "status": "MISSING_DATA", "reason": "MISSING_NEXT_MINUTE_ENTRY"}
        fill = class7_tick(a[i]["open"])
    else:
        fill = max(trig, class7_tick(a[i]["open"]))
        if fill >= tp:
            return None, {"date": trade_date, "expiry_date": expiry_date, "status": "GAP_BEYOND_TARGET", "reason": f"OPEN_{fill}_GE_{tp}"}

    if wick_sl and a[i]["low"] <= sl and a[i]["high"] >= tp:
        return None, {"date": trade_date, "expiry_date": expiry_date, "status": "AMBIGUOUS", "reason": f"ENTRY_BAR_SL_AND_TP_{_idx_to_hhmm(i)}"}

    exit_j: int | None = None
    exit_px: float = fill
    exit_reason = "time"
    best_high = a[i]["high"]

    for j in range(i, exit_idx + 1):
        if j not in a:
            return None, {"date": trade_date, "expiry_date": expiry_date, "status": "MISSING_DATA", "reason": f"GAP_AT_{_idx_to_hhmm(j)}"}
        bar = a[j]
        o, hi, lo, c = bar["open"], bar["high"], bar["low"], bar["close"]
        if hi > best_high:
            best_high = hi

        if next_minute_fills:
            if j == exit_idx:
                exit_j = j
                exit_px = class7_tick(o)
                exit_reason = "time"
                break
            if hi >= tp or c <= sl:
                if (j + 1) not in a:
                    return None, {"date": trade_date, "expiry_date": expiry_date, "status": "MISSING_DATA", "reason": "MISSING_NEXT_MINUTE_EXIT"}
                exit_j = j + 1
                exit_px = class7_tick(a[exit_j]["open"])
                exit_reason = "next TP" if hi >= tp else "next SL"
                break
            continue

        if j > i and o >= tp:
            exit_j = j
            exit_px = class7_tick(o)
            exit_reason = "gap TP"
            break
        if wick_sl and j > i and o <= sl:
            exit_j = j
            exit_px = class7_tick(o)
            exit_reason = "gap SL"
            break
        if wick_sl and lo <= sl:
            exit_j = j
            exit_px = sl
            exit_reason = "wick SL"
            break
        if hi >= tp:
            exit_j = j
            exit_px = tp
            exit_reason = "TP"
            break
        if j == exit_idx:
            exit_j = j
            exit_px = class7_tick(c)
            exit_reason = "time"
            break
        if not wick_sl and c <= sl:
            if (j + 1) not in a:
                return None, {"date": trade_date, "expiry_date": expiry_date, "status": "MISSING_DATA", "reason": "MISSING_CLOSE_SL_NEXT_OPEN"}
            exit_j = j + 1
            exit_px = class7_tick(a[exit_j]["open"])
            exit_reason = "close SL"
            break

    if exit_j is None:
        return None, {"date": trade_date, "expiry_date": expiry_date, "status": "MISSING_DATA", "reason": "TRUNCATED_SESSION"}

    gross = round(round(exit_px - fill, 2) * lot_size, 2)
    costs = round((2.0 * brokerage_per_order) + ((fill + exit_px) * lot_size * (taxes_pct / 100.0)) + (slippage_pts * lot_size), 2)
    net = round(gross - costs, 2)
    target_missed = round(max(0.0, tp - best_high), 2) if net < 0 else None

    w_strike = ce_strike if winner_side == "CE" else pe_strike
    w_sym = ce_sym if winner_side == "CE" else pe_sym
    trade_obj = {
        "date": trade_date,
        "expiry_date": expiry_date,
        "strike": w_strike,
        "ce_strike": ce_strike,
        "pe_strike": pe_strike,
        "option_type": winner_side,
        "option_symbol": w_sym,
        "ce_symbol": ce_sym,
        "pe_symbol": pe_sym,
        "first_open": round(ref_bar["open"], 2),
        "first_high": round(h, 2),
        "first_low": round(l, 2),
        "first_close": round(ref_bar["close"], 2),
        "range": r,
        "fib_base": round(base, 2),
        "fib_width": round(width, 2),
        "trigger_price": trig,
        "entry_time": _idx_to_hhmm(i),
        "entry_ts": a[i]["time"],
        "entry_price": fill,
        "sl_price": sl,
        "t1_price": t1,
        "t2_price": t2,
        "t3_price": t3,
        "target_price": tp,
        "exit_time": _idx_to_hhmm(exit_j),
        "exit_ts": a[exit_j]["time"],
        "exit_price": exit_px,
        "exit_reason": exit_reason,
        "target_missed_pts": target_missed,
        "lot_size": lot_size,
        "investment": round(fill * lot_size, 2),
        "gross_pnl": gross,
        "costs_rs": costs,
        "net_pnl": net,
    }
    return trade_obj, {"date": trade_date, "expiry_date": expiry_date, "status": "TRADED", "reason": exit_reason}


def _summarize_trades(trades: list[dict[str, Any]]) -> dict[str, Any]:
    tot = len(trades)
    wins = [t for t in trades if t["net_pnl"] > 0]
    losses = [t for t in trades if t["net_pnl"] <= 0]
    gross_pnl = round(sum(t["gross_pnl"] for t in trades), 2)
    total_costs = round(sum(t["costs_rs"] for t in trades), 2)
    net_pnl = round(sum(t["net_pnl"] for t in trades), 2)
    win_sum = sum(t["net_pnl"] for t in wins)
    loss_sum = abs(sum(t["net_pnl"] for t in losses))
    pf = round(win_sum / loss_sum, 3) if loss_sum > 0 else (99.9 if win_sum > 0 else 0.0)
    avg_win = round(win_sum / len(wins), 2) if wins else 0.0
    avg_loss = round(-loss_sum / len(losses), 2) if losses else 0.0
    expectancy = round(net_pnl / tot, 2) if tot > 0 else 0.0

    investments = sorted(float(t.get("investment", round(float(t.get("entry_price", 0.0)) * int(t.get("lot_size", 0)), 2))) for t in trades)
    if investments:
        n_inv = len(investments)
        min_inv = round(investments[0], 2)
        max_inv = round(investments[-1], 2)
        avg_inv = round(sum(investments) / n_inv, 2)
        med_inv = round(statistics.median(investments), 2)
        k_p90 = (n_inv - 1) * 0.90
        f_p90 = int(k_p90)
        c_p90 = min(f_p90 + 1, n_inv - 1)
        p90_val = investments[f_p90] + (k_p90 - f_p90) * (investments[c_p90] - investments[f_p90])
        p90_inv = round(p90_val, 2)
        gt_15k = sum(1 for x in investments if x > 15000.0)
        gt_20k = sum(1 for x in investments if x > 20000.0)
    else:
        min_inv = max_inv = avg_inv = med_inv = p90_inv = 0.0
        gt_15k = gt_20k = 0

    v = pk = dd = 0.0
    consec_loss = max_consec_loss = 0
    for t in trades:
        p = t["net_pnl"]
        v += p
        pk = max(pk, v)
        dd = max(dd, pk - v)
        if p <= 0:
            consec_loss += 1
            max_consec_loss = max(max_consec_loss, consec_loss)
        else:
            consec_loss = 0

    return {
        "trades": tot,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round((len(wins) / tot) * 100.0, 2) if tot > 0 else 0.0,
        "gross_pnl": gross_pnl,
        "total_costs": total_costs,
        "net_pnl": net_pnl,
        "max_drawdown": round(dd, 2),
        "profit_factor": pf,
        "expectancy": expectancy,
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        "max_consecutive_losses": max_consec_loss,
        "min_investment": min_inv,
        "avg_investment": avg_inv,
        "median_investment": med_inv,
        "max_investment": max_inv,
        "p90_investment": p90_inv,
        "trades_gt_15000": gt_15k,
        "trades_gt_20000": gt_20k,
    }


def run_class7_backtest(payload: dict[str, Any]) -> dict[str, Any]:
    """Run Class 7 backtest across scanned days using cached SQLite candles (0 FYERS API calls)."""
    underlying = "NSE:NIFTY50-INDEX"
    days = payload.get("days") or []
    if not days:
        raise ValueError("Select at least one trading day to run Class 7 backtest.")

    selection_mode = str(payload.get("selection_mode", "PREMIUM")).upper()
    premium_threshold = float(payload.get("premium_threshold", 300.0))
    itm_offset = int(payload.get("itm_offset", 150))
    entry_buffer = float(payload.get("entry_buffer", 1.0))
    small_thresh = float(payload.get("small_thresh", 20.0))
    large_thresh = float(payload.get("large_thresh", 60.0))
    fib_sl_ratio = float(payload.get("fib_sl_ratio", 0.55))
    target_mult = float(payload.get("target_mult", 1.618))
    wick_sl = bool(payload.get("wick_sl", False))
    next_minute_fills = bool(payload.get("next_minute_fills", False))
    cutoff_idx = _hhmm_to_idx(str(payload.get("cutoff_time", "11:30")))
    exit_idx = _hhmm_to_idx(str(payload.get("exit_time", "15:00")))
    brokerage_per_order = float(payload.get("brokerage_per_order", 20.0))
    taxes_pct = float(payload.get("taxes_pct", 0.1))
    slippage_pts = float(payload.get("slippage_pts", 0.0))
    skip_expiry_days = bool(payload.get("skip_expiry_days", False))
    compare_all_targets = bool(payload.get("compare_all_targets", False))

    bulk_cache = get_cached_fib916_all_for_underlying(underlying, "1")

    def _run_for_target(t_mult: float) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, int]]:
        trades_acc: list[dict[str, Any]] = []
        statuses_acc: list[dict[str, Any]] = []
        skips_acc: dict[str, int] = {}
        for d in days:
            td = str(d["date"])
            exp = str(d["expiry_date"])
            if skip_expiry_days and td == exp:
                skips_acc["SKIPPED_EXPIRY"] = skips_acc.get("SKIPPED_EXPIRY", 0) + 1
                statuses_acc.append({"date": td, "expiry_date": exp, "status": "SKIPPED_EXPIRY", "reason": "EXPIRY_EXCLUDED"})
                continue

            atm = int(d["atm_strike"])
            ce_s, ce_sym, ce_map, _, ce_st = _select_strike_for_day(
                bulk_cache=bulk_cache, expiry_date=exp, trade_date=td, atm_strike=atm,
                side="CE", selection_mode=selection_mode, premium_threshold=premium_threshold, itm_offset=itm_offset
            )
            pe_s, pe_sym, pe_map, _, pe_st = _select_strike_for_day(
                bulk_cache=bulk_cache, expiry_date=exp, trade_date=td, atm_strike=atm,
                side="PE", selection_mode=selection_mode, premium_threshold=premium_threshold, itm_offset=itm_offset
            )
            if ce_st != "OK" or pe_st != "OK":
                rsn = f"CE:{ce_st}|PE:{pe_st}"
                skips_acc["MISSING_DATA"] = skips_acc.get("MISSING_DATA", 0) + 1
                statuses_acc.append({"date": td, "expiry_date": exp, "status": "MISSING_DATA", "reason": rsn})
                continue

            lot = _get_historical_lot_size(underlying, td)
            tr, st = _simulate_class7_day(
                trade_date=td,
                expiry_date=exp,
                ce_strike=ce_s,
                pe_strike=pe_s,
                ce_sym=ce_sym,
                pe_sym=pe_sym,
                ce_map=ce_map,
                pe_map=pe_map,
                lot_size=lot,
                entry_buffer=entry_buffer,
                small_thresh=small_thresh,
                large_thresh=large_thresh,
                fib_sl_ratio=fib_sl_ratio,
                target_mult=t_mult,
                wick_sl=wick_sl,
                next_minute_fills=next_minute_fills,
                cutoff_idx=cutoff_idx,
                exit_idx=exit_idx,
                brokerage_per_order=brokerage_per_order,
                taxes_pct=taxes_pct,
                slippage_pts=slippage_pts,
            )
            skips_acc[st["status"]] = skips_acc.get(st["status"], 0) + 1
            statuses_acc.append(st)
            if tr is not None:
                trades_acc.append(tr)
        return trades_acc, statuses_acc, skips_acc

    trades, day_statuses, skip_summary = _run_for_target(target_mult)
    summary = _summarize_trades(trades)

    monthly_map: dict[str, list[dict[str, Any]]] = {}
    for t in trades:
        m = t["date"][:7]
        monthly_map.setdefault(m, []).append(t)
    monthly = [{"month": m, **_summarize_trades(monthly_map[m])} for m in sorted(monthly_map.keys())]

    target_comparison: list[dict[str, Any]] = []
    if compare_all_targets:
        for label, mult in [("T1 (1.618)", 1.618), ("T2 (2.618)", 2.618), ("T3 (3.618)", 3.618)]:
            t_list, _, _ = _run_for_target(mult)
            target_comparison.append({"label": label, "target_mult": mult, **_summarize_trades(t_list)})

    return {
        "summary": summary,
        "monthly": monthly,
        "target_comparison": target_comparison,
        "skip_summary": skip_summary,
        "day_statuses": day_statuses,
        "trades": trades,
    }


def get_class7_chart_candles(payload: dict[str, Any]) -> dict[str, Any]:
    """Load raw 1m candles + Class 7 Fibonacci levels for a single trade on demand."""
    underlying = "NSE:NIFTY50-INDEX"
    trade_date = str(payload["date"])
    expiry_date = str(payload["expiry_date"])
    strike = int(round(float(payload["strike"])))
    opt_type = str(payload["option_type"]).upper()

    recs, sym = get_cached_fib916_entry(underlying, expiry_date, strike, opt_type, "1", trade_date)
    if not recs:
        raise ValueError(f"Cached 1m candles not found for {expiry_date} {strike}{opt_type} on {trade_date}.")
    idx_map = _records_to_idx_map(recs, trade_date)
    candles = [idx_map[k] for k in sorted(idx_map.keys())]
    return {
        "symbol": sym or "",
        "date": trade_date,
        "expiry_date": expiry_date,
        "strike": strike,
        "option_type": opt_type,
        "candles": candles,
    }


# ---------------------------------------------------------------------------
# Background Prepare-Data Job for Class 7 (ATM & Stepwise Premium Search)
# ---------------------------------------------------------------------------

_C7_PREP_LOCK = threading.Lock()
_C7_PREP_JOB: dict[str, Any] = {
    "job_id": None,
    "status": "IDLE",
    "selection_mode": "PREMIUM",
    "premium_threshold": 300.0,
    "itm_offset": 150,
    "total_dates": 0,
    "completed_dates": 0,
    "progress_pct": 0.0,
    "current_date": None,
    "api_calls": 0,
    "cache_hits": 0,
    "retries": 0,
    "failed_contracts": [],
    "started_at": 0.0,
    "elapsed_sec": 0.0,
    "eta_sec": None,
    "error": None,
    "days": [],
}


def get_class7_prepare_status() -> dict[str, Any]:
    with _C7_PREP_LOCK:
        st = {k: v for k, v in _C7_PREP_JOB.items() if k != "days"}
        st["failed_contracts"] = list(_C7_PREP_JOB["failed_contracts"])
        if st["status"] == "RUNNING" and st["started_at"] > 0:
            elapsed = max(0.0, time.time() - st["started_at"])
            st["elapsed_sec"] = round(elapsed, 1)
            done = st["completed_dates"]
            tot = st["total_dates"]
            st["progress_pct"] = round((done / tot) * 100.0, 1) if tot > 0 else 100.0
            st["eta_sec"] = round((elapsed / done) * (tot - done), 1) if done > 0 and tot > done else None
        return st


def _run_c7_prepare_worker(days: list[dict[str, Any]], selection_mode: str, premium_threshold: float, itm_offset: int = 150) -> None:
    underlying = "NSE:NIFTY50-INDEX"
    mode_up = selection_mode.upper()
    try:
        for d in days:
            td = str(d["date"])
            exp = str(d["expiry_date"])
            atm = int(d["atm_strike"])
            with _C7_PREP_LOCK:
                _C7_PREP_JOB["current_date"] = td

            for side in ("CE", "PE"):
                step = -50 if side == "CE" else 50
                if mode_up == "ATM":
                    strikes_to_try = [atm]
                elif mode_up == "FIXED_ITM":
                    strikes_to_try = [atm - itm_offset if side == "CE" else atm + itm_offset]
                else:
                    strikes_to_try = [atm + k * step for k in range(20)]
                for strike in strikes_to_try:
                    try:
                        recs, sym, fc, st_counts = _fetch_fib916_candles_strict(
                            underlying=underlying,
                            expiry_date=exp,
                            strike=strike,
                            opt_type=side,
                            trade_date=td,
                            max_uncached_remaining=None,
                        )
                        with _C7_PREP_LOCK:
                            _C7_PREP_JOB["api_calls"] += st_counts["contracts_api"] + st_counts["candles_api"]
                            _C7_PREP_JOB["retries"] += st_counts["retries"]
                            if fc:
                                _C7_PREP_JOB["cache_hits"] += 1
                        if not recs:
                            with _C7_PREP_LOCK:
                                _C7_PREP_JOB["failed_contracts"].append(
                                    {"date": td, "expiry_date": exp, "strike": strike, "side": side, "reason": "NO_DATA_OR_MISSING_SYMBOL", "symbol": sym}
                                )
                            break
                        if mode_up in ("ATM", "FIXED_ITM"):
                            break
                        idx_map = _records_to_idx_map(recs, td)
                        if 0 in idx_map and idx_map[0]["close"] >= premium_threshold:
                            break
                    except Exception as exc:
                        with _C7_PREP_LOCK:
                            _C7_PREP_JOB["failed_contracts"].append(
                                {"date": td, "expiry_date": exp, "strike": strike, "side": side, "reason": str(exc)}
                            )
                        break

            with _C7_PREP_LOCK:
                _C7_PREP_JOB["completed_dates"] += 1
                done = _C7_PREP_JOB["completed_dates"]
                tot = _C7_PREP_JOB["total_dates"]
                _C7_PREP_JOB["progress_pct"] = round((done / tot) * 100.0, 1) if tot > 0 else 100.0

        with _C7_PREP_LOCK:
            _C7_PREP_JOB["status"] = "COMPLETED"
            _C7_PREP_JOB["elapsed_sec"] = round(max(0.0, time.time() - _C7_PREP_JOB["started_at"]), 1)
            _C7_PREP_JOB["eta_sec"] = 0.0
    except Exception as exc:
        with _C7_PREP_LOCK:
            _C7_PREP_JOB["status"] = "FAILED"
            _C7_PREP_JOB["error"] = str(exc)


def start_class7_prepare_job(payload: dict[str, Any]) -> dict[str, Any]:
    days = payload.get("days") or []
    selection_mode = str(payload.get("selection_mode", "PREMIUM")).upper()
    premium_threshold = float(payload.get("premium_threshold", 300.0))
    itm_offset = int(payload.get("itm_offset", 150))
    if not days:
        raise ValueError("Scan trading days before preparing data.")
    with _C7_PREP_LOCK:
        if _C7_PREP_JOB["status"] == "RUNNING":
            raise ValueError("A Class 7 data preparation job is already running.")
        _C7_PREP_JOB.update(
            {
                "job_id": f"c7prep_{int(time.time())}",
                "status": "RUNNING",
                "selection_mode": selection_mode,
                "premium_threshold": premium_threshold,
                "itm_offset": itm_offset,
                "total_dates": len(days),
                "completed_dates": 0,
                "progress_pct": 0.0,
                "current_date": str(days[0]["date"]),
                "api_calls": 0,
                "cache_hits": 0,
                "retries": 0,
                "failed_contracts": [],
                "started_at": time.time(),
                "elapsed_sec": 0.0,
                "eta_sec": None,
                "error": None,
                "days": list(days),
            }
        )
    t = threading.Thread(target=_run_c7_prepare_worker, args=(list(days), selection_mode, premium_threshold, itm_offset), daemon=True)
    t.start()
    return get_class7_prepare_status()


def retry_class7_prepare_failed() -> dict[str, Any]:
    with _C7_PREP_LOCK:
        if _C7_PREP_JOB["status"] == "RUNNING":
            raise ValueError("Job is already running.")
        failed = list(_C7_PREP_JOB["failed_contracts"])
        if not failed:
            return get_class7_prepare_status()
        failed_dates = {f["date"] for f in failed}
        days_retry = [d for d in _C7_PREP_JOB["days"] if str(d["date"]) in failed_dates]
        if not days_retry:
            days_retry = [{"date": f["date"], "expiry_date": f["expiry_date"], "atm_strike": f["strike"]} for f in failed]
        sel_mode = str(_C7_PREP_JOB["selection_mode"])
        prem_th = float(_C7_PREP_JOB["premium_threshold"])
        itm_off = int(_C7_PREP_JOB.get("itm_offset", 150))
        _C7_PREP_JOB.update(
            {
                "job_id": f"c7retry_{int(time.time())}",
                "status": "RUNNING",
                "total_dates": len(days_retry),
                "completed_dates": 0,
                "progress_pct": 0.0,
                "current_date": str(days_retry[0]["date"]),
                "failed_contracts": [],
                "started_at": time.time(),
                "elapsed_sec": 0.0,
                "eta_sec": None,
                "error": None,
            }
        )
    t = threading.Thread(target=_run_c7_prepare_worker, args=(days_retry, sel_mode, prem_th, itm_off), daemon=True)
    t.start()
    return get_class7_prepare_status()
