"""Public regular-session history for the bundled signal strategy."""
from dataclasses import dataclass

import numpy as np
import pandas as pd
import yfinance as yf


class DataError(Exception):
    pass


@dataclass(frozen=True)
class CandleData:
    daily: pd.DataFrame
    four_hour: pd.DataFrame


def _history(stock, interval, minimum):
    try:
        frame = stock.history(period="1y", interval=interval, auto_adjust=False,
                              actions=False, prepost=False, timeout=15)
        frame = frame[["Open", "High", "Low", "Close", "Volume"]].copy()
        frame.columns = ["open", "high", "low", "close", "volume"]
        frame.index = frame.index.tz_convert("UTC")
        frame = frame.sort_index().astype(float)
    except Exception as exc:
        raise DataError(f"Yahoo Finance {interval} history unavailable") from exc
    if (len(frame) < minimum or frame.index.has_duplicates or frame.index.hasnans
            or not np.isfinite(frame.values).all() or (frame.volume < 0).any()
            or (frame.low <= 0).any()
            or (frame.high < frame[["open", "close"]].max(axis=1)).any()
            or (frame.low > frame[["open", "close"]].min(axis=1)).any()):
        raise DataError(f"Invalid or incomplete {interval} history")
    return frame


def load_candles(ticker: str) -> CandleData:
    stock = yf.Ticker(ticker)
    daily = _history(stock, "1d", 60)
    hourly = _history(stock, "1h", 20)
    now = pd.Timestamp.now(tz="UTC")
    latest = hourly.index[-1]
    if (now - latest > pd.Timedelta(days=5) or latest > now
            or abs(daily.index[-1] - latest) > pd.Timedelta(days=1)):
        raise DataError("Stale or inconsistent Yahoo Finance history")
    local = now.tz_convert("America/New_York")
    if (local.weekday() < 5 and 570 <= local.hour * 60 + local.minute < 960
            and (latest.tz_convert("America/New_York").date() != local.date()
                 or now - latest > pd.Timedelta(minutes=80))):
        raise DataError("Missing current session bars")
    four_hour = (
        hourly.resample("4h")
        .agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
        .dropna()
    )
    if len(daily) < 60:
        raise DataError("Not enough daily candles to compute indicators safely.")
    if len(four_hour) < 5:
        raise DataError("Not enough intraday candles to compute 4h context safely.")
    return CandleData(daily=daily, four_hour=four_hour)
