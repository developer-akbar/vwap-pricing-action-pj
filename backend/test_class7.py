"""Unit tests for independent 916 Fibonacci - Class 7 engine."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import class7_service as c7

IST = ZoneInfo("Asia/Kolkata")


def _bars(trade_date: str, b0: tuple[float, float, float, float], ov: dict[int, tuple[float, float, float, float]] | None = None) -> dict[int, dict]:
    dt0 = datetime.strptime(f"{trade_date} 09:15", "%Y-%m-%d %H:%M").replace(tzinfo=IST)
    ov = ov or {}
    out = {}
    for i in range(375):
        o, h, l, c = b0 if i == 0 else ov.get(i, (b0[3], b0[3] + 0.1, b0[3] - 0.1, b0[3]))
        out[i] = {"time": int((dt0 + timedelta(minutes=i)).timestamp()), "open": o, "high": h, "low": l, "close": c, "volume": 100.0}
    return out


class TestClass7(unittest.TestCase):
    def test_fib_levels_and_close_sl_next_open(self) -> None:
        # 20 < R <= 60: H=140, L=100 -> R=40, Base=100, Width=40, SL=122.0, T1=164.70
        # Entry at 09:16 (i=1) trigger=141.0; bar 2 wicks below 122 (lo=120) but closes 125 (>122) -> ignored!
        # Bar 3 closes 121 (<=122) -> exits at bar 4 open (119.5)!
        ce = _bars("2026-01-05", (110, 140, 100, 130), {
            1: (139, 142, 138, 141.5),
            2: (140, 141, 120, 125),
            3: (125, 126, 120, 121),
            4: (119.5, 121, 118, 120),
        })
        pe = _bars("2026-01-05", (100, 120, 100, 110))
        tr, st = c7._simulate_class7_day(
            trade_date="2026-01-05", expiry_date="2026-01-06", ce_strike=26350, pe_strike=26350,
            ce_sym="CE", pe_sym="PE", ce_map=ce, pe_map=pe, lot_size=65,
        )
        self.assertEqual(st["status"], "TRADED")
        self.assertEqual(tr["fib_base"], 100.0)
        self.assertEqual(tr["fib_width"], 40.0)
        self.assertEqual(tr["sl_price"], 122.0)
        self.assertEqual(tr["t1_price"], 164.70)
        self.assertEqual(tr["exit_reason"], "close SL")
        self.assertEqual(tr["exit_time"], "09:19")
        self.assertEqual(tr["exit_price"], 119.5)

    def test_large_range_gt_60_and_small_range_le_20(self) -> None:
        # R > 60: H=180, L=100 -> R=80, Base=140, Width=40, SL=162.0, T1=204.70
        ce_lg = _bars("2026-01-05", (110, 180, 100, 150), {1: (180, 182, 179, 181), 2: (181, 206, 180, 205)})
        pe_idle = _bars("2026-01-05", (100, 120, 100, 110))
        tr, _ = c7._simulate_class7_day(
            trade_date="2026-01-05", expiry_date="2026-01-06", ce_strike=26350, pe_strike=26350,
            ce_sym="CE", pe_sym="PE", ce_map=ce_lg, pe_map=pe_idle, lot_size=65,
        )
        self.assertEqual((tr["fib_base"], tr["fib_width"], tr["sl_price"], tr["t1_price"]), (140.0, 40.0, 162.0, 204.70))

        # R <= 20: H=120, L=100 -> R=20, Base=100, Width=20, SL=100.0
        ce_sm = _bars("2026-01-05", (110, 120, 100, 115), {1: (120, 122, 119, 121), 2: (121, 133, 120, 132.5)})
        tr2, _ = c7._simulate_class7_day(
            trade_date="2026-01-05", expiry_date="2026-01-06", ce_strike=26350, pe_strike=26350,
            ce_sym="CE", pe_sym="PE", ce_map=ce_sm, pe_map=pe_idle, lot_size=65,
        )
        self.assertEqual((tr2["fib_base"], tr2["fib_width"], tr2["sl_price"], tr2["t1_price"]), (100.0, 20.0, 100.0, 132.35))

    def test_premium_strike_selection_uses_0915_close_only(self) -> None:
        dt0 = datetime(2026, 1, 5, 9, 15, tzinfo=IST)
        mk = lambda c0, c1: [
            {"time": int(dt0.timestamp()), "open": c0, "high": c0 + 5, "low": c0 - 5, "close": c0, "volume": 100},
            {"time": int((dt0 + timedelta(minutes=1)).timestamp()), "open": c1, "high": c1 + 5, "low": c1 - 5, "close": c1, "volume": 100},
        ]
        bulk = {
            ("2026-01-06", 26350, "CE", "2026-01-05"): (mk(250.0, 400.0), "ATM_CE"),  # 09:15 close < 300 even though 09:16 is 400!
            ("2026-01-06", 26300, "CE", "2026-01-05"): (mk(315.0, 320.0), "ITM1_CE"),
            ("2026-01-06", 26250, "CE", "2026-01-05"): (mk(365.0, 370.0), "ITM2_CE"),
        }
        s, sym, _, prem, st = c7._select_strike_for_day(
            bulk_cache=bulk, expiry_date="2026-01-06", trade_date="2026-01-05",
            atm_strike=26350, side="CE", selection_mode="PREMIUM", premium_threshold=300.0,
        )
        self.assertEqual((s, sym, prem, st), (26300, "ITM1_CE", 315.0, "OK"))

    def test_fixed_itm_strike_selection_exact_and_no_fallback(self) -> None:
        dt0 = datetime(2026, 1, 5, 9, 15, tzinfo=IST)
        mk = lambda c0: [{"time": int(dt0.timestamp()), "open": c0, "high": c0 + 5, "low": c0 - 5, "close": c0, "volume": 100}]
        bulk = {
            ("2026-01-06", 25200, "CE", "2026-01-05"): (mk(120.0), "ATM_CE"),
            ("2026-01-06", 25100, "CE", "2026-01-05"): (mk(190.0), "ITM100_CE"),
            ("2026-01-06", 25050, "CE", "2026-01-05"): (mk(230.0), "ITM150_CE"),
            ("2026-01-06", 25350, "PE", "2026-01-05"): (mk(240.0), "ITM150_PE"),
        }
        ce_s, ce_sym, _, ce_p, ce_st = c7._select_strike_for_day(
            bulk_cache=bulk, expiry_date="2026-01-06", trade_date="2026-01-05",
            atm_strike=25200, side="CE", selection_mode="FIXED_ITM", premium_threshold=300.0, itm_offset=150,
        )
        pe_s, pe_sym, _, pe_p, pe_st = c7._select_strike_for_day(
            bulk_cache=bulk, expiry_date="2026-01-06", trade_date="2026-01-05",
            atm_strike=25200, side="PE", selection_mode="FIXED_ITM", premium_threshold=300.0, itm_offset=150,
        )
        self.assertEqual((ce_s, ce_sym, ce_p, ce_st), (25050, "ITM150_CE", 230.0, "OK"))
        self.assertEqual((pe_s, pe_sym, pe_p, pe_st), (25350, "ITM150_PE", 240.0, "OK"))

        # Missing exact offset 200 must NOT fall back to 150 or 100
        miss_s, miss_sym, _, _, miss_st = c7._select_strike_for_day(
            bulk_cache=bulk, expiry_date="2026-01-06", trade_date="2026-01-05",
            atm_strike=25200, side="CE", selection_mode="FIXED_ITM", premium_threshold=300.0, itm_offset=200,
        )
        self.assertEqual((miss_s, miss_sym, miss_st), (25000, None, "MISSING_FIXED_ITM_CACHE"))

    def test_capital_analytics_summary(self) -> None:
        trades = [
            {"net_pnl": 500.0, "gross_pnl": 550.0, "costs_rs": 50.0, "investment": 10000.0},
            {"net_pnl": -200.0, "gross_pnl": -150.0, "costs_rs": 50.0, "investment": 15000.0},
            {"net_pnl": 800.0, "gross_pnl": 850.0, "costs_rs": 50.0, "investment": 18000.0},
            {"net_pnl": 1000.0, "gross_pnl": 1060.0, "costs_rs": 60.0, "investment": 22000.0},
        ]
        s = c7._summarize_trades(trades)
        self.assertEqual(s["min_investment"], 10000.0)
        self.assertEqual(s["avg_investment"], 16250.0)
        self.assertEqual(s["median_investment"], 16500.0)
        self.assertEqual(s["max_investment"], 22000.0)
        self.assertEqual(s["p90_investment"], 20800.0)
        self.assertEqual(s["trades_gt_15000"], 2)
        self.assertEqual(s["trades_gt_20000"], 1)


if __name__ == "__main__":
    unittest.main()
