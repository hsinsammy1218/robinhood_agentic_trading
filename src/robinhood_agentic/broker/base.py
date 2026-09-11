"""Broker client protocol.

The executor depends only on this interface, so the mock and the real MCP client are
interchangeable. Method names and shapes mirror the Robinhood MCP equity tools.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Optional, Protocol, runtime_checkable

from ..models import (
    OrderResult,
    PnLWindow,
    PortfolioSnapshot,
    Position,
    Quote,
    ReviewResult,
    Side,
)


@runtime_checkable
class BrokerClient(Protocol):
    def get_portfolio(self, account_number: str) -> PortfolioSnapshot: ...

    def get_equity_positions(self, account_number: str) -> list[Position]: ...

    def get_equity_quotes(self, symbols: list[str]) -> dict[str, Quote]: ...

    def get_realized_pnl(self, account_number: str, span: str) -> PnLWindow: ...

    def review_equity_order(
        self,
        account_number: str,
        symbol: str,
        side: Side,
        order_type: str,
        quantity: int,
        limit_price: Decimal,
    ) -> ReviewResult: ...

    def place_equity_order(
        self,
        account_number: str,
        symbol: str,
        side: Side,
        order_type: str,
        quantity: int,
        limit_price: Decimal,
        ref_id: Optional[str] = None,
    ) -> OrderResult: ...

    def get_equity_orders(
        self,
        account_number: str,
        *,
        order_id: Optional[str] = None,
        ref_id: Optional[str] = None,
    ) -> list[OrderResult]: ...
