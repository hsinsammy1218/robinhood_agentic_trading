"""Refresh only public daily stock data. No brokerage access."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import pandas as pd
import yfinance as yf
from robinhood_agentic.penny import features
from robinhood_agentic.penny_v3 import score, select
from .v2 import build
from .disclosures import download

ROOT = Path(__file__).parent / "account99"


def history(sym, day):
    df = yf.Ticker(sym).history(period="1y", auto_adjust=False, timeout=12)
    df.index = df.index.tz_localize(None)
    if day not in df.index or not df.index.is_unique:
        raise ValueError("missing price")
    return df.loc[:day]


def screen(sym, dates, index, folder):
    try:
        day = dates[-1]
        df = history(sym, day).reindex(dates)
        f = features(df, [])
        if not ((f.nominal.between(.5,5,inclusive="left") & (f.rvol>=1.5)
                 & (f.dollars>=1e6) & (f.momentum>=.03) & (f.Close>f.high10)).tail(6).any()):
            return sym, [], "no_breakout"
        stock = yf.Ticker(sym)
        eps = stock.get_earnings_dates(limit=12).dropna(subset=["Reported EPS"])
        releases = eps.index.tz_convert("America/New_York").tz_localize(None).normalize()
        if not releases.isin(dates[-17:]).any():
            return sym, [], "no_recent_earnings"
        f = features(df,releases)
        f["symbol"] = sym
        eps.to_csv(folder/(sym+"_events.csv"))
        records = stock.sec_filings
        pd.DataFrame(records)[["date","type"]].to_csv(folder/(sym+"_forms.csv"),index=False)
        shares = stock.get_shares_full(start=str(dates[0].date()))
        shares.index = shares.index.tz_localize(None)
        shares.rename("shares").to_csv(folder/(sym+"_shares.csv"))
        download((sym,dates[-6:]),folder,records)
        events = build(f,folder,True,dates,index)
        if events.empty:
            return sym, [], "no_setup"
        orders = select(score(events),80,dates)
        return sym, orders[orders.index==day].to_dict("records"), "checked"
    except Exception as exc:
        return sym, [], type(exc).__name__


def scan(dates):
    symbols = (ROOT/"watchlist.txt").read_text().split()
    ref = history("QQQ",dates[-1])["Adj Close"]
    if ref.reindex(dates).isna().any():
        raise ValueError("Incomplete regime data")
    with TemporaryDirectory() as tmp, ThreadPoolExecutor(4) as pool:
        results=list(pool.map(lambda s:screen(s,dates,ref,Path(tmp)),symbols))
    status={s:why for s,_,why in results}
    orders=[row for _,rows,_ in results for row in rows]
    orders.sort(key=lambda r:(-r["score"],-r["rvol"],r["symbol"]))
    return orders,status
