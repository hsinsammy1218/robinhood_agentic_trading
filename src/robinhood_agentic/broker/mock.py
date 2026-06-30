"""In-memory mock Robinhood client.

No network. State is seeded in the constructor; every call is recorded in ``self.calls`` so tests
can assert what happened. Orders fill immediately at the limit price and update positions/cash.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Optional

from ..models import (
    OrderResult,
    PnLWindow,
    PortfolioSnapshot,
    Position,
    Quote,
    ReviewResult,
    Side,
)


class MockRobinhoodClient:
    def __init__(
        self,
        *,
        portfolio: Optional[PortfolioSnapshot] = None,
        positions: Optional[list[Position]] = None,
        quotes: Optional[dict[str, Quote]] = None,
        realized_pnl: Optional[dict[str, Decimal]] = None,
    ) -> None:
        self._portfolio = portfolio or PortfolioSnapshot(
            total_value=Decimal("10000"),
            cash=Decimal("10000"),
            buying_power=Decimal("10000"),
        )
        self._positions = {p.symbol.upper(): p for p in (positions or [])}
        self._quotes = quotes or {}
        self._realized_pnl = realized_pnl or {}
        self.calls: list[tuple[str, dict]] = []
        self.orders: list[OrderResult] = []

    def _record(self, name: str, **kwargs) -> None:
        self.calls.append((name, kwargs))

    def call_count(self, name: str) -> int:
        return sum(1 for call_name, _ in self.calls if call_name == name)

    def get_portfolio(self, account_number: str) -> PortfolioSnapshot:
        self._record("get_portfolio", account_number=account_number)
        return self._portfolio

    def get_equity_positions(self, account_number: str) -> list[Position]:
        self._record("get_equity_positions", account_number=account_number)
        return list(self._positions.values())

    def get_equity_quotes(self, symbols: list[str]) -> dict[str, Quote]:
        self._record("get_equity_quotes", symbols=symbols)
        return {s.upper(): self._quotes[s.upper()] for s in symbols if s.upper() in self._quotes}

    def get_realized_pnl(self, account_number: str, span: str) -> PnLWindow:
        self._record("get_realized_pnl", account_number=account_number, span=span)
        return PnLWindow(span=span, realized_pnl=self._realized_pnl.get(span, Decimal("0")))

    def review_equity_order(
        self,
        account_number: str,
        symbol: str,
        side: Side,
        order_type: str,
        quantity: int,
        limit_price: Decimal,
    ) -> ReviewResult:
        self._record(
            "review_equity_order",
            account_number=account_number,
            symbol=symbol,
            side=side,
            order_type=order_type,
            quantity=quantity,
            limit_price=limit_price,
        )
        quote = self._quotes.get(
            symbol.upper(),
            Quote(
                symbol=symbol.upper(),
                bid_price=limit_price,
                ask_price=limit_price,
                last_trade_price=limit_price,
            ),
        )
        disclosure = (
            f"Bid ${quote.bid_price} \u00b7 Ask ${quote.ask_price} \u00b7 "
            f"Last ${quote.last_trade_price}. (mock data)"
        )
        return ReviewResult(
            symbol=symbol.upper(),
            side=side,
            quantity=quantity,
            limit_price=limit_price,
            quote=quote,
            order_checks={},
            market_data_disclosure=disclosure,
        )

    def place_equity_order(
        self,
        account_number: str,
        symbol: str,
        side: Side,
        order_type: str,
        quantity: int,
        limit_price: Decimal,
        ref_id: Optional[str] = None,
    ) -> OrderResult:
        self._record(
            "place_equity_order",
            account_number=account_number,
            symbol=symbol,
            side=side,
            order_type=order_type,
            quantity=quantity,
            limit_price=limit_price,
            ref_id=ref_id,
        )
        symbol = symbol.upper()
        notional = Decimal(limit_price) * Decimal(quantity)

        if side == Side.BUY:
            existing = self._positions.get(symbol)
            new_qty = (existing.quantity if existing else Decimal(0)) + Decimal(quantity)
            self._positions[symbol] = Position(
                symbol=symbol, quantity=new_qty, average_buy_price=Decimal(limit_price)
            )
            self._portfolio = PortfolioSnapshot(
                total_value=self._portfolio.total_value,
                cash=self._portfolio.cash - notional,
                buying_power=self._portfolio.buying_power - notional,
            )
        else:  # SELL
            existing = self._positions.get(symbol)
            if existing is not None:
                remaining = existing.quantity - Decimal(quantity)
                if remaining <= 0:
                    self._positions.pop(symbol, None)
                else:
                    self._positions[symbol] = Position(
                        symbol=symbol,
                        quantity=remaining,
                        average_buy_price=existing.average_buy_price,
                    )
            self._portfolio = PortfolioSnapshot(
                total_value=self._portfolio.total_value,
                cash=self._portfolio.cash + notional,
                buying_power=self._portfolio.buying_power + notional,
            )

        result = OrderResult(
            order_id=str(uuid.uuid4()),
            symbol=symbol,
            side=side,
            quantity=quantity,
            limit_price=Decimal(limit_price),
            state="filled",
            raw={"placed_agent": "mock", "ref_id": ref_id},
        )
        self.orders.append(result)
        return result
