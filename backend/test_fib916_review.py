"""Copy beside test_fib916_audit.py. Run python -m unittest test_fib916_review -v."""
import unittest
from test_fib916_audit import _make_1m_session
import expired_options_service as engine

DAY = '2027-01-01'
class FibReview(unittest.TestCase):
    def simulate(self, first_high=140, next_open=139, **kwargs):
        ce = _make_1m_session(DAY, (131.95,138.25,105.90,124.85), {
            '09:16': (122.45,first_high,115.95,139.55),
            '09:17': (next_open,max(next_open,141),100,105)})
        pe = _make_1m_session(DAY,(135.05,160,126.70,135.35))
        trades, _, status = engine._simulate_fib_916_day(
            trade_date=DAY, expiry_date='2027-01-05', strike_ce=25200,
            strike_pe=25200, ce_sym='CE', pe_sym='PE', ce_records=ce,
            pe_records=pe, lot_size=65, sim_mode='REALISTIC', **kwargs)
        return trades

    def test_entry_bar_reaches_target_above_trigger_without_stop(self):
        trade = self.simulate(first_high=162)[0]
        self.assertEqual((trade['exit_time'],trade['exit_reason'],trade['exit_price']),
                         ('09:16','TP HIT',158.25))

    def test_open_above_target_precedes_later_low(self):
        trade = self.simulate(next_open=162)[0]
        self.assertEqual((trade['exit_time'],trade['exit_reason'],trade['exit_price']),
                         ('09:17','TP HIT',162))

    def test_guided_cannot_use_later_daily_bias_at_0916(self):
        trades = self.simulate(side_mode='V11_GUIDED',spot_bias='CALL',guided_fut_bars=None)
        self.assertEqual([t['entry_time'] for t in trades], [])

    def test_both_ignores_daily_bias(self):
        self.assertEqual(self.simulate(side_mode='BOTH',spot_bias='PUT')[0]['option_type'],'CE')
