"""Atomic runner-state persistence fail-closed behavior."""

from __future__ import annotations

from pathlib import Path

import pytest

from robinhood_agentic.persistence import (
    StateIntegrityError,
    atomic_write_json,
    load_json_object,
)


def test_missing_state_file_returns_none(tmp_path):
    assert load_json_object(tmp_path / "missing.json") is None


def test_corrupt_state_raises(tmp_path):
    path = tmp_path / "runner_state.json"
    path.write_text("[]", encoding="utf-8")
    with pytest.raises(StateIntegrityError, match="not a JSON object"):
        load_json_object(path)


def test_invalid_json_raises(tmp_path):
    path = tmp_path / "runner_state.json"
    path.write_text("{", encoding="utf-8")
    with pytest.raises(StateIntegrityError, match="corrupt"):
        load_json_object(path)


def test_atomic_write_roundtrip(tmp_path):
    path = tmp_path / "runner_state.json"
    atomic_write_json(path, {"last_fingerprint": "abc", "in_flight": None})
    data = load_json_object(path)
    assert data["last_fingerprint"] == "abc"
    leftovers = list(tmp_path.glob(".runner_state.json.*.tmp"))
    assert leftovers == []
