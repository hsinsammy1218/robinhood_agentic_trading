from types import SimpleNamespace
import pandas as pd
import pytest

from research.penny.disclosures import classify, public_float
from robinhood_agentic.penny import Rules, replay
from robinhood_agentic.penny_v2 import checks, eligible, retest, atr


def test_annual_report_float_scale():
    raw = '<ix:nonFraction name="dei:EntityPublicFloat" scale="6">137.3</ix:nonFraction>'
    assert public_float(raw) == 137300000
    assert public_float("<span>shares 500</span>") is None


@pytest.mark.parametrize("phrase,flag",[
    ("Issuer received FDA approval", "fda"),
    ("Company entered into a supply agreement", "contract"),
    ("Issuer received regulatory approval", "regulatory"),
    ("Registered direct offering", "funding"),
    ("Convertible notes", "funding"),
])
def test_document_indicators(phrase,flag):
    assert classify(phrase)[flag]


def test_publication_lag_and_dilution():
    day = pd.Timestamp("2025-03-14")
    old = day-pd.Timedelta(days=120)
    dates = [old, day]
    filings = pd.DataFrame(dict(date=dates,type=["10-K","S-3"]))
    docs = pd.DataFrame(dict(date=dates,type=["10-K","10-K"],float_usd=[12e6,100e6],
                             funding=False,ok=True,fda=False,regulatory=False,contract=False))
    shares = pd.Series([100,120,900],index=[old,day-pd.Timedelta(days=2),day])
    info = checks(day,filings,docs,shares)
    assert info["float_usd"]==12e6 and info["coverage"]
    assert not info["registration"]
    assert info["share_growth"]==pytest.approx(.2)
    assert checks(day+pd.Timedelta(days=1),filings,docs,shares)["registration"]


def test_filters_fail_closed():
    row=dict(quality=True,coverage=True,registration=False,financing=False,
             share_growth=.05,float_usd=50e6,up50=True,rvol=2,symbol="ABC",signal=1)
    assert len(eligible(pd.DataFrame([row]),250e6,50))==1
    for key,value in dict(quality=False,coverage=False,registration=True,financing=True,
                          share_growth=.10,float_usd=float("nan"),up50=False).items():
        assert eligible(pd.DataFrame([row|{key:value}]),250e6,50).empty


def test_no_same_day_retest_and_failed_support():
    bars=pd.DataFrame(dict(Open=[1,1,1],Low=[1,1.2,1],Close=[1.3,1.3,1.4],atr=.1))
    assert retest(bars,0,1)==2
    bars.loc[1,"Close"]=.9
    assert retest(bars,0,1) is None


def test_atr_and_risk_sizing():
    bars=pd.DataFrame(dict(High=2.1,Low=1.9,Close=2),index=range(18))
    assert atr(bars).iloc[14]==pytest.approx(.2)
    sig=SimpleNamespace(symbol="ABC",nominal=2,factor=1,dollars=1e7,release=-1,rvol=2,risk=.25)
    bar=SimpleNamespace(Open=2,High=2.6,Low=1.6,Close=2.2,Volume=1e6,factor=1)
    _,t=replay([0,1],{(1,"ABC"):bar},{0:[sig]},Rules())
    assert t.iloc[0].shares==1000 and t.iloc[0].exit==1.75
