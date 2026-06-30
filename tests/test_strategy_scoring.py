"""Signal interpretation - score and confidence parsing from journal rows."""

from __future__ import annotations

import pytest

from robinhood_agentic.signals import extract_regime, parse_alert_row


def test_parses_scores_and_confidence(journal_rows):
    alert = parse_alert_row(journal_rows["buy_tqqq"])
    assert alert.bull_score == 7.0
    assert alert.bear_score == 0.0
    assert alert.confidence == 88


def test_confidence_below_threshold_flagged_not_tradeable(journal_rows, settings):
    alert = parse_alert_row(journal_rows["buy_tqqq_low_confidence"])
    assert alert.confidence == 61
    assert alert.confidence < settings.min_confidence_to_trade


def test_confidence_at_or_above_threshold_is_tradeable(journal_rows, settings):
    alert = parse_alert_row(journal_rows["buy_tqqq"])
    assert alert.confidence >= settings.min_confidence_to_trade


def test_signal_quality_parsed_when_present(journal_rows):
    high = parse_alert_row(journal_rows["buy_tqqq"])
    medium = parse_alert_row(journal_rows["buy_sqqq"])
    empty = parse_alert_row(journal_rows["sell_tqqq"])
    assert high.signal_quality == "HIGH"
    assert medium.signal_quality == "MEDIUM"
    assert empty.signal_quality == ""


@pytest.mark.parametrize(
    "reason,expected",
    [
        ("daily close > EMA20 | regime=trend_up", "trend_up"),
        ("daily close < EMA20 | regime=trend_down", "trend_down"),
        ("range-bound | regime=range", "range"),
        ("no regime token here", "unknown"),
    ],
)
def test_regime_extraction(reason, expected):
    assert extract_regime(reason) == expected


def test_dominance_direction(journal_rows):
    bullish = parse_alert_row(journal_rows["buy_tqqq"])
    bearish = parse_alert_row(journal_rows["buy_sqqq"])
    assert bullish.bull_score > bullish.bear_score
    assert bearish.bear_score > bearish.bull_score
