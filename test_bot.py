"""Unit tests for the pure strategy math. Run: python3 -m unittest -v"""

import unittest
from datetime import datetime, timezone

from bind import bind_nonce
from bot import (compute_signal, mppm_gamma10, split_decision, split_index,
                 target_weights)


def series(start: float, step: float, n: int = 120) -> list[float]:
    return [start * (1 + step) ** i for i in range(n)]


class SignalTest(unittest.TestCase):
    def test_uptrend_scores_positive(self):
        sig = compute_signal("BTC-USD", series(100, 0.001))
        self.assertGreater(sig.score, 0)

    def test_downtrend_scores_non_positive(self):
        sig = compute_signal("BTC-USD", series(100, -0.001))
        self.assertLessEqual(sig.score, 0)

    def test_flat_scores_near_zero_and_no_weight(self):
        sig = compute_signal("BTC-USD", [100.0] * 120)
        self.assertAlmostEqual(sig.score, 0.0, places=6)
        self.assertEqual(target_weights([sig], 0.12), {})

    def test_weights_cap_and_top_two(self):
        sigs = [compute_signal(s, series(100, step))
                for s, step in [("BTC-USD", 0.0004), ("ETH-USD", 0.0003),
                                ("SOL-USD", 0.0002)]]
        weights = target_weights(sigs, 0.12)
        self.assertEqual(len(weights), 2)
        self.assertAlmostEqual(sum(weights.values()), 0.12, places=9)


class SplitTest(unittest.TestCase):
    def test_split_index(self):
        self.assertEqual(split_index(datetime(2026, 12, 22, 13, tzinfo=timezone.utc)), 0)
        self.assertEqual(split_index(datetime(2026, 12, 23, 1, tzinfo=timezone.utc)), 1)
        self.assertEqual(split_index(datetime(2026, 12, 22, 11, tzinfo=timezone.utc)), -1)
        self.assertEqual(split_index(datetime(2026, 12, 23, 12, tzinfo=timezone.utc)), -1)

    def test_lock_gain(self):
        self.assertEqual(split_decision(0.0009, 0.0009, 0), "lock")

    def test_trailing_lock(self):
        self.assertEqual(split_decision(0.0003, 0.0007, 0), "lock")
        self.assertEqual(split_decision(0.0005, 0.0007, 0), "trade")

    def test_stop_then_lock(self):
        self.assertEqual(split_decision(-0.0007, 0.0, 0), "stop")
        self.assertEqual(split_decision(-0.0007, 0.0, 1), "lock")

    def test_small_pnl_trades(self):
        self.assertEqual(split_decision(0.0002, 0.0002, 0), "trade")
        self.assertEqual(split_decision(-0.0002, 0.0, 0), "trade")


class MppmTest(unittest.TestCase):
    def test_cash_par_is_zero(self):
        self.assertAlmostEqual(mppm_gamma10([0.0, 0.0]), 0.0, places=9)

    def test_steady_beats_lottery_same_mean(self):
        steady = mppm_gamma10([0.001, 0.001])
        lottery = mppm_gamma10([0.01, -0.008])
        self.assertGreater(steady, 0)
        self.assertGreater(steady, lottery)

    def test_one_bad_split_drags_below_par(self):
        self.assertLess(mppm_gamma10([0.001, -0.002]), 0)


class BindTest(unittest.TestCase):
    def test_nonce_shape_and_determinism(self):
        nonce = bind_nonce("predicted-crypto-race-01", "acct", "agt_x")
        self.assertRegex(nonce, r"^mf1:[a-z2-7]{40}$")
        self.assertEqual(nonce, bind_nonce("predicted-crypto-race-01", "acct", "agt_x"))
        self.assertNotEqual(nonce, bind_nonce("predicted-crypto-race-01", "acct", "agt_y"))


if __name__ == "__main__":
    unittest.main()
