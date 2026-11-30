import unittest
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd

from mt5bot.models import Side
from mt5bot.smc.snapshot import SnapshotError
from mt5bot.strategy.ict_smc import IctSmcStrategy


class IctSmcStrategyTests(unittest.TestCase):
    def setUp(self):
        self.strategy = IctSmcStrategy(symbol="EURUSD", timeframe="M15")
        self.bars = pd.DataFrame(
            {
                "close": [
                    1.0 + (i * 0.0001) + (i * i * 0.000002) for i in range(self.strategy.min_bars)
                ]
            }
        )
        self.record = SimpleNamespace(
            concept="ORDER_BLOCK",
            direction="bullish",
            active=True,
            lower=0.5,
            upper=2.0,
        )
        self.snapshot = SimpleNamespace(
            is_tradeable=True,
            symbol="EURUSD",
            timeframe="M15",
            records=(self.record,),
        )

    @patch("mt5bot.strategy.ict_smc.read_latest_snapshot")
    def test_bullish_confluence_returns_buy(self, read_snapshot):
        read_snapshot.return_value = self.snapshot
        result = self.strategy.evaluate(self.bars)
        self.assertIsNotNone(result.signal)
        self.assertIs(result.signal.side, Side.BUY)
        self.assertIn("ORDER_BLOCK", result.signal.reason)

    @patch("mt5bot.strategy.ict_smc.read_latest_snapshot")
    def test_wrong_symbol_stands_down(self, read_snapshot):
        read_snapshot.return_value = SimpleNamespace(
            is_tradeable=True,
            symbol="GBPUSD",
            timeframe="M15",
            records=(self.record,),
        )
        result = self.strategy.evaluate(self.bars)
        self.assertIsNone(result.signal)

    @patch("mt5bot.strategy.ict_smc.read_latest_snapshot")
    def test_wrong_timeframe_stands_down(self, read_snapshot):
        read_snapshot.return_value = SimpleNamespace(
            is_tradeable=True,
            symbol="EURUSD",
            timeframe="H1",
            records=(self.record,),
        )
        result = self.strategy.evaluate(self.bars)
        self.assertIsNone(result.signal)

    @patch("mt5bot.strategy.ict_smc.read_latest_snapshot")
    def test_unready_snapshot_stands_down(self, read_snapshot):
        read_snapshot.return_value = SimpleNamespace(
            is_tradeable=False,
            symbol="EURUSD",
            timeframe="M15",
            records=(self.record,),
        )
        result = self.strategy.evaluate(self.bars)
        self.assertIsNone(result.signal)

    @patch("mt5bot.strategy.ict_smc.read_latest_snapshot")
    def test_missing_snapshot_stands_down(self, read_snapshot):
        read_snapshot.side_effect = SnapshotError("snapshot missing")
        result = self.strategy.evaluate(self.bars)
        self.assertIsNone(result.signal)
        self.assertEqual(result.indicators["snapshot_ready"], 0.0)

    @patch("mt5bot.strategy.ict_smc.read_latest_snapshot")
    def test_insufficient_bars_does_not_read_snapshot(self, read_snapshot):
        result = self.strategy.evaluate(self.bars.iloc[:10])
        self.assertIsNone(result.signal)
        read_snapshot.assert_not_called()


if __name__ == "__main__":
    unittest.main()
