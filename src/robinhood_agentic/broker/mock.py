"""In-memory mock Robinhood client.

No network. State is seeded in the constructor; every call is recorded in ``self.calls`` so tests
can assert what happened. By default orders fill immediately at the limit price and update
positions/cash. Tests can set ``place_state`` / ``raise_after_accept`` to simulate live MCP.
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
        place_state: str = "filled",
        raise_before_accept: Optional[BaseException] = None,
        raise_after_accept: Optional[BaseException] = None,
        filled_quantity_on_place: Optional[int] = None,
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
        self.place_state = place_state
        self.raise_before_accept = raise_before_accept
        self.raise_after_accept = raise_after_accept
        self.filled_quantity_on_place = filled_quantity_on_place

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

    def get_equity_orders(
        self,
        account_number: str,
        *,
        order_id: Optional[str] = None,
        ref_id: Optional[str] = None,
    ) -> list[OrderResult]:
        self._record(
            "get_equity_orders",
            account_number=account_number,
            order_id=order_id,
            ref_id=ref_id,
        )
        results = list(self.orders)
        if order_id:
            results = [o for o in results if o.order_id == order_id]
        if ref_id:
            results = [o for o in results if o.ref_id == ref_id]
        return results

    def set_order_state(
        self,
        *,
        order_id: str | None = None,
        ref_id: str | None = None,
        state: str,
        filled_quantity: Optional[int] = None,
        apply_fill: bool = True,
    ) -> OrderResult:
        """Test helper: mutate a stored order's broker state."""

        found: OrderResult | None = None
        index = -1
        for i, order in enumerate(self.orders):
            if order_id and order.order_id == order_id:
                found, index = order, i
                break
            if ref_id and order.ref_id == ref_id:
                found, index = order, i
                break
        if found is None:
            raise KeyError("order not found")
        new_filled = found.filled_quantity if filled_quantity is None else filled_quantity
        if state.lower() in {"filled", "executed"} and new_filled <= 0:
            new_filled = found.quantity
        updated = OrderResult(
            order_id=found.order_id,
            symbol=found.symbol,
            side=found.side,
            quantity=found.quantity,
            limit_price=found.limit_price,
            state=state,
            raw=found.raw,
            filled_quantity=new_filled,
            ref_id=found.ref_id,
        )
        previously_filled = found.state.lower() in {"filled", "executed"}
        now_filled = state.lower() in {"filled", "executed"}
        self.orders[index] = updated
        if apply_fill and now_filled and not previously_filled:
            self._apply_fill(updated)
        return updated

    def _apply_fill(self, result: OrderResult) -> None:
        symbol = result.symbol.upper()
        qty = result.filled_quantity if result.filled_quantity > 0 else result.quantity
        notional = Decimal(result.limit_price) * Decimal(qty)
        if result.side == Side.BUY:
            existing = self._positions.get(symbol)
            new_qty = (existing.quantity if existing else Decimal(0)) + Decimal(qty)
            self._positions[symbol] = Position(
                symbol=symbol, quantity=new_qty, average_buy_price=Decimal(result.limit_price)
            )
            self._portfolio = PortfolioSnapshot(
                total_value=self._portfolio.total_value,
                cash=self._portfolio.cash - notional,
                buying_power=self._portfolio.buying_power - notional,
            )
        else:
            existing = self._positions.get(symbol)
            if existing is not None:
                remaining = existing.quantity - Decimal(qty)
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
        if self.raise_before_accept is not None:
            raise self.raise_before_accept

        symbol = symbol.upper()
        ref = str(ref_id or "")
        if ref:
            existing = next((o for o in self.orders if o.ref_id == ref), None)
            if existing is not None:
                return existing

        state = self.place_state
        filled_qty = self.filled_quantity_on_place
        if filled_qty is None:
            filled_qty = quantity if state.lower() in {"filled", "executed"} else 0
        result = OrderResult(
            order_id=str(uuid.uuid4()),
            symbol=symbol,
            side=side,
            quantity=quantity,
            limit_price=Decimal(limit_price),
            state=state,
            raw={"placed_agent": "mock", "ref_id": ref},
            filled_quantity=int(filled_qty),
            ref_id=ref,
        )
        self.orders.append(result)
        if state.lower() in {"filled", "executed"}:
            self._apply_fill(result)
        if self.raise_after_accept is not None:
            raise self.raise_after_accept
        return result
