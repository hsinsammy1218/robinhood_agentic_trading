"""Log backend: JSONL, Supabase row mapping, dual-write, failure gating."""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import MagicMock

import pytest

from robinhood_agentic.audit_logger import AuditLogger, LoggingUnavailableError
from robinhood_agentic.config import load_settings
from robinhood_agentic.executor import Executor
from robinhood_agentic.log_backend import (
    CallableLogBackend,
    DualLogBackend,
    JsonlLogBackend,
    LogBackendError,
    SupabaseLogBackend,
    create_log_backend,
    validate_log_backend_settings,
)
from robinhood_agentic.models import OrderDraft, Side, Signal, ValidationResult
from robinhood_agentic.runner import validate_runner_settings


def test_supabase_row_maps_envelope_fields():
    envelope = {
        "timestamp_utc": "2026-07-14T16:00:00Z",
        "run_id": "run-1",
        "environment": "live",
        "source": "cursor",
        "event_type": "order_result",
        "signal_id": "sig-9",
        "ticker": "TQQQ",
        "action": "buy",
        "order_id": "ord-1",
        "rejection_reason": None,
        "approval_status": None,
        "limit_price": Decimal("72.00"),
        "raw_payload_redacted": {"state": "filled"},
    }
    row = SupabaseLogBackend._row("orders", envelope)
    assert row["category"] == "orders"
    assert row["event_type"] == "order_result"
    assert row["ticker"] == "TQQQ"
    assert row["envelope"]["limit_price"] == "72.00"


def test_dual_backend_writes_to_both(tmp_path):
    memory = CallableLogBackend()
    jsonl = JsonlLogBackend(tmp_path / "logs")
    dual = DualLogBackend(jsonl, memory)
    envelope = {"timestamp_utc": "2026-07-14T16:00:00Z", "event_type": "signal_received"}
    dual.append("signals", envelope)
    assert len(memory.events) == 1
    assert (tmp_path / "logs" / "signals.jsonl").exists()


def test_dual_backend_keeps_jsonl_when_second_fails(tmp_path):
    jsonl = JsonlLogBackend(tmp_path / "logs")

    class Boom:
        def append(self, category, envelope):
            raise RuntimeError("supabase down")

    dual = DualLogBackend(jsonl, Boom())
    with pytest.raises(RuntimeError, match="supabase down"):
        dual.append("signals", {"event_type": "signal_received"})
    assert (tmp_path / "logs" / "signals.jsonl").exists()


def test_audit_logger_with_callable_backend():
    backend = CallableLogBackend()
    logger = AuditLogger(
        log_dir="/unused",
        run_id="run-test",
        environment="dry_run",
        backend=backend,
    )
    logger.log_signal({"ticker": "TQQQ"})
    assert len(backend.events) == 1
    category, envelope = backend.events[0]
    assert category == "signals"
    assert envelope["event_type"] == "signal_received"
    assert envelope["ticker"] == "TQQQ"


def test_create_log_backend_requires_supabase_credentials():
    settings = load_settings({"LOG_BACKEND": "supabase"})
    with pytest.raises(LogBackendError, match="SUPABASE_URL"):
        create_log_backend(settings)


def test_create_log_backend_rejects_unknown_mode():
    settings = load_settings({"LOG_BACKEND": "postgres"})
    with pytest.raises(LogBackendError, match="Unknown LOG_BACKEND"):
        create_log_backend(settings)


def test_create_log_backend_dual(tmp_path):
    settings = load_settings(
        {
            "LOG_BACKEND": "dual",
            "LOG_DIR": str(tmp_path / "logs"),
            "SUPABASE_URL": "https://example.supabase.co",
            "SUPABASE_SERVICE_ROLE_KEY": "service-key",
        }
    )
    backend = create_log_backend(settings)
    assert isinstance(backend, DualLogBackend)


def test_validate_runner_settings_requires_supabase_for_dual():
    settings = load_settings({"LOG_BACKEND": "dual", "AUTO_APPROVE": "false"})
    with pytest.raises(LogBackendError, match="SUPABASE_URL"):
        validate_runner_settings(settings)


def test_validate_log_backend_settings_jsonl_ok():
    settings = load_settings({"LOG_BACKEND": "jsonl"})
    validate_log_backend_settings(settings)


def test_supabase_append_wraps_client_errors():
    backend = SupabaseLogBackend("https://example.supabase.co", "service-key")
    client = MagicMock()
    client.table.return_value.insert.return_value.execute.side_effect = ConnectionError(
        "network"
    )
    backend._client = client
    with pytest.raises(LogBackendError, match="Supabase insert failed"):
        backend.append("signals", {"event_type": "signal_received", "run_id": "r1"})


def test_supabase_append_rejects_empty_data():
    backend = SupabaseLogBackend("https://example.supabase.co", "service-key")
    client = MagicMock()
    response = MagicMock()
    response.data = []
    response.error = None
    client.table.return_value.insert.return_value.execute.return_value = response
    backend._client = client
    with pytest.raises(LogBackendError, match="no rows"):
        backend.append("signals", {"event_type": "signal_received", "run_id": "r1"})


def test_supabase_failure_marks_logger_unhealthy_and_blocks_live(mock_broker):
    class BoomBackend:
        def append(self, category, envelope):
            raise ConnectionError("supabase timeout")

    settings = load_settings({"TRADING_ENV": "live"})
    logger = AuditLogger(
        log_dir="/unused",
        run_id="run-live",
        environment="live",
        backend=BoomBackend(),
    )
    logger.log_signal({"ticker": "TQQQ"})
    assert not logger.is_healthy()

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
        executor.submit_order(draft=draft, signal_id="sig-1", validation_result=passed)
    assert mock_broker.call_count("place_equity_order") == 0
