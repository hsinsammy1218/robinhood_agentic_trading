"""Instrument-correct long ETF stops for TQQQ/SQQQ execution.

The signal engine (`vendor/tqqq-sqqq-alerts`) analyzes QQQ and writes ``stop_price`` as a
QQQ reference level. Those values are not executable TQQQ/SQQQ protective prices and must
not be passed into share sizing.

This module never converts QQQ dollars to ETF dollars (including via a 3x multiplier).
It either:

1. Uses an explicit journal ``etf_stop_price`` when that price is a valid long stop
   versus the live ETF limit, or
2. Applies the engine's ``STOP_LOSS_PCT`` to the live ETF limit. Both TQQQ and SQQQ
   are long share purchases, so the executable stop is always below the entry:

   ``stop = limit * (1 - stop_loss_pct)``

That is the same percentage the watcher uses on QQQ, applied to the instrument we buy.
"""

from __future__ import annotations

from decimal import Decimal

from .sizing import InvalidStopError, assert_valid_long_stop


def long_stop_from_pct(limit_price: Decimal, stop_loss_pct: Decimal) -> Decimal:
    """Return a long ETF stop ``limit * (1 - pct)`` or raise :class:`InvalidStopError`."""

    limit_price = Decimal(limit_price)
    stop_loss_pct = Decimal(stop_loss_pct)
    if stop_loss_pct <= 0 or stop_loss_pct >= 1:
        raise InvalidStopError(
            f"STOP_LOSS_PCT must be between 0 and 1 exclusive, got {stop_loss_pct}."
        )
    stop = limit_price * (1 - stop_loss_pct)
    assert_valid_long_stop(limit_price, stop)
    return stop


def resolve_executable_long_stop(
    *,
    limit_price: Decimal,
    journal_etf_stop: Decimal | None,
    stop_loss_pct: Decimal,
) -> Decimal:
    """Pick a valid long ETF stop for sizing.

    An explicit ``etf_stop_price`` that fails validation is not ignored and does not
    fall back to the percentage stop. Missing ``etf_stop_price`` uses ``STOP_LOSS_PCT``.
    """

    limit_price = Decimal(limit_price)
    if journal_etf_stop is not None:
        assert_valid_long_stop(limit_price, Decimal(journal_etf_stop))
        return Decimal(journal_etf_stop)
    return long_stop_from_pct(limit_price, stop_loss_pct)
