"""Reapply the previously selected V3 threshold to whole-share $99 balances."""
import pandas as pd
from .v3 import TEST, OUT, load, DATA, EXTRA, FOLDER, select
from .scan99 import ROOT
from robinhood_agentic.penny99 import advance, initial


def main():
    market, frames = {}, []
    for name,folder in [("original",DATA),("secondary",EXTRA),("fresh",FOLDER)]:
        _,bars=load(folder)
        market.update(bars)
        frames.append(pd.read_csv(OUT/(name+"_scores.csv"),parse_dates=["breakout","release","signal"]))
    eligible=select(pd.concat(frames,ignore_index=True),80,TEST)
    state=initial()
    ledger, fills = [], []
    for day in TEST:
        bars={}
        for sym in set(state["positions"]) | {p["symbol"] for p in state["pending"]}:
            b=market[day,sym]
            if getattr(b,"Volume")<=0 or b.factor!=market[TEST[TEST.get_loc(day)-1],sym].factor:
                raise ValueError("Missing volume or split")
            bars[sym]=[v*b.factor for v in (b.Open,b.High,b.Low,b.Close)]
        signals=eligible.loc[eligible.index==day].to_dict("records")
        state=advance(state,str(day.date()),bars,signals,day==TEST[-1])
        fills.extend(state["fills"])
        ledger.append([day,state["cash"],state["equity"],state["drawdown"],len(state["positions"])])
    result=pd.DataFrame(ledger,columns=["date","cash","equity","drawdown","positions"])
    trades=pd.DataFrame(fills)
    result.to_csv(ROOT/"daily.csv",index=False)
    trades.to_csv(ROOT/"fills.csv",index=False)
    assert abs(trades.pnl.sum()+99-state["equity"])<.00001
    print(len(eligible),trades.pnl.count(),(trades.pnl>0).sum(),state["equity"],result.drawdown.min())


if __name__=="__main__":
    main()
