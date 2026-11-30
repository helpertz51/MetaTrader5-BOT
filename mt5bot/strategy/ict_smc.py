"""ICT/SMC strategy consuming validated MT5 JSON snapshots."""
from __future__ import annotations

import math
from dataclasses import dataclass

import pandas as pd

from mt5bot.models import Signal
from mt5bot.smc.bridge import read_latest_snapshot
from mt5bot.smc.confluence import evaluate_confluence
from mt5bot.smc.snapshot import SnapshotError
from mt5bot.strategy.base import Evaluation, Strategy

@dataclass(frozen=True, slots=True)
class IctSmcStrategy(Strategy):
    symbol: str
    timeframe: str
    snapshot_file: str = "smc_snapshot.json"
    minimum_score: int = 3
    macd_fast: int = 12
    macd_slow: int = 26
    macd_signal: int = 9

    def __post_init__(self) -> None:
        if self.macd_fast < 1 or self.macd_slow <= self.macd_fast:
            raise ValueError("MACD periods are invalid")
        if self.macd_signal < 1:
            raise ValueError("MACD signal period must be positive")
        if self.minimum_score < 1:
            raise ValueError("minimum_score must be positive")

    @property
    def name(self) -> str:
        return "ict-smc"

    @property
    def min_bars(self) -> int:
        return self.macd_slow + self.macd_signal + 10

    def describe(self) -> str:
        return (
            f"ICT/SMC {self.symbol} {self.timeframe}; "
            f"minimum confluence={self.minimum_score}"
        )

    def evaluate(self, bars: pd.DataFrame) -> Evaluation:
        close = bars["close"].astype(float)
        if len(close) < self.min_bars:
            last = float(close.iloc[-1]) if len(close) else 0.0
            return Evaluation(None, {"close": last, "snapshot_ready": 0.0})

        try:
            snapshot = read_latest_snapshot(self.snapshot_file)
        except (SnapshotError, OSError, ValueError):
            return Evaluation(None, {"snapshot_ready": 0.0})

        # The reader validates the JSON envelope; these checks bind it to this chart.
        if not snapshot.is_tradeable:
            return Evaluation(None, {"snapshot_ready": 0.0})
        if snapshot.symbol != self.symbol:
            return Evaluation(None, {"snapshot_ready": 0.0})
        if snapshot.timeframe.upper() != self.timeframe.upper():
            return Evaluation(None, {"snapshot_ready": 0.0})

        fast = close.ewm(span=self.macd_fast, adjust=False).mean()
        slow = close.ewm(span=self.macd_slow, adjust=False).mean()
        macd_line = fast - slow
        signal_line = macd_line.ewm(span=self.macd_signal, adjust=False).mean()

        macd_value = float(macd_line.iloc[-1])
        signal_value = float(signal_line.iloc[-1])
        price = float(close.iloc[-1])
        if not all(math.isfinite(value) for value in (macd_value, signal_value, price)):
            return Evaluation(None, {"snapshot_ready": 1.0})

        result = evaluate_confluence(
            snapshot.records, price, macd_value, signal_value, self.minimum_score
        )
        indicators = {
            "close": price,
            "macd": macd_value,
            "macd_signal": signal_value,
            "confluence_score": float(result.score),
            "snapshot_ready": 1.0,
        }
        if result.side is None:
            return Evaluation(None, indicators)

        reason = (
            f"ICT/SMC {result.side.value}; score={result.score}; "
            + ",".join(result.reasons)
        )
        return Evaluation(Signal(result.side, reason), indicators)
