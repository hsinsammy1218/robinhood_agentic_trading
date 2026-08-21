"""Dataclasses and enums shared across the broker-assistant.

Money values use :class:`decimal.Decimal` to avoid binary float rounding. The signal pipeline
turns a journal row into a :class:`ParsedAlert`, then a :class:`TradeIntent`, then an
:class:`OrderDraft` once sizing and validation pass.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Optional


class Signal(str, Enum):
    BUY = "BUY"
    SELL = "SELL"
    FLIP = "FLIP"
    CASH = "CASH"


class Action(str, Enum):
    """Concrete broker-facing action derived from a signal."""

    OPEN_LONG = "open_long"
    CLOSE_POSITION = "close_position"
    FLIP_TO = "flip_to"
    NO_TRADE = "no_trade"


class Side(str, Enum):
    BUY = "buy"
    SELL = "sell"


class ReconcileStatus(str, Enum):
    RECONCILED = "reconciled"
    STATE_STALE = "state_stale"
    BROKER_MISMATCH = "broker_mismatch"


@dataclass(frozen=True)
class ParsedAlert:
    """A single signal parsed from the bot's journal/CSV row."""

    timestamp_utc: datetime
    signal: Signal
    symbol: str  # execution symbol from the journal (TQQQ / SQQQ); may be context-only for CASH
    confidence: int
    bull_score: float
    bear_score: float
    regime: str
    qqq_trend_reason: str
    # Journal stop/TP are signal-engine QQQ reference levels, not executable
    # TQQQ/SQQQ protective prices. Do not pass these into ETF share sizing.
    stop_loss: Optional[Decimal]
    take_profit: Optional[Decimal]
    stretch_take_profit: Optional[Decimal]
    entry_zone_low: Optional[Decimal]
    entry_zone_high: Optional[Decimal]
    max_hold_date: str
    notes: str
    signal_quality: str = ""
    # Optional journal column: instrument-correct TQQQ/SQQQ stop. Ignored unless
    # it validates as a long stop versus the live ETF limit.
    etf_stop_price: Optional[Decimal] = None

    @property
    def signal_stop_price(self) -> Optional[Decimal]:
        """QQQ-denominated signal stop; not an ETF executable stop."""

        return self.stop_loss

    @property
    def signal_take_profit_price(self) -> Optional[Decimal]:
        """QQQ-denominated signal take-profit; not an ETF executable target."""

        return self.take_profit

    @property
    def is_actionable(self) -> bool:
        """True only for BUY, SELL, FLIP (mirrors the bot's actionable filter)."""

        return self.signal in (Signal.BUY, Signal.SELL, Signal.FLIP)

    @property
    def blackout_in_notes(self) -> bool:
        """Heuristic blackout detection from the bot's note wording."""

        text = (self.notes or "").lower()
        return "event-risk" in text or "event risk" in text or "blackout" in text or "blocked" in text


@dataclass(frozen=True)
class TradeIntent:
    """What the assistant intends to do with a parsed alert.

    FLIP produces two legs: close the current symbol then open ``flip_to_symbol``.
    """

    action: Action
    symbol: Optional[str]
    flip_to_symbol: Optional[str] = None

    @property
    def is_trade(self) -> bool:
        return self.action != Action.NO_TRADE


@dataclass(frozen=True)
class Position:
    symbol: str
    quantity: Decimal
    average_buy_price: Optional[Decimal] = None


@dataclass(frozen=True)
class Quote:
    symbol: str
    bid_price: Decimal
    ask_price: Decimal
    last_trade_price: Decimal


@dataclass(frozen=True)
class PortfolioSnapshot:
    total_value: Decimal
    cash: Decimal
    buying_power: Decimal  # unleveraged buying power only (no margin)


@dataclass(frozen=True)
class PnLWindow:
    span: str
    realized_pnl: Decimal


@dataclass(frozen=True)
class PositionState:
    """Mirror of the bot's position_state.json."""

    symbol: Optional[str]
    entry_price: Optional[Decimal]
    entry_time: Optional[str]
    last_signal: Optional[str]
    updated_at: Optional[str]

    @property
    def is_flat(self) -> bool:
        return not self.symbol


@dataclass(frozen=True)
class ReconcileResult:
    status: ReconcileStatus
    reason: str
    needs_manual_update: bool


@dataclass(frozen=True)
class Violation:
    code: str
    message: str


@dataclass(frozen=True)
class ValidationResult:
    ok: bool
    checks: list["RiskCheck"] = field(default_factory=list)
    violations: list[Violation] = field(default_factory=list)

    @property
    def rejection_reason(self) -> Optional[str]:
        if self.violations:
            return self.violations[0].code
        return None


@dataclass(frozen=True)
class RiskCheck:
    """Outcome of a single risk rule."""

    name: str
    passed: bool
    detail: str = ""


@dataclass(frozen=True)
class OrderDraft:
    """A fully-sized, ready-to-review limit order."""

    symbol: str
    side: Side
    quantity: int
    limit_price: Decimal
    stop_loss: Optional[Decimal]
    take_profit: Optional[Decimal]
    account_value: Decimal
    allocation_pct: Decimal
    signal: Signal
    confidence: int
    regime: str
    reason: str
    order_type: str = "limit"

    @property
    def notional(self) -> Decimal:
        return self.limit_price * Decimal(self.quantity)


@dataclass(frozen=True)
class ReviewResult:
    symbol: str
    side: Side
    quantity: int
    limit_price: Decimal
    quote: Quote
    order_checks: dict
    market_data_disclosure: str = ""


@dataclass(frozen=True)
class OrderResult:
    order_id: str
    symbol: str
    side: Side
    quantity: int
    limit_price: Decimal
    state: str
    raw: dict = field(default_factory=dict)
    filled_quantity: int = 0
    ref_id: str = ""
