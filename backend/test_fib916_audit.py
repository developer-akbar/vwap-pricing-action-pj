"""Failing-first audit test suite for FIB_916 (916 Fibonacci 1m strategy)."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import database
import expired_options_service as eos

IST = ZoneInfo("Asia/Kolkata")


def _make_1m_session(
    trade_date: str,
    bar_915: tuple[float, float, float, float],
    overrides: dict[str, tuple[float, float, float, float]] | None = None,
    default_bar: tuple[float, float, float, float] | None = None,
    total_bars: int = 375,
) -> list[dict]:
    """Build a synthetic 1m option session starting at 09:15 IST."""
    dt0 = datetime.strptime(f"{trade_date} 09:15", "%Y-%m-%d %H:%M").replace(tzinfo=IST)
    overrides = overrides or {}
    if default_bar is None:
        default_bar = (bar_915[3], bar_915[3] + 0.2, bar_915[3] - 0.2, bar_915[3])
    out = []
    for i in range(total_bars):
        dt = dt0 + timedelta(minutes=i)
        hhmm = dt.strftime("%H:%M")
        if i == 0:
            o, h, l, c = bar_915
        elif hhmm in overrides:
            o, h, l, c = overrides[hhmm]
        else:
            o, h, l, c = default_bar
        out.append(
            {
                "time": int(dt.timestamp()),
                "open": float(o),
                "high": float(h),
                "low": float(l),
                "close": float(c),
                "volume": 1000.0,
            }
        )
    return out


class TestFib916Audit(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_db_path = database.DB_PATH
        database.DB_PATH = os.path.join(self._tmpdir.name, "test_fib916.db")
        database.init_db()
        eos._CONTRACTS_CACHE.clear()

    def tearDown(self) -> None:
        database.DB_PATH = self._orig_db_path
        self._tmpdir.cleanup()

    def test_01_range_boundaries_30_60_and_1168_small_range(self) -> None:
        # Range = 29.95 (< 30) -> SL = L1, TP = L1 + 1.618 * 29.95
        b_lt30 = {"high": 129.95, "low": 100.0}
        lvl_lt30 = eos._compute_fib_916_levels(b_lt30, fib_ext=1.618)
        self.assertEqual(lvl_lt30["entry"], 130.50)
        self.assertEqual(lvl_lt30["sl"], 100.00)
        self.assertEqual(lvl_lt30["target"], 148.45)  # 100 + 1.618*29.95 = 148.4591 -> tick 148.45

        # Range == 30.0 -> SL = Entry - 30.0, TP = L1 + 1.618 * 30.0
        b_eq30 = {"high": 130.0, "low": 100.0}
        lvl_eq30 = eos._compute_fib_916_levels(b_eq30, fib_ext=1.618)
        self.assertEqual(lvl_eq30["entry"], 130.55)
        self.assertEqual(lvl_eq30["sl"], 100.55)
        self.assertEqual(lvl_eq30["target"], 148.55)

        # Range == 60.0 -> SL = Entry - 30.0, TP = L1 + 1.618 * 60.0
        b_eq60 = {"high": 160.0, "low": 100.0}
        lvl_eq60 = eos._compute_fib_916_levels(b_eq60, fib_ext=1.618)
        self.assertEqual(lvl_eq60["entry"], 160.55)
        self.assertEqual(lvl_eq60["sl"], 130.55)
        self.assertEqual(lvl_eq60["target"], 197.10)  # 100 + 97.08 = 197.08 -> tick 197.10

        # Range > 60.0 (60.05) -> SL = Entry - 30.0, TP = Entry + 45.0
        b_gt60 = {"high": 160.05, "low": 100.0}
        lvl_gt60 = eos._compute_fib_916_levels(b_gt60, fib_ext=1.618)
        self.assertEqual(lvl_gt60["entry"], 160.60)
        self.assertEqual(lvl_gt60["sl"], 130.60)
        self.assertEqual(lvl_gt60["target"], 205.60)

        # Small range with fib_ext = 1.168
        b_small = {"high": 120.0, "low": 100.0}
        lvl_1168 = eos._compute_fib_916_levels(b_small, fib_ext=1.168)
        self.assertEqual(lvl_1168["entry"], 120.55)
        self.assertEqual(lvl_1168["sl"], 100.00)
        self.assertEqual(lvl_1168["target"], 123.35)  # 100 + 23.36 = 123.36 -> tick 123.35

    def test_02_v3b_stop_migration_preserves_original_sl(self) -> None:
        ce_recs = _make_1m_session(
            "2026-01-05",
            bar_915=(100.0, 120.0, 100.0, 110.0),
            overrides={
                "09:16": (118.0, 121.0, 117.0, 120.8),  # entry at 120.55, risk = 20.55, TP = 147.25
                "09:20": (121.0, 142.0, 120.0, 141.5),  # reaches +1.0R (141.10) -> BE migrates to 121.55
                "09:25": (122.0, 123.0, 121.0, 121.2),  # hits trailing BE SL 121.55
            },
            default_bar=(122.0, 123.0, 121.6, 122.0),
        )
        pe_recs = _make_1m_session(
            "2026-01-05",
            bar_915=(100.0, 120.0, 100.0, 110.0),
            default_bar=(105.0, 106.0, 104.0, 105.0),
        )
        trades, _, status = eos._simulate_fib_916_day(
            trade_date="2026-01-05",
            expiry_date="2026-01-06",
            strike_ce=26350,
            strike_pe=26350,
            ce_sym="CE_SYM",
            pe_sym="PE_SYM",
            ce_records=ce_recs,
            pe_records=pe_recs,
            lot_size=65,
            side_mode="BOTH",
            cap_sl_25_v3b=True,
        )
        self.assertEqual(status["status"], "TRADED")
        self.assertEqual(len(trades), 1)
        t = trades[0]
        self.assertEqual(t["original_sl"], 100.00)
        self.assertEqual(t["sl_price"], 121.55)
        self.assertEqual(t["exit_reason"], "BE HIT")
        self.assertEqual(t["exit_price"], 121.55)

    def test_03_cutoff_1130_and_simultaneous_touch_ambiguous(self) -> None:
        # 1) Cutoff: trigger at 11:31 must NOT enter
        ce_late = _make_1m_session(
            "2026-01-05",
            bar_915=(100.0, 110.0, 100.0, 105.0),
            overrides={"11:31": (109.0, 112.0, 108.0, 111.5)},
            default_bar=(104.0, 105.0, 103.0, 104.0),
        )
        pe_none = _make_1m_session(
            "2026-01-05",
            bar_915=(100.0, 110.0, 100.0, 105.0),
            default_bar=(104.0, 105.0, 103.0, 104.0),
        )
        trades, _, status = eos._simulate_fib_916_day(
            trade_date="2026-01-05",
            expiry_date="2026-01-06",
            strike_ce=26350,
            strike_pe=26350,
            ce_sym="CE_SYM",
            pe_sym="PE_SYM",
            ce_records=ce_late,
            pe_records=pe_none,
            lot_size=65,
            side_mode="BOTH",
        )
        self.assertEqual(len(trades), 0)
        self.assertEqual(status["status"], "NO_SIGNAL")

        # 2) Simultaneous touch at 09:16 must be skipped as ambiguous by default
        ce_sim = _make_1m_session(
            "2026-01-05",
            bar_915=(100.0, 110.0, 100.0, 105.0),
            overrides={"09:16": (109.0, 112.0, 108.0, 111.5)},
            default_bar=(104.0, 105.0, 103.0, 104.0),
        )
        pe_sim = _make_1m_session(
            "2026-01-05",
            bar_915=(100.0, 110.0, 100.0, 105.0),
            overrides={"09:16": (109.0, 113.0, 108.0, 112.5)},
            default_bar=(104.0, 105.0, 103.0, 104.0),
        )
        trades2, _, status2 = eos._simulate_fib_916_day(
            trade_date="2026-01-05",
            expiry_date="2026-01-06",
            strike_ce=26350,
            strike_pe=26350,
            ce_sym="CE_SYM",
            pe_sym="PE_SYM",
            ce_records=ce_sim,
            pe_records=pe_sim,
            lot_size=65,
            side_mode="BOTH",
        )
        self.assertEqual(len(trades2), 0)
        self.assertEqual(status2["status"], "AMBIGUOUS_SIMULTANEOUS_TOUCH")

    def test_04_both_independent_of_spot_bias_and_missing_leg_is_incomplete(self) -> None:
        # Even if d_obj has spot_bias="CALL", BOTH mode must require both CE and PE.
        # If PE leg is missing/empty, it must yield INCOMPLETE and NOT trade CE alone.
        ce_recs = _make_1m_session(
            "2026-01-05",
            bar_915=(100.0, 110.0, 100.0, 105.0),
            overrides={"09:16": (109.0, 112.0, 108.0, 111.5)},
        )
        trades, _, status = eos._simulate_fib_916_day(
            trade_date="2026-01-05",
            expiry_date="2026-01-06",
            strike_ce=26350,
            strike_pe=26350,
            ce_sym="CE_SYM",
            pe_sym="PE_SYM",
            ce_records=ce_recs,
            pe_records=[],
            lot_size=65,
            side_mode="BOTH",
            spot_bias="CALL",
        )
        self.assertEqual(len(trades), 0)
        self.assertEqual(status["status"], "INCOMPLETE")

    def test_05_truncated_session_and_missing_0915_yield_incomplete(self) -> None:
        # Truncated session ending at 12:00 while trade is open must yield INCOMPLETE, never fabricated EOD
        ce_trunc = _make_1m_session(
            "2026-01-05",
            bar_915=(100.0, 110.0, 100.0, 105.0),
            overrides={"09:16": (109.0, 111.0, 108.0, 110.8)},
            default_bar=(108.0, 109.0, 107.0, 108.5),
            total_bars=166,  # ends at 12:00
        )
        pe_trunc = _make_1m_session(
            "2026-01-05",
            bar_915=(100.0, 110.0, 100.0, 105.0),
            default_bar=(104.0, 105.0, 103.0, 104.0),
            total_bars=166,
        )
        trades, _, status = eos._simulate_fib_916_day(
            trade_date="2026-01-05",
            expiry_date="2026-01-06",
            strike_ce=26350,
            strike_pe=26350,
            ce_sym="CE_SYM",
            pe_sym="PE_SYM",
            ce_records=ce_trunc,
            pe_records=pe_trunc,
            lot_size=65,
            side_mode="BOTH",
        )
        self.assertEqual(len(trades), 0)
        self.assertEqual(status["status"], "INCOMPLETE")

        # Missing 09:15 bar -> INCOMPLETE
        ce_no915 = ce_trunc[1:]
        trades2, _, status2 = eos._simulate_fib_916_day(
            trade_date="2026-01-05",
            expiry_date="2026-01-06",
            strike_ce=26350,
            strike_pe=26350,
            ce_sym="CE_SYM",
            pe_sym="PE_SYM",
            ce_records=ce_no915,
            pe_records=pe_trunc,
            lot_size=65,
            side_mode="BOTH",
        )
        self.assertEqual(len(trades2), 0)
        self.assertEqual(status2["status"], "INCOMPLETE")

    def test_06_cache_isolation_by_key_no_collisions(self) -> None:
        recs_a = _make_1m_session("2026-01-05", (100, 110, 100, 105))
        recs_b = _make_1m_session("2026-01-05", (200, 210, 200, 205))
        database.save_cached_fib916_candles("NSE:NIFTY50-INDEX", "2026-01-06", 26350, "PE", "1", "2026-01-05", recs_a)
        database.save_cached_fib916_candles("NSE:NIFTY50-INDEX", "2026-01-13", 26350, "PE", "1", "2026-01-05", recs_b)
        got_a = database.get_cached_fib916_candles("NSE:NIFTY50-INDEX", "2026-01-06", 26350, "PE", "1", "2026-01-05")
        got_b = database.get_cached_fib916_candles("NSE:NIFTY50-INDEX", "2026-01-13", 26350, "PE", "1", "2026-01-05")
        self.assertEqual(got_a[0]["open"], 100.0)
        self.assertEqual(got_b[0]["open"], 200.0)

    def test_07_guided_mode_invariant_to_future_candles_and_no_retroactive_flip(self) -> None:
        # Futures breaks UP at 09:20 (closed at 09:25) -> CALL, then flips DOWN at 09:35.
        # Option CE breaks at 09:26 (while guided bias is CALL) and must still enter!
        dt0 = datetime(2026, 1, 5, 9, 15, tzinfo=IST)
        fut_bars = [
            {"ts": int((dt0 + timedelta(minutes=0)).timestamp()), "open": 26350, "high": 26360, "low": 26340, "close": 26350, "volume": 1000},
            {"ts": int((dt0 + timedelta(minutes=5)).timestamp()), "open": 26350, "high": 26385, "low": 26348, "close": 26380, "volume": 2000},
            {"ts": int((dt0 + timedelta(minutes=10)).timestamp()), "open": 26380, "high": 26385, "low": 26370, "close": 26382, "volume": 1500},
            {"ts": int((dt0 + timedelta(minutes=15)).timestamp()), "open": 26382, "high": 26385, "low": 26320, "close": 26325, "volume": 3000},
            {"ts": int((dt0 + timedelta(minutes=20)).timestamp()), "open": 26325, "high": 26330, "low": 26300, "close": 26305, "volume": 3000},
        ]
        ce_recs = _make_1m_session(
            "2026-01-05",
            bar_915=(100.0, 110.0, 100.0, 105.0),
            overrides={
                "09:26": (109.0, 112.0, 108.0, 111.5),
                "09:30": (111.5, 117.0, 111.0, 116.5),
            },
            default_bar=(104.0, 105.0, 103.0, 104.0),
        )
        pe_recs = _make_1m_session(
            "2026-01-05",
            bar_915=(100.0, 110.0, 100.0, 105.0),
            default_bar=(104.0, 105.0, 103.0, 104.0),
        )
        trades, _, status = eos._simulate_fib_916_day(
            trade_date="2026-01-05",
            expiry_date="2026-01-06",
            strike_ce=26350,
            strike_pe=26350,
            ce_sym="CE_SYM",
            pe_sym="PE_SYM",
            ce_records=ce_recs,
            pe_records=pe_recs,
            lot_size=65,
            side_mode="V11_GUIDED",
            guided_fut_bars=fut_bars,
            guided_source="FUTURES:NSE:NIFTY26JANFUT",
        )
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0]["option_type"], "CE")
        self.assertEqual(trades[0]["entry_time"], "09:26")

    def test_08_realistic_gap_fills_reject_target_le_fill_and_costs(self) -> None:
        # Gap-up open above TP -> reject target <= fill
        ce_gap_tp = _make_1m_session(
            "2026-01-05",
            bar_915=(100.0, 110.0, 100.0, 105.0),  # entry trigger 110.55, TP 116.20
            overrides={"09:16": (118.0, 119.0, 117.0, 118.5)},
            default_bar=(104.0, 105.0, 103.0, 104.0),
        )
        pe_idle = _make_1m_session("2026-01-05", (100, 110, 100, 105), default_bar=(104, 105, 103, 104))
        trades, _, status = eos._simulate_fib_916_day(
            trade_date="2026-01-05",
            expiry_date="2026-01-06",
            strike_ce=26350,
            strike_pe=26350,
            ce_sym="CE_SYM",
            pe_sym="PE_SYM",
            ce_records=ce_gap_tp,
            pe_records=pe_idle,
            lot_size=65,
            side_mode="BOTH",
            sim_mode="REALISTIC",
        )
        self.assertEqual(len(trades), 0)
        self.assertEqual(status["status"], "TARGET_BELOW_FILL")

    def test_09_2026_01_05_nifty_26350_exact_spec_and_single_vs_wide_and_cached_vs_fresh(self) -> None:
        # 2026-01-05 NIFTY ATM 26350 expiry 2026-01-06, 375 1m bars/leg
        # PE 09:15 range such that H1 + 0.55 = 70.65 (H1 = 70.10), L1 = 48.50 (Range = 21.60 < 30),
        # Target = 48.50 + 1.618 * 21.60 = 48.50 + 34.9488 = 83.4488 -> tick 83.45!
        # Gross = (83.45 - 70.65) * 65 = 12.80 * 65 = 832.00!
        ce_recs = _make_1m_session(
            "2026-01-05",
            bar_915=(95.0, 105.0, 92.0, 98.0),
            default_bar=(96.0, 98.0, 94.0, 96.5),
            total_bars=375,
        )
        pe_recs = _make_1m_session(
            "2026-01-05",
            bar_915=(55.0, 70.10, 48.50, 65.0),
            overrides={
                "09:16": (66.0, 72.0, 65.5, 71.0),
                "09:23": (80.0, 84.0, 79.5, 83.6),
            },
            default_bar=(74.0, 76.0, 72.0, 74.5),
            total_bars=375,
        )
        trades, _, status = eos._simulate_fib_916_day(
            trade_date="2026-01-05",
            expiry_date="2026-01-06",
            strike_ce=26350,
            strike_pe=26350,
            ce_sym="NSE:NIFTY2610626350CE",
            pe_sym="NSE:NIFTY2610626350PE",
            ce_records=ce_recs,
            pe_records=pe_recs,
            lot_size=65,
            side_mode="BOTH",
            brokerage_per_order=20.0,
        )
        self.assertEqual(status["status"], "TRADED")
        self.assertEqual(len(trades), 1)
        t = trades[0]
        self.assertEqual(t["option_type"], "PE")
        self.assertEqual(t["entry_time"], "09:16")
        self.assertEqual(t["entry_price"], 70.65)
        self.assertEqual(t["sl_price"], 48.50)
        self.assertEqual(t["target_price"], 83.45)
        self.assertEqual(t["exit_time"], "09:23")
        self.assertEqual(t["exit_reason"], "TP HIT")
        self.assertEqual(t["gross_pnl"], 832.0)
        self.assertEqual(t["lot_size"], 65)
        self.assertLess(t["net_pnl"], t["gross_pnl"])

    def test_10_expiry_outside_range_and_never_substitute_todays_chain(self) -> None:
        mock_fyers = MagicMock()

        def _fake_history(req: dict) -> dict:
            sym = req["symbol"]
            if sym == "NSE:NIFTY50-INDEX":
                dt0 = datetime(2026, 1, 5, 9, 15, tzinfo=IST)
                return {
                    "s": "ok",
                    "candles": [[int((dt0 + timedelta(minutes=5 * i)).timestamp()), 26350, 26360, 26340, 26352, 0] for i in range(10)],
                }
            return {"s": "no_data"}

        def _fake_expiry_dates(req: dict) -> dict:
            # Only return 2026-01-06 when range_to >= 2026-01-06
            if req["range_to"] >= "2026-01-06":
                return {"s": "ok", "data": {"expiry_dates": {"options": ["2026-01-06"]}}}
            return {"s": "ok", "data": {"expiry_dates": {"options": []}}}

        mock_fyers.history.side_effect = _fake_history
        mock_fyers.expiry_dates.side_effect = _fake_expiry_dates

        with patch("expired_options_service.get_fyers_client_if_connected", return_value=mock_fyers):
            scan = eos.scan_trading_days_v3(
                underlying="NSE:NIFTY50-INDEX",
                range_from="2026-01-05",
                range_to="2026-01-05",
                resolution="1",
            )
        self.assertEqual(len(scan["days"]), 1)
        self.assertEqual(scan["days"][0]["expiry_date"], "2026-01-06")
        self.assertFalse(scan["days"][0]["is_active"])
        self.assertIsNone(scan["days"][0]["ce_symbol"])  # Never substituted today's option chain

    def test_11_single_day_vs_wider_range_cached_vs_fresh_and_quota(self) -> None:
        mock_fyers = MagicMock()
        ce_raw = [[r["time"], r["open"], r["high"], r["low"], r["close"], r["volume"]] for r in _make_1m_session(
            "2026-01-05", (95.0, 105.0, 92.0, 98.0), default_bar=(96.0, 98.0, 94.0, 96.5), total_bars=375
        )]
        pe_raw = [[r["time"], r["open"], r["high"], r["low"], r["close"], r["volume"]] for r in _make_1m_session(
            "2026-01-05",
            (55.0, 70.10, 48.50, 65.0),
            overrides={"09:16": (66.0, 72.0, 65.5, 71.0), "09:23": (80.0, 84.0, 79.5, 83.6)},
            default_bar=(74.0, 76.0, 72.0, 74.5),
            total_bars=375,
        )]

        mock_fyers.history_underlying_symbols.return_value = {
            "s": "ok",
            "data": {
                "contracts": {
                    "options": [
                        {"symbol": "NSE:NIFTY2610626350CE", "strike_price": 26350, "option_type": "CE"},
                        {"symbol": "NSE:NIFTY2610626350PE", "strike_price": 26350, "option_type": "PE"},
                    ]
                }
            },
        }
        fno_calls = {"n": 0}

        def _fake_fno(req: dict) -> dict:
            fno_calls["n"] += 1
            if req["symbol"].endswith("CE") and req["range_from"] == "2026-01-05":
                if fno_calls["n"] == 1:
                    return {"s": "error", "code": -429, "message": "rate limit"}
                return {"s": "ok", "candles": ce_raw}
            if req["symbol"].endswith("PE") and req["range_from"] == "2026-01-05":
                return {"s": "ok", "candles": pe_raw}
            return {"s": "no_data"}

        mock_fyers.fno_historical_data.side_effect = _fake_fno

        day_jan5 = {"date": "2026-01-05", "expiry_date": "2026-01-06", "ce_strike": 26350, "pe_strike": 26350, "atm_strike": 26350, "spot_bias": "CALL"}
        day_jan2 = {"date": "2026-01-02", "expiry_date": "2026-01-06", "ce_strike": 26350, "pe_strike": 26350, "atm_strike": 26350, "spot_bias": "PUT"}

        with patch("expired_options_service.get_fyers_client_if_connected", return_value=mock_fyers), patch("expired_options_service.time.sleep"):
            fresh_single = eos.run_expired_batch_backtest({
                "underlying": "NSE:NIFTY50-INDEX",
                "strategy_id": "FIB_916",
                "side_mode": "BOTH",
                "skip_neutral_days": False,
                "days": [day_jan5],
                "params": {"sim_mode": "REALISTIC"},
            })
            cached_single = eos.run_expired_batch_backtest({
                "underlying": "NSE:NIFTY50-INDEX",
                "strategy_id": "FIB_916",
                "side_mode": "BOTH",
                "skip_neutral_days": False,
                "days": [day_jan5],
                "params": {"sim_mode": "REALISTIC"},
            })
            wide_res = eos.run_expired_batch_backtest({
                "underlying": "NSE:NIFTY50-INDEX",
                "strategy_id": "FIB_916",
                "side_mode": "BOTH",
                "skip_neutral_days": False,
                "days": [day_jan2, day_jan5],
                "params": {"sim_mode": "REALISTIC"},
            })

        # Quota reconciliation: 1 contracts_api + 3 candles_api (1 retry + 2 ok) = 4
        self.assertEqual(fresh_single["quota_reconciliation"]["contracts_api_calls"], 1)
        self.assertEqual(fresh_single["quota_reconciliation"]["retry_calls"], 1)
        self.assertEqual(fresh_single["quota_reconciliation"]["candles_api_calls"], 3)
        self.assertEqual(fresh_single["quota_reconciliation"]["total_api_calls"], 4)

        # Cached vs fresh identical
        self.assertEqual(cached_single["quota_reconciliation"]["total_api_calls"], 0)
        self.assertEqual(fresh_single["trades"], cached_single["trades"])
        self.assertEqual(fresh_single["trades"][0]["gross_pnl"], 832.0)

        # Single-day vs wider-range identical on 2026-01-05
        jan5_wide = [t for t in wide_res["trades"] if t["date"] == "2026-01-05"]
        self.assertEqual(jan5_wide, fresh_single["trades"])
        self.assertGreaterEqual(wide_res["quota_reconciliation"]["no_data_calls"], 2)

    def test_12_historical_lot_size_and_gap_down_sl_fill(self) -> None:
        self.assertEqual(eos._get_historical_lot_size("NSE:NIFTY50-INDEX", "2025-12-15"), 75)
        self.assertEqual(eos._get_historical_lot_size("NSE:NIFTY50-INDEX", "2026-01-05"), 65)

        ce_gap_sl = _make_1m_session(
            "2026-01-05",
            bar_915=(100.0, 110.0, 100.0, 105.0),  # entry 110.55, SL 100.0
            overrides={
                "09:16": (109.0, 112.0, 108.0, 111.5),
                "09:17": (95.0, 96.0, 94.0, 94.5),  # gap down below SL 100 -> fill at 95.0
            },
            default_bar=(104.0, 105.0, 103.0, 104.0),
        )
        pe_idle = _make_1m_session("2026-01-05", (100, 110, 100, 105), default_bar=(104, 105, 103, 104))
        trades, _, status = eos._simulate_fib_916_day(
            trade_date="2026-01-05",
            expiry_date="2026-01-06",
            strike_ce=26350,
            strike_pe=26350,
            ce_sym="CE_SYM",
            pe_sym="PE_SYM",
            ce_records=ce_gap_sl,
            pe_records=pe_idle,
            lot_size=65,
            side_mode="BOTH",
            sim_mode="REALISTIC",
        )
        self.assertEqual(status["status"], "TRADED")
        self.assertEqual(trades[0]["exit_price"], 95.0)
        self.assertEqual(trades[0]["exit_reason"], "SL HIT")


if __name__ == "__main__":
    unittest.main()
