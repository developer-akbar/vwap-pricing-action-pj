from datetime import datetime, timedelta
from unittest import TestCase
from unittest.mock import patch, MagicMock

import expired_options_service as svc


class TodayTest(TestCase):
    def setUp(self):
        self.day = "2027-01-01"
        self.start = datetime(2027, 1, 1, 9, 15, tzinfo=svc.IST)
        self.client = MagicMock()
        def mock(name, value):
            obj = patch.object(svc, name, return_value=value)
            self.addCleanup(obj.stop)
            return obj.start()
        self.clock = mock("datetime", None)
        self.clock.strptime = datetime.strptime
        self.clock.fromtimestamp = datetime.fromtimestamp
        self.clock.now.return_value = self.start.replace(hour=15, minute=30)
        mock("get_fyers_client_if_connected", self.client)
        mock("get_expired_quota_status", {})
        mock("list_cached_expired_daily_keys", set())
        mock("list_cached_fib916_keys", set())
        mock("get_cached_expired_contracts", [])
        self.cache = mock("get_cached_scanned_days", {})
        mock("save_cached_scanned_days", None)
        mock("get_cached_fib916_entry", (None, None))
        self.save = mock("save_cached_fib916_candles", None)
        self.expired = mock("fetch_expiry_dates_v3", {"expiry_dates": []})
        self.chain = mock("_fetch_active_optionchain_map", ("2027-01-05", {(25200, "CE"): "NSE:NIFTY2710525200CE"}))
        self.index = "NSE:NIFTY50-INDEX"

    def scan(self):
        return svc.scan_trading_days_v3(self.index, self.day, self.day, resolution="1")

    def fetch(self):
        return svc._fetch_fib916_candles_strict(self.index, "2027-01-05", 25200, "CE", self.day)

    def bars(self, n):
        return {"s":"ok", "candles":[[int(self.start.timestamp())+60*i, 100, 110, 90, 105, 500] for i in range(n)]}

    def test_before_close(self):
        self.clock.now.return_value -= timedelta(seconds=1)
        with self.assertRaisesRegex(ValueError, "15:30"):
            self.scan()

    def test_today_uses_active_chain(self):
        self.client.history.side_effect = lambda req: {"s":"ok", "candles":[[int(self.start.timestamp())+300*i,25206.3,25220,25190,25210,100] for i in range(75)]} if req["symbol"] == self.index else {"s":"no_data"}
        day, = self.scan()["days"]
        self.assertEqual((day["date"],day["atm_strike"],day["expiry_date"]), (self.day,25200,"2027-01-05"))
        self.expired.assert_not_called()

    def test_missing_last_minute(self):
        self.client.history.return_value = self.bars(374)
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.fetch()
        self.save.assert_not_called()

    def test_cache_regular_minutes_only(self):
        self.client.history.return_value = self.bars(390)
        self.assertEqual(len(self.fetch()[0]), 375)
        self.save.assert_called_once()

    def test_expiry_mismatch(self):
        self.chain.return_value = ("2027-01-12", {})
        with self.assertRaisesRegex(ValueError, "expiry"):
            self.fetch()
        self.save.assert_not_called()

    def test_repeated_block(self):
        data = self.bars(390)
        data["candles"] *= 2
        self.client.history.return_value = data
        self.assertEqual(len(self.fetch()[0]), 375)

    def test_conflict(self):
        data = self.bars(375)
        data["candles"].append(data["candles"][0][:5] + [501])
        self.client.history.return_value = data
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            self.fetch()
        self.save.assert_not_called()

    def test_miss_bounds(self):
        bars = {1: dict(open=98, high=108), 2: dict(open=101, high=109), 3: dict(open=120, high=130)}
        self.assertEqual(svc._target_miss(bars, 1, 2, 100, 110, 90, "SL HIT"), (1, 2))
        bars[2]["open"] = 89
        self.assertEqual(svc._target_miss(bars, 1, 2, 100, 110, 90, "SL HIT"), (2, 2))
