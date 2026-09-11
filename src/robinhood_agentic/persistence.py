"""Atomic JSON persistence for runner/execution state.

Live order identity lives in ``runner_state.json``. A torn write must not leave a
half-formed file that later loads as empty and allows a duplicate order.
Corrupt existing state fails closed rather than resetting to a blank cursor.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any


class StateIntegrityError(RuntimeError):
    """Raised when on-disk runner state cannot be trusted."""


def atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    """Serialize ``data`` and replace ``path`` via same-directory rename."""

    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def load_json_object(path: Path) -> dict[str, Any] | None:
    """Load a JSON object from ``path``.

    Returns ``None`` when the file does not exist (first run). Raises
    :class:`StateIntegrityError` if the file exists but is unreadable, invalid
    JSON, or not an object. Never invents an empty cursor for a corrupt file.
    """

    if not path.exists():
        return None
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, json.JSONDecodeError) as exc:
        raise StateIntegrityError(
            f"Runner state at {path} is corrupt or unreadable; refusing to trade. {exc}"
        ) from exc
    if not isinstance(data, dict):
        raise StateIntegrityError(
            f"Runner state at {path} is not a JSON object; refusing to trade."
        )
    return data
