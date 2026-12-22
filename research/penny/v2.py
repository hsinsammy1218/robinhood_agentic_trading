"""Run the six-filter dry-run study. Never update the production strategies."""
from itertools import product
import json
import sys
import pandas as pd
import numpy as np
from .study import load, DATA, ROOT, DATES, TRAIN, TEST, Rules, replay, candidates, metrics
from .unseen import EXTRA
from robinhood_agentic.penny_v2 import atr, retest, checks, eligible

OUT=ROOT/"v2"
GRID=list(product([250e6,750e6],[50,200],[1.,1.5],[5,10]))
BASE=Rules(10,2,10,10)
DOCS=["date","type","float_usd","ok","funding","fda","contract","regulatory"]


def read(folder,sym,suffix,fields):
    p=folder/f"{sym}_{suffix}.csv"
    df=pd.read_csv(p).reindex(columns=fields) if p.exists() else pd.DataFrame(columns=fields)
    df["date"]=pd.to_datetime(df.date)
    return df


def build(frame,folder,include_breakouts=False,dates=DATES,index=None):
    if index is None:
        index=pd.read_csv(ROOT.parent/"phase3b/prices/QQQ.csv",index_col=0,parse_dates=True).Close
    regimes={n:index>index.ewm(span=n,adjust=False).mean() for n in (50,200)}
    pool=candidates(frame,Rules(10,1.5,5,10))
    events=[]
    for sym,group in pool.groupby("symbol"):
        full=frame[frame.symbol==sym].reindex(dates)
        full["atr"]=atr(full)
        docs=read(folder,sym,"docs",DOCS)
        forms=read(folder,sym,"forms",["date","type"])
        p=folder/f"{sym}_shares.csv"
        shares=pd.Series(dtype=float,index=pd.DatetimeIndex([]))
        if p.exists():
            shares=pd.read_csv(p,index_col=0,parse_dates=True).shares.groupby(level=0).median().sort_index()
        eps=pd.read_csv(folder/f"{sym}_events.csv")
        eps.index=pd.to_datetime(eps["Earnings Date"],utc=True).dt.tz_convert("America/New_York").dt.tz_localize(None).dt.normalize()
        eps=eps.drop_duplicates("Earnings Date")
        for start,row in group.iterrows():
            touch=retest(full,dates.get_loc(start),row.high10)
            for day in ([start,touch] if include_breakouts else [touch]):
                if day is None or day not in index.index:
                    continue
                current=full.loc[day]
                if not (.5<=current.nominal<5 and current.dollars>=1e6 and current.atr>0 and current.release==row.release):
                    continue
                info=checks(day,forms,docs,shares)
                releases=eps.loc[[row.release]]
                beat=bool((releases["Reported EPS"]>releases["EPS Estimate"]).all())
                events.append(dict(symbol=sym,breakout=start,signal=day,release=row.release,
                                   cleared20=row.Close>row.high20,
                                   strong_close=row.Close-row.Low>=.75*(row.High-row.Low),
                                   beat=beat, quality=beat or bool(info["corroboration"]),
                                   rvol=row.rvol,nominal=current.nominal,dollars=current.dollars,
                                   factor=current.factor,atr=current.atr*current.factor,**info,
                                   **{"up"+str(n):bool(r.loc[day]) for n,r in regimes.items()}))
    return pd.DataFrame(events)


def evaluate(dates,market,picks,rule,fee=.005,label=None):
    signals={}
    for row in picks.itertuples():
        signals.setdefault(row.Index,[]).append(row)
    d,t=replay(dates,market,signals,rule,fee)
    if label:
        d.to_csv(OUT/(label+"_daily.csv"),index=False)
        t.to_csv(OUT/(label+"_trades.csv"),index=False)
    return metrics(d,t)


def chosen(events,params,dates):
    cap,regime,mult,hold=params
    sub=events[events.breakout.ge(dates[0])&events.signal.le(dates[-1])]
    e=eligible(sub,cap,regime).copy()
    e["risk"]=mult*e.atr
    return e.set_index("signal"),Rules(hold=hold)


def run(extra=False):
    OUT.mkdir(exist_ok=True)
    folder=EXTRA if extra else DATA
    frame,market=load(folder)
    e=build(frame,folder)
    label="unseen" if extra else "original"
    e.to_csv(OUT/(label+"_retests.csv"),index=False)
    print(label,"stocks",frame.symbol.nunique(),"retests",len(e),"quality",e.quality.sum(),
          "covered",e.coverage.sum(),"float",e.float_usd.notna().sum())
    if not extra:
        train=[]
        for params in GRID:
            picks,rule=chosen(e,params,TRAIN)
            train.append(dict(params=str(params),**evaluate(TRAIN,market,picks,rule)))
        table=pd.DataFrame(train)
        table.to_csv(OUT/"grid.csv",index=False)
        print(table[["trades","wins","score"]].describe().round(3))
        valid=table[table.trades>=10]
        if valid.empty:
            valid=table[table.trades==table.trades.max()]
        params=GRID[valid.score.idxmax()]
        (OUT/"settings.json").write_text(json.dumps(params))
    else:
        params=json.loads((OUT/"settings.json").read_text())
    print("frozen",params)
    summary={}
    for name,dates in ([("unseen",TEST),("unseen_early",TRAIN)] if extra else [("train",TRAIN),("test",TEST)]):
        baseline=candidates(frame.loc[frame.index.isin(dates)],BASE)
        picks,rule=chosen(e,params,dates)
        picks.to_csv(OUT/(name+"_signals.csv"))
        for tag,orders,r,fee in [("v1",baseline,BASE,.005),("v2",picks,rule,.005),
                                 ("stress",picks,rule,.01)]:
            key=name+"_"+tag
            summary[key]=evaluate(dates,market,orders,r,fee,key)
    table=pd.DataFrame(summary).T
    table.to_csv(OUT/(label+"_summary.csv"))
    print(table.round(3).to_string())


if __name__=="__main__":
    run("--unseen" in sys.argv)
