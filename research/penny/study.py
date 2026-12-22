"""Run with python -m research.penny.study after populating data/."""
from itertools import product
from dataclasses import asdict
import json

import exchange_calendars as xc
import numpy as np
import pandas as pd

from .download import DATA, ROOT
from robinhood_agentic.penny import Rules, candidates, features, replay

DATES = xc.get_calendar("XNYS").sessions_in_range("2019-09-03","2026-12-21")
TRAIN = DATES[(DATES.year>=2020) & (DATES.year<2025)]
TEST = DATES[DATES.year>=2025]


def load(folder=None):
    folder = DATA if folder is None else folder
    frames = []
    for path in sorted(folder.glob("*_events.csv")):
        sym = path.name.split("_")[0]
        prices = pd.read_csv(folder/(sym+".csv"),index_col=0,parse_dates=True)
        dates = pd.read_csv(path).dropna(subset=["Reported EPS"])["Earnings Date"]
        days = pd.to_datetime(dates,utc=True).dt.tz_convert("America/New_York").dt.tz_localize(None).dt.normalize()
        if prices.empty or days.empty:
            continue
        prices = prices.reindex(DATES)
        valid = ((prices.Low>0) & (prices.Volume>0)
                 & (prices.High>=prices[["Open","Close"]].max(axis=1))
                 & (prices.Low<=prices[["Open","Close"]].min(axis=1)))
        prices.loc[~valid,["Open","High","Low","Close","Volume"]] = np.nan
        f = features(prices, days)
        f["symbol"] = sym
        frames.append(f.dropna(subset=["Open","High","Low","Close","Volume"]))
    frame = pd.concat(frames)
    market = {(r.Index,r.symbol): r for r in frame.itertuples()}
    return frame, market


def metrics(ledger,trades):
    ret = ledger.equity.iloc[-1]/1000-100
    dd = ledger.drawdown.min()
    profit = trades.pnl
    losses = -profit[profit<0].sum()
    assert np.isclose(profit.sum(),ledger.equity.iloc[-1]-100000)
    return dict(trades=len(trades),wins=int((profit>0).sum()),win_pct=100*(profit>0).mean(),
                return_pct=ret,max_dd_pct=dd,profit_factor=profit[profit>0].sum()/losses if losses else None,
                ending=ledger.equity.iloc[-1],score=ret+dd)


def study():
    frame, market = load()
    print("Universe",frame.symbol.nunique(),len(frame))
    frame.groupby("symbol").agg(sessions=("Close","size"),events=("release","nunique")).to_csv(ROOT/"coverage.csv")
    pool = frame[(frame.momentum>=.03)&(frame.rvol>=1.5)]
    def evaluate(rule, dates, fee=.005, label=None):
        picks = candidates(pool.loc[pool.index.isin(dates)],rule)
        signals = {}
        for r in picks.itertuples():
            signals.setdefault(r.Index,[]).append(r)
        daily, trades = replay(dates,market,signals,rule,fee)
        if label:
            daily.to_csv(ROOT/(label+"_daily.csv"),index=False)
            trades.to_csv(ROOT/(label+"_trades.csv"),index=False)
        return metrics(daily,trades)

    grid = [Rules(*p) for p in product((10,20),(1.5,2.),(3,5,10),(5,10))]
    fits = pd.DataFrame([dict(**asdict(r),**evaluate(r,TRAIN)) for r in grid])
    fits.to_csv(ROOT/"training.csv",index=False)
    eligible = fits[fits.trades>=30]
    if eligible.empty:
        raise ValueError("Fewer than 30 trades for every candidate")
    best = grid[eligible.score.idxmax()]
    (ROOT/"selected.json").write_text(json.dumps(asdict(best),indent=2))
    print(best)
    reports = {}
    for period,dates in [("training",TRAIN),("holdout",TEST)]:
        for key,rule,fee in [("baseline",Rules(),.005),("selected",best,.005),("stress",best,.01)]:
            label = period+"_"+key
            reports[label] = evaluate(rule,dates,fee,label)
    table = pd.DataFrame(reports).T
    table.to_csv(ROOT/"summary.csv")
    print(table.round(3).to_string())
    last = candidates(frame.loc[frame.index==DATES[-1]],best)
    last[["symbol","nominal","rvol","release","momentum"]].to_csv(ROOT/"latest.csv")


if __name__=="__main__":
    study()
