"""Unit tests for ExpiredFnoClient using mocked FYERS API responses."""

import unittest
from unittest.mock import MagicMock, patch

from expired_fno_client import ExpiredFnoClient


class TestExpiredFnoClient(unittest.TestCase):
    def setUp(self) -> None:
        self.client = ExpiredFnoClient(
            client_id="TEST_APP-100",
            access_token="TEST_TOKEN",
            min_interval_sec=0.0,
            max_retries=2,
        )

    @patch("expired_fno_client.requests.get")
    def test_get_expiry_dates_parses_official_dict_and_lists(self, mock_get: MagicMock) -> None:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "s": "ok",
            "data": {
                "expiry_dates": {
                    "futures": ["2026-01-27", "2026-02-24"],
                    "options": ["2026-01-06", "2026-01-13"],
                }
            },
        }
        mock_get.return_value = mock_resp

        fut_dates = self.client.get_expiry_dates(
            "NSE:NIFTY50-INDEX", "2026-01-01", "2026-02-28", instrument_type="futures"
        )
        opt_dates = self.client.get_expiry_dates(
            "NSE:NIFTY50-INDEX", "2026-01-01", "2026-02-28", instrument_type="options"
        )
        self.assertEqual(fut_dates, ["2026-01-27", "2026-02-24"])
        self.assertEqual(opt_dates, ["2026-01-06", "2026-01-13"])
        self.assertEqual(self.client.stats["success"], 2)

    @patch("expired_fno_client.requests.get")
    def test_get_expired_contracts_returns_futures_and_options(self, mock_get: MagicMock) -> None:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "s": "ok",
            "data": {
                "contracts": {
                    "futures": [{"symbol": "NSE:NIFTY26JANFUT"}],
                    "options": [
                        {"symbol": "NSE:NIFTY26JAN25400CE", "strike_price": 25400, "option_type": "CE"},
                        {"symbol": "NSE:NIFTY26JAN25400PE", "strike_price": 25400, "option_type": "PE"},
                    ],
                }
            },
        }
        mock_get.return_value = mock_resp

        res = self.client.get_expired_contracts("NSE:NIFTY50-INDEX", "2026-01-27")
        self.assertEqual(res["futures"][0]["symbol"], "NSE:NIFTY26JANFUT")
        self.assertEqual(len(res["options"]), 2)

    @patch("expired_fno_client.requests.get")
    def test_get_expired_candles_handles_no_data_without_fabricating(self, mock_get: MagicMock) -> None:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"s": "no_data", "message": "No data"}
        mock_get.return_value = mock_resp

        res = self.client.get_expired_candles(
            "NSE:NIFTY26JANFUT", "2026-01-01", "2026-01-27", use_cache=False
        )
        self.assertEqual(res["s"], "no_data")
        self.assertEqual(res["candles"], [])
        self.assertEqual(self.client.stats["no_data"], 1)

    @patch("expired_fno_client.requests.get")
    def test_retry_on_429_rate_limit(self, mock_get: MagicMock) -> None:
        resp_429 = MagicMock(status_code=429)
        resp_ok = MagicMock(status_code=200)
        resp_ok.json.return_value = {"s": "ok", "candles": [[1769485500, 25000, 25010, 24990, 25005, 1000]]}
        mock_get.side_effect = [resp_429, resp_ok]

        res = self.client.get_expired_candles(
            "NSE:NIFTY26FEBFUT", "2026-02-01", "2026-02-24", use_cache=False
        )
        self.assertEqual(res["s"], "ok")
        self.assertEqual(len(res["candles"]), 1)
        self.assertEqual(mock_get.call_count, 2)


if __name__ == "__main__":
    unittest.main()
