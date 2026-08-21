"""Production-safety regressions: live latches, ref_id, order lifecycle, stale FLIP."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from robinhood_agentic.audit_logger import AuditLogger, LoggingUnavailableError
from robinhood_agentic.broker.mcp import McpBrokerClient, RealMcpDisabledError
from robinhood_agentic.broker.mcp_transport import CallableMcpTransport
from robinhood_agentic.broker.mock import MockRobinhoodClient
from robinhood_agentic.config import load_settings
from robinhood_agentic.executor import Executor
from robinhood_agentic.models import (
    OrderDraft,
    PortfolioSnapshot,
    Position,
    Quote,
    Side,
    Signal,
    ValidationResult,
)
from robinhood_agentic.order_state import execution_key, stable_ref_id
from robinhood_agentic.persistence import StateIntegrityError
from robinhood_agentic.risk import validate_trade
from robinhood_agentic.runner import AssistantRunner, alert_fingerprint
from robinhood_agentic.signals import parse_alert_row, to_trade_intent
from test_mcp_broker import _handler
from test_runner import _runner_with_broker, _write_journal


def _write_journal_row(path: Path, row: dict) -> None:
    _write_journal(path, row)


def _seeded_broker(*, positions=None, place_state="filled", **kwargs) -> MockRobinhoodClient:
    return MockRobinhoodClient(
        portfolio=PortfolioSnapshot(
            total_value=Decimal("10000"),
            cash=Decimal("10000"),
            buying_power=Decimal("10000"),
        ),
        positions=positions or [],
        quotes={
            "TQQQ": Quote("TQQQ", Decimal("71.95"), Decimal("72.05"), Decimal("72.00")),
            "SQQQ": Quote("SQQQ", Decimal("20.10"), Decimal("20.20"), Decimal("20.15")),
        },
        place_state=place_state,
        **kwargs,
    )


def _live_runner(tmp_path, journal, broker, extra_env=None) -> AssistantRunner:
    env = {
        "TRADING_ENV": "live",
        "AUTO_APPROVE": "true",
        "ENABLE_REAL_MCP": "true",
        "ENABLE_REAL_MCP_ORDERS": "true",
        "ROBINHOOD_ACCOUNT_NUMBER": "acct-1",
        "ROBINHOOD_MCP_AUTHORIZATION": "Bearer test",
        "ALERTS_JOURNAL_PATH": str(journal),
        "LOG_DIR": str(tmp_path / "logs"),
        "RUNNER_STATE_PATH": str(tmp_path / "runner_state.json"),
        "LOG_BACKEND": "jsonl",
    }
    if extra_env:
        env.update(extra_env)
    settings = load_settings(env)
    runner = AssistantRunner(settings)
    runner.broker = broker
    runner.executor.broker = broker
    return runner


def _mcp_client(env: dict) -> tuple[McpBrokerClient, CallableMcpTransport]:
    transport = CallableMcpTransport(_handler)
    client = McpBrokerClient(load_settings(env), transport=transport)
    return client, transport


def _place(client: McpBrokerClient, ref_id: str = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"):
    return client.place_equity_order(
        account_number="acct-1",
        symbol="TQQQ",
        side=Side.BUY,
        order_type="limit",
        quantity=1,
        limit_price=Decimal("72"),
        ref_id=ref_id,
    )


# --- CRITICAL 1: TRADING_ENV hard-gate -------------------------------------------------

def test_dry_run_with_mcp_order_latches_cannot_place():
    client, transport = _mcp_client(
        {
            "TRADING_ENV": "dry_run",
            "ENABLE_REAL_MCP": "true",
            "ENABLE_REAL_MCP_ORDERS": "true",
            "AUTO_APPROVE": "true",
        }
    )
    with pytest.raises(RealMcpDisabledError, match="TRADING_ENV=live"):
        _place(client)
    assert all(name != "place_equity_order" for name, _ in transport.calls)


def test_paper_with_mcp_order_latches_cannot_place():
    client, transport = _mcp_client(
        {
            "TRADING_ENV": "paper",
            "ENABLE_REAL_MCP": "true",
            "ENABLE_REAL_MCP_ORDERS": "true",
            "AUTO_APPROVE": "true",
        }
    )
    with pytest.raises(RealMcpDisabledError, match="TRADING_ENV=live"):
        _place(client)
    assert all(name != "place_equity_order" for name, _ in transport.calls)


def test_direct_place_bypassing_runner_still_requires_live():
    client, transport = _mcp_client(
        {
            "TRADING_ENV": "dry_run",
            "ENABLE_REAL_MCP": "true",
            "ENABLE_REAL_MCP_ORDERS": "true",
        }
    )
    with pytest.raises(RealMcpDisabledError, match="TRADING_ENV=live"):
        client.place_equity_order(
            account_number="acct-1",
            symbol="TQQQ",
            side=Side.BUY,
            order_type="limit",
            quantity=1,
            limit_price=Decimal("72"),
            ref_id="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        )
    assert transport.calls == []


def test_live_with_latches_reaches_place_transport():
    client, transport = _mcp_client(
        {
            "TRADING_ENV": "live",
            "ENABLE_REAL_MCP": "true",
            "ENABLE_REAL_MCP_ORDERS": "true",
        }
    )
    result = _place(client)
    assert result.order_id == "ord-1"
    assert result.state == "queued"
    assert transport.calls[-1][0] == "place_equity_order"


def test_live_place_without_ref_id_is_refused():
    client, transport = _mcp_client(
        {
            "TRADING_ENV": "live",
            "ENABLE_REAL_MCP": "true",
            "ENABLE_REAL_MCP_ORDERS": "true",
        }
    )
    with pytest.raises(RealMcpDisabledError, match="stable ref_id"):
        client.place_equity_order(
            account_number="acct-1",
            symbol="TQQQ",
            side=Side.BUY,
            order_type="limit",
            quantity=1,
            limit_price=Decimal("72"),
        )
    assert all(name != "place_equity_order" for name, _ in transport.calls)


# --- CRITICAL 2: stable ref_id + ambiguous submit --------------------------------------

def test_stable_ref_id_is_deterministic():
    key = execution_key(signal_id="sig-1", leg="BUY", symbol="TQQQ")
    assert stable_ref_id(key) == stable_ref_id(key)
    assert stable_ref_id(key) != stable_ref_id(
        execution_key(signal_id="sig-1", leg="SELL", symbol="TQQQ")
    )


def test_ambiguous_timeout_keeps_ref_id_and_does_not_resubmit(tmp_path, journal_rows):
    journal = tmp_path / "alerts_journal.csv"
    row = journal_rows["buy_tqqq"]
    _write_journal_row(journal, row)
    broker = _seeded_broker(place_state="queued", raise_after_accept=TimeoutError("mcp timeout"))
    runner = _runner_with_broker(tmp_path, journal, broker)
    now = datetime(2026, 6, 30, 20, 0, 0, tzinfo=timezone.utc)

    assert not runner.process_row(row, now_utc=now)
    assert broker.call_count("place_equity_order") == 1
    inf = runner.state.in_flight
    assert inf is not None
    first_ref = inf.ref_id
    assert first_ref
    assert inf.broker_state == "submit_ambiguous"
    assert runner.state.last_fingerprint == ""

    assert not runner.run_once(now_utc=now)
    assert broker.call_count("place_equity_order") == 1
    assert runner.state.in_flight is not None
    assert runner.state.in_flight.ref_id == first_ref
    assert broker.call_count("get_equity_orders") >= 1


# --- HIGH 3: queued/open is not filled -------------------------------------------------

def test_queued_does_not_advance_cursor_or_trade_count(tmp_path, journal_rows):
    journal = tmp_path / "alerts_journal.csv"
    row = journal_rows["buy_tqqq"]
    _write_journal_row(journal, row)
    broker = _seeded_broker(place_state="queued")
    runner = _runner_with_broker(tmp_path, journal, broker)
    now = datetime(2026, 6, 30, 20, 0, 0, tzinfo=timezone.utc)

    assert not runner.process_row(row, now_utc=now)
    assert runner.state.last_fingerprint == ""
    assert runner.state.last_processed_count == 0
    assert runner.state.trades_opened_today == 0
    assert runner.state.in_flight is not None
    assert runner.state.in_flight.broker_state == "queued"


def test_open_does_not_advance_cursor(tmp_path, journal_rows):
    journal = tmp_path / "alerts_journal.csv"
    row = journal_rows["buy_tqqq"]
    _write_journal_row(journal, row)
    broker = _seeded_broker(place_state="open")
    runner = _runner_with_broker(tmp_path, journal, broker)
    now = datetime(2026, 6, 30, 20, 0, 0, tzinfo=timezone.utc)

    assert not runner.process_row(row, now_utc=now)
    assert runner.state.last_fingerprint == ""
    broker.set_order_state(ref_id=runner.state.in_flight.ref_id, state="open", apply_fill=False)
    assert not runner.run_once(now_utc=now)
    assert broker.call_count("place_equity_order") == 1
    assert runner.state.last_fingerprint == ""


def test_partial_fill_is_not_treated_as_complete(tmp_path, journal_rows):
    journal = tmp_path / "alerts_journal.csv"
    row = journal_rows["buy_tqqq"]
    _write_journal_row(journal, row)
    broker = _seeded_broker(place_state="partially_filled", filled_quantity_on_place=1)
    runner = _runner_with_broker(tmp_path, journal, broker)
    now = datetime(2026, 6, 30, 20, 0, 0, tzinfo=timezone.utc)

    assert not runner.process_row(row, now_utc=now)
    inf = runner.state.in_flight
    assert inf is not None
    assert inf.filled_quantity == 1
    assert inf.quantity > 1
    assert runner.state.last_fingerprint == ""
    assert runner.state.trades_opened_today == 0


def test_filled_advances_execution_state(tmp_path, journal_rows):
    journal = tmp_path / "alerts_journal.csv"
    row = journal_rows["buy_tqqq"]
    _write_journal_row(journal, row)
    broker = _seeded_broker(place_state="filled")
    runner = _runner_with_broker(tmp_path, journal, broker)
    now = datetime(2026, 6, 30, 20, 0, 0, tzinfo=timezone.utc)

    assert runner.process_row(row, now_utc=now)
    assert runner.state.last_fingerprint == alert_fingerprint(row)
    assert runner.state.trades_opened_today == 1
    assert runner.state.in_flight is None


def test_queued_then_filled_on_reconcile_advances_state(tmp_path, journal_rows):
    journal = tmp_path / "alerts_journal.csv"
    row = journal_rows["buy_tqqq"]
    _write_journal_row(journal, row)
    broker = _seeded_broker(place_state="queued")
    runner = _runner_with_broker(tmp_path, journal, broker)
    now = datetime(2026, 6, 30, 20, 0, 0, tzinfo=timezone.utc)

    assert not runner.process_row(row, now_utc=now)
    ref = runner.state.in_flight.ref_id
    qty = runner.state.in_flight.quantity
    broker.set_order_state(ref_id=ref, state="filled", filled_quantity=qty)
    assert runner.run_once(now_utc=now)
    assert runner.state.last_fingerprint == alert_fingerprint(row)
    assert runner.state.trades_opened_today == 1
    assert runner.state.in_flight is None
    assert broker.call_count("place_equity_order") == 1


def test_rejected_does_not_advance_or_retry(tmp_path, journal_rows):
    journal = tmp_path / "alerts_journal.csv"
    row = journal_rows["buy_tqqq"]
    _write_journal_row(journal, row)
    broker = _seeded_broker(place_state="rejected")
    runner = _runner_with_broker(tmp_path, journal, broker)
    now = datetime(2026, 6, 30, 20, 0, 0, tzinfo=timezone.utc)

    assert not runner.process_row(row, now_utc=now)
    assert runner.state.last_fingerprint == ""
    assert runner.state.trades_opened_today == 0
    assert not runner.run_once(now_utc=now)
    assert broker.call_count("place_equity_order") == 1


def test_cancelled_does_not_advance(tmp_path, journal_rows):
    journal = tmp_path / "alerts_journal.csv"
    row = journal_rows["buy_tqqq"]
    _write_journal_row(journal, row)
    broker = _seeded_broker(place_state="cancelled")
    runner = _runner_with_broker(tmp_path, journal, broker)
    now = datetime(2026, 6, 30, 20, 0, 0, tzinfo=timezone.utc)

    assert not runner.process_row(row, now_utc=now)
    assert runner.state.last_fingerprint == ""
    assert runner.state.in_flight is not None


def test_reconciliation_timeout_does_not_resubmit(tmp_path, journal_rows):
    journal = tmp_path / "alerts_journal.csv"
    row = journal_rows["buy_tqqq"]
    _write_journal_row(journal, row)
    broker = _seeded_broker(place_state="queued")
    runner = _runner_with_broker(
        tmp_path, journal, broker, extra_env={"ORDER_RECONCILE_MAX_POLLS": "2"}
    )
    now = datetime(2026, 6, 30, 20, 0, 0, tzinfo=timezone.utc)
    assert not runner.process_row(row, now_utc=now)
    assert not runner.run_once(now_utc=now)  # poll 1
    assert not runner.run_once(now_utc=now)  # poll 2 -> timeout
    assert runner.state.in_flight is not None
    assert runner.state.in_flight.broker_state == "reconciliation_timeout"
    assert broker.call_count("place_equity_order") == 1
    assert runner.state.last_fingerprint == ""


def test_queued_flip_close_does_not_start_buy(tmp_path, journal_rows):
    journal = tmp_path / "alerts_journal.csv"
    row = journal_rows["flip_to_sqqq"]
    _write_journal_row(journal, row)
    broker = _seeded_broker(
        positions=[Position("TQQQ", Decimal("12"), average_buy_price=Decimal("70"))],
        place_state="queued",
    )
    runner = _runner_with_broker(
        tmp_path, journal, broker, extra_env={"POSITION_STATE_PATH": str(tmp_path / "ps.json")}
    )
    (tmp_path / "ps.json").write_text(json.dumps({"symbol": "TQQQ"}), encoding="utf-8")
    now = datetime(2026, 6, 30, 20, 0, 0, tzinfo=timezone.utc)

    assert not runner.process_row(row, now_utc=now)
    placed = [c for n, c in broker.calls if n == "place_equity_order"]
    assert len(placed) == 1
    assert placed[0]["side"] == Side.SELL
    assert runner.state.pending_flip_buy_symbol == ""
    assert runner.state.in_flight is not None
    assert runner.state.in_flight.leg == "FLIP_CLOSE"


# --- HIGH 5: audit failure during submit blocks place ----------------------------------

def test_log_failure_on_placement_attempt_blocks_place(mock_broker):
    settings = load_settings({"TRADING_ENV": "live"})

    class BoomOnAttempt:
        def append(self, category, envelope):
            if envelope.get("event_type") == "order_placement_attempted":
                raise OSError("disk full during placement attempt")

    logger = AuditLogger(
        log_dir="/unused",
        run_id="run-live",
        environment="live",
        backend=BoomOnAttempt(),
    )
    executor = Executor(
        settings=settings, broker=mock_broker, logger=logger, account_number="RH-AGENTIC-TEST"
    )
    draft = OrderDraft(
        symbol="TQQQ",
        side=Side.BUY,
        quantity=10,
        limit_price=Decimal("72"),
        stop_loss=Decimal("66"),
        take_profit=Decimal("82"),
        account_value=Decimal("10000"),
        allocation_pct=Decimal("0.072"),
        signal=Signal.BUY,
        confidence=88,
        regime="trend_up",
        reason="x",
    )
    passed = ValidationResult(ok=True, checks=[], violations=[])
    with pytest.raises(LoggingUnavailableError):
        executor.submit_order(
            draft=draft,
            signal_id="sig-1",
            validation_result=passed,
            ref_id="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        )
    assert mock_broker.call_count("place_equity_order") == 0
    assert not logger.is_healthy()


# --- HIGH 4 / live missing stop --------------------------------------------------------

def test_live_entry_without_executable_stop_is_rejected(
    journal_rows, portfolio, now_utc, settings
):
    live = load_settings({"TRADING_ENV": "live", "MIN_CONFIDENCE_TO_TRADE": "62"})
    alert = parse_alert_row(journal_rows["buy_tqqq"])
    intent = to_trade_intent(alert)
    result = validate_trade(
        intent,
        alert,
        portfolio,
        settings=live,
        now_utc=now_utc,
        require_executable_stop=True,
        executable_stop=None,
        quantity=10,
        limit_price=Decimal("72"),
    )
    assert not result.ok
    assert result.rejection_reason == "missing_executable_stop"


def test_live_runner_buy_places_with_pct_etf_stop(tmp_path, journal_rows):
    journal = tmp_path / "alerts_journal.csv"
    row = journal_rows["buy_tqqq"]
    _write_journal_row(journal, row)
    broker = _seeded_broker()
    runner = _live_runner(tmp_path, journal, broker)
    now = datetime(2026, 6, 30, 20, 0, 0, tzinfo=timezone.utc)
    assert runner.process_row(row, now_utc=now)
    placed = [c for n, c in broker.calls if n == "place_equity_order"]
    assert len(placed) == 1
    assert placed[0]["symbol"] == "TQQQ"
    assert placed[0]["side"] == Side.BUY
    assert placed[0]["quantity"] >= 1
    assert runner.state.trades_opened_today == 1


def test_live_runner_buy_ignores_journal_qqq_stop_for_sizing(tmp_path, journal_rows):
    """Wide STOP_LOSS_PCT binds risk; journal stop_price would have allocated 13 shares."""
    journal = tmp_path / "alerts_journal.csv"
    row = journal_rows["buy_tqqq"]
    _write_journal_row(journal, row)
    broker = _seeded_broker()
    runner = _live_runner(tmp_path, journal, broker, extra_env={"STOP_LOSS_PCT": "0.50"})
    now = datetime(2026, 6, 30, 20, 0, 0, tzinfo=timezone.utc)
    assert runner.process_row(row, now_utc=now)
    placed = [c for n, c in broker.calls if n == "place_equity_order"]
    assert len(placed) == 1
    # limit 72.05, 50% stop → risk ~36/share, $100 risk budget → 2 shares.
    assert placed[0]["quantity"] == 2


def test_live_runner_buy_fails_closed_without_quote(tmp_path, journal_rows):
    journal = tmp_path / "alerts_journal.csv"
    row = journal_rows["buy_tqqq"]
    _write_journal_row(journal, row)
    broker = MockRobinhoodClient(
        portfolio=PortfolioSnapshot(
            total_value=Decimal("10000"),
            cash=Decimal("10000"),
            buying_power=Decimal("10000"),
        ),
        quotes={},
        place_state="filled",
    )
    runner = _live_runner(tmp_path, journal, broker)
    now = datetime(2026, 6, 30, 20, 0, 0, tzinfo=timezone.utc)
    assert not runner.process_row(row, now_utc=now)
    assert broker.call_count("place_equity_order") == 0
    assert runner.state.trades_opened_today == 0


def test_live_runner_buy_uses_journal_etf_stop_when_valid(tmp_path, journal_rows):
    journal = tmp_path / "alerts_journal.csv"
    row = dict(journal_rows["buy_tqqq"])
    row["etf_stop_price"] = "22.00"
    _write_journal_row(journal, row)
    broker = _seeded_broker()
    runner = _live_runner(tmp_path, journal, broker)
    now = datetime(2026, 6, 30, 20, 0, 0, tzinfo=timezone.utc)
    assert runner.process_row(row, now_utc=now)
    placed = [c for n, c in broker.calls if n == "place_equity_order"]
    assert len(placed) == 1
    # limit 72.05 - 22 = 50.05 risk/share → 1 share at 1% of $10k.
    assert placed[0]["quantity"] == 1


def test_live_flip_executes_when_etf_stop_can_be_derived(tmp_path, journal_rows):
    journal = tmp_path / "alerts_journal.csv"
    row = journal_rows["flip_to_sqqq"]
    _write_journal_row(journal, row)
    ps = tmp_path / "ps.json"
    ps.write_text(json.dumps({"symbol": "TQQQ"}), encoding="utf-8")
    broker = _seeded_broker(
        positions=[Position("TQQQ", Decimal("12"), average_buy_price=Decimal("70"))]
    )
    runner = _live_runner(
        tmp_path, journal, broker, extra_env={"POSITION_STATE_PATH": str(ps)}
    )
    now = datetime(2026, 6, 30, 20, 0, 0, tzinfo=timezone.utc)
    assert runner.process_row(row, now_utc=now)
    placed = [c for n, c in broker.calls if n == "place_equity_order"]
    assert len(placed) == 2
    assert placed[0]["side"] == Side.SELL
    assert placed[1]["side"] == Side.BUY
    assert placed[1]["symbol"] == "SQQQ"


def test_live_flip_does_not_sell_when_buy_quote_missing(tmp_path, journal_rows):
    journal = tmp_path / "alerts_journal.csv"
    row = journal_rows["flip_to_sqqq"]
    _write_journal_row(journal, row)
    ps = tmp_path / "ps.json"
    ps.write_text(json.dumps({"symbol": "TQQQ"}), encoding="utf-8")
    broker = MockRobinhoodClient(
        portfolio=PortfolioSnapshot(
            total_value=Decimal("10000"),
            cash=Decimal("10000"),
            buying_power=Decimal("10000"),
        ),
        positions=[Position("TQQQ", Decimal("12"), average_buy_price=Decimal("70"))],
        quotes={
            "TQQQ": Quote("TQQQ", Decimal("71.95"), Decimal("72.05"), Decimal("72.00")),
        },
        place_state="filled",
    )
    runner = _live_runner(
        tmp_path, journal, broker, extra_env={"POSITION_STATE_PATH": str(ps)}
    )
    now = datetime(2026, 6, 30, 20, 0, 0, tzinfo=timezone.utc)
    assert not runner.process_row(row, now_utc=now)
    assert broker.call_count("place_equity_order") == 0


# --- HIGH 6: stale FLIP ----------------------------------------------------------------

def test_yesterdays_untouched_flip_is_rejected(tmp_path, journal_rows):
    journal = tmp_path / "alerts_journal.csv"
    row = journal_rows["flip_to_sqqq"]
    _write_journal_row(journal, row)
    broker = _seeded_broker(
        positions=[Position("TQQQ", Decimal("12"), average_buy_price=Decimal("70"))]
    )
    runner = _runner_with_broker(
        tmp_path, journal, broker, extra_env={"POSITION_STATE_PATH": str(tmp_path / "ps.json")}
    )
    (tmp_path / "ps.json").write_text(json.dumps({"symbol": "TQQQ"}), encoding="utf-8")
    next_day = datetime(2026, 7, 1, 20, 0, 0, tzinfo=timezone.utc)

    assert not runner.process_row(row, now_utc=next_day)
    assert broker.call_count("place_equity_order") == 0
    assert runner.state.pending_flip_buy_symbol == ""
    assert runner.state.in_flight is None


def test_todays_flip_is_allowed(tmp_path, journal_rows):
    journal = tmp_path / "alerts_journal.csv"
    row = journal_rows["flip_to_sqqq"]
    _write_journal_row(journal, row)
    broker = _seeded_broker(
        positions=[Position("TQQQ", Decimal("12"), average_buy_price=Decimal("70"))]
    )
    runner = _runner_with_broker(
        tmp_path, journal, broker, extra_env={"POSITION_STATE_PATH": str(tmp_path / "ps.json")}
    )
    (tmp_path / "ps.json").write_text(json.dumps({"symbol": "TQQQ"}), encoding="utf-8")
    now = datetime(2026, 6, 30, 20, 0, 0, tzinfo=timezone.utc)

    assert runner.process_row(row, now_utc=now)
    placed = [c for n, c in broker.calls if n == "place_equity_order"]
    assert len(placed) == 2
    assert placed[0]["side"] == Side.SELL
    assert placed[1]["side"] == Side.BUY


def test_restart_after_filled_close_can_resume_stale_open(tmp_path, journal_rows):
    journal = tmp_path / "alerts_journal.csv"
    row = journal_rows["flip_to_sqqq"]
    _write_journal_row(journal, row)
    broker = _seeded_broker()
    runner = _runner_with_broker(tmp_path, journal, broker)
    runner.state.pending_flip_buy_symbol = "SQQQ"
    runner.state.pending_flip_signal_id = "sig-flip-restart"
    runner.state.pending_flip_row = dict(row)
    runner.state.pending_flip_close_filled = True
    runner.state.last_fingerprint = alert_fingerprint(row)
    next_day = datetime(2026, 7, 1, 20, 0, 0, tzinfo=timezone.utc)

    assert runner.resume_pending_flip(now_utc=next_day)
    placed = [c for n, c in broker.calls if n == "place_equity_order"]
    assert len(placed) == 1
    assert placed[0]["symbol"] == "SQQQ"
    assert placed[0]["side"] == Side.BUY


# --- persistence fail-closed ------------------------------------------------------------

def test_corrupt_runner_state_fails_closed(tmp_path):
    state_path = tmp_path / "runner_state.json"
    state_path.write_text("{not-json", encoding="utf-8")
    settings = load_settings(
        {
            "TRADING_ENV": "dry_run",
            "AUTO_APPROVE": "true",
            "ALERTS_JOURNAL_PATH": str(tmp_path / "missing.csv"),
            "LOG_DIR": str(tmp_path / "logs"),
            "RUNNER_STATE_PATH": str(state_path),
        }
    )
    with pytest.raises(StateIntegrityError, match="corrupt"):
        AssistantRunner(settings)
