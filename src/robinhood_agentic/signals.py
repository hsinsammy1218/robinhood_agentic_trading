"""Parse the bot's journal rows into signals and concrete trade intents.

Journal ``stop_price`` is a QQQ reference level. Optional ``etf_stop_price`` is an
instrument-correct TQQQ/SQQQ long stop consumed by execution sizing.

FLIP semantics follow the bot exactly: on a reversal the bot sets the row's ``execution_symbol`` to
the symbol it wants to switch *into* (``symbol = flip_to`` in ``strategy_decision.py``) and the
notes read "sell <old> and buy <new>". So for a FLIP, ``execution_symbol`` is the buy leg and the
opposite allowed symbol is the sell leg.
"""

from __future__ import annotations

import csv
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Iterable, Optional

from .models import Action, ParsedAlert, Signal, TradeIntent

ALLOWED_SYMBOLS = ("TQQQ", "SQQQ")

_REGIME_RE = re.compile(r"regime\s*=\s*([a-z_]+)", re.IGNORECASE)


class ParseError(Exception):
    """Raised when a journal row cannot be parsed into a valid alert."""


def _opposite(symbol: str) -> str:
    return "SQQQ" if symbol.upper() == "TQQQ" else "TQQQ"


def parse_timestamp(value: str | None) -> datetime:
    if value is None or str(value).strip() == "":
        raise ParseError("Missing alert timestamp")
    text = str(value).strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ParseError(f"Unparseable timestamp: {value!r}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def extract_regime(qqq_trend_reason: str | None) -> str:
    if not qqq_trend_reason:
        return "unknown"
    match = _REGIME_RE.search(qqq_trend_reason)
    return match.group(1).lower() if match else "unknown"


def _to_decimal(value: str | None) -> Optional[Decimal]:
    if value is None or str(value).strip() == "":
        return None
    try:
        return Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None


def _to_float(value: str | None, default: float = 0.0) -> float:
    if value is None or str(value).strip() == "":
        return default
    try:
        return float(str(value).strip())
    except ValueError:
        return default


def _to_int(value: str | None, default: int = 0) -> int:
    if value is None or str(value).strip() == "":
        return default
    try:
        return int(float(str(value).strip()))
    except ValueError:
        return default


def parse_alert_row(row: dict) -> ParsedAlert:
    """Turn a journal CSV row (as a dict) into a :class:`ParsedAlert`."""

    if not isinstance(row, dict):
        raise ParseError(f"Expected a mapping row, got {type(row).__name__}")

    raw_type = (row.get("alert_type") or "").strip().upper()
    if not raw_type:
        raise ParseError("Missing alert_type")
    try:
        signal = Signal(raw_type)
    except ValueError as exc:
        raise ParseError(f"Unknown alert_type: {raw_type!r}") from exc

    symbol = (row.get("execution_symbol") or "").strip().upper()
    if signal in (Signal.BUY, Signal.SELL, Signal.FLIP) and symbol not in ALLOWED_SYMBOLS:
        raise ParseError(
            f"{signal.value} alert has unsupported execution_symbol: {symbol!r}"
        )

    timestamp = parse_timestamp(row.get("timestamp_utc"))
    qqq_trend_reason = (row.get("qqq_trend_reason") or "").strip()

    return ParsedAlert(
        timestamp_utc=timestamp,
        signal=signal,
        symbol=symbol,
        confidence=_to_int(row.get("confidence")),
        bull_score=_to_float(row.get("bull_score")),
        bear_score=_to_float(row.get("bear_score")),
        regime=extract_regime(qqq_trend_reason),
        qqq_trend_reason=qqq_trend_reason,
        stop_loss=_to_decimal(row.get("stop_price")),
        take_profit=_to_decimal(row.get("take_profit_price")),
        stretch_take_profit=_to_decimal(row.get("take_profit_stretch_price")),
        entry_zone_low=_to_decimal(row.get("entry_zone_low")),
        entry_zone_high=_to_decimal(row.get("entry_zone_high")),
        max_hold_date=(row.get("max_hold_date") or "").strip(),
        notes=(row.get("notes") or "").strip(),
        signal_quality=(row.get("signal_quality") or "").strip(),
        etf_stop_price=_to_decimal(row.get("etf_stop_price")),
    )


def is_actionable(alert: ParsedAlert) -> bool:
    """True only for BUY, SELL, FLIP (mirrors the bot's actionable filter)."""

    return alert.is_actionable


def to_trade_intent(alert: ParsedAlert) -> TradeIntent:
    """Map a parsed alert to a concrete broker-facing intent.

    For FLIP, ``symbol`` is the leg to close (the opposite of the journal's execution symbol) and
    ``flip_to_symbol`` is the leg to open (the journal's execution symbol).
    """

    if alert.signal == Signal.BUY:
        return TradeIntent(action=Action.OPEN_LONG, symbol=alert.symbol)
    if alert.signal == Signal.SELL:
        return TradeIntent(action=Action.CLOSE_POSITION, symbol=alert.symbol)
    if alert.signal == Signal.FLIP:
        return TradeIntent(
            action=Action.FLIP_TO,
            symbol=_opposite(alert.symbol),
            flip_to_symbol=alert.symbol,
        )
    return TradeIntent(action=Action.NO_TRADE, symbol=None)


def read_journal_rows(path: str | Path) -> list[dict]:
    path = Path(path)
    if not path.exists():
        raise ParseError(f"Journal file not found: {path}")
    with path.open("r", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def latest_alert(path: str | Path) -> ParsedAlert:
    """Parse the most recent row of a journal file."""

    rows = read_journal_rows(path)
    if not rows:
        raise ParseError(f"Journal file has no rows: {path}")
    return parse_alert_row(rows[-1])


def parse_alerts(rows: Iterable[dict]) -> list[ParsedAlert]:
    return [parse_alert_row(row) for row in rows]
