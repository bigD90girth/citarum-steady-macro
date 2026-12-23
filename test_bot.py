#!/usr/bin/env python3
"""Unit tests for bot.py's pure functions: signals, stopping rules,
chunking and order tags. No network, no venue — run with:
    python3 -m unittest test_bot -v
"""

import unittest
from datetime import datetime, timezone

import bot


def rising(n=100, start=100.0, step=0.4):
    return [start + step * i for i in range(n)]


def falling(n=100, start=140.0, step=0.4):
    return [start - step * i for i in range(n)]


class TestEmaAndMomentum(unittest.TestCase):
    def test_ema_of_constant_series_is_the_constant(self):
        self.assertAlmostEqual(bot.ema([50.0] * 30, 8), 50.0)

    def test_ema_tracks_recent_values_more(self):
        values = [100.0] * 20 + [110.0]
        self.assertGreater(bot.ema(values, 8), bot.ema(values, 24))
        self.assertLess(bot.ema(values, 8), 110.0)

    def test_ema_rejects_empty(self):
        with self.assertRaises(ValueError):
            bot.ema([], 8)

    def test_momentum_four_bars(self):
        closes = [100.0, 101.0, 102.0, 103.0, 104.0]
        self.assertAlmostEqual(bot.momentum(closes, 4), 0.04)

    def test_momentum_short_series_is_zero(self):
        self.assertEqual(bot.momentum([100.0, 101.0], 4), 0.0)


class TestSignals(unittest.TestCase):
    def test_uptrend_is_tradable(self):
        signal = bot.evaluate("BTC-USD", rising())
        self.assertTrue(signal.tradable)
        self.assertGreater(signal.score, 0)

    def test_downtrend_means_cash(self):
        signal = bot.evaluate("BTC-USD", falling())
        self.assertFalse(signal.tradable)

    def test_short_history_not_tradable(self):
        self.assertFalse(bot.evaluate("ETH-USD", [10.0] * 5).tradable)

    def test_pick_targets_top_two_equal_weight_capped(self):
        signals = [bot.evaluate("BTC-USD", rising()),
                   bot.evaluate("ETH-USD", rising(step=0.3)),
                   bot.evaluate("SOL-USD", rising(step=0.2))]
        targets = bot.pick_targets(signals, equity=100_000.0, cap=0.12)
        self.assertEqual(len(targets), 2)
        self.assertAlmostEqual(sum(targets.values()), 12_000.0)

    def test_pick_targets_hard_cap(self):
        signals = [bot.evaluate("BTC-USD", rising())]
        targets = bot.pick_targets(signals, equity=100_000.0, cap=0.90)
        self.assertAlmostEqual(sum(targets.values()), 25_000.0)

    def test_pick_targets_cash_when_nothing_tradable(self):
        signals = [bot.evaluate("BTC-USD", falling())]
        self.assertEqual(bot.pick_targets(signals, 100_000.0, 0.12), {})

    def test_probe_buys_least_bad_small(self):
        signals = [bot.evaluate("BTC-USD", falling()),
                   bot.evaluate("ETH-USD", falling(step=0.1))]
        targets = bot.pick_targets(signals, 100_000.0, 0.12, probe=True)
        self.assertEqual(len(targets), 1)
        self.assertLessEqual(sum(targets.values()), 3_000.0)


class TestStopping(unittest.TestCase):
    def decide(self, pnl, peak=0.0, minutes=300.0, locked=False,
               cooldown=False):
        return bot.stopping_decision(pnl, peak, minutes, locked, cooldown)

    def test_lock_at_target(self):
        self.assertEqual(self.decide(0.0008), "lock")
        self.assertEqual(self.decide(0.002), "lock")

    def test_trailing_lock_after_giveback(self):
        # Peak +0.10%, now +0.04%: gave back 60% > 55% -> lock.
        self.assertEqual(self.decide(0.0004, peak=0.001), "lock")
        # Peak +0.10%, now +0.06%: gave back only 40% -> keep trading.
        self.assertEqual(self.decide(0.0006, peak=0.001), "trade")

    def test_trailing_not_armed_below_threshold(self):
        self.assertEqual(self.decide(0.0, peak=0.0004), "trade")

    def test_stop_at_minus_six_bp(self):
        self.assertEqual(self.decide(-0.0006), "stop")
        self.assertEqual(self.decide(-0.0005), "trade")

    def test_clock_rules(self):
        self.assertEqual(self.decide(0.0, minutes=40), "no_entry")
        self.assertEqual(self.decide(0.0, minutes=20), "flat_end")
        # Flat-at-end beats even a lock-worthy P&L.
        self.assertEqual(self.decide(0.005, minutes=10), "flat_end")

    def test_locked_and_cooldown(self):
        self.assertEqual(self.decide(0.0, locked=True), "locked")
        self.assertEqual(self.decide(0.0, cooldown=True), "cooldown")

    def test_asset_stop(self):
        self.assertTrue(bot.asset_stopped(100.0, 99.1))
        self.assertFalse(bot.asset_stopped(100.0, 99.5))
        self.assertFalse(bot.asset_stopped(0.0, 1.0))


class TestOrdersAndSplits(unittest.TestCase):
    def test_chunking_preserves_total_and_sign(self):
        pieces = bot.chunk_notional(7_500.0)
        self.assertEqual(pieces, [3000.0, 3000.0, 1500.0])
        self.assertEqual(bot.chunk_notional(-7_500.0),
                         [-3000.0, -3000.0, -1500.0])
        self.assertEqual(bot.chunk_notional(0.0), [])
        self.assertEqual(bot.chunk_notional(500.0), [500.0])

    def test_client_order_id_format(self):
        self.assertEqual(bot.make_client_order_id("275cbc3c", 7),
                         "mf1.275cbc3c.7")
        with self.assertRaises(ValueError):
            bot.make_client_order_id("short", 1)
        with self.assertRaises(ValueError):
            bot.make_client_order_id("275cbc3c", 0)

    def test_decimal_str(self):
        self.assertEqual(bot.decimal_str(0.00010000), "0.0001")
        self.assertEqual(bot.decimal_str(2.0), "2")
        self.assertEqual(bot.decimal_str(0.0), "0")

    def test_split_bounds(self):
        morning = datetime(2026, 12, 23, 5, 30, tzinfo=timezone.utc)
        start, end = bot.split_bounds(morning)
        self.assertEqual((start.hour, end.hour), (0, 12))
        evening = datetime(2026, 12, 23, 18, 10, tzinfo=timezone.utc)
        start, end = bot.split_bounds(evening)
        self.assertEqual(start.hour, 12)
        self.assertEqual((end - start).total_seconds(), 12 * 3600)


if __name__ == "__main__":
    unittest.main()
