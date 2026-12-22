"""Isolated $99 paper ledger. No order transport."""
from copy import deepcopy
from math import floor, isfinite

from .paper_rules import barrier

FEE = .005
START = 99.0


def initial():
    return dict(environment="dry_run", cash=START, equity=START, peak=START,
                positions={}, pending=[], fills=[], date=None, drawdown=0.)


def size(equity, cash, price, risk, dollars):
    if (not all(map(isfinite,(equity,cash,price,risk,dollars))) or
            not .5 <= price < 5 or not 0 < risk < price or dollars < 1e6):
        return 0
    debit = price*(1+FEE)
    loss = debit-(price-risk)*(1-FEE)
    return max(0, floor(min(min(.05*equity, cash, .001*dollars)/debit,
                            .0025*equity/loss)))


def advance(previous, date, bars, signals, final=False):
    if previous["environment"] != "dry_run" or (previous["date"] and date <= previous["date"]):
        raise ValueError("Requires a new dry-run session")
    s = deepcopy(previous)
    positions = s["positions"]
    fills = s["fills"] = []
    s["date"] = date
    for sym in set(positions) | {p["symbol"] for p in s["pending"]}:
        o,h,l,c = bars[sym]
        if not all(isfinite(x) and x>0 for x in (o,h,l,c)) or not l<=min(o,c)<=max(o,c)<=h:
            raise ValueError("Invalid bar")
    for p in s["pending"]:
        sym = p["symbol"]
        price = bars[sym][0]
        qty = p["qty"]
        if qty > size(s["equity"],s["cash"],price,p["risk"],p["dollars"]):
            continue
        cost = price*qty*(1+FEE)
        s["cash"] -= cost
        positions[sym] = dict(qty=qty,cost=cost,age=0,stop=price-p["risk"],
                              target=price+2*p["risk"],opened=date)
        fills.append(dict(date=date,symbol=sym,action="buy",qty=qty,price=price))
    marks = 0.
    for sym,p in list(positions.items()):
        o,h,l,c = bars[sym]
        p["age"] += 1
        px,reason = barrier(o,h,l,p["stop"],p["target"])
        if not reason and (p["age"]>=5 or final):
            px,reason = c,("time" if p["age"]>=5 else "boundary")
        if reason:
            net = px*p["qty"]*(1-FEE)
            s["cash"] += net
            fills.append(dict(date=date,symbol=sym,action="sell",qty=p["qty"],
                              price=px,reason=reason,pnl=net-p["cost"]))
            del positions[sym]
        else:
            marks += c*p["qty"]
    s["equity"] = s["cash"] + marks
    s["peak"] = max(s["peak"],s["equity"])
    s["drawdown"] = 100*(s["equity"]/s["peak"]-1)
    s["pending"] = []
    reserved = set(positions)
    cash = s["cash"]
    for r in signals:
        if final or len(reserved)>=3:
            break
        sym = r["symbol"]
        if sym in reserved or not r["allowed"] or not 80<=r["score"]<=100:
            continue
        qty = size(s["equity"],cash,r["nominal"],r["risk"],r["dollars"])
        if qty:
            s["pending"].append(dict(symbol=sym,qty=qty,risk=r["risk"],
                                     dollars=r["dollars"],score=r["score"]))
            reserved.add(sym)
            cash -= qty*r["nominal"]*(1+FEE)
    return s
