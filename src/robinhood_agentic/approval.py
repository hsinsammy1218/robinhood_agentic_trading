"""Approval gate.

No order reaches the broker without an exact ``APPROVE`` reply. ``format_approval_block`` renders
the human-facing approval request in the required format; ``ApprovalGate`` holds the pending draft
and only invokes the execute callback when ``confirm`` receives exactly ``"APPROVE"`` (after
stripping surrounding whitespace). Anything else - lowercase ``approve``, ``REJECT``, an empty
string - cancels and never calls the broker.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from typing import Any, Callable, Optional

from .models import OrderDraft, Side, Signal

APPROVE_TOKEN = "APPROVE"
REJECT_TOKEN = "REJECT"


class ApprovalStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


def _signal_label(draft: OrderDraft) -> str:
    if draft.signal == Signal.BUY:
        return f"BUY {draft.symbol}"
    if draft.signal == Signal.FLIP:
        return f"FLIP -> {draft.symbol}"
    return draft.signal.value


def format_approval_block(draft: OrderDraft, *, preview: bool = False) -> str:
    """Render the approval request exactly in the required format."""

    side_word = "Buy" if draft.side == Side.BUY else "Sell"
    allocation_pct = (draft.allocation_pct * 100).quantize(Decimal("0.01"))
    stop = f"${draft.stop_loss}" if draft.stop_loss is not None else "n/a"
    take = f"${draft.take_profit}" if draft.take_profit is not None else "n/a"
    heading = "Dry-run preview" if preview else "Approval required"
    footer = ("Preview only. No order will be sent." if preview else
              "Reply APPROVE to place the order or REJECT to cancel.")
    return (
        f"{heading}:\n"
        f"Signal: {_signal_label(draft)}\n"
        f"Action: {side_word} {draft.quantity}\n"
        f"Ticker: {draft.symbol}\n"
        f"Limit price: ${draft.limit_price}\n"
        f"Max account allocation: {allocation_pct}%\n"
        f"Stop loss: {stop}\n"
        f"Take profit: {take}\n"
        f"Reason: {draft.reason}\n\n"
        f"{footer}"
    )


@dataclass
class ApprovalOutcome:
    status: ApprovalStatus
    executed: bool
    result: Any = None


class ApprovalGate:
    """Single-pending-order approval gate."""

    def __init__(
        self,
        on_approve: Callable[[OrderDraft], Any],
        *,
        logger=None,
        log_context: Optional[dict] = None,
    ) -> None:
        self._on_approve = on_approve
        self._logger = logger
        self._log_context = log_context or {}
        self._pending: Optional[OrderDraft] = None

    @property
    def pending(self) -> Optional[OrderDraft]:
        return self._pending

    def submit(self, draft: OrderDraft) -> str:
        """Register ``draft`` as pending and return the approval block to show the user."""

        self._pending = draft
        block = format_approval_block(draft)
        if self._logger is not None:
            event = dict(self._log_context)
            event.update(
                {
                    "ticker": draft.symbol,
                    "action": draft.side.value,
                    "limit_price": draft.limit_price,
                    "stop_loss": draft.stop_loss,
                    "take_profit": draft.take_profit,
                    "allocation_pct": draft.allocation_pct,
                    "confidence": draft.confidence,
                    "regime": draft.regime,
                    "approval_status": ApprovalStatus.PENDING.value,
                    "raw_payload_redacted": {"approval_block": block},
                }
            )
            self._logger.log_approval_request(event)
        return block

    def confirm(self, token: str) -> ApprovalOutcome:
        """Resolve the pending order. Only an exact ``APPROVE`` executes."""

        draft = self._pending
        token_approved = isinstance(token, str) and token.strip() == APPROVE_TOKEN
        can_execute = token_approved and draft is not None
        status = ApprovalStatus.APPROVED if can_execute else ApprovalStatus.REJECTED

        result = None
        executed = False
        if can_execute:
            result = self._on_approve(draft)
            executed = True

        if self._logger is not None:
            event = dict(self._log_context)
            event.update(
                {
                    "ticker": draft.symbol if draft else None,
                    "approval_status": status.value,
                    "raw_payload_redacted": {"reply": token},
                }
            )
            self._logger.log_approval_response(event)

        self._pending = None
        return ApprovalOutcome(status=status, executed=executed, result=result)
