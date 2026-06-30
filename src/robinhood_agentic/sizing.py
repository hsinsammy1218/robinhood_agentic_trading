"""Position sizing.

Share quantity is the smaller of three caps, then floored to whole shares:

a) Maximum allocation: ``max_position_pct`` of total account value.
b) Cash floor: the spend that still leaves at least ``min_cash_pct`` of the account in cash.
c) Risk cap: the size whose stop-loss risk per share is at most ``max_risk_pct`` of the account.

If the result is below one share, do not trade (return 0).
"""

from __future__ import annotations

from decimal import Decimal, ROUND_DOWN


def _floor_shares(value: Decimal) -> int:
    if value <= 0:
        return 0
    return int(value.to_integral_value(rounding=ROUND_DOWN))


def compute_share_quantity(
    account_value: Decimal,
    cash: Decimal,
    limit_price: Decimal,
    stop_price: Decimal | None,
    *,
    max_position_pct: Decimal = Decimal("0.10"),
    min_cash_pct: Decimal = Decimal("0.20"),
    max_risk_pct: Decimal = Decimal("0.01"),
) -> int:
    """Return the whole-share quantity to trade (0 means do not trade)."""

    account_value = Decimal(account_value)
    cash = Decimal(cash)
    limit_price = Decimal(limit_price)

    if limit_price <= 0 or account_value <= 0:
        return 0

    # a) Allocation cap.
    alloc_budget = account_value * max_position_pct
    shares_alloc = alloc_budget / limit_price

    # b) Cash-floor cap: spendable while keeping the minimum cash reserve.
    min_cash_reserve = account_value * min_cash_pct
    spendable = cash - min_cash_reserve
    shares_cash = spendable / limit_price if spendable > 0 else Decimal(0)

    candidates = [shares_alloc, shares_cash]

    # c) Risk cap (only when a stop is provided and below the entry for a long).
    if stop_price is not None:
        stop_price = Decimal(stop_price)
        risk_per_share = limit_price - stop_price
        if risk_per_share > 0:
            risk_budget = account_value * max_risk_pct
            shares_risk = risk_budget / risk_per_share
            candidates.append(shares_risk)

    smallest = min(candidates)
    return _floor_shares(smallest)
