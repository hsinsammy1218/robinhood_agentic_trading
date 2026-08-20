"""Production-grade audit trail (JSONL, Supabase, or both).

Every meaningful step of the signal -> risk -> approval -> order workflow is written as one redacted
event. The default backend is append-only JSONL under ``LOG_DIR``; set ``LOG_BACKEND=supabase`` or
``dual`` to persist to Supabase as well.

If any write fails, the logger becomes unhealthy. The executor consults :meth:`AuditLogger.is_healthy`
(via :meth:`assert_logging_healthy`) before submitting a live order, so a broken audit trail blocks
live trading rather than letting an untraceable order through.
"""

from __future__ import annotations

import traceback
from pathlib import Path
from typing import Optional

from .config import Settings
from .log_backend import (
    CallableLogBackend,
    JsonlLogBackend,
    LogBackend,
    category_for_filename,
    create_log_backend,
    report_log_backend_failure,
)
from .redaction import redact
from .run_context import utc_now_iso

# Log file names (JSONL categories).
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


def create_audit_logger(settings: Settings, *, run_id: str) -> "AuditLogger":
    """Build an :class:`AuditLogger` using ``settings.log_backend``."""

    return AuditLogger(
        log_dir=settings.log_dir,
        run_id=run_id,
        environment=settings.environment,
        backend=create_log_backend(settings),
    )


class AuditLogger:
    """Writes redacted audit events via a pluggable backend (JSONL / Supabase / dual)."""

    def __init__(
        self,
        log_dir: str | Path,
        run_id: str,
        environment: str,
        *,
        backend: LogBackend | None = None,
    ) -> None:
        self.log_dir = Path(log_dir)
        self.run_id = run_id
        self.environment = environment
        self._backend: LogBackend = backend or JsonlLogBackend(self.log_dir)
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

    def _write(
        self, filename: str, source: str, event_type: str, event: dict, *, strict: bool = False
    ) -> dict:
        envelope = self._build_envelope(source, event_type, event)
        redacted = redact(envelope)
        category = category_for_filename(filename)
        try:
            self._backend.append(category, redacted)
        except Exception as exc:  # noqa: BLE001 - any write failure blocks live trading
            self._write_failed = True
            report_log_backend_failure(category, exc)
            if strict:
                raise LoggingUnavailableError(
                    f"Audit write failed for {event_type}; refusing to proceed."
                ) from exc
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

    def log_order_placement_attempted(self, event: dict, *, strict: bool = True) -> dict:
        """Record that a brokerage write is about to happen.

        Strict by default: a failed write raises so the caller cannot place.
        """

        return self._write(
            ORDERS_LOG,
            event.pop("source", "cursor"),
            "order_placement_attempted",
            event,
            strict=strict,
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


__all__ = [
    "AuditLogger",
    "CallableLogBackend",
    "LoggingUnavailableError",
    "create_audit_logger",
]
