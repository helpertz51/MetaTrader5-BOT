"""Typed TOML configuration with ICT/SMC strategy selection."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, fields, is_dataclass, replace
from pathlib import Path
from typing import Any, TypeVar

from mt5bot.errors import ConfigError
from mt5bot.models import SymbolSpec, Timeframe
from mt5bot.strategy import RsiSmaStrategy, TrendFilter
from mt5bot.strategy.base import Strategy

T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class TradingConfig:
    symbol: str = "EURUSD"
    timeframe: str = "M15"
    magic: int = 234000
    deviation: int = 20
    poll_seconds: int | None = None


@dataclass(frozen=True, slots=True)
class StrategyConfig:
    name: str = "ict-smc"
    rsi_period: int = 14
    sma_period: int = 12
    oversold: float = 30.0
    overbought: float = 70.0
    trend_filter: str = "aligned"
    require_cross: bool = False
    snapshot_file: str = "smc_snapshot.json"
    minimum_score: int = 3
    macd_fast: int = 12
    macd_slow: int = 26
    macd_signal: int = 9


@dataclass(frozen=True, slots=True)
class RiskConfig:
    sl_pips: float = 25.0
    tp_pips: float = 50.0
    sizing: str = "risk"
    fixed_lot: float = 0.01
    risk_percent: float = 1.0
    max_spread_pips: float | None = 3.0
    max_trades_per_day: int = 5
    max_open_positions: int = 1
    max_daily_loss_percent: float = 3.0


@dataclass(frozen=True, slots=True)
class TerminalConfig:
    path: str | None = None
    login: int | None = None
    password: str | None = None
    server: str | None = None


@dataclass(frozen=True, slots=True)
class SymbolConfig:
    digits: int = 5
    point: float = 0.00001
    volume_min: float = 0.01
    volume_max: float = 100.0
    volume_step: float = 0.01
    trade_tick_value: float = 1.0
    trade_tick_size: float = 0.00001
    trade_stops_level: int = 0
    contract_size: float = 100000.0


@dataclass(frozen=True, slots=True)
class BacktestConfig:
    balance: float = 10000.0
    spread_pips: float = 1.0
    slippage_pips: float = 0.0
    commission_per_lot: float = 0.0


@dataclass(frozen=True, slots=True)
class Config:
    trading: TradingConfig = TradingConfig()
    strategy: StrategyConfig = StrategyConfig()
    risk: RiskConfig = RiskConfig()
    terminal: TerminalConfig = TerminalConfig()
    symbol: SymbolConfig = SymbolConfig()
    backtest: BacktestConfig = BacktestConfig()
    log_level: str = "INFO"
    log_dir: str | None = "logs"
    journal_path: str | None = "journal.csv"

    @property
    def timeframe(self) -> Timeframe:
        return Timeframe.parse(self.trading.timeframe)

    @property
    def poll_seconds(self) -> int:
        return (
            max(1, self.trading.poll_seconds)
            if self.trading.poll_seconds is not None
            else max(5, min(60, self.timeframe.seconds // 15))
        )

    def symbol_spec(self) -> SymbolSpec:
        c = self.symbol
        return SymbolSpec(
            symbol=self.trading.symbol,
            digits=c.digits,
            point=c.point,
            volume_min=c.volume_min,
            volume_max=c.volume_max,
            volume_step=c.volume_step,
            trade_tick_value=c.trade_tick_value,
            trade_tick_size=c.trade_tick_size,
            trade_stops_level=c.trade_stops_level,
            contract_size=c.contract_size,
        )

    def build_strategy(self) -> Strategy:
        s = self.strategy
        if s.name == "ict-smc":
            from mt5bot.strategy.ict_smc import IctSmcStrategy

            try:
                return IctSmcStrategy(
                    symbol=self.trading.symbol,
                    timeframe=self.trading.timeframe,
                    snapshot_file=s.snapshot_file,
                    minimum_score=s.minimum_score,
                    macd_fast=s.macd_fast,
                    macd_slow=s.macd_slow,
                    macd_signal=s.macd_signal,
                )
            except ValueError as exc:
                raise ConfigError(str(exc)) from exc
        if s.name == "rsi-sma":
            try:
                trend = TrendFilter(s.trend_filter)
                return RsiSmaStrategy(
                    rsi_period=s.rsi_period,
                    sma_period=s.sma_period,
                    oversold=s.oversold,
                    overbought=s.overbought,
                    trend_filter=trend,
                    require_cross=s.require_cross,
                )
            except ValueError as exc:
                raise ConfigError(str(exc)) from exc
        raise ConfigError("strategy.name must be 'ict-smc' or 'rsi-sma'")

    def validate(self) -> None:
        try:
            Timeframe.parse(self.trading.timeframe)
        except ValueError as exc:
            raise ConfigError(str(exc)) from exc
        if self.risk.sizing not in ("risk", "fixed"):
            raise ConfigError("risk.sizing must be 'risk' or 'fixed'")
        if self.risk.sl_pips <= 0 or self.risk.tp_pips <= 0:
            raise ConfigError("SL and TP must be positive")
        if not 0 < self.risk.risk_percent <= 100:
            raise ConfigError("risk_percent must be in (0,100]")
        if self.risk.max_trades_per_day < 1 or self.risk.max_open_positions < 1:
            raise ConfigError("trade/position limits must be >= 1")
        if not 0 < self.risk.max_daily_loss_percent <= 100:
            raise ConfigError("max_daily_loss_percent must be in (0,100]")
        self.build_strategy()

    @classmethod
    def load(cls, path: str | Path | None = None) -> Config:
        data: dict[str, Any] = {}
        if path is not None:
            p = Path(path)
            if not p.is_file():
                raise ConfigError(f"config file not found: {p}")
            try:
                data = tomllib.loads(p.read_text(encoding="utf-8"))
            except tomllib.TOMLDecodeError as exc:
                raise ConfigError(f"{p} is not valid TOML: {exc}") from exc
        config = _build(cls, data, where="config")
        env = {
            k: os.environ.get("MT5_" + k.upper()) for k in ("path", "login", "password", "server")
        }
        if any(env.values()):
            login = config.terminal.login
            if env["login"]:
                try:
                    login = int(env["login"])
                except ValueError:
                    raise ConfigError("MT5_LOGIN must be a number") from None
            config = replace(
                config,
                terminal=TerminalConfig(
                    path=env["path"] or config.terminal.path,
                    login=login,
                    password=env["password"] or config.terminal.password,
                    server=env["server"] or config.terminal.server,
                ),
            )
        return config


def _build(target: type[T], data: dict[str, Any], *, where: str) -> T:
    assert is_dataclass(target)
    known = {f.name: f for f in fields(target)}
    unknown = set(data) - set(known)
    if unknown:
        raise ConfigError(f"unknown {where} key(s): {', '.join(sorted(unknown))}")
    nested = {
        "trading": TradingConfig,
        "strategy": StrategyConfig,
        "risk": RiskConfig,
        "terminal": TerminalConfig,
        "symbol": SymbolConfig,
        "backtest": BacktestConfig,
    }
    kwargs: dict[str, Any] = {}
    for name, value in data.items():
        sub = nested.get(name) if target is Config else None
        if sub:
            if not isinstance(value, dict):
                raise ConfigError(f"{where}.{name} must be a table")
            kwargs[name] = _build(sub, value, where=f"{where}.{name}")
        else:
            kwargs[name] = value
    try:
        return target(**kwargs)
    except TypeError as exc:
        raise ConfigError(f"invalid {where}: {exc}") from exc
