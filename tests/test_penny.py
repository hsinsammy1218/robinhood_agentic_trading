from types import SimpleNamespace

import pandas as pd
import pytest

from robinhood_agentic.penny import Rules, candidates, features, replay


def test_earnings_confirmation_prior_high_and_volume():
    ix = pd.bdate_range("2024-02-01",periods=23)
    frame = pd.DataFrame(dict(Open=2.,High=2.1,Low=1.9,Close=2.,Volume=1e6,
                              symbol="ABC"),index=ix)
    frame["Stock Splits"] = 0.
    frame.loc[ix[-1],["High","Close","Volume"]] = [2.5,2.3,2e6]
    for dates in ([], [ix[-1]], [ix[-7]]):
        assert candidates(features(frame,dates),Rules()).empty
    result = candidates(features(frame,[ix[-2]]),Rules(rvol=2))
    assert result.rvol.iloc[0] == 2
    assert result.high20.iloc[0] == 2.1
    assert result.age.iloc[0] == 0
    assert result.release.iloc[0] == ix[-2]


def test_nominal_price_before_and_after_reverse_split():
    ix = pd.bdate_range("2024-02-01",periods=3)
    frame = pd.DataFrame(dict(Close=20.,High=21.,Volume=10000),index=ix)
    frame["Stock Splits"] = [0,.1,0]
    assert features(frame,[]).nominal.tolist() == [2,20,20]


def bar(o,h,l,c):
    return SimpleNamespace(Open=o,High=h,Low=l,Close=c,factor=1,Volume=1000000)


@pytest.mark.parametrize("last,why,price",[
    (bar(1.5,2,1.4,1.6),"gap_stop",1.5),
    (bar(2,2.5,1.7,2),"stop",1.84),
    (bar(2,2.5,2,2.1),"target",2.32),
    (bar(2,2.1,2,2),"time",2),
])
def test_trade(last,why,price):
    dates = pd.bdate_range("2024-05-01",periods=3)
    signal = SimpleNamespace(symbol="ABC",release=dates[0]-pd.Timedelta(days=1),
                             dollars=2e6,nominal=2,rvol=2,factor=1)
    market = {(dates[1],"ABC"):bar(2,2.1,2,2),(dates[2],"ABC"):last}
    ledger,t = replay(dates,market,{dates[0]:[signal]},Rules(hold=2))
    assert t.reason.iloc[0] == why
    assert t.opened.iloc[0] == dates[1]
    assert t.shares.iloc[0] == 1000
    assert ledger.equity.iloc[-1] == pytest.approx(100000+1000*(price*.995-2*1.005))
    assert replay(dates,{}, {dates[0]:[signal]},Rules())[1].empty
