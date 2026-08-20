"""Position sizing.

Share quantity is the smaller of three caps, then floored to whole shares:

a) Maximum allocation: ``max_position_pct`` of total account value.
b) Cash floor: the spend that still leaves at least ``min_cash_pct`` of the account in cash.
c) Risk cap: the size whose stop-loss risk per share is at most ``max_risk_pct`` of the account.

The risk cap is only applied when an **instrument-correct** executable stop is supplied
(same ETF as the order, stop below the long entry, positive risk-per-share). A stop that
fails those checks is never ignored: this module raises rather than silently sizing on
allocation/cash caps alone.

Journal ``stop_price`` values from the signal engine are QQQ-denominated and must not be
passed here as ``stop_price``. Live entries that lack an executable ETF stop must fail
closed in the runner/risk layer (``require_stop=True``).

If the result is below one share, do not trade (return 0).
"""

from __future__ import annotations

from decimal import Decimal, ROUND_DOWN


class InvalidStopError(ValueError):
    """Raised when a supplied stop cannot be used for ETF risk sizing."""


def _floor_shares(value: Decimal) -> int:
    if value <= 0:
        return 0
    return int(value.to_integral_value(rounding=ROUND_DOWN))


def assert_valid_long_stop(limit_price: Decimal, stop_price: Decimal) -> Decimal:
    """Return positive risk-per-share for a long, or raise :class:`InvalidStopError`.

    A valid executable stop is strictly below the limit (long) so that
    ``limit - stop > 0``. Stops at/above the entry, zero/negative prices, and
    QQQ-denominated levels (typically hundreds vs ETF tens) fail this check.
    """

    limit_price = Decimal(limit_price)
    stop_price = Decimal(stop_price)
    if stop_price <= 0 or limit_price <= 0:
        raise InvalidStopError(
            f"Stop {stop_price} and limit {limit_price} must be positive ETF prices."
        )
    risk_per_share = limit_price - stop_price
    if risk_per_share <= 0:
        raise InvalidStopError(
            f"Stop {stop_price} is not below long entry {limit_price}; "
            "refusing to size without a positive ETF risk-per-share. "
            "QQQ signal stops and inverted SQQQ signal stops are not executable."
        )
    return risk_per_share


def compute_share_quantity(
    account_value: Decimal,
    cash: Decimal,
    limit_price: Decimal,
    stop_price: Decimal | None,
    *,
    max_position_pct: Decimal = Decimal("0.10"),
    min_cash_pct: Decimal = Decimal("0.20"),
    max_risk_pct: Decimal = Decimal("0.01"),
    require_stop: bool = False,
) -> int:
    """Return the whole-share quantity to trade (0 means do not trade).

    ``require_stop=True`` (live entries) fails closed when no executable stop is given.
    When a stop is given it must pass :func:`assert_valid_long_stop`; it is never skipped.
    """

    account_value = Decimal(account_value)
    cash = Decimal(cash)
    limit_price = Decimal(limit_price)

    if limit_price <= 0 or account_value <= 0:
        return 0

    if require_stop and stop_price is None:
        raise InvalidStopError(
            "Live entry sizing requires an instrument-correct ETF stop; none was supplied."
        )

    # a) Allocation cap.
    alloc_budget = account_value * max_position_pct
    shares_alloc = alloc_budget / limit_price

    # b) Cash-floor cap: spendable while keeping the minimum cash reserve.
    min_cash_reserve = account_value * min_cash_pct
    spendable = cash - min_cash_reserve
    shares_cash = spendable / limit_price if spendable > 0 else Decimal(0)

    candidates = [shares_alloc, shares_cash]

    # c) Risk cap — mandatory when a stop is present; never silently omitted.
    if stop_price is not None:
        risk_per_share = assert_valid_long_stop(limit_price, Decimal(stop_price))
        risk_budget = account_value * max_risk_pct
        shares_risk = risk_budget / risk_per_share
        candidates.append(shares_risk)

    smallest = min(candidates)
    return _floor_shares(smallest)
