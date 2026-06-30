"""Audit logging: creation, required fields, redaction, append-only, and the live-trading gate."""

from __future__ import annotations

import json
from decimal import Decimal

import pytest

from robinhood_agentic.audit_logger import (
    APPROVALS_LOG,
    AuditLogger,
    LoggingUnavailableError,
    ORDERS_LOG,
    REQUIRED_KEYS,
    RISK_CHECKS_LOG,
    SIGNALS_LOG,
)
from robinhood_agentic.config import load_settings
from robinhood_agentic.executor import Executor
from robinhood_agentic.models import OrderDraft, Side, Signal
from conftest import read_jsonl


def _logger(tmp_path) -> AuditLogger:
    return AuditLogger(log_dir=tmp_path / "logs", run_id="run-123", environment="dry_run")


def test_jsonl_log_creation(tmp_path):
    log_dir = tmp_path / "logs"
    assert not log_dir.exists()
    logger = AuditLogger(log_dir=log_dir, run_id="run-123", environment="dry_run")
    logger.log_signal({"ticker": "TQQQ", "action": "buy"})
    assert (log_dir / SIGNALS_LOG).exists()


def test_required_fields_present(tmp_path):
    logger = _logger(tmp_path)
    logger.log_signal({"ticker": "TQQQ"})
    lines = read_jsonl(tmp_path / "logs" / SIGNALS_LOG)
    assert len(lines) == 1
    for key in REQUIRED_KEYS:
        assert key in lines[0] and lines[0][key] is not None


def test_sensitive_data_redacted(tmp_path):
    logger = _logger(tmp_path)
    logger.log_order_result(
        {
            "order_id": "abc",
            "raw_payload_redacted": {
                "access_token": "supersecret-token",
                "account_number": "123456789",
                "api_key": "ak_live_xyz",
                "nested": {"refresh_token": "rt_value", "ok_field": "keep-me"},
                "contact": "Trader at trader@example.com lives at 123 Main St",
            },
        }
    )
    line = read_jsonl(tmp_path / "logs" / ORDERS_LOG)[0]
    payload = line["raw_payload_redacted"]
    assert payload["access_token"] == "[REDACTED_SECRET]"
    assert payload["account_number"] == "[REDACTED_ACCOUNT]"
    assert payload["api_key"] == "[REDACTED_SECRET]"
    assert payload["nested"]["refresh_token"] == "[REDACTED_SECRET]"
    assert payload["nested"]["ok_field"] == "keep-me"
    assert "trader@example.com" not in payload["contact"]
    blob = json.dumps(line)
    assert "supersecret-token" not in blob
    assert "123456789" not in blob


def test_append_only_behavior(tmp_path):
    logger = _logger(tmp_path)
    logger.log_signal({"ticker": "TQQQ"})
    logger.log_signal({"ticker": "SQQQ"})
    path = tmp_path / "logs" / SIGNALS_LOG
    lines = read_jsonl(path)
    assert len(lines) == 2
    assert lines[0]["ticker"] == "TQQQ"
    assert lines[1]["ticker"] == "SQQQ"


def test_rejected_trade_logging(tmp_path):
    logger = _logger(tmp_path)
    logger.log_rejection({"ticker": "TQQQ", "rejection_reason": "confidence_below_threshold"})
    line = read_jsonl(tmp_path / "logs" / RISK_CHECKS_LOG)[0]
    assert line["event_type"] == "rejection"
    assert line["rejection_reason"] == "confidence_below_threshold"


def test_approval_logging(tmp_path):
    logger = _logger(tmp_path)
    logger.log_approval_request({"ticker": "TQQQ"})
    logger.log_approval_response({"ticker": "TQQQ", "approval_status": "approved"})
    lines = read_jsonl(tmp_path / "logs" / APPROVALS_LOG)
    assert len(lines) == 2
    assert lines[0]["approval_status"] == "pending"
    assert lines[0]["event_type"] == "approval_request"
    assert lines[1]["approval_status"] == "approved"
    assert lines[1]["event_type"] == "approval_response"


def test_order_logging_chain(tmp_path):
    logger = _logger(tmp_path)
    logger.log_order_prepared({"ticker": "TQQQ"})
    logger.log_order_submitted({"ticker": "TQQQ"})
    logger.log_order_result({"ticker": "TQQQ", "order_id": "ord-1"})
    lines = read_jsonl(tmp_path / "logs" / ORDERS_LOG)
    assert [line["event_type"] for line in lines] == [
        "order_prepared",
        "order_submitted",
        "order_result",
    ]
    assert lines[-1]["order_id"] == "ord-1"


def test_error_logging_includes_traceback(tmp_path):
    logger = _logger(tmp_path)
    try:
        raise ValueError("boom")
    except ValueError as exc:
        logger.log_error({"ticker": "TQQQ"}, exc)
    line = read_jsonl(tmp_path / "logs" / "errors.jsonl")[0]
    assert line["raw_payload_redacted"]["exception_type"] == "ValueError"
    assert "Traceback" in line["raw_payload_redacted"]["traceback"]


def test_logging_failure_marks_unhealthy(tmp_path, monkeypatch):
    logger = _logger(tmp_path)

    def boom(_path, _line):
        raise OSError("disk full")

    monkeypatch.setattr(logger, "_write_line", boom)
    logger.log_signal({"ticker": "TQQQ"})
    assert not logger.is_healthy()
    with pytest.raises(LoggingUnavailableError):
        logger.assert_logging_healthy()


def test_logging_failure_blocks_live_submit(tmp_path, monkeypatch, mock_broker):
    settings = load_settings({"TRADING_ENV": "live"})
    logger = AuditLogger(log_dir=tmp_path / "logs", run_id="run-live", environment="live")

    def boom(_path, _line):
        raise OSError("disk full")

    monkeypatch.setattr(logger, "_write_line", boom)
    logger.log_signal({"ticker": "TQQQ"})  # fails -> unhealthy

    executor = Executor(
        settings=settings, broker=mock_broker, logger=logger, account_number="RH-AGENTIC-TEST"
    )
    draft = OrderDraft(
        symbol="TQQQ", side=Side.BUY, quantity=10, limit_price=Decimal("72"),
        stop_loss=Decimal("66"), take_profit=Decimal("82"),
        account_value=Decimal("10000"), allocation_pct=Decimal("0.072"),
        signal=Signal.BUY, confidence=88, regime="trend_up", reason="x",
    )
    with pytest.raises(LoggingUnavailableError):
        executor.submit_order(draft=draft, signal_id="sig-1")
    assert mock_broker.call_count("place_equity_order") == 0
