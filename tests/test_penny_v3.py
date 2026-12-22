import pandas as pd
import pytest

from robinhood_agentic.penny_v3 import score, select, choose
from research.penny.validation_v3 import WATCH
from research.penny import unseen, download

DATES = pd.bdate_range("2024-05-01",periods=5)


def row(**change):
    base = dict(symbol="ABC", release=DATES[0], breakout=DATES[1],signal=DATES[2],
                quality=True,rvol=3,cleared20=True,strong_close=True,up50=True,
                float_usd=100e6,coverage=True,financing=False,registration=False,
                share_growth=.01,nominal=2,dollars=1e7,atr=.2)
    return base | change


def test_scoring_bounds_and_missing_float():
    events = score(pd.DataFrame([row(), row(float_usd=float("nan")),
                                 row(quality=False,rvol=1.5,cleared20=False,strong_close=False,
                                     up50=False,float_usd=900e6,signal=DATES[1])]))
    assert list(events.score) == [100,85,30]
    assert events.risk.iloc[0] == pytest.approx(.30)


@pytest.mark.parametrize("change",[
    dict(coverage=False),dict(registration=True),dict(financing=True),
    dict(share_growth=.10),dict(nominal=5),dict(dollars=999999),
    dict(release=DATES[1]),dict(rvol=1.49),dict(atr=0),
])
def test_mandatory_gates_override_points(change):
    assert select(score(pd.DataFrame([row(**change)])),60,DATES).empty


def test_retest_does_not_backdate_or_duplicate_entry():
    s = score(pd.DataFrame([row(signal=DATES[1],quality=False),row(quality=False)]))
    assert list(s.score)==[75,85]
    assert list(select(s,70,DATES).index)==[DATES[1]]
    assert list(select(s,80,DATES).index)==[DATES[2]]
    assert select(s,80,DATES[:2]).empty
    assert select(s,60,DATES[2:]).empty


def test_cutoff_inclusive_and_rank_by_score():
    s=score(pd.DataFrame([row(symbol="B",float_usd=900e6,rvol=2),row(symbol="A")]))
    assert list(select(s,80,DATES).symbol)==["A","B"]
    with pytest.raises(ValueError):
        select(s,65,DATES)


def test_selection_ignores_underpowered_configuration():
    assert choose(pd.DataFrame(dict(threshold=[60,70,80],trades=[25,15,2],
                                    net_less_dd=[1,2,3])))==70


def test_fresh_tickers_disjoint():
    assert not (set(WATCH) & (set(unseen.NAMES)|set(download.NAMES)))
