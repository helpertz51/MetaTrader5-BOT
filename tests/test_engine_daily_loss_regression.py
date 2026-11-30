"""Regression coverage for daily realised-loss reconciliation."""

from datetime import datetime, timedelta

import pandas as pd

from mt5bot.brokers.paper import PaperBroker
from mt5bot.config import Config, RiskConfig, TradingConfig
from mt5bot.engine import Engine
from mt5bot.journal import TradeJournal
from mt5bot.models import ClosedTrade, Side, SymbolSpec
from mt5bot.strategy.base import Evaluation, Strategy


class NoSignalStrategy(Strategy):
    @property
    def name(self) -> str:
        return "no-signal"

    @property
    def min_bars(self) -> int:
        return 3

    def evaluate(self, bars: pd.DataFrame) -> Evaluation:
        return Evaluation(None, {})


def test_first_reconciliation_of_the_day_keeps_closed_trade_loss() -> None:
    start = datetime(2024, 1, 1)
    feed = pd.DataFrame(
        {
            "time": [start + timedelta(minutes=15 * i) for i in range(10)],
            "open": [1.08] * 10,
            "high": [1.081] * 10,
            "low": [1.079] * 10,
            "close": [1.08] * 10,
            "volume": [100.0] * 10,
        }
    )
    spec = SymbolSpec("EURUSD", 5, 0.00001, 0.01, 100.0, 0.01, 1.0, 0.00001)
    broker = PaperBroker(feed, spec, balance=10_000.0, warmup=3)
    closed_at = start + timedelta(minutes=45)
    broker._undrained.append(
        ClosedTrade(
            ticket=99,
            symbol="EURUSD",
            side=Side.BUY,
            volume=0.10,
            price_open=1.08000,
            price_close=1.07900,
            time_open=closed_at - timedelta(minutes=15),
            time_close=closed_at,
            profit=-300.0,
            exit_reason="sl",
        )
    )
    config = Config(
        trading=TradingConfig(symbol="EURUSD", timeframe="M15", poll_seconds=1),
        risk=RiskConfig(sizing="fixed", fixed_lot=0.01),
        log_dir=None,
        journal_path=None,
    )
    engine = Engine(broker, NoSignalStrategy(), config, TradeJournal(None), sleep=lambda _: None)
    broker.connect()
    try:
        engine._day_start_balance = broker.account().balance
        engine._cycle(config.symbol_spec())
    finally:
        broker.shutdown()
    assert engine._day == closed_at.date()
    assert engine._day_realized_pnl == -300.0
    assert engine._day_start_balance == 10_000.0
