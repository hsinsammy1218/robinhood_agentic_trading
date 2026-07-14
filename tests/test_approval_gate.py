"""Approval-gate enforcement: only an exact APPROVE places an order."""

from __future__ import annotations

from decimal import Decimal

import pytest

from robinhood_agentic.approval import (
    ApprovalGate,
    ApprovalStatus,
    format_approval_block,
)
from robinhood_agentic.models import OrderDraft, Side, Signal


def _draft() -> OrderDraft:
    return OrderDraft(
        symbol="TQQQ",
        side=Side.BUY,
        quantity=13,
        limit_price=Decimal("72.00"),
        stop_loss=Decimal("66.93"),
        take_profit=Decimal("82.16"),
        account_value=Decimal("10000"),
        allocation_pct=Decimal("0.0936"),
        signal=Signal.BUY,
        confidence=88,
        regime="trend_up",
        reason="Bullish QQQ setup.",
    )


def test_approval_block_contains_required_fields():
    block = format_approval_block(_draft())
    for needle in (
        "Approval required:",
        "Signal: BUY TQQQ",
        "Action: Buy 13",
        "Ticker: TQQQ",
        "Limit price: $72.00",
        "Max account allocation: 9.36%",
        "Stop loss: $66.93",
        "Take profit: $82.16",
        "Reason: Bullish QQQ setup.",
        "Reply APPROVE to place the order or REJECT to cancel.",
    ):
        assert needle in block


def test_exact_approve_executes_once():
    calls = []
    gate = ApprovalGate(on_approve=lambda d: calls.append(d))
    gate.submit(_draft())
    outcome = gate.confirm("APPROVE")
    assert outcome.executed
    assert outcome.status == ApprovalStatus.APPROVED
    assert len(calls) == 1


def test_approve_with_surrounding_whitespace_executes():
    calls = []
    gate = ApprovalGate(on_approve=lambda d: calls.append(d))
    gate.submit(_draft())
    outcome = gate.confirm("  APPROVE  ")
    assert outcome.executed
    assert len(calls) == 1


@pytest.mark.parametrize("token", ["approve", "Approve", "REJECT", "", "yes", "APPROVE please"])
def test_non_exact_tokens_do_not_execute(token):
    calls = []
    gate = ApprovalGate(on_approve=lambda d: calls.append(d))
    gate.submit(_draft())
    outcome = gate.confirm(token)
    assert not outcome.executed
    assert outcome.status == ApprovalStatus.REJECTED
    assert calls == []


def test_place_not_called_without_confirmation(mock_broker):
    gate = ApprovalGate(
        on_approve=lambda d: mock_broker.place_equity_order(
            account_number="RH-AGENTIC-TEST",
            symbol=d.symbol,
            side=d.side,
            order_type="limit",
            quantity=d.quantity,
            limit_price=d.limit_price,
        )
    )
    gate.submit(_draft())
    # No confirm call at all.
    assert mock_broker.call_count("place_equity_order") == 0


def test_approve_without_pending_draft_does_not_execute():
    calls = []
    gate = ApprovalGate(on_approve=lambda d: calls.append(d))
    outcome = gate.confirm("APPROVE")
    assert not outcome.executed
    assert outcome.status == ApprovalStatus.REJECTED
    assert calls == []
