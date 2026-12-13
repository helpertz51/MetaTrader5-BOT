"""Confirmed swing points and close-confirmed BOS / CHOCH detection.

Only completed candles are evaluated. A swing at index ``i`` is not available
until ``right_bars`` candles after it have closed, avoiding look-ahead bias.
A structural break requires a candle CLOSE beyond the latest confirmed level;
a wick through the level is not enough.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd


class StructureDataError(ValueError):
    """Raised when OHLC input is missing or internally inconsistent."""


@dataclass(frozen=True, slots=True)
class SwingPoint:
    kind: str
    index: int
    price: float


@dataclass(frozen=True, slots=True)
class StructureEvent:
    event: str
    direction: str
    index: int
    level: float
    swing_index: int


@dataclass(frozen=True, slots=True)
class MarketStructure:
    swings: tuple[SwingPoint, ...]
    events: tuple[StructureEvent, ...]
    bias: str | None


StructureResult = MarketStructure


def detect_market_structure(
    bars: pd.DataFrame,
    *,
    left_bars: int = 2,
    right_bars: int = 2,
) -> MarketStructure:
    """Detect confirmed swing highs/lows and BOS/CHOCH events.

    ``BOS`` continues the current structural direction (or establishes the
    initial direction); ``CHOCH`` is the first confirmed break against it.
    Each swing level can trigger at most one event.
    """
    if left_bars < 1 or right_bars < 1:
        raise ValueError("left_bars and right_bars must both be at least 1")

    required = {"high", "low", "close"}
    if not isinstance(bars, pd.DataFrame) or not required.issubset(bars.columns):
        missing = sorted(required - set(getattr(bars, "columns", [])))
        raise StructureDataError(f"missing required OHLC columns: {', '.join(missing)}")

    data = bars.loc[:, ["high", "low", "close"]]
    if data.empty:
        return MarketStructure((), (), None)

    try:
        values = data.astype(float)
    except (TypeError, ValueError) as exc:
        raise StructureDataError("OHLC values must be numeric") from exc

    if values.isna().any().any():
        raise StructureDataError("OHLC values cannot contain NaN")
    if not values.apply(lambda col: col.map(lambda x: abs(x) != float("inf"))).all().all():
        raise StructureDataError("OHLC values must be finite")

    highs = values["high"].tolist()
    lows = values["low"].tolist()
    closes = values["close"].tolist()
    for i, (high, low, close) in enumerate(zip(highs, lows, closes, strict=True)):
        if high < low:
            raise StructureDataError(f"high is below low at row {i}")
        if close < low or close > high:
            raise StructureDataError(f"close is outside candle range at row {i}")

    swings: list[SwingPoint] = []
    n = len(values)
    for i in range(left_bars, n - right_bars):
        left = range(i - left_bars, i)
        right = range(i + 1, i + right_bars + 1)
        if all(highs[i] > highs[j] for j in left) and all(
            highs[i] > highs[j] for j in right
        ):
            swings.append(SwingPoint("high", i, highs[i]))
        if all(lows[i] < lows[j] for j in left) and all(
            lows[i] < lows[j] for j in right
        ):
            swings.append(SwingPoint("low", i, lows[i]))

    swings.sort(key=lambda swing: (swing.index, swing.kind))
    swings_by_confirmation: dict[int, list[SwingPoint]] = {}
    for swing in swings:
        swings_by_confirmation.setdefault(swing.index + right_bars, []).append(swing)

    active_high: SwingPoint | None = None
    active_low: SwingPoint | None = None
    broken_highs: set[int] = set()
    broken_lows: set[int] = set()
    events: list[StructureEvent] = []
    bias: str | None = None

    for i, close in enumerate(closes):
        for swing in swings_by_confirmation.get(i, []):
            if swing.kind == "high":
                active_high = swing
            else:
                active_low = swing

        # Strictly after confirmation: the confirmation candle itself cannot
        # also be treated as a break of the newly confirmed swing.
        if active_high is not None and i > active_high.index + right_bars:
            if active_high.index not in broken_highs and close > active_high.price:
                event = "CHOCH" if bias == "bearish" else "BOS"
                events.append(StructureEvent(event, "bullish", i, active_high.price, active_high.index))
                bias = "bullish"
                broken_highs.add(active_high.index)

        if active_low is not None and i > active_low.index + right_bars:
            if active_low.index not in broken_lows and close < active_low.price:
                event = "CHOCH" if bias == "bullish" else "BOS"
                events.append(StructureEvent(event, "bearish", i, active_low.price, active_low.index))
                bias = "bearish"
                broken_lows.add(active_low.index)

    return MarketStructure(tuple(swings), tuple(events), bias)
