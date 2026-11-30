"""Closed-bar trading engine with enforced independent risk guard."""
from __future__ import annotations

import logging
import signal
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

import pandas as pd

from mt5bot.brokers.base import Broker
from mt5bot.config import Config
from mt5bot.errors import BrokerError
from mt5bot.journal import TradeJournal
from mt5bot.models import Position, Signal, SymbolSpec
from mt5bot.risk import position_size, spread_is_acceptable, spread_pips, stop_levels
from mt5bot.smc.risk_guard import RiskGuard, RiskLimits
from mt5bot.strategy.base import Strategy

log = logging.getLogger(__name__)
MAX_CONSECUTIVE_ERRORS = 10
MAX_BACKOFF_SECONDS = 300


@dataclass(slots=True)
class EngineStats:
    cycles: int = 0
    bars_processed: int = 0
    signals: int = 0
    orders_opened: int = 0
    orders_closed: int = 0
    orders_rejected: int = 0
    skipped_spread: int = 0
    skipped_daily_cap: int = 0
    skipped_risk_guard: int = 0
    errors: int = 0

    def summary(self) -> str:
        return (
            f"{self.bars_processed} bars, {self.signals} signals, "
            f"{self.orders_opened} opened, {self.orders_closed} closed, "
            f"{self.orders_rejected} rejected, {self.skipped_risk_guard} risk-blocked, "
            f"{self.errors} errors"
        )


@dataclass(slots=True)
class _DailyCap:
    limit: int
    day: date | None = None
    count: int = 0

    def allows(self, when: date) -> bool:
        return not (self.day == when and self.count >= self.limit)

    def record(self, when: date) -> None:
        if self.day != when:
            self.day, self.count = when, 0
        self.count += 1


@dataclass(slots=True)
class Engine:
    broker: Broker
    strategy: Strategy
    config: Config
    journal: TradeJournal = field(default_factory=lambda: TradeJournal(None))
    sleep: Callable[[float], None] = time.sleep
    stats: EngineStats = field(default_factory=EngineStats)
    _stop: bool = False
    _position: Position | None = None
    _last_bar_time: pd.Timestamp | None = None
    _cap: _DailyCap | None = None
    _risk_guard: RiskGuard = field(init=False)
    _day: date | None = None
    _day_start_balance: float = 0.0
    _day_realized_pnl: float = 0.0

    def __post_init__(self) -> None:
        r = self.config.risk
        self._risk_guard = RiskGuard(
            RiskLimits(
                risk_percent=r.risk_percent,
                max_open_positions=r.max_open_positions,
                max_trades_per_day=r.max_trades_per_day,
                max_daily_loss_percent=r.max_daily_loss_percent,
            )
        )

    def request_stop(self) -> None:
        self._stop = True

    def install_signal_handlers(self) -> None:
        def handler(signum: int, _frame: object) -> None:
            log.warning("received signal %s, finishing current cycle", signum)
            self.request_stop()

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                signal.signal(sig, handler)
            except ValueError:
                log.debug("cannot install signal handler for %s here", sig)

    def run(self, *, max_cycles: int | None = None) -> EngineStats:
        self._cap = _DailyCap(self.config.risk.max_trades_per_day)
        self.broker.connect()
        try:
            self._day_start_balance = self.broker.account().balance
            spec = self.broker.symbol_spec(self.config.trading.symbol)
            self._announce(spec)
            self._loop(spec, max_cycles)
        finally:
            self._farewell()
            self.broker.shutdown()
        log.info("Run finished: %s", self.stats.summary())
        return self.stats

    def _announce(self, spec: SymbolSpec) -> None:
        account = self.broker.account()
        log.info(
            "Broker: %s | Account: %s %s %.2f",
            self.broker.name,
            account.login,
            account.currency,
            account.balance,
        )
        log.info(
            "Market: %s %s | Strategy: %s",
            spec.symbol,
            self.config.trading.timeframe,
            self.strategy.describe(),
        )
        r = self.config.risk
        log.info(
            "Risk: %.2f%% per trade; max %d trades/day; max %d positions; daily stop %.2f%%",
            r.risk_percent,
            r.max_trades_per_day,
            r.max_open_positions,
            r.max_daily_loss_percent,
        )

    def _farewell(self) -> None:
        if self._position is not None:
            log.warning(
                "Exiting with %s %.2f %s open (ticket #%d); broker SL/TP remain active",
                self._position.side,
                self._position.volume,
                self._position.symbol,
                self._position.ticket,
            )

    def _loop(self, spec: SymbolSpec, max_cycles: int | None) -> None:
        consecutive = 0
        while not self._stop:
            if max_cycles is not None and self.stats.cycles >= max_cycles:
                return
            if not self.broker.on_cycle():
                return
            self.stats.cycles += 1
            try:
                self._cycle(spec)
            except BrokerError as exc:
                self.stats.errors += 1
                consecutive += 1
                if consecutive >= MAX_CONSECUTIVE_ERRORS:
                    log.error(
                        "giving up after %d consecutive broker failures: %s",
                        consecutive,
                        exc,
                    )
                    return
                self.sleep(
                    min(self.config.poll_seconds * 2**consecutive, MAX_BACKOFF_SECONDS)
                )
                continue
            consecutive = 0
            self.sleep(self.config.poll_seconds)

    def _roll_day(self, when: date) -> None:
        if self._day != when:
            self._day = when
            self._day_realized_pnl = 0.0
            self._day_start_balance = self.broker.account().balance

    def _cycle(self, spec: SymbolSpec) -> None:
        symbol = self.config.trading.symbol

        # Obtain the broker's latest closed-bar date and initialise that day's
        # risk baseline BEFORE draining closed trades. Otherwise the first
        # reconciliation can be erased by _roll_day resetting the P&L to zero.
        bars = self.broker.bars(symbol, self.config.timeframe, self.strategy.min_bars)
        bar_time = pd.Timestamp(bars["time"].iloc[-1])
        self._roll_day(bar_time.date())
        self._reconcile(symbol)

        if bar_time == self._last_bar_time:
            return
        self._last_bar_time = bar_time
        self.stats.bars_processed += 1
        evaluation = self.strategy.evaluate(bars)
        readings = " ".join(f"{k}={v:.5f}" for k, v in evaluation.indicators.items())
        log.info("%s | %s", bar_time, readings)
        if evaluation.signal is None:
            return
        self.stats.signals += 1
        log.info("SIGNAL %s -- %s", evaluation.signal.side, evaluation.signal.reason)
        self._act(evaluation.signal, spec)

    def _reconcile(self, symbol: str) -> None:
        for trade in self.broker.drain_closed_trades():
            self.journal.record(trade)
            if self._day is not None and trade.time_close.date() == self._day:
                self._day_realized_pnl += trade.profit
            log.info(
                "CLOSED #%d %s %.2f -> %+.2f (%s)",
                trade.ticket,
                trade.side,
                trade.volume,
                trade.profit,
                trade.exit_reason,
            )
        positions = self.broker.positions(symbol)
        self._position = positions[0] if positions else None
        if len(positions) > self.config.risk.max_open_positions:
            log.error("position count exceeds configured cap; all new entries blocked")

    def _act(self, sig: Signal, spec: SymbolSpec) -> None:
        if self._position is not None:
            if self._position.side is sig.side:
                log.info("already %s; holding", self._position.side)
                return
            result = self.broker.close_position(self._position, comment=sig.reason)
            if not result.ok:
                self.stats.orders_rejected += 1
                log.error("close failed (%s); not opening reverse", result.comment)
                return
            self.stats.orders_closed += 1
            self._reconcile(self.config.trading.symbol)
            if self._position is not None:
                log.error("position remains open after close; standing down")
                return
        self._open(sig, spec)

    def _open(self, sig: Signal, spec: SymbolSpec) -> None:
        r = self.config.risk
        symbol = self.config.trading.symbol
        today = self._last_bar_time.date() if self._last_bar_time is not None else date.today()
        assert self._cap is not None
        if not self._cap.allows(today):
            self.stats.skipped_daily_cap += 1
            return
        open_count = len(self.broker.positions(symbol))
        loss_pct = (
            max(0.0, -self._day_realized_pnl) / self._day_start_balance * 100.0
            if self._day_start_balance > 0
            else 100.0
        )
        decision = self._risk_guard.check_entry(
            open_positions=open_count,
            trades_today=self._cap.count if self._cap.day == today else 0,
            daily_loss_percent=loss_pct,
        )
        if not decision.allowed:
            self.stats.skipped_risk_guard += 1
            log.warning("risk guard blocked entry: %s", decision.reason)
            return
        tick = self.broker.tick(symbol)
        if not spread_is_acceptable(tick, spec, r.max_spread_pips):
            self.stats.skipped_spread += 1
            log.info("spread %.2f exceeds configured limit; skipping", spread_pips(tick, spec))
            return
        account = self.broker.account()
        volume = position_size(
            mode=r.sizing,
            fixed_lot=r.fixed_lot,
            risk_percent=r.risk_percent,
            balance=account.balance,
            sl_pips=r.sl_pips,
            spec=spec,
        )
        if volume <= 0:
            log.warning("calculated volume below broker minimum; skipping")
            return
        entry = tick.price_for(sig.side)
        levels = stop_levels(entry, sig.side, spec, sl_pips=r.sl_pips, tp_pips=r.tp_pips)
        result = self.broker.open_position(
            symbol, sig.side, volume, sl=levels.sl, tp=levels.tp, comment=sig.reason
        )
        if not result.ok:
            self.stats.orders_rejected += 1
            log.error("open failed: %s", result.comment)
            return
        self.stats.orders_opened += 1
        self._cap.record(today)
        log.info(
            "OPENED %s %.2f %s at %.5f (ticket #%s)",
            sig.side,
            volume,
            symbol,
            result.price or entry,
            result.ticket,
        )
