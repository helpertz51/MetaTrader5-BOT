import unittest

import numpy as np
import pandas as pd

from mt5bot.strategy.base import Evaluation
from mt5bot.strategy.ict_smc import IctSmcStrategy


class IctSmcStrategyTests(unittest.TestCase):
    def setUp(self):
        self.strategy = IctSmcStrategy(symbol="EURUSD", timeframe="M15")

    def make_bars(self, count):
        close = 1.1000 + np.arange(count) * 0.0001
        return pd.DataFrame({
            "open": close - 0.00005,
            "high": close + 0.00015,
            "low": close - 0.00015,
            "close": close,
        })

    def test_insufficient_bars_stands_down(self):
        bars = self.make_bars(10)
        result = self.strategy.evaluate(bars)
        self.assertIsNone(result.signal)

    def test_valid_ohlc_returns_evaluation(self):
        bars = self.make_bars(self.strategy.min_bars + 30)
        result = self.strategy.evaluate(bars)
        self.assertIsInstance(result, Evaluation)

    def test_missing_ohlc_columns_stands_down(self):
        bars = pd.DataFrame({"close": [1.1] * (self.strategy.min_bars + 10)})
        result = self.strategy.evaluate(bars)
        self.assertIsNone(result.signal)

    def test_strategy_uses_native_ict_smc(self):
        self.assertEqual(self.strategy.name, "ict-smc-native")


if __name__ == "__main__":
    unittest.main()
