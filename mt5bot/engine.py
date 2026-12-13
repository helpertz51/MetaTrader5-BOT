"""Closed-bar trading engine with enforced independent risk guard."""

from __future__ import annotations

import json
import logging
import os
import signal
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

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
    _paused: bool = False
    _control_path: Path = field(default_factory=lambda: Path.cwd() / 'bot_control.json')
    _status_path: Path = field(default_factory=lambda: Path.cwd() / 'bot_status.json')
    _position: Position | None = None
    _last_bar_time: pd.Timestamp | None = None
    _cap: _DailyCap | None = None
    _risk_guard: RiskGuard = field(init=False)
    _day: date | None = None
    _day_start_balance: float = 0.0
    _day_realized_pnl: float = 0.0
    _last_signal: dict[str, object] | None = None
    _pending_signal: Signal | None = None
    _pending_signal_id: str | None = None
    _pending_spec: SymbolSpec | None = None
    _pending_preview: dict[str, object] | None = None
    _last_control_at: str | None = None
    _daily_drawdown_percent: float = 0.0
    _daily_loss_halted: bool = False
    _last_status_write_monotonic: float = 0.0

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

    def request_pause(self) -> None:
        self._paused = True

    def request_resume(self) -> None:
        self._paused = False

    def _control(self) -> None:
        try:
            command = json.loads(self._control_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return
        action = command.get("command")
        command_at = str(command.get("at", ""))
        if command_at and command_at == self._last_control_at:
            return
        if command_at:
            self._last_control_at = command_at
        if action == "PAUSE":
            self.request_pause()
        elif action == "RESUME":
            self.request_resume()
        elif action == "STOP":
            self.request_stop()
        elif action in ("APPROVE", "DENY"):
            signal_id = str(command.get("signal_id", ""))
            if self._pending_signal is not None and signal_id == self._pending_signal_id:
                if action == "APPROVE" and self._pending_spec is not None:
                    if self.broker.positions(self.config.trading.symbol):
                        log.warning("manual approval ignored: an existing position is open")
                    else:
                        self._open(self._pending_signal, self._pending_spec)
                self._pending_signal = None
                self._pending_signal_id = None
                self._pending_spec = None
                self._pending_preview = None

    def _write_status(self, state: str) -> None:
        # Dashboard telemetry is intentionally throttled; replay/backtest can
        # process thousands of bars per second and must not perform thousands
        # of synchronous disk writes. Terminal states are always flushed.
        now = time.monotonic()
        if state == "RUNNING" and now - self._last_status_write_monotonic < 1.0:
            return
        self._last_status_write_monotonic = now
        try:
            account = self.broker.account()
            positions = self.broker.positions(self.config.trading.symbol)
            floating_pnl = sum(p.profit for p in positions)
            drawdown = (
                max(0.0, (self._day_start_balance - account.equity) / self._day_start_balance * 100.0)
                if self._day_start_balance > 0 else 0.0
            )
            self._daily_drawdown_percent = drawdown
            if drawdown >= self.config.risk.max_daily_loss_percent:
                self._daily_loss_halted = True
            payload = {
                "state": state, "updated_at": datetime.now().isoformat(timespec="seconds"),
                "symbol": self.config.trading.symbol, "timeframe": self.config.trading.timeframe,
                "strategy": self.strategy.describe(),
                "balance": account.balance, "equity": account.equity,
                "currency": account.currency, "login": account.login, "server": account.server,
                "positions": len(positions), "floating_pnl": floating_pnl,
                "daily_drawdown_percent": drawdown,
                "daily_loss_limit_percent": self.config.risk.max_daily_loss_percent,
                "daily_loss_halted": self._daily_loss_halted,
                "last_signal": self._last_signal,
                "pending_signal": (
                    {"id": self._pending_signal_id, "side": self._pending_signal.side.value,
                     "reason": self._pending_signal.reason,
                     "preview": self._pending_preview or {}}
                    if self._pending_signal is not None else None
                ),
                "execution_mode": os.environ.get("MT5BOT_EXECUTION_MODE", "auto").lower(),
                "stats": {
                    "cycles": self.stats.cycles, "bars": self.stats.bars_processed,
                    "signals": self.stats.signals, "orders_opened": self.stats.orders_opened,
                    "orders_closed": self.stats.orders_closed, "rejected": self.stats.orders_rejected,
                    "errors": self.stats.errors,
                },
            }
            # A fixed .tmp name can collide with another engine instance or
            # be held briefly by Windows scanners. Use a per-process unique
            # temp file and retry atomic replacement on transient sharing locks.
            tmp = self._status_path.with_name(
                f"{self._status_path.stem}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
            )
            try:
                tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
                last_error: OSError | None = None
                for attempt in range(5):
                    try:
                        os.replace(tmp, self._status_path)
                        last_error = None
                        break
                    except PermissionError as exc:
                        last_error = exc
                        time.sleep(0.05 * (attempt + 1))
                if last_error is not None:
                    raise last_error
            finally:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
        except Exception:
            log.exception("could not publish dashboard status")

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
            self._write_status("STOPPED")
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
                "Exiting with %s %.2f %s still open (ticket #%d); broker SL/TP remain active",
                self._position.side,
                self._position.volume,
                self._position.symbol,
                self._position.ticket,
            )

    def _loop(self, spec: SymbolSpec, max_cycles: int | None) -> None:
        consecutive = 0
        while not self._stop:
            self._control()
            if self._stop:
                break
            if self._paused:
                self._write_status("PAUSED")
                self.sleep(min(max(self.config.poll_seconds, 1), 2))
                continue
            self._write_status("RUNNING")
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
                self.sleep(min(self.config.poll_seconds * 2**consecutive, MAX_BACKOFF_SECONDS))
                continue
            consecutive = 0
            self._write_status("RUNNING")
            self.sleep(self.config.poll_seconds)

    def _roll_day(self, when: date) -> None:
        if self._day != when:
            self._day = when
            self._day_realized_pnl = 0.0
            self._day_start_balance = self.broker.account().balance
            self._daily_loss_halted = False
            self._daily_drawdown_percent = 0.0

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
        self._last_signal = {
            "time": bar_time.isoformat(),
            "side": evaluation.signal.side.value if evaluation.signal else "NONE",
            "reason": evaluation.signal.reason if evaluation.signal else "No trade signal",
            "indicators": {k: float(v) for k, v in evaluation.indicators.items()},
        }
        if evaluation.signal is not None:
            self._last_signal["trade_preview"] = self._trade_preview(evaluation.signal, spec)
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
        mode = os.environ.get("MT5BOT_EXECUTION_MODE", "auto").strip().lower()
        if mode == "signal":
            log.info("SIGNAL-ONLY mode: no order sent")
            return
        if mode == "manual":
            if self._pending_signal is None:
                self._pending_signal = sig
                self._pending_spec = spec
                self._pending_signal_id = f"{self._last_bar_time.isoformat()}:{sig.side.value}"
                self._pending_preview = self._trade_preview(sig, spec)
                log.info("MANUAL APPROVAL REQUIRED: %s (%s)", sig.side, self._pending_signal_id)
            return
        if mode != "auto":
            log.error("unknown MT5BOT_EXECUTION_MODE=%r; blocking order", mode)
            return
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

    def _trade_preview(self, sig: Signal, spec: SymbolSpec) -> dict[str, object]:
        """Build a broker-quoted, non-executing preview for dashboard approval.

        The preview is informational only. _open() fetches a fresh tick and
        recalculates volume/stops again after approval, so a stale dashboard
        quote is never submitted as an order price.
        """
        r = self.config.risk
        account = self.broker.account()
        tick = self.broker.tick(self.config.trading.symbol)
        entry = tick.price_for(sig.side)
        volume = position_size(
            mode=r.sizing,
            fixed_lot=r.fixed_lot,
            risk_percent=r.risk_percent,
            balance=account.balance,
            sl_pips=r.sl_pips,
            spec=spec,
        )
        levels = stop_levels(entry, sig.side, spec, sl_pips=r.sl_pips, tp_pips=r.tp_pips)
        risk_amount = None
        reward_amount = None
        if volume > 0 and spec.trade_tick_size > 0 and spec.trade_tick_value > 0:
            risk_ticks = abs(entry - float(levels.sl)) / spec.trade_tick_size if levels.sl is not None else 0.0
            reward_ticks = abs(float(levels.tp) - entry) / spec.trade_tick_size if levels.tp is not None else 0.0
            risk_amount = risk_ticks * spec.trade_tick_value * volume
            reward_amount = reward_ticks * spec.trade_tick_value * volume
        return {
            "symbol": self.config.trading.symbol,
            "side": sig.side.value,
            "quote_time": tick.time.isoformat(),
            "bid": tick.bid,
            "ask": tick.ask,
            "entry": entry,
            "stop_loss": levels.sl,
            "take_profit": levels.tp,
            "sl_distance_pips": r.sl_pips,
            "tp_distance_pips": r.tp_pips,
            "volume_lots": volume,
            "risk_percent_configured": r.risk_percent,
            "estimated_risk_money": risk_amount,
            "estimated_reward_money": reward_amount,
            "currency": account.currency,
            "spread_pips": spread_pips(tick, spec),
            "spread_acceptable": spread_is_acceptable(tick, spec, r.max_spread_pips),
            "volume_valid": volume > 0,
            "stops_widened_by_broker_minimum": levels.widened,
        }

    def _open(self, sig: Signal, spec: SymbolSpec) -> None:
        r = self.config.risk
        symbol = self.config.trading.symbol
        today = self._last_bar_time.date() if self._last_bar_time is not None else date.today()
        assert self._cap is not None
        if not self._cap.allows(today):
            self.stats.skipped_daily_cap += 1
            return
        open_count = len(self.broker.positions(symbol))
        # Equity includes both realised and floating P/L. This prevents the
        # bot from opening fresh risk after an open position breaches the daily
        # loss budget, even before that position is closed.
        account = self.broker.account()
        loss_pct = (
            max(0.0, self._day_start_balance - account.equity) / self._day_start_balance * 100.0
            if self._day_start_balance > 0 else 100.0
        )
        self._daily_drawdown_percent = loss_pct
        if loss_pct >= r.max_daily_loss_percent:
            self._daily_loss_halted = True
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
        if self._daily_loss_halted:
            self.stats.skipped_risk_guard += 1
            log.error("daily equity drawdown limit reached; new entries halted for today")
            return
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
