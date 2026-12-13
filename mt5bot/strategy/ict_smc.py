"""Native OHLC-based ICT/SMC strategy for MetaBot."""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from mt5bot.models import Side, Signal
from mt5bot.smc.native import NativeSmcDataError, NativeSmcResult, SmcZone, analyze_smc
from mt5bot.strategy.base import Evaluation, Strategy


@dataclass(frozen=True, slots=True)
class IctSmcStrategy(Strategy):
    symbol: str
    timeframe: str
    minimum_score: int = 3
    macd_fast: int = 12
    macd_slow: int = 26
    macd_signal: int = 9
    atr_period: int = 14
    displacement_multiple: float = 1.5
    left_bars: int = 2
    right_bars: int = 2

    def __post_init__(self) -> None:
        if self.macd_fast < 1 or self.macd_slow <= self.macd_fast:
            raise ValueError("MACD periods are invalid")
        if self.macd_signal < 1:
            raise ValueError("MACD signal period must be positive")
        if self.minimum_score < 1:
            raise ValueError("minimum_score must be positive")
        if self.atr_period < 2:
            raise ValueError("atr_period must be at least 2")
        if self.displacement_multiple <= 0:
            raise ValueError("displacement_multiple must be positive")
        if self.left_bars < 1 or self.right_bars < 1:
            raise ValueError("swing confirmation periods must be positive")

    @property
    def name(self) -> str:
        return "ict-smc-native"

    @property
    def min_bars(self) -> int:
        return max(
            self.macd_slow + self.macd_signal + 10,
            self.atr_period + 2,
            self.left_bars + self.right_bars + 5,
        )

    def describe(self) -> str:
        return (
            f"Native ICT/SMC {self.symbol} {self.timeframe}; "
            f"minimum confluence={self.minimum_score}"
        )

    @staticmethod
    def _zone_near_price(
        zones: tuple[SmcZone, ...], price: float, distance: float
    ) -> list[SmcZone]:
        return [
            zone
            for zone in zones
            if zone.state == "active"
            and zone.lower - distance <= price <= zone.upper + distance
        ]

    def _score(
        self, result: NativeSmcResult, price: float, atr: float, macd: float,
        macd_signal: float, bar_count: int,
    ) -> tuple[dict[str, int], dict[str, list[str]]]:
        scores = {"bullish": 0, "bearish": 0}
        reasons: dict[str, list[str]] = {"bullish": [], "bearish": []}

        if result.structure.events:
            event = result.structure.events[-1]
            age = bar_count - 1 - event.index
            points = 2 if age <= 20 else 1
            scores[event.direction] += points
            reasons[event.direction].append(
                f"{event.event} {event.direction} ({points} points)"
            )

        for direction in ("bullish", "bearish"):
            if result.structure.bias == direction and not result.structure.events:
                scores[direction] += 1
                reasons[direction].append("market structure bias")

        for zone in self._zone_near_price(
            result.order_blocks, price, atr * 0.5
        ):
            scores[zone.direction] += 2
            reasons[zone.direction].append("price near active Order Block")

        for zone in self._zone_near_price(result.fvgs, price, atr * 0.5):
            scores[zone.direction] += 1
            reasons[zone.direction].append("price near active FVG")

        for zone in result.liquidity:
            age = bar_count - 1 - zone.index
            if zone.state == "swept" and 0 <= age <= 10:
                scores[zone.direction] += 1
                reasons[zone.direction].append(
                    f"recent liquidity sweep ({zone.direction})"
                )

        recent_displacements = [
            item for item in result.displacements
            if bar_count - 1 - item.index <= 3
        ]
        if recent_displacements:
            latest = recent_displacements[-1]
            scores[latest.direction] += 1
            reasons[latest.direction].append(
                f"recent displacement {latest.direction}"
            )

        macd_direction = "bullish" if macd > macd_signal else "bearish"
        scores[macd_direction] += 1
        reasons[macd_direction].append("MACD confirmation")

        return scores, reasons

    def evaluate(self, bars: pd.DataFrame) -> Evaluation:
        if not isinstance(bars, pd.DataFrame) or bars.empty:
            return Evaluation(None, {"data_ready": 0.0})

        if len(bars) < self.min_bars:
            return Evaluation(
                None,
                {
                    "data_ready": 0.0,
                    "bars_available": float(len(bars)),
                    "bars_required": float(self.min_bars),
                },
            )

        close = pd.to_numeric(bars["close"], errors="coerce")
        if close.isna().any():
            return Evaluation(None, {"data_ready": 0.0})

        fast = close.ewm(span=self.macd_fast, adjust=False).mean()
        slow = close.ewm(span=self.macd_slow, adjust=False).mean()
        macd_line = fast - slow
        signal_line = macd_line.ewm(
            span=self.macd_signal, adjust=False
        ).mean()

        price = float(close.iloc[-1])
        macd = float(macd_line.iloc[-1])
        macd_signal = float(signal_line.iloc[-1])

        try:
            result = analyze_smc(
                bars,
                left_bars=self.left_bars,
                right_bars=self.right_bars,
                atr_period=self.atr_period,
                displacement_multiple=self.displacement_multiple,
            )
        except (NativeSmcDataError, ValueError, KeyError, TypeError):
            return Evaluation(None, {"data_ready": 0.0})

        previous_close = close.shift(1)
        true_range = pd.concat(
            [
                bars["high"].astype(float) - bars["low"].astype(float),
                (bars["high"].astype(float) - previous_close).abs(),
                (bars["low"].astype(float) - previous_close).abs(),
            ],
            axis=1,
        ).max(axis=1)
        atr = float(true_range.rolling(self.atr_period).mean().iloc[-1])

        if atr <= 0 or not all(
            pd.notna(value) for value in (price, macd, macd_signal, atr)
        ):
            return Evaluation(None, {"data_ready": 0.0})

        scores, reasons = self._score(
            result, price, atr, macd, macd_signal, len(bars)
        )

        indicators = {
            "data_ready": 1.0,
            "close": price,
            "atr": atr,
            "macd": macd,
            "macd_signal": macd_signal,
            "bullish_score": float(scores["bullish"]),
            "bearish_score": float(scores["bearish"]),
            "structure_bullish": float(result.structure.bias == "bullish"),
            "structure_bearish": float(result.structure.bias == "bearish"),
            "fvg_count": float(len(result.fvgs)),
            "order_block_count": float(len(result.order_blocks)),
            "liquidity_count": float(len(result.liquidity)),
            "displacement_count": float(len(result.displacements)),
        }

        if scores["bullish"] >= self.minimum_score and (
            scores["bullish"] > scores["bearish"]
        ):
            reason = (
                f"Native ICT/SMC BUY; score={scores['bullish']}; "
                + "; ".join(reasons["bullish"])
            )
            return Evaluation(Signal(Side.BUY, reason), indicators)

        if scores["bearish"] >= self.minimum_score and (
            scores["bearish"] > scores["bullish"]
        ):
            reason = (
                f"Native ICT/SMC SELL; score={scores['bearish']}; "
                + "; ".join(reasons["bearish"])
            )
            return Evaluation(Signal(Side.SELL, reason), indicators)

        return Evaluation(None, indicators)
