"""Position sizing: min of allocation cap, cash floor, and stop-risk cap; floored to shares."""

from __future__ import annotations

from decimal import Decimal

import pytest

from robinhood_agentic.sizing import InvalidStopError, compute_share_quantity


def test_standard_case_allocation_or_risk_binds():
    # $10k account, $72 price, stop $66.93 (risk ~$5.07/share).
    # alloc cap: 1000/72 = 13.8 -> 13 ; cash cap: 8000/72 = 111 ; risk cap: 100/5.07 = 19.7 -> 19
    # smallest -> 13 shares (allocation binds).
    qty = compute_share_quantity(
        account_value=Decimal("10000"),
        cash=Decimal("10000"),
        limit_price=Decimal("72"),
        stop_price=Decimal("66.9264"),
    )
    assert qty == 13


def test_risk_cap_binds_with_wide_stop():
    # Wide stop -> large per-share risk -> risk cap is the smallest.
    # risk/share = 72 - 22 = 50 ; risk budget 100 -> 2 shares.
    qty = compute_share_quantity(
        account_value=Decimal("10000"),
        cash=Decimal("10000"),
        limit_price=Decimal("72"),
        stop_price=Decimal("22"),
    )
    assert qty == 2


def test_low_account_returns_zero():
    # $500 account: alloc cap 50/72 = 0.69 -> floors to 0 -> do not trade.
    qty = compute_share_quantity(
        account_value=Decimal("500"),
        cash=Decimal("500"),
        limit_price=Decimal("72"),
        stop_price=Decimal("66"),
    )
    assert qty == 0


def test_cash_floor_binds():
    # Account $10k but only $2.5k cash: spendable above 20% reserve = 500 -> 500/72 = 6 shares.
    qty = compute_share_quantity(
        account_value=Decimal("10000"),
        cash=Decimal("2500"),
        limit_price=Decimal("72"),
        stop_price=Decimal("66.9264"),
    )
    assert qty == 6


def test_always_integer_floor_not_round():
    qty = compute_share_quantity(
        account_value=Decimal("10000"),
        cash=Decimal("10000"),
        limit_price=Decimal("71.9"),  # alloc cap 1000/71.9 = 13.9 -> floor 13
        stop_price=None,
    )
    assert isinstance(qty, int)
    assert qty == 13


def test_valid_same_instrument_stop_binds_max_risk_pct():
    qty = compute_share_quantity(
        account_value=Decimal("10000"),
        cash=Decimal("10000"),
        limit_price=Decimal("72"),
        stop_price=Decimal("22"),
    )
    assert qty == 2


def test_qqq_denominated_stop_does_not_skip_risk_cap():
    with pytest.raises(InvalidStopError, match="not below long entry"):
        compute_share_quantity(
            account_value=Decimal("10000"),
            cash=Decimal("10000"),
            limit_price=Decimal("72"),
            stop_price=Decimal("480"),
        )


def test_sqqq_inverted_signal_stop_is_rejected():
    with pytest.raises(InvalidStopError, match="not below long entry"):
        compute_share_quantity(
            account_value=Decimal("10000"),
            cash=Decimal("10000"),
            limit_price=Decimal("20.20"),
            stop_price=Decimal("21.80"),
        )


def test_stop_above_long_entry_is_rejected():
    with pytest.raises(InvalidStopError):
        compute_share_quantity(
            account_value=Decimal("10000"),
            cash=Decimal("10000"),
            limit_price=Decimal("72"),
            stop_price=Decimal("73"),
        )


def test_live_require_stop_rejects_missing_stop():
    with pytest.raises(InvalidStopError, match="instrument-correct ETF stop"):
        compute_share_quantity(
            account_value=Decimal("10000"),
            cash=Decimal("10000"),
            limit_price=Decimal("72"),
            stop_price=None,
            require_stop=True,
        )
