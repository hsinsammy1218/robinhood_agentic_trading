from datetime import datetime, UTC
from decimal import Decimal
import pytest
from research.penny.manual99 import preview
from robinhood_agentic.penny99 import initial


def check(**changes):
    state = initial()
    state.update(date="2026-12-22", pending=[dict(symbol="ABC", qty=2, score=80,
                                                  dollars=2e6, risk=.05)])
    args = dict(state=state, now=datetime(2026,12,23,16,tzinfo=UTC), symbol="ABC",
                bid=Decimal("1.99"), ask=Decimal("2"), available=Decimal("99"), slots=3)
    return preview(**{**args, **changes})


def test_preview():
    assert "REVIEW ONLY" in check()


@pytest.mark.parametrize("changes", [
    dict(now=datetime(2026,12,24,16,tzinfo=UTC)), dict(symbol="XYZ"),
    dict(slots=0), dict(available=Decimal("100")), dict(available=Decimal("4")),
    dict(ask=Decimal("3")), dict(bid=Decimal("0")), dict(bid=Decimal("2.01"))])
def test_rejected(changes):
    with pytest.raises(ValueError):
        check(**changes)
