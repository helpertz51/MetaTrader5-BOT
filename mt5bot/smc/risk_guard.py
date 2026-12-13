"""Risk limits used by the order-entry engine."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RiskLimits:
    risk_percent: float = 1.0
    max_open_positions: int = 1
    max_trades_per_day: int = 5
    max_daily_loss_percent: float = 3.0

    def __post_init__(self) -> None:
        if not 0 < self.risk_percent <= 100:
            raise ValueError("risk_percent must be in (0,100]")
        if self.max_open_positions < 1 or self.max_trades_per_day < 1:
            raise ValueError("position/trade limits must be >= 1")
        if not 0 < self.max_daily_loss_percent <= 100:
            raise ValueError("daily loss limit must be in (0,100]")


@dataclass(frozen=True, slots=True)
class RiskDecision:
    allowed: bool
    reason: str


class RiskGuard:
    def __init__(self, limits: RiskLimits | None = None) -> None:
        self.limits = limits or RiskLimits()

    def check_entry(
        self,
        *,
        open_positions: int,
        trades_today: int,
        daily_loss_percent: float,
    ) -> RiskDecision:
        if open_positions < 0:
            raise ValueError("open_positions cannot be negative")
        if trades_today < 0:
            raise ValueError("trades_today cannot be negative")
        if daily_loss_percent < 0:
            raise ValueError("daily_loss_percent cannot be negative")

        if open_positions >= self.limits.max_open_positions:
            return RiskDecision(False, "maximum open positions reached")
        if trades_today >= self.limits.max_trades_per_day:
            return RiskDecision(False, "daily trade limit reached")
        if daily_loss_percent >= self.limits.max_daily_loss_percent:
            return RiskDecision(False, "maximum daily loss reached")
        return RiskDecision(True, "risk checks passed")

    def risk_amount(self, balance: float) -> float:
        if balance <= 0:
            raise ValueError("balance must be positive")
        return balance * self.limits.risk_percent / 100.0
