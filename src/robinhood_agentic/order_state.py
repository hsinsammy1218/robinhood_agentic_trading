"""Broker order lifecycle, stable execution identity, and in-flight records.

Submission is not execution. Unknown broker state is not failure and must not
cause a second logically distinct order.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Any, Optional

from .models import Side

# uuid5 namespace for deterministic Robinhood-compatible ref_ids.
_REF_NAMESPACE = uuid.UUID("8b7e0c2a-4d31-5f6a-9c8d-1e2f3a4b5c6d")


class OrderPhase(str, Enum):
    """Normalized brokerage lifecycle bucket."""

    NON_TERMINAL = "non_terminal"
    FILLED = "filled"
    TERMINAL_FAILURE = "terminal_failure"
    UNKNOWN = "unknown"


class ExecutionLeg(str, Enum):
    BUY = "BUY"
    SELL = "SELL"
    FLIP_CLOSE = "FLIP_CLOSE"
    FLIP_OPEN = "FLIP_OPEN"


class LegOutcome(str, Enum):
    FILLED = "filled"
    WORKING = "working"
    AMBIGUOUS = "ambiguous"
    REJECTED = "rejected"
    FAILED = "failed"
    RECONCILIATION_REQUIRED = "reconciliation_required"


# Broker/MCP strings observed or reasonably expected. Unknown values fail closed.
_NON_TERMINAL_STATES = frozenset(
    {
        "queued",
        "unconfirmed",
        "confirmed",
        "new",
        "open",
        "partially_filled",
        "partial",
        "pending",
        "submitted",
        "received",
        "untriggered",
        "queued_for_submission",
        "working",
        "pending_submit",
        "submit_ambiguous",
    }
)
_FILLED_STATES = frozenset({"filled", "executed"})
_TERMINAL_FAILURE_STATES = frozenset(
    {
        "rejected",
        "cancelled",
        "canceled",
        "failed",
        "expired",
        "voided",
        "failed_at_broker",
        "reconciliation_timeout",
        "reconciliation_required",
    }
)


def normalize_order_state(raw: str | None) -> OrderPhase:
    """Map a broker state string to a phase. Unknown → UNKNOWN (fail closed)."""

    if raw is None or str(raw).strip() == "":
        return OrderPhase.UNKNOWN
    key = str(raw).strip().lower()
    if key in _FILLED_STATES:
        return OrderPhase.FILLED
    if key in _TERMINAL_FAILURE_STATES:
        return OrderPhase.TERMINAL_FAILURE
    if key in _NON_TERMINAL_STATES:
        return OrderPhase.NON_TERMINAL
    return OrderPhase.UNKNOWN


def execution_key(*, signal_id: str, leg: ExecutionLeg | str, symbol: str) -> str:
    """Stable logical identity for one brokerage order (not one network attempt)."""

    leg_value = leg.value if isinstance(leg, ExecutionLeg) else str(leg)
    return f"{signal_id}:{leg_value}:{symbol.strip().upper()}"


def stable_ref_id(key: str) -> str:
    """Deterministic UUID suitable for Robinhood ``ref_id`` idempotency."""

    return str(uuid.uuid5(_REF_NAMESPACE, f"robinhood-agentic:{key}"))


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class InFlightOrder:
    """Persisted working/ambiguous order. Survives ``--once`` process restarts."""

    signal_id: str
    execution_key: str
    ref_id: str
    symbol: str
    side: str
    quantity: int
    limit_price: str
    leg: str
    fingerprint: str
    is_new_entry: bool
    submit_attempted: bool = False
    broker_order_id: str = ""
    filled_quantity: int = 0
    broker_state: str = "pending_submit"
    phase: str = OrderPhase.NON_TERMINAL.value
    submitted_at: str = ""
    poll_count: int = 0
    row_index: Optional[int] = None
    flip_buy_symbol: str = ""
    row: Optional[dict[str, Any]] = None
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "signal_id": self.signal_id,
            "execution_key": self.execution_key,
            "ref_id": self.ref_id,
            "symbol": self.symbol,
            "side": self.side,
            "quantity": self.quantity,
            "limit_price": self.limit_price,
            "leg": self.leg,
            "fingerprint": self.fingerprint,
            "is_new_entry": self.is_new_entry,
            "submit_attempted": self.submit_attempted,
            "broker_order_id": self.broker_order_id,
            "filled_quantity": self.filled_quantity,
            "broker_state": self.broker_state,
            "phase": self.phase,
            "submitted_at": self.submitted_at,
            "poll_count": self.poll_count,
            "row_index": self.row_index,
            "flip_buy_symbol": self.flip_buy_symbol,
            "row": self.row,
            "extra": self.extra,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "InFlightOrder":
        return cls(
            signal_id=str(data.get("signal_id") or ""),
            execution_key=str(data.get("execution_key") or ""),
            ref_id=str(data.get("ref_id") or ""),
            symbol=str(data.get("symbol") or ""),
            side=str(data.get("side") or ""),
            quantity=int(data.get("quantity") or 0),
            limit_price=str(data.get("limit_price") or "0"),
            leg=str(data.get("leg") or ""),
            fingerprint=str(data.get("fingerprint") or ""),
            is_new_entry=bool(data.get("is_new_entry")),
            submit_attempted=bool(data.get("submit_attempted")),
            broker_order_id=str(data.get("broker_order_id") or ""),
            filled_quantity=int(data.get("filled_quantity") or 0),
            broker_state=str(data.get("broker_state") or "pending_submit"),
            phase=str(data.get("phase") or OrderPhase.NON_TERMINAL.value),
            submitted_at=str(data.get("submitted_at") or ""),
            poll_count=int(data.get("poll_count") or 0),
            row_index=data.get("row_index") if data.get("row_index") is not None else None,
            flip_buy_symbol=str(data.get("flip_buy_symbol") or ""),
            row=data.get("row") if isinstance(data.get("row"), dict) else None,
            extra=data.get("extra") if isinstance(data.get("extra"), dict) else {},
        )

    @property
    def side_enum(self) -> Side:
        return Side.BUY if str(self.side).lower() == "buy" else Side.SELL

    @property
    def requested_quantity(self) -> int:
        return self.quantity

    def is_full_fill(self) -> bool:
        return (
            normalize_order_state(self.broker_state) == OrderPhase.FILLED
            and self.filled_quantity >= self.quantity
            and self.quantity >= 1
        )


class AmbiguousOrderSubmitError(RuntimeError):
    """Place was attempted; broker acceptance is unknown. Do not resubmit."""

    def __init__(self, message: str, *, ref_id: str, execution_key: str) -> None:
        super().__init__(message)
        self.ref_id = ref_id
        self.execution_key = execution_key


def classify_place_exception(exc: BaseException) -> str:
    """Return ``ambiguous`` or ``definite`` for an error during/after place."""

    name = type(exc).__name__.lower()
    text = str(exc).lower()
    definite_names = (
        "realmcpdisablederror",
        "loggingunavailableerror",
        "orderrejectederror",
        "nonlimitordererror",
        "invalidstoperror",
        "stateintegrityerror",
        "configerror",
    )
    if name in definite_names:
        return "definite"
    if "timeout" in name or "timeout" in text:
        return "ambiguous"
    if "connection" in name or "transport" in name:
        return "ambiguous"
    if isinstance(exc, (TimeoutError, ConnectionError, OSError)):
        return "ambiguous"
    # Fail closed: an error after the write may have been accepted.
    return "ambiguous"
