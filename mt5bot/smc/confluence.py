"""Deterministic ICT/SMC confluence scoring."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from mt5bot.models import Side


@dataclass(frozen=True, slots=True)
class ConfluenceResult:
    side: Side | None
    score: int
    reasons: tuple[str, ...]


WEIGHTS = {
    "BOS": 2,
    "CHOCH": 2,
    "MSS": 2,
    "ORDER_BLOCK": 2,
    "BREAKER": 2,
    "FVG": 1,
    "LIQUIDITY": 1,
    "OTE": 1,
    "DISPLACEMENT": 1,
}


def evaluate_confluence(
    records: Iterable[object],
    price: float,
    macd: float,
    signal_line: float,
    minimum_score: int = 3,
) -> ConfluenceResult:
    """Score active ICT records overlapping current price plus MACD direction."""
    if minimum_score < 1:
        raise ValueError("minimum_score must be positive")

    bullish = 0
    bearish = 0
    reasons: list[str] = []

    for record in records:
        concept = getattr(record, "concept", "")
        direction = getattr(record, "direction", "")
        active = getattr(record, "active", False)
        lower = getattr(record, "lower", 0.0)
        upper = getattr(record, "upper", 0.0)

        if not active or concept not in WEIGHTS or not lower <= price <= upper:
            continue

        weight = WEIGHTS[concept]
        if direction == "bullish":
            bullish += weight
            reasons.append(f"BULL:{concept}")
        elif direction == "bearish":
            bearish += weight
            reasons.append(f"BEAR:{concept}")

    if macd > signal_line:
        bullish += 1
        reasons.append("MACD:BULLISH")
    elif macd < signal_line:
        bearish += 1
        reasons.append("MACD:BEARISH")

    if bullish >= minimum_score and bullish > bearish:
        return ConfluenceResult(Side.BUY, bullish, tuple(reasons))
    if bearish >= minimum_score and bearish > bullish:
        return ConfluenceResult(Side.SELL, bearish, tuple(reasons))
    return ConfluenceResult(None, max(bullish, bearish), tuple(reasons))
