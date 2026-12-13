import unittest

from mt5bot.smc.risk_guard import RiskGuard, RiskLimits


class RiskGuardTests(unittest.TestCase):
    def setUp(self):
        self.guard = RiskGuard()

    def test_allows_safe_entry(self):
        result = self.guard.check_entry(open_positions=0, trades_today=0, daily_loss_percent=0.0)
        self.assertTrue(result.allowed)

    def test_blocks_second_open_position(self):
        result = self.guard.check_entry(open_positions=1, trades_today=0, daily_loss_percent=0.0)
        self.assertFalse(result.allowed)

    def test_blocks_daily_trade_limit(self):
        result = self.guard.check_entry(open_positions=0, trades_today=5, daily_loss_percent=0.0)
        self.assertFalse(result.allowed)

    def test_blocks_daily_loss_limit(self):
        result = self.guard.check_entry(open_positions=0, trades_today=0, daily_loss_percent=3.0)
        self.assertFalse(result.allowed)

    def test_risk_amount_is_one_percent(self):
        self.assertEqual(self.guard.risk_amount(1000), 10)

    def test_rejects_invalid_balance(self):
        with self.assertRaises(ValueError):
            self.guard.risk_amount(0)

    def test_custom_limits(self):
        guard = RiskGuard(RiskLimits(max_trades_per_day=2))
        result = guard.check_entry(open_positions=0, trades_today=2, daily_loss_percent=0.0)
        self.assertFalse(result.allowed)

    def test_rejects_risk_percent_above_100(self):
        with self.assertRaises(ValueError):
            RiskLimits(risk_percent=101)

    def test_rejects_negative_open_positions(self):
        with self.assertRaises(ValueError):
            self.guard.check_entry(
                open_positions=-1,
                trades_today=0,
                daily_loss_percent=0.0,
            )

    def test_rejects_negative_trades_today(self):
        with self.assertRaises(ValueError):
            self.guard.check_entry(
                open_positions=0,
                trades_today=-1,
                daily_loss_percent=0.0,
            )

    def test_rejects_negative_daily_loss(self):
        with self.assertRaises(ValueError):
            self.guard.check_entry(
                open_positions=0,
                trades_today=0,
                daily_loss_percent=-1.0,
            )


if __name__ == "__main__":
    unittest.main()
