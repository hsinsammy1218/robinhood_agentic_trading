"""Offline V3 research. Train before inspecting either held-out list."""
import json
import sys
import pandas as pd
from .study import DATA, ROOT, TRAIN, TEST, load, Rules, replay, metrics
from .v2 import build
from .unseen import EXTRA
from .validation_v3 import FOLDER
from robinhood_agentic.penny_v3 import score, select, choose, THRESHOLDS

OUT = ROOT / "v3"


def evaluate(market, events, dates, name):
    rows = []
    for threshold in THRESHOLDS:
        entries = select(events, threshold, dates)
        signals = {}
        for order in entries.itertuples():
            signals.setdefault(order.Index, []).append(order)
        for fee in (.005, .01):
            daily, trades = replay(dates, market, signals, Rules(hold=5), fee)
            stats = metrics(daily, trades)
            stats["net_less_dd"] = stats.pop("score")
            rows.append(dict(sample=name, threshold=threshold, fee=fee, **stats))
            if fee == .005:
                prefix = OUT / f"{name}_{threshold}"
                if len(trades):
                    trades = trades.merge(entries.reset_index()[["symbol","signal","score","breakout"]],
                                          on=["symbol","signal"], validate="many_to_one")
                    assert (trades.signal < trades.opened).all()
                    assert len(trades)==stats["trades"]
                daily.to_csv(str(prefix)+"_daily.csv",index=False)
                trades.to_csv(str(prefix)+"_trades.csv",index=False)
    result = pd.DataFrame(rows)
    result.to_csv(OUT / (name+"_summary.csv"), index=False)
    print(result.loc[result.fee==.005,["sample","threshold","trades","wins","win_pct","return_pct","max_dd_pct","profit_factor"]].round(3).to_string(index=False))
    return result


def main(sample):
    OUT.mkdir(exist_ok=True)
    folder = {"original": DATA, "secondary": EXTRA, "fresh": FOLDER}[sample]
    frame, market = load(folder)
    scored = score(build(frame, folder, include_breakouts=True))
    scored.to_csv(OUT / (sample+"_scores.csv"),index=False)
    print(sample,frame.symbol.nunique(),"stocks",len(scored),"decisions")
    if sample=="original":
        results = evaluate(market,scored,TRAIN,"train")
        winner = choose(results.loc[results.fee==.005])
        (OUT/"selection.json").write_text(json.dumps({"threshold":winner,"through":str(TRAIN[-1].date())}))
    print("Locked",json.loads((OUT/"selection.json").read_text()))
    evaluate(market,scored,TEST,sample)
    if sample=="fresh":
        evaluate(market,scored,TRAIN,"fresh_early")


if __name__=="__main__":
    main(sys.argv[1])
