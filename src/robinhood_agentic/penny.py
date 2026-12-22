"""Long-only stock research. No order routing, account access or network calls."""
from dataclasses import dataclass
from math import floor

import pandas as pd

from .paper_rules import barrier


@dataclass(frozen=True)
class Rules:
    breakout: int = 10
    rvol: float = 1.5
    hold: int = 5
    catalyst_days: int = 5
    stop: float = .08
    target: float = .16


def features(prices, releases):
    """Prices indexed by exchange session. Exclude release day even for morning news."""
    bars = prices.copy()
    splits = bars["Stock Splits"].fillna(0).replace(0, 1)
    # Yahoo OHLC is retrospectively split adjusted. Restore the then-quoted price.
    bars["factor"] = splits.shift(-1, fill_value=1)[::-1].cumprod()[::-1]
    bars["nominal"] = bars.Close * bars.factor
    bars["dollars"] = (bars.Close * bars.Volume).shift().rolling(20).median()
    bars["rvol"] = bars.Volume / bars.Volume.shift().rolling(20).mean()
    bars["momentum"] = bars.Close.pct_change(fill_method=None)
    for n in (10, 20):
        bars[f"high{n}"] = bars.High.shift().rolling(n).max()
    days = pd.DatetimeIndex(releases).sort_values().unique()
    prior = days.searchsorted(bars.index, side="left") - 1
    if len(days):
        bars["release"] = days.take(prior).where(prior >= 0)
    else:
        bars["release"] = pd.NaT
    bars["age"] = range(len(bars))
    bars["age"] -= bars.index.searchsorted(bars.release, side="right")
    return bars


def candidates(frame, rule):
    valid = (
        frame.nominal.between(.50, 5, inclusive="left")
        & (frame.dollars >= 1_000_000)
        & (frame.momentum >= .03)
        & (frame.Close > frame["high"+str(rule.breakout)])
        & (frame.rvol >= rule.rvol)
        & frame.release.notna()
        & frame.age.between(0, rule.catalyst_days-1)
    )
    return frame.loc[valid].sort_values(["rvol", "symbol"], ascending=[False, True])


def replay(dates, market, signals, rule, friction=.005):
    """Use frozen share orders. Each independent window begins and ends flat."""
    cash = peak = 100_000.
    pending, positions, ledger, trades = [], {}, [], []
    for day in dates:
        for symbol, shares, signal_day, release, rv, factor, risk in pending:
            bar = market.get((day,symbol))
            if not bar or bar.Volume <= 0 or bar.factor != factor:
                continue
            px = bar.Open * factor
            cost = shares * px * (1+friction)
            if px < .50 or px >= 5 or cost > cash or (risk and risk >= px):
                continue
            cash -= cost
            positions[symbol] = dict(symbol=symbol, signal=signal_day, catalyst=release,
                                     rvol=rv, opened=day, shares=shares, entry=px,
                                     factor=factor, cost=cost, age=0, mark=px,
                                     stop=px-risk if risk else px*(1-rule.stop),
                                     target=px+2*risk if risk else px*(1+rule.target))
        for symbol, p in list(positions.items()):
            bar = market.get((day,symbol))
            p["age"] += 1
            if not bar or bar.Volume <= 0:
                if day == dates[-1]:
                    raise ValueError(f"No terminal price for {symbol} on {day}")
                continue
            # Mark in original share units through subsequent splits.
            o,h,l,c = (x*p["factor"] for x in (bar.Open,bar.High,bar.Low,bar.Close))
            p["mark"] = c
            exit_px, reason = barrier(o,h,l,p["stop"],p["target"])
            if not reason and (p["age"] >= rule.hold or day == dates[-1]):
                exit_px = c
                reason = "time" if p["age"] >= rule.hold else "boundary"
            if reason:
                proceeds = p["shares"] * exit_px * (1-friction)
                cash += proceeds
                trades.append(dict(**p, closed=day, exit=exit_px, reason=reason,
                                   pnl=proceeds-p["cost"]))
                del positions[symbol]
        equity = cash + sum(p["shares"]*p["mark"] for p in positions.values())
        peak = max(peak, equity)
        ledger.append(dict(date=day, equity=equity, cash=cash, positions=len(positions),
                           drawdown=100*(equity/peak-1)))
        pending = []
        for row in signals.get(day, []):
            if len(pending)+len(positions) >= 3:
                break
            if row.symbol in positions:
                continue
            shares = floor(min(equity*.05, row.dollars*.001)/row.nominal)
            risk = getattr(row, "risk", None)
            if risk is not None:
                if not 0 < risk < row.nominal:
                    continue
                shares = min(shares, floor(.0025*equity/risk))
            if shares:
                pending.append((row.symbol,shares,day,row.release,row.rvol,row.factor,risk))
    return pd.DataFrame(ledger), pd.DataFrame(trades,columns=None if trades else ["pnl"])
