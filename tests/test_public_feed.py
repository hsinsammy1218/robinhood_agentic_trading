from pathlib import Path
from importlib.util import module_from_spec, spec_from_file_location
from unittest.mock import Mock

import pandas as pd
import pytest


spec = spec_from_file_location("public_feed", Path(__file__).resolve().parents[1] / "signal_engine/data.py")
feed = module_from_spec(spec)
spec.loader.exec_module(feed)


def bars(n, freq, end):
    return pd.DataFrame({"Open": 10, "Close": 12, "Low": 9, "High": 13, "Volume": 100},
                        index=pd.date_range(end=end, periods=n, freq=freq))


def test_public_candles(monkeypatch):
    now = pd.Timestamp.now(tz="UTC")
    stock = Mock()
    stock.history.side_effect = [bars(80, "D", now), bars(40, "h", now)]
    monkeypatch.setattr(feed.yf, "Ticker", lambda symbol: stock)
    candles = feed.load_candles("QQQ")
    assert [call.kwargs["interval"] for call in stock.history.call_args_list] == ["1d", "1h"]
    assert candles.four_hour.volume.sum() == 4000
    assert candles.four_hour.volume.max() == 400


@pytest.mark.parametrize("problem", ["empty", "stale", "invalid", "timeout"])
def test_bad_market_data_blocks_signal(monkeypatch, problem):
    end = pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=10)
    daily = bars(80, "D", end)
    if problem == "invalid":
        daily.iloc[0, 2] = 20
    stock = Mock()
    stock.history.side_effect = [daily, bars(40, "h", end)]
    if problem == "empty":
        stock.history.side_effect = [pd.DataFrame()]
    if problem == "timeout":
        stock.history.side_effect = TimeoutError()
    monkeypatch.setattr(feed.yf, "Ticker", lambda symbol: stock)
    with pytest.raises(feed.DataError, match={"invalid": "Invalid", "stale": "Stale"}.get(problem, "unavailable")):
        feed.load_candles("QQQ")
