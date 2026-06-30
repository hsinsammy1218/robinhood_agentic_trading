"""Stale-alert detection.

Policy (confirmed): an alert is fresh only when its timestamp falls on the current US/Eastern
calendar day. Anything from a prior trading day is rejected so the assistant never acts on a
yesterday's-close signal.
"""

from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

EASTERN = ZoneInfo("America/New_York")

STALE_ALERT_REASON = "stale_alert"


def _to_eastern_date(value: datetime):
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(EASTERN).date()


def is_fresh_alert(timestamp_utc: datetime | None, now_utc: datetime) -> bool:
    """True when ``timestamp_utc`` is on the same US/Eastern day as ``now_utc``.

    A missing timestamp is never fresh.
    """

    if timestamp_utc is None:
        return False
    return _to_eastern_date(timestamp_utc) == _to_eastern_date(now_utc)
