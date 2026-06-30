"""Reconcile the bot's position memory (position_state.json) against broker holdings.

The broker is always the source of truth. When the bot's memory disagrees with what the account
actually holds, we surface the mismatch and flag that the JSON needs a manual update; we never let
stale bot memory drive a trade.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Optional

from .models import Position, PositionState, ReconcileResult, ReconcileStatus

ALLOWED_SYMBOLS = ("TQQQ", "SQQQ")


def _to_decimal(value) -> Optional[Decimal]:
    if value is None or str(value).strip() == "":
        return None
    try:
        return Decimal(str(value))
    except Exception:  # noqa: BLE001
        return None


def load_position_state(path: str | Path) -> PositionState:
    """Load position_state.json into a :class:`PositionState`.

    A missing file is treated as flat (no position), which is the safe default.
    """

    path = Path(path)
    if not path.exists():
        return PositionState(symbol=None, entry_price=None, entry_time=None,
                             last_signal=None, updated_at=None)
    data = json.loads(path.read_text(encoding="utf-8"))
    symbol = (data.get("symbol") or None)
    if symbol:
        symbol = str(symbol).upper()
    return PositionState(
        symbol=symbol,
        entry_price=_to_decimal(data.get("entry_price")),
        entry_time=data.get("entry_time"),
        last_signal=data.get("last_signal"),
        updated_at=data.get("updated_at"),
    )


def _held_symbol(positions: list[Position]) -> Optional[str]:
    """Return the single allowed symbol currently held, if any (ignores zero-qty rows)."""

    for pos in positions:
        if pos.symbol.upper() in ALLOWED_SYMBOLS and pos.quantity != 0:
            return pos.symbol.upper()
    return None


def reconcile(state: PositionState, positions: list[Position]) -> ReconcileResult:
    """Compare bot memory against broker holdings.

    - Same symbol (or both flat) -> reconciled.
    - State thinks we hold something but broker is flat -> state is stale; broker wins.
    - State and broker hold different symbols -> mismatch; block until manually resolved.
    """

    broker_symbol = _held_symbol(positions)
    state_symbol = state.symbol.upper() if state.symbol else None

    if broker_symbol == state_symbol:
        if broker_symbol is None:
            return ReconcileResult(
                status=ReconcileStatus.RECONCILED,
                reason="Both bot memory and broker are flat.",
                needs_manual_update=False,
            )
        return ReconcileResult(
            status=ReconcileStatus.RECONCILED,
            reason=f"Bot memory and broker agree on {broker_symbol}.",
            needs_manual_update=False,
        )

    if broker_symbol is None and state_symbol is not None:
        return ReconcileResult(
            status=ReconcileStatus.STATE_STALE,
            reason=(
                f"Bot memory shows {state_symbol} but the broker is flat. "
                "Broker wins; position_state.json should be reset to flat."
            ),
            needs_manual_update=True,
        )

    return ReconcileResult(
        status=ReconcileStatus.BROKER_MISMATCH,
        reason=(
            f"Bot memory shows {state_symbol or 'flat'} but the broker holds "
            f"{broker_symbol or 'nothing'}. Resolve manually before trading."
        ),
        needs_manual_update=True,
    )
