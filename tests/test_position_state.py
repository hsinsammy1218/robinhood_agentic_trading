"""Reconciliation between bot memory (position_state.json) and broker holdings."""

from __future__ import annotations

import json
from decimal import Decimal

from robinhood_agentic.models import Position, PositionState, ReconcileStatus
from robinhood_agentic.position_state import load_position_state, reconcile


def _state(symbol):
    return PositionState(
        symbol=symbol,
        entry_price=Decimal("72.5") if symbol else None,
        entry_time="2026-06-12T14:00:06Z" if symbol else None,
        last_signal="BUY" if symbol else None,
        updated_at="2026-06-12T16:30:00Z" if symbol else None,
    )


def test_load_position_state_schema(tmp_path):
    path = tmp_path / "position_state.json"
    path.write_text(
        json.dumps(
            {
                "symbol": "TQQQ",
                "entry_price": 716.569,
                "entry_time": "2026-06-12T14:00:06Z",
                "last_signal": "CASH",
                "updated_at": "2026-06-17T19:30:04Z",
            }
        ),
        encoding="utf-8",
    )
    state = load_position_state(path)
    assert state.symbol == "TQQQ"
    assert state.entry_price == Decimal("716.569")
    assert state.last_signal == "CASH"
    assert not state.is_flat


def test_missing_file_is_flat(tmp_path):
    state = load_position_state(tmp_path / "does_not_exist.json")
    assert state.is_flat


def test_reconciled_when_both_hold_tqqq():
    result = reconcile(_state("TQQQ"), [Position("TQQQ", Decimal("10"))])
    assert result.status == ReconcileStatus.RECONCILED
    assert not result.needs_manual_update


def test_state_stale_when_broker_flat():
    result = reconcile(_state("TQQQ"), [])
    assert result.status == ReconcileStatus.STATE_STALE
    assert result.needs_manual_update


def test_broker_mismatch_when_symbols_differ():
    result = reconcile(_state("TQQQ"), [Position("SQQQ", Decimal("5"))])
    assert result.status == ReconcileStatus.BROKER_MISMATCH
    assert result.needs_manual_update


def test_reconciled_when_both_flat():
    result = reconcile(_state(None), [])
    assert result.status == ReconcileStatus.RECONCILED
    assert not result.needs_manual_update


def test_zero_quantity_position_treated_as_flat():
    result = reconcile(_state(None), [Position("TQQQ", Decimal("0"))])
    assert result.status == ReconcileStatus.RECONCILED
