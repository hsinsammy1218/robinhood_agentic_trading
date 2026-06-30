"""Identifiers and timestamps for correlating audit events.

A ``run_id`` is created once per assistant session; a ``signal_id`` is created once per ingested
journal row and stays stable through risk, approval, and order events so the trail can be
reconstructed later by grepping either id.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone


def new_run_id() -> str:
    return str(uuid.uuid4())


def new_signal_id() -> str:
    return str(uuid.uuid4())


def utc_now_iso() -> str:
    """Current UTC time as ISO-8601 with a trailing ``Z``."""

    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class RunContext:
    """Carries the run identity and environment for a session."""

    environment: str
    run_id: str = field(default_factory=new_run_id)

    def new_signal_id(self) -> str:
        return new_signal_id()
