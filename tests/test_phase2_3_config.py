import unittest

from mt5bot.config import Config, StrategyConfig
from mt5bot.errors import ConfigError
from mt5bot.strategy.ict_smc import IctSmcStrategy


class FinalConfigTests(unittest.TestCase):
    def test_ict_smc_is_default(self):
        self.assertIsInstance(Config().build_strategy(), IctSmcStrategy)

    def test_rsi_sma_remains_available(self):
        self.assertEqual(
            Config(strategy=StrategyConfig(name="rsi-sma")).build_strategy().name, "rsi-sma"
        )

    def test_unknown_strategy_rejected(self):
        with self.assertRaises(ConfigError):
            Config(strategy=StrategyConfig(name="bad")).validate()

    def test_project_risk_defaults(self):
        risk = Config().risk
        self.assertEqual(
            (
                risk.risk_percent,
                risk.max_trades_per_day,
                risk.max_open_positions,
                risk.max_daily_loss_percent,
            ),
            (1.0, 5, 1, 3.0),
        )


if __name__ == "__main__":
    unittest.main()
