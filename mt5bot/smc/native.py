"""Native OHLC-based SMC detections for MetaBot.

All detections use completed candles. This module is deliberately read-only:
it analyses price data and never submits orders.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import pandas as pd

from mt5bot.smc.structure import StructureResult, detect_market_structure

Direction = Literal["bullish", "bearish"]
ZoneKind = Literal["FVG", "ORDER_BLOCK", "LIQUIDITY"]
ZoneState = Literal["active", "mitigated", "swept"]


class NativeSmcDataError(ValueError):
    """Raised when candle data is unsuitable for SMC analysis."""


@dataclass(frozen=True, slots=True)
class SmcZone:
    kind: ZoneKind
    direction: Direction
    lower: float
    upper: float
    formed_at: object
    index: int
    state: ZoneState = "active"
    strength: float = 0.0
    reason: str = ""


@dataclass(frozen=True, slots=True)
class Displacement:
    direction: Direction
    index: int
    time: object
    open: float
    close: float
    body: float
    atr: float
    body_atr: float


@dataclass(frozen=True, slots=True)
class NativeSmcResult:
    structure: StructureResult
    fvgs: tuple[SmcZone, ...]
    order_blocks: tuple[SmcZone, ...]
    liquidity: tuple[SmcZone, ...]
    displacements: tuple[Displacement, ...]

    @property
    def active_zones(self) -> tuple[SmcZone, ...]:
        return tuple(
            zone
            for zone in (*self.fvgs, *self.order_blocks, *self.liquidity)
            if zone.state == "active"
        )


def _validate(bars: pd.DataFrame) -> pd.DataFrame:
    required = {"open", "high", "low", "close"}
    if not isinstance(bars, pd.DataFrame):
        raise NativeSmcDataError("bars must be a pandas DataFrame")
    missing = required.difference(bars.columns)
    if missing:
        raise NativeSmcDataError(f"Missing OHLC columns: {sorted(missing)}")
    if len(bars) < 5:
        raise NativeSmcDataError("At least 5 completed candles are required")

    frame = bars.copy()
    for column in required:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    if frame[list(required)].isna().any().any():
        raise NativeSmcDataError("OHLC columns contain missing or invalid values")
    if not frame[list(required)].map(lambda x: float("-inf") < float(x) < float("inf")).all().all():
        raise NativeSmcDataError("OHLC columns contain non-finite values")
    if (frame["high"] < frame["low"]).any():
        raise NativeSmcDataError("A candle high cannot be below its low")
    if ((frame["open"] > frame["high"]) | (frame["open"] < frame["low"])).any():
        raise NativeSmcDataError("Candle open must be within high/low")
    if ((frame["close"] > frame["high"]) | (frame["close"] < frame["low"])).any():
        raise NativeSmcDataError("Candle close must be within high/low")
    return frame.reset_index(drop=True)


def _times(frame: pd.DataFrame) -> list[object]:
    if "time" in frame.columns:
        return frame["time"].tolist()
    return frame.index.tolist()


def _atr(frame: pd.DataFrame, period: int) -> pd.Series:
    previous_close = frame["close"].shift(1)
    ranges = pd.concat(
        [
            frame["high"] - frame["low"],
            (frame["high"] - previous_close).abs(),
            (frame["low"] - previous_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return ranges.rolling(period, min_periods=period).mean()


def detect_fvgs(frame: pd.DataFrame) -> tuple[SmcZone, ...]:
    """Detect three-candle fair value gaps; later candle overlap marks mitigation."""
    times = _times(frame)
    highs = frame["high"].tolist()
    lows = frame["low"].tolist()
    zones: list[SmcZone] = []
    for i in range(2, len(frame)):
        direction: Direction | None = None
        lower = upper = 0.0
        if lows[i] > highs[i - 2]:
            direction, lower, upper = "bullish", highs[i - 2], lows[i]
        elif highs[i] < lows[i - 2]:
            direction, lower, upper = "bearish", highs[i], lows[i - 2]
        if direction is None:
            continue

        mitigated = any(
            float(frame.iloc[j]["low"]) <= upper
            and float(frame.iloc[j]["high"]) >= lower
            for j in range(i + 1, len(frame))
        )
        zones.append(
            SmcZone(
                "FVG", direction, float(lower), float(upper), times[i], i,
                "mitigated" if mitigated else "active",
                float(upper - lower),
                f"{direction} three-candle imbalance",
            )
        )
    return tuple(zones)


def detect_displacements(
    frame: pd.DataFrame, *, atr_period: int = 14, body_atr_multiple: float = 1.5
) -> tuple[Displacement, ...]:
    if atr_period < 2 or body_atr_multiple <= 0:
        raise ValueError("atr_period must be >= 2 and body_atr_multiple must be positive")
    atr = _atr(frame, atr_period)
    times = _times(frame)
    found: list[Displacement] = []
    for i in range(atr_period, len(frame)):
        atr_value = float(atr.iloc[i])
        body = abs(float(frame.iloc[i]["close"]) - float(frame.iloc[i]["open"]))
        if atr_value <= 0 or body < atr_value * body_atr_multiple:
            continue
        direction: Direction = (
            "bullish" if frame.iloc[i]["close"] > frame.iloc[i]["open"] else "bearish"
        )
        if frame.iloc[i]["close"] == frame.iloc[i]["open"]:
            continue
        found.append(
            Displacement(
                direction, i, times[i], float(frame.iloc[i]["open"]),
                float(frame.iloc[i]["close"]), body, atr_value, body / atr_value,
            )
        )
    return tuple(found)


def detect_order_blocks(
    frame: pd.DataFrame, structure: StructureResult
) -> tuple[SmcZone, ...]:
    """Find the last opposite-colour candle before each confirmed structure break."""
    times = _times(frame)
    found: list[SmcZone] = []
    seen: set[tuple[int, Direction]] = set()
    for event in structure.events:
        start = max(0, event.swing_index + 1)
        end = event.index
        candidate: int | None = None
        for i in range(end - 1, start - 1, -1):
            candle = frame.iloc[i]
            opposite = (
                candle["close"] < candle["open"]
                if event.direction == "bullish"
                else candle["close"] > candle["open"]
            )
            if opposite:
                candidate = i
                break
        if candidate is None or (candidate, event.direction) in seen:
            continue
        seen.add((candidate, event.direction))
        candle = frame.iloc[candidate]
        lower, upper = float(candle["low"]), float(candle["high"])
        # A later close through the far edge invalidates this simple OB.
        invalidated = any(
            (float(frame.iloc[j]["close"]) < lower if event.direction == "bullish"
             else float(frame.iloc[j]["close"]) > upper)
            for j in range(candidate + 1, len(frame))
        )
        found.append(
            SmcZone(
                "ORDER_BLOCK", event.direction, lower, upper, times[candidate],
                candidate, "mitigated" if invalidated else "active",
                float(upper - lower),
                f"last opposing candle before {event.event} {event.direction} break",
            )
        )
    return tuple(found)


def detect_liquidity(
    frame: pd.DataFrame,
    *,
    left_bars: int = 2,
    right_bars: int = 2,
    tolerance: float | None = None,
    minimum_touches: int = 2,
) -> tuple[SmcZone, ...]:
    """Group confirmed swing highs/lows at similar prices into liquidity pools."""
    if minimum_touches < 2:
        raise ValueError("minimum_touches must be at least 2")
    structure = detect_market_structure(frame, left_bars=left_bars, right_bars=right_bars)
    highs = [s for s in structure.swings if s.kind == "high"]
    lows = [s for s in structure.swings if s.kind == "low"]
    zones: list[SmcZone] = []
    for direction, points in (("bearish", highs), ("bullish", lows)):
        clusters: list[list[object]] = []
        for point in points:
            tol = tolerance if tolerance is not None else max(abs(point.price) * 0.0001, 1e-9)
            match = next((cluster for cluster in clusters
                          if abs(float(cluster[0].price) - point.price) <= tol), None)
            if match is None:
                clusters.append([point])
            else:
                match.append(point)
        for cluster in clusters:
            if len(cluster) < minimum_touches:
                continue
            prices = [float(p.price) for p in cluster]
            level = sum(prices) / len(prices)
            last_index = max(int(p.index) for p in cluster)
            swept = any(
                (float(frame.iloc[j]["high"]) > level if direction == "bearish"
                 else float(frame.iloc[j]["low"]) < level)
                for j in range(last_index + 1, len(frame))
            )
            zones.append(
                SmcZone(
                    "LIQUIDITY", direction, level, level, _times(frame)[last_index],
                    last_index, "swept" if swept else "active", float(len(cluster)),
                    f"{len(cluster)} similar confirmed swing {'highs' if direction == 'bearish' else 'lows'}",
                )
            )
    return tuple(zones)


def analyze_smc(
    bars: pd.DataFrame,
    *,
    left_bars: int = 2,
    right_bars: int = 2,
    atr_period: int = 14,
    displacement_multiple: float = 1.5,
    liquidity_tolerance: float | None = None,
) -> NativeSmcResult:
    """Run native structure, FVG, order-block, liquidity and displacement analysis."""
    frame = _validate(bars)
    structure = detect_market_structure(
        frame, left_bars=left_bars, right_bars=right_bars
    )
    return NativeSmcResult(
        structure=structure,
        fvgs=detect_fvgs(frame),
        order_blocks=detect_order_blocks(frame, structure),
        liquidity=detect_liquidity(
            frame, left_bars=left_bars, right_bars=right_bars,
            tolerance=liquidity_tolerance,
        ),
        displacements=detect_displacements(
            frame, atr_period=atr_period,
            body_atr_multiple=displacement_multiple,
        ),
    )
