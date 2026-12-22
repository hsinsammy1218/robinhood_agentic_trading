"""Evaluate pooled signals with a single account and shared risk limits."""
import pandas as pd
from .v3 import OUT, evaluate, DATA, EXTRA, FOLDER, load, TEST


def combined(watchlists, name):
    market = {}
    frames = []
    stocks = set()
    for label, folder in watchlists:
        f, bars = load(folder)
        symbols = set(f.symbol)
        assert not stocks.intersection(symbols)
        stocks.update(symbols)
        market.update(bars)
        frames.append(pd.read_csv(OUT/(label+"_scores.csv"),
                                  parse_dates=["signal","breakout","release"]))
    evaluate(market,pd.concat(frames,ignore_index=True),TEST,name)
    print(name,len(stocks))


if __name__=="__main__":
    prior = [("original",DATA),("secondary",EXTRA)]
    combined(prior,"prior")
    combined(prior+[("fresh",FOLDER)],"combined")
