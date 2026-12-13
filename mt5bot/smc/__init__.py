"""Smart Money Concepts (SMC) market-structure primitives."""

from mt5bot.smc.structure import (
    MarketStructure,
    StructureEvent,
    StructureDataError,
    SwingPoint,
    detect_market_structure,
)

__all__ = [
    "MarketStructure",
    "StructureEvent",
    "StructureDataError",
    "SwingPoint",
    "detect_market_structure",
]
