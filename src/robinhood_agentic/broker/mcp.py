"""Real Robinhood MCP broker client - gated and disabled by default.

Read-only methods require ``ENABLE_REAL_MCP=true``. Placing an order additionally requires
``TRADING_ENV=live``, ``ENABLE_REAL_MCP_ORDERS=true``, and a caller-supplied stable ``ref_id``.
Pass a concrete :class:`~.mcp_transport.McpTransport` (HTTP by default) so the client can reach
``agent.robinhood.com``.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Optional

from ..config import Settings
from ..models import (
    OrderResult,
    PnLWindow,
    PortfolioSnapshot,
    Position,
    Quote,
    ReviewResult,
    Side,
)
from .mcp_transport import CallableMcpTransport, HttpMcpTransport, McpTransport, McpTransportError


class RealMcpDisabledError(RuntimeError):
    """Raised when a real MCP call is attempted while the latches are disabled."""


def _decimal(value: Any, default: str = "0") -> Decimal:
    if value is None or str(value).strip() == "":
        return Decimal(default)
    return Decimal(str(value))


# Field names the Robinhood MCP may use for a span's realized rate of return, in
# priority order. Live responses use ``total_rate_of_return`` as a percentage string
# (e.g. "0", "-2.5"); we convert to a fraction for risk thresholds.
_REALIZED_RETURN_KEYS: tuple[str, ...] = (
    "total_rate_of_return",
    "rate_of_return",
    "total_return_rate",
)


def _parse_realized_return_rate(data: dict[str, Any]) -> Decimal:
    """Return the span's realized rate of return as a fraction (e.g. -0.02 for -2%).

    Live ``get_realized_pnl`` returns percentage strings under ``total_rate_of_return``.
    Fail closed: if none of the recognized fields are present, raise rather than
    defaulting to 0. A silent 0 would neutralize the daily/weekly loss-limit risk
    checks, which is unsafe in live trading.
    """

    for key in _REALIZED_RETURN_KEYS:
        raw = data.get(key)
        if raw is not None and str(raw).strip() != "":
            return _decimal(raw) / Decimal("100")
    raise McpTransportError(
        "get_realized_pnl response is missing a recognized rate-of-return field "
        f"(looked for {_REALIZED_RETURN_KEYS}); refusing to trade without loss-limit "
        f"data. Keys present: {sorted(data.keys())}"
    )


def _parse_quote(payload: dict[str, Any]) -> Quote:
    return Quote(
        symbol=str(payload["symbol"]).upper(),
        bid_price=_decimal(payload.get("bid_price")),
        ask_price=_decimal(payload.get("ask_price")),
        last_trade_price=_decimal(payload.get("last_trade_price")),
    )


def _parse_portfolio(data: dict[str, Any]) -> PortfolioSnapshot:
    buying_power_block = data.get("buying_power") or {}
    unleveraged = buying_power_block.get("unleveraged_buying_power")
    if unleveraged is None:
        unleveraged = buying_power_block.get("buying_power", data.get("cash", "0"))
    return PortfolioSnapshot(
        total_value=_decimal(data.get("total_value")),
        cash=_decimal(data.get("cash")),
        buying_power=_decimal(unleveraged),
    )


def _parse_positions(data: dict[str, Any]) -> list[Position]:
    positions: list[Position] = []
    for row in data.get("positions") or []:
        if not row:
            continue
        qty = _decimal(row.get("quantity"))
        if qty == 0:
            continue
        avg = row.get("average_buy_price")
        positions.append(
            Position(
                symbol=str(row["symbol"]).upper(),
                quantity=qty,
                average_buy_price=_decimal(avg) if avg not in (None, "") else None,
            )
        )
    return positions


def _parse_order_result(data: dict[str, Any], *, ref_id: Optional[str]) -> OrderResult:
    order = data.get("order") or data
    if not isinstance(order, dict):
        order = {}
    qty_raw = order.get("quantity") or "0"
    filled_raw = (
        order.get("cumulative_quantity")
        or order.get("filled_quantity")
        or order.get("filled_qty")
        or 0
    )
    requested = int(_decimal(qty_raw))
    filled = int(_decimal(filled_raw, default="0"))
    state = str(order.get("state") or "unknown")
    if filled == 0 and state.lower() in {"filled", "executed"}:
        filled = requested
    raw_ref = str(order.get("ref_id") or ref_id or "")
    return OrderResult(
        order_id=str(order.get("id") or ""),
        symbol=str(order.get("symbol") or "").upper(),
        side=Side(str(order.get("side") or "buy").lower()),
        quantity=requested,
        limit_price=_decimal(order.get("price") or order.get("limit_price")),
        state=state,
        raw={"order": order, "ref_id": raw_ref},
        filled_quantity=filled,
        ref_id=raw_ref,
    )


class McpBrokerClient:
    def __init__(
        self,
        settings: Settings,
        *,
        transport: Optional[McpTransport] = None,
    ) -> None:
        self._settings = settings
        self._transport = transport or self._default_transport(settings)

    @staticmethod
    def _default_transport(settings: Settings) -> McpTransport:
        headers: dict[str, str] = {}
        if settings.robinhood_mcp_authorization:
            headers["Authorization"] = settings.robinhood_mcp_authorization
        return HttpMcpTransport(settings.mcp_url, headers=headers or None)

    def _require_read(self) -> None:
        if not self._settings.enable_real_mcp:
            raise RealMcpDisabledError(
                "Real Robinhood MCP is disabled. Set ENABLE_REAL_MCP=true to enable read access."
            )

    def _require_orders(self) -> None:
        self._require_read()
        if not self._settings.enable_real_mcp_orders:
            raise RealMcpDisabledError(
                "Real MCP order placement is disabled. Set ENABLE_REAL_MCP_ORDERS=true to enable it."
            )
        if not self._settings.is_live:
            raise RealMcpDisabledError(
                "Real MCP order placement requires TRADING_ENV=live. "
                f"Current TRADING_ENV={self._settings.environment!r}."
            )

    def _call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            return self._transport.call_tool(name, arguments)
        except McpTransportError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise McpTransportError(f"MCP call {name!r} failed: {exc}") from exc

    def get_portfolio(self, account_number: str) -> PortfolioSnapshot:
        self._require_read()
        data = self._call("get_portfolio", {"account_number": account_number})
        return _parse_portfolio(data)

    def get_equity_positions(self, account_number: str) -> list[Position]:
        self._require_read()
        data = self._call("get_equity_positions", {"account_number": account_number})
        return _parse_positions(data)

    def get_equity_quotes(self, symbols: list[str]) -> dict[str, Quote]:
        self._require_read()
        data = self._call("get_equity_quotes", {"symbols": [s.upper() for s in symbols]})
        quotes: dict[str, Quote] = {}
        for item in data.get("results") or []:
            quote_payload = (item or {}).get("quote")
            if quote_payload:
                quote = _parse_quote(quote_payload)
                quotes[quote.symbol] = quote
        return quotes

    def get_realized_pnl(self, account_number: str, span: str) -> PnLWindow:
        self._require_read()
        data = self._call(
            "get_realized_pnl",
            {
                "account_number": account_number,
                "span": span,
                # Live API rejects calls without an asset class.
                "asset_classes": ["equity"],
            },
        )
        rate = _parse_realized_return_rate(data)
        return PnLWindow(span=span, realized_pnl=rate)

    def review_equity_order(
        self,
        account_number: str,
        symbol: str,
        side: Side,
        order_type: str,
        quantity: int,
        limit_price: Decimal,
    ) -> ReviewResult:
        self._require_read()
        data = self._call(
            "review_equity_order",
            {
                "account_number": account_number,
                "symbol": symbol.upper(),
                "side": side.value,
                "type": order_type,
                "quantity": str(quantity),
                "limit_price": str(limit_price),
            },
        )
        quote_payload = data.get("quote_data") or {}
        quote = _parse_quote(quote_payload) if quote_payload else Quote(
            symbol=symbol.upper(),
            bid_price=limit_price,
            ask_price=limit_price,
            last_trade_price=limit_price,
        )
        return ReviewResult(
            symbol=symbol.upper(),
            side=side,
            quantity=quantity,
            limit_price=limit_price,
            quote=quote,
            order_checks=data.get("order_checks") or {},
            market_data_disclosure=str(data.get("market_data_disclosure") or ""),
        )

    def get_equity_orders(
        self,
        account_number: str,
        *,
        order_id: Optional[str] = None,
        ref_id: Optional[str] = None,
    ) -> list[OrderResult]:
        """Query working/historical equity orders for reconciliation (read-only)."""

        self._require_read()
        arguments: dict[str, Any] = {"account_number": account_number}
        if order_id:
            arguments["order_id"] = order_id
        if ref_id:
            arguments["ref_id"] = ref_id
        data = self._call("get_equity_orders", arguments)
        rows = data.get("orders") or data.get("results") or data.get("data") or []
        if isinstance(data, dict) and data.get("order"):
            rows = [data]
        if isinstance(rows, dict):
            rows = [rows]
        results: list[OrderResult] = []
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            parsed = _parse_order_result(row, ref_id=ref_id)
            if order_id and parsed.order_id and parsed.order_id != order_id:
                continue
            if ref_id and parsed.ref_id != ref_id:
                continue
            results.append(parsed)
        return results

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
        self._require_orders()
        if not (ref_id or "").strip():
            raise RealMcpDisabledError(
                "Live MCP order placement requires a caller-supplied stable ref_id; "
                "refusing to mint a new brokerage identity."
            )
        ref = str(ref_id).strip()
        data = self._call(
            "place_equity_order",
            {
                "account_number": account_number,
                "symbol": symbol.upper(),
                "side": side.value,
                "type": order_type,
                "quantity": str(quantity),
                "limit_price": str(limit_price),
                "ref_id": ref,
            },
        )
        return _parse_order_result(data, ref_id=ref)


__all__ = [
    "CallableMcpTransport",
    "McpBrokerClient",
    "McpTransportError",
    "RealMcpDisabledError",
]
