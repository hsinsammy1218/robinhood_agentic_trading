"""Post-earnings breakout retests. Offline signals only, never routes orders."""
import pandas as pd
import numpy as np


def retest(bars, breakout, level):
    """First successful touch in five sessions. Cancel on a failed close or gap in history."""
    for day, bar in bars.iloc[breakout+1:breakout+6].iterrows():
        if pd.isna(bar.Close) or bar.Close <= level:
            break
        if bar.Low <= level + .25*bar.atr and bar.Close > bar.Open:
            return day
    return None


def atr(bars):
    prior = bars.Close.shift()
    ranges = pd.concat([bars.High-bars.Low,(bars.High-prior).abs(),
                        (bars.Low-prior).abs()],axis=1)
    return ranges.max(axis=1,skipna=False).rolling(14).mean()


def disclosed(events, day, days):
    age = (day-events.date).dt.days
    return events[age.between(1,days)]


def checks(day, filings, docs, shares):
    """All filing dates and share observations lag at least one calendar date."""
    prior = disclosed(docs,day,540)
    annual = prior[prior.type=="10-K"].sort_values("date")
    value = annual.float_usd.iloc[-1] if len(annual) else np.nan
    recent = disclosed(filings,day,30)
    registration = recent.type.str.match(r"^(S-1|S-3|F-1|F-3|424B|POS AM|EFFECT)").any()
    news = disclosed(docs,day,30)
    financing = news.funding.eq(True).any()
    public = disclosed(docs,day,14)
    extra = [k for k in ("fda","contract","regulatory") if public[k].eq(True).any()]
    prior_counts = shares[shares.index<day]
    before = prior_counts[prior_counts.index<=day-pd.Timedelta(days=90)]
    available = (len(before)>0 and (day-before.index[-1]).days<=150 and
                 (day-prior_counts.index[-1]).days<=60)
    change = prior_counts.iloc[-1]/before.iloc[-1]-1 if available else np.nan
    recent_forms = recent[recent.type.isin(["8-K","6-K"])]
    complete = (not filings.empty and filings.date.min()<=day-pd.Timedelta(days=30)
                and len(news[news.type.isin(["8-K","6-K"]) & news.ok.eq(True)])>=len(recent_forms))
    return dict(float_usd=value, registration=bool(registration), financing=bool(financing),
                share_growth=change, coverage=bool(complete and available),
                corroboration=",".join(extra))


def eligible(events, cap, regime):
    if events.empty:
        return events
    return events.loc[
        events.quality & events.coverage & ~events.registration & ~events.financing
        & (events.share_growth<.10) & events.float_usd.between(1,cap)
        & events["up"+str(regime)]
    ].sort_values(["rvol","symbol"],ascending=[False,True]).drop_duplicates(["signal","symbol"])
