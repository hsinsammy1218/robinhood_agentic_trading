"""Pluggable audit-log backends (local JSONL and Supabase).

The default is append-only JSONL under ``LOG_DIR``. Set ``LOG_BACKEND=supabase`` or ``dual`` to
also persist events to a Supabase ``audit_events`` table (service role key, server-side only).

In ``dual`` mode, JSONL is written first, then Supabase. If Supabase fails after a successful
JSONL write, the two stores diverge until the event is re-persisted; the logger still marks
itself unhealthy so live trading is blocked.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any, Protocol

from .config import Settings

AUDIT_EVENTS_TABLE = "audit_events"
VALID_LOG_BACKENDS = frozenset({"jsonl", "supabase", "dual"})


class LogBackendError(RuntimeError):
    """Raised when an audit event cannot be persisted."""


class LogBackend(Protocol):
    def append(self, category: str, envelope: dict[str, Any]) -> None:
        """Persist one redacted audit envelope."""


def category_for_filename(filename: str) -> str:
    return filename.removesuffix(".jsonl")


def json_safe(value: Any) -> Any:
    """Return a JSON-serializable copy (Decimals -> str, etc.)."""

    return json.loads(json.dumps(value, default=_json_default))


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


class JsonlLogBackend:
    """Append-only JSONL files (one file per category)."""

    def __init__(self, log_dir: str | Path) -> None:
        self.log_dir = Path(log_dir)

    def _write_line(self, path: Path, line: str) -> None:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")

    def append(self, category: str, envelope: dict[str, Any]) -> None:
        self.log_dir.mkdir(parents=True, exist_ok=True)
        path = self.log_dir / f"{category}.jsonl"
        line = json.dumps(envelope, default=_json_default, ensure_ascii=False)
        self._write_line(path, line)


class SupabaseLogBackend:
    """Insert redacted envelopes into Supabase ``audit_events``."""

    def __init__(self, url: str, service_role_key: str) -> None:
        self._url = url.rstrip("/")
        self._key = service_role_key
        self._client = None

    def _get_client(self):
        if self._client is not None:
            return self._client
        try:
            from supabase import create_client
        except ImportError as exc:
            raise LogBackendError(
                "LOG_BACKEND requires the 'supabase' package. Install with: pip install supabase"
            ) from exc
        self._client = create_client(self._url, self._key)
        return self._client

    @staticmethod
    def _row(category: str, envelope: dict[str, Any]) -> dict[str, Any]:
        safe = json_safe(envelope)
        return {
            "category": category,
            "timestamp_utc": safe.get("timestamp_utc"),
            "run_id": safe.get("run_id"),
            "environment": safe.get("environment"),
            "source": safe.get("source"),
            "event_type": safe.get("event_type"),
            "signal_id": safe.get("signal_id"),
            "ticker": safe.get("ticker"),
            "action": safe.get("action"),
            "order_id": safe.get("order_id"),
            "rejection_reason": safe.get("rejection_reason"),
            "approval_status": safe.get("approval_status"),
            "envelope": safe,
        }

    def append(self, category: str, envelope: dict[str, Any]) -> None:
        try:
            client = self._get_client()
            row = self._row(category, envelope)
            response = client.table(AUDIT_EVENTS_TABLE).insert(row).execute()
        except LogBackendError:
            raise
        except Exception as exc:  # noqa: BLE001 - any transport/client failure is a log failure
            raise LogBackendError(f"Supabase insert failed: {exc!r}") from exc

        data = getattr(response, "data", None)
        error = getattr(response, "error", None)
        if error is not None:
            raise LogBackendError(f"Supabase insert failed: {error!r}")
        if not data:
            raise LogBackendError("Supabase insert returned no rows")


class DryAuditWriter:
    """Write a redacted row without requiring SELECT or a service key."""

    def __init__(self, dsn: str):
        self._dsn = dsn

    def append(self, category: str, envelope: dict[str, Any]) -> None:
        import psycopg
        from psycopg.types.json import Jsonb

        if envelope.get("environment") != "dry_run":
            raise LogBackendError("Only dry-run events are permitted")
        row = SupabaseLogBackend._row(category, envelope)
        row["envelope"] = Jsonb(row["envelope"])
        try:
            with psycopg.connect(self._dsn, connect_timeout=8, sslmode="verify-full",
                                 sslrootcert=str(Path(__file__).with_name("supabase-ca.crt")),
                                 prepare_threshold=None) as db:
                db.execute("SET LOCAL statement_timeout = '8s'")
                db.execute("""
                    INSERT INTO public.audit_events
                    (category, timestamp_utc, run_id, environment, source, event_type,
                     signal_id, ticker, action, order_id, rejection_reason, approval_status, envelope)
                    VALUES (%(category)s, %(timestamp_utc)s, %(run_id)s, %(environment)s,
                     %(source)s, %(event_type)s, %(signal_id)s, %(ticker)s, %(action)s,
                     %(order_id)s, %(rejection_reason)s, %(approval_status)s, %(envelope)s)
                """ + (" ON CONFLICT DO NOTHING" if row["source"] in ("phase4", "penny99") else ""), row)
        except Exception as exc:
            # Never include connection details in worker logs.
            reason = type(exc).__name__
            for hint in ("certificate verify failed", "password authentication failed",
                         "Tenant or user not found", "timeout expired", "permission denied"):
                if hint in str(exc):
                    reason = hint
                    break
            raise LogBackendError(f"Audit insert failed ({reason})") from None


class DualLogBackend:
    """Write to JSONL and Supabase; fails if either backend fails.

    JSONL is attempted first. If a later backend fails, earlier writes are kept and the
    exception propagates so the audit logger can mark itself unhealthy.
    """

    def __init__(self, *backends: LogBackend) -> None:
        self._backends = backends

    def append(self, category: str, envelope: dict[str, Any]) -> None:
        for backend in self._backends:
            backend.append(category, envelope)


class CallableLogBackend:
    """In-memory backend for tests."""

    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    def append(self, category: str, envelope: dict[str, Any]) -> None:
        self.events.append((category, json_safe(envelope)))


def validate_log_backend_settings(settings: Settings) -> None:
    """Raise :class:`LogBackendError` if ``LOG_BACKEND`` / Supabase env is invalid."""

    mode = (settings.log_backend or "jsonl").strip().lower()
    if mode not in VALID_LOG_BACKENDS:
        raise LogBackendError(
            f"Unknown LOG_BACKEND={settings.log_backend!r}; expected jsonl, supabase, or dual."
        )
    if mode in {"supabase", "dual"}:
        if settings.dry_audit_dsn:
            if settings.environment != "dry_run":
                raise LogBackendError("Dry-run audit writer requires dry_run")
            return
        if not settings.supabase_url or not settings.supabase_service_role_key:
            raise LogBackendError(
                f"LOG_BACKEND={mode!r} requires SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY."
            )


def create_log_backend(settings: Settings) -> LogBackend:
    validate_log_backend_settings(settings)
    mode = (settings.log_backend or "jsonl").strip().lower()
    jsonl = JsonlLogBackend(settings.log_dir)

    if mode == "jsonl":
        return jsonl

    if settings.dry_audit_dsn:
        writer = DryAuditWriter(settings.dry_audit_dsn)
        return DualLogBackend(jsonl, writer) if mode == "dual" else writer

    supabase = SupabaseLogBackend(
        settings.supabase_url,
        settings.supabase_service_role_key,
    )
    if mode == "supabase":
        return supabase
    return DualLogBackend(jsonl, supabase)


def log_backend_failure_message(category: str, exc: BaseException) -> str:
    return f"[audit_logger] FAILED to write category={category!r}: {exc!r}"


def report_log_backend_failure(category: str, exc: BaseException) -> None:
    print(log_backend_failure_message(category, exc), file=sys.stderr)
