"""Public adjusted daily candles only. Keep the snapshot separate from Phase 3."""

from pathlib import Path

import yfinance as yf

folder = Path(__file__).resolve().parent / "prices"
folder.mkdir(exist_ok=True)
for ticker in ["QQQ", "TQQQ", "SQQQ"]:
    path = folder / f"{ticker}.csv"
    if path.exists():
        raise FileExistsError("Preserve frozen data. Move snapshot before refetching.")
    d = yf.Ticker(ticker).history(
        start="2010-01-01",
        end="2026-12-19",
        interval="1d",
        auto_adjust=True,
        actions=False,
        prepost=False,
        timeout=30,
    )
    d = d[["Open", "High", "Low", "Close", "Volume"]]
    d.index = d.index.tz_convert("America/New_York").tz_localize(None)
    print(ticker, len(d), d.index.min(), d.index.max())
    if len(d) < 4150 or str(d.index[-1].date()) != "2026-12-18":
        raise ValueError("Incomplete provider response")
    d.to_csv(path)
