"""End-to-end execution against the mock broker, with the real MCP client gated off."""

from __future__ import annotations

from decimal import Decimal

import pytest

from conftest import read_jsonl
from robinhood_agentic.audit_logger import AuditLogger
from robinhood_agentic.broker.mcp import McpBrokerClient, RealMcpDisabledError
from robinhood_agentic.broker.mock import MockRobinhoodClient
from robinhood_agentic.config import load_settings
from robinhood_agentic.executor import Executor
from robinhood_agentic.models import (
    PortfolioSnapshot,
    Position,
    Quote,
    Side,
)
from robinhood_agentic.risk import validate_trade
from robinhood_agentic.signals import parse_alert_row, to_trade_intent
from robinhood_agentic.sizing import compute_share_quantity


def test_full_buy_flow_writes_full_audit_trail(executor, buy_alert, settings, portfolio, now_utc):
    logs = executor.logger.log_dir

    signal_id = executor.ingest_signal(buy_alert)
    intent = to_trade_intent(buy_alert)
    limit_price = Decimal("72")

    qty = compute_share_quantity(
        account_value=portfolio.total_value,
        cash=portfolio.cash,
        limit_price=limit_price,
        stop_price=buy_alert.stop_loss,
    )
    assert qty >= 1

    result = validate_trade(
        intent, buy_alert, portfolio,
        settings=settings, now_utc=now_utc, positions=[],
        quantity=qty, limit_price=limit_price,
        logger=executor.logger,
        log_context=executor.log_context(signal_id, alert=buy_alert, portfolio=portfolio),
    )
    assert result.ok, [v.code for v in result.violations]

    draft = executor.build_draft(
        alert=buy_alert, symbol="TQQQ", side=Side.BUY,
        quantity=qty, limit_price=limit_price, portfolio=portfolio, signal_id=signal_id,
    )
    gate = executor.make_gate(draft, signal_id=signal_id)
    block = gate.submit(draft)
    assert "Approval required:" in block

    outcome = gate.confirm("APPROVE")
    assert outcome.executed
    order = outcome.result
    assert order.state == "filled"
    assert executor.broker.call_count("place_equity_order") == 1
    assert executor.broker.call_count("review_equity_order") == 1

    # Audit trail across the four workflow logs.
    assert read_jsonl(logs / "signals.jsonl"), "signal not logged"
    assert read_jsonl(logs / "risk_checks.jsonl"), "risk checks not logged"

    approvals = read_jsonl(logs / "approvals.jsonl")
    assert [e["event_type"] for e in approvals] == ["approval_request", "approval_response"]
    assert approvals[-1]["approval_status"] == "approved"

    order_events = [e["event_type"] for e in read_jsonl(logs / "orders.jsonl")]
    assert "order_prepared" in order_events
    assert "order_submitted" in order_events
    assert "order_result" in order_events
    # Prepared must precede submitted which must precede the result.
    assert order_events.index("order_prepared") < order_events.index("order_submitted")
    assert order_events.index("order_submitted") < order_events.index("order_result")


def test_flip_runs_two_approved_legs(journal_rows, settings, now_utc, tmp_path):
    alert = parse_alert_row(journal_rows["flip_to_sqqq"])
    intent = to_trade_intent(alert)
    assert intent.symbol == "TQQQ"  # sell leg
    assert intent.flip_to_symbol == "SQQQ"  # buy leg

    portfolio = PortfolioSnapshot(
        total_value=Decimal("10000"), cash=Decimal("4000"), buying_power=Decimal("4000")
    )
    broker = MockRobinhoodClient(
        portfolio=portfolio,
        positions=[Position("TQQQ", Decimal("12"), average_buy_price=Decimal("70"))],
        quotes={
            "TQQQ": Quote("TQQQ", Decimal("71.95"), Decimal("72.05"), Decimal("72.00")),
            "SQQQ": Quote("SQQQ", Decimal("20.10"), Decimal("20.20"), Decimal("20.15")),
        },
    )
    logger = AuditLogger(log_dir=tmp_path / "logs", run_id="flip-run", environment="dry_run")
    executor = Executor(
        settings=settings, broker=broker, logger=logger, account_number="RH-AGENTIC-TEST"
    )

    signal_id = executor.ingest_signal(alert)

    # Leg 1: sell the held TQQQ.
    sell_draft = executor.build_draft(
        alert=alert, symbol="TQQQ", side=Side.SELL,
        quantity=12, limit_price=Decimal("71.95"), portfolio=portfolio, signal_id=signal_id,
    )
    sell_gate = executor.make_gate(sell_draft, signal_id=signal_id)
    sell_gate.submit(sell_draft)
    sell_outcome = sell_gate.confirm("APPROVE")
    assert sell_outcome.executed

    # Leg 2: buy the SQQQ target (sized within limits after the sell freed cash).
    refreshed = broker.get_portfolio("RH-AGENTIC-TEST")
    buy_qty = compute_share_quantity(
        account_value=refreshed.total_value,
        cash=refreshed.cash,
        limit_price=Decimal("20.20"),
        stop_price=alert.stop_loss,
    )
    assert buy_qty >= 1
    buy_draft = executor.build_draft(
        alert=alert, symbol="SQQQ", side=Side.BUY,
        quantity=buy_qty, limit_price=Decimal("20.20"), portfolio=refreshed, signal_id=signal_id,
    )
    buy_gate = executor.make_gate(buy_draft, signal_id=signal_id)
    buy_gate.submit(buy_draft)
    buy_outcome = buy_gate.confirm("APPROVE")
    assert buy_outcome.executed

    assert broker.call_count("place_equity_order") == 2
    approvals = read_jsonl(tmp_path / "logs" / "approvals.jsonl")
    # Two request/response pairs.
    assert approvals.count({}) == 0
    assert sum(1 for e in approvals if e["event_type"] == "approval_request") == 2
    assert sum(1 for e in approvals if e["event_type"] == "approval_response") == 2

    order_results = [
        e for e in read_jsonl(tmp_path / "logs" / "orders.jsonl")
        if e["event_type"] == "order_result"
    ]
    assert len(order_results) == 2


def test_mcp_place_blocked_by_default():
    client = McpBrokerClient(load_settings({}))
    with pytest.raises(RealMcpDisabledError):
        client.place_equity_order(
            account_number="x", symbol="TQQQ", side=Side.BUY,
            order_type="limit", quantity=1, limit_price=Decimal("72"),
        )


def test_mcp_place_blocked_when_only_read_enabled():
    client = McpBrokerClient(load_settings({"ENABLE_REAL_MCP": "true"}))
    with pytest.raises(RealMcpDisabledError):
        client.place_equity_order(
            account_number="x", symbol="TQQQ", side=Side.BUY,
            order_type="limit", quantity=1, limit_price=Decimal("72"),
        )


def test_mcp_read_blocked_by_default():
    client = McpBrokerClient(load_settings({}))
    with pytest.raises(RealMcpDisabledError):
        client.get_portfolio("x")
