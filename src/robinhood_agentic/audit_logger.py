"""Production-grade, append-only JSONL audit trail.

Every meaningful step of the signal -> risk -> approval -> order workflow is written as one JSON
object per line. Files are opened in append mode only; existing logs are never truncated. The
``logs`` directory is created on first write. Sensitive values are redacted before serialization.

If any write fails, the logger becomes unhealthy. The executor consults :meth:`AuditLogger.is_healthy`
(via :meth:`assert_logging_healthy`) before submitting a live order, so a broken audit trail blocks
live trading rather than letting an untraceable order through.
"""

from __future__ import annotations

import json
import sys
import traceback
from datetime import datetime
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any, Optional

from .redaction import redact
from .run_context import utc_now_iso

# Log file names.
SIGNALS_LOG = "signals.jsonl"
RISK_CHECKS_LOG = "risk_checks.jsonl"
APPROVALS_LOG = "approvals.jsonl"
ORDERS_LOG = "orders.jsonl"
ERRORS_LOG = "errors.jsonl"
DAILY_SUMMARY_LOG = "daily_summary.jsonl"

# Canonical envelope keys. Every event carries all of these; unset values are written as null.
ENVELOPE_KEYS: tuple[str, ...] = (
    "timestamp_utc",
    "run_id",
    "environment",
    "source",
    "event_type",
    "signal_id",
    "position_state_before",
    "position_state_after",
    "ticker",
    "action",
    "confidence",
    "regime",
    "account_value",
    "buying_power",
    "allocation_pct",
    "cash_after_trade_pct",
    "daily_pnl_pct",
    "weekly_pnl_pct",
    "limit_price",
    "stop_loss",
    "take_profit",
    "rejection_reason",
    "approval_status",
    "order_id",
    "raw_payload_redacted",
)

REQUIRED_KEYS: tuple[str, ...] = (
    "timestamp_utc",
    "run_id",
    "environment",
    "source",
    "event_type",
)


class LoggingUnavailableError(RuntimeError):
    """Raised when the audit trail is unhealthy and live trading must be blocked."""


def _json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Path):
        return str(value)
    return str(value)


class AuditLogger:
    """Writes redacted audit events to per-category JSONL files."""

    def __init__(self, log_dir: str | Path, run_id: str, environment: str) -> None:
        self.log_dir = Path(log_dir)
        self.run_id = run_id
        self.environment = environment
        self._write_failed = False

    # -- health -----------------------------------------------------------------

    def is_healthy(self) -> bool:
        return not self._write_failed

    def assert_logging_healthy(self) -> None:
        if self._write_failed:
            raise LoggingUnavailableError(
                "Audit logging is unhealthy; refusing to proceed. A previous log write failed."
            )

    # -- envelope ---------------------------------------------------------------

    def _build_envelope(self, source: str, event_type: str, event: dict) -> dict:
        envelope = {key: None for key in ENVELOPE_KEYS}
        envelope["timestamp_utc"] = utc_now_iso()
        envelope["run_id"] = self.run_id
        envelope["environment"] = self.environment
        envelope["source"] = source
        envelope["event_type"] = event_type

        for key, value in event.items():
            envelope[key] = value

        # Caller-supplied envelope fields win, but identity/time/env are authoritative.
        envelope["run_id"] = self.run_id
        envelope["environment"] = self.environment
        if not envelope.get("timestamp_utc"):
            envelope["timestamp_utc"] = utc_now_iso()
        return envelope

    # -- writing ----------------------------------------------------------------

    def _write_line(self, path: Path, line: str) -> None:
        """Append a single line to ``path``. Isolated so tests can simulate a write failure."""

        with path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")

    def _write(self, filename: str, source: str, event_type: str, event: dict) -> dict:
        envelope = self._build_envelope(source, event_type, event)
        redacted = redact(envelope)
        try:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            path = self.log_dir / filename
            line = json.dumps(redacted, default=_json_default, ensure_ascii=False)
            self._write_line(path, line)
        except OSError as exc:
            self._write_failed = True
            print(
                f"[audit_logger] FAILED to write {filename}: {exc!r}",
                file=sys.stderr,
            )
        return redacted

    # -- public API -------------------------------------------------------------

    def log_signal(self, event: dict) -> dict:
        return self._write(SIGNALS_LOG, event.pop("source", "bot"), "signal_received", event)

    def log_risk_check(self, event: dict) -> dict:
        return self._write(
            RISK_CHECKS_LOG, event.pop("source", "cursor"), "risk_check", event
        )

    def log_rejection(self, event: dict) -> dict:
        if not event.get("rejection_reason"):
            event["rejection_reason"] = "unspecified"
        return self._write(
            RISK_CHECKS_LOG, event.pop("source", "cursor"), "rejection", event
        )

    def log_approval_request(self, event: dict) -> dict:
        event.setdefault("approval_status", "pending")
        return self._write(
            APPROVALS_LOG, event.pop("source", "cursor"), "approval_request", event
        )

    def log_approval_response(self, event: dict) -> dict:
        return self._write(
            APPROVALS_LOG, event.pop("source", "manual"), "approval_response", event
        )

    def log_order_prepared(self, event: dict) -> dict:
        return self._write(
            ORDERS_LOG, event.pop("source", "cursor"), "order_prepared", event
        )

    def log_order_submitted(self, event: dict) -> dict:
        return self._write(
            ORDERS_LOG, event.pop("source", "cursor"), "order_submitted", event
        )

    def log_order_result(self, event: dict) -> dict:
        return self._write(
            ORDERS_LOG, event.pop("source", "robinhood_mcp"), "order_result", event
        )

    def log_error(self, event: dict, exc: Optional[BaseException] = None) -> dict:
        payload = dict(event.get("raw_payload_redacted") or {})
        if exc is not None:
            payload["exception_type"] = type(exc).__name__
            payload["exception_message"] = str(exc)
            payload["traceback"] = "".join(
                traceback.format_exception(type(exc), exc, exc.__traceback__)
            )
        event["raw_payload_redacted"] = payload
        return self._write(ERRORS_LOG, event.pop("source", "cursor"), "error", event)

    def write_daily_summary(self, event: dict) -> dict:
        return self._write(
            DAILY_SUMMARY_LOG, event.pop("source", "cursor"), "daily_summary", event
        )
