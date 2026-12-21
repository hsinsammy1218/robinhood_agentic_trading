"""Long-only research simulation. No broker, scheduler or network dependency."""

import hashlib
import itertools
import json
from pathlib import Path

import numpy as np
import pandas as pd
from robinhood_agentic.paper_rules import SYMS, close_features, weight, barrier, next_stop

HERE = Path(__file__).resolve().parent
P = json.loads((HERE / "protocol.json").read_text())
BASE = P["initial"]


def load():
    daily = {}
    for name in ("QQQ", *SYMS):
        d = pd.read_csv(HERE / "prices" / f"{name}.csv", index_col=0, parse_dates=True)
        if (
            not d.index.is_monotonic_increasing
            or d.index.has_duplicates
            or not np.isfinite(d.values).all()
            or (d.Low <= 0).any()
            or (d.Low > d[["Open", "Close"]].min(axis=1) * 1.000001).any()
            or (d.High < d[["Open", "Close"]].max(axis=1) * 0.999999).any()
        ):
            raise ValueError("Invalid OHLC " + name)
        daily[name] = d
    for s in SYMS:
        if not daily[s].index.equals(daily["QQQ"].loc["2010-02-11":].index):
            raise ValueError("Calendar mismatch")
    return daily


def features(daily, trend, eff):
    return close_features(daily, trend, eff).shift(1)


def simulate(data, window, mult, bps=P["bps"], scaled=True, protect=True, allowed=SYMS):
    days = data.loc[slice(*window)]
    cash = BASE
    fee = bps / 10000
    sym = ""
    age = 0
    stop = target = 0.0
    rule = None
    trades = []
    marks = []

    def sell(px, reason):
        nonlocal cash, sym
        proceeds = units * px * (1 - fee)
        cash += proceeds
        trades.append(
            {
                "symbol": sym,
                "signal": signal.date(),
                "entry": start.date(),
                "exit": day.date(),
                "entry_px": entry,
                "exit_px": px,
                "units": units,
                "weight_pct": allocation * 100,
                "reason": reason,
                "pnl": proceeds - paid,
                "return_pct": (proceeds / paid - 1) * 100,
                "days": age,
            }
        )
        sym = ""

    for i, row in enumerate(days.itertuples()):
        day = row.Index
        if not row.asof < day:
            raise ValueError("Noncausal input")
        prior = sym
        if sym:
            o = getattr(row, sym + "_Open")
            if o <= stop or o >= target:
                sell(o, "gap_stop" if o <= stop else "gap_target")
            elif age >= rule["max_days"] or getattr(row, sym + "_exit"):
                sell(o, "time" if age >= rule["max_days"] else "trend")
        # Never recycle a same-day exit. New signals require a flat prior close.
        if not prior and row.entry in allowed:
            rule = P[row.entry]
            allocation = weight(rule, getattr(row, row.entry + "_vol"), scaled)
            if allocation:
                sym = row.entry
                entry = getattr(row, sym + "_Open")
                paid = allocation * cash
                units = paid / (entry * (1 + fee))
                cash -= paid
                signal, start, age = row.asof, day, 0
                stop, target = entry * (1 - rule["stop"]), entry * (1 + rule["target"])
        held = sym
        invested = units * getattr(row, sym + "_Open") if sym else 0.0
        opening = cash + invested
        if sym:
            age += 1
            o, h, l, close = (
                getattr(row, sym + "_" + x) for x in ("Open", "High", "Low", "Close")
            )
            px, why = barrier(o, h, l, stop, target)
            if px is not None:
                if why == "stop" and stop > entry:
                    why = "profit_lock"
                sell(px, why)
            elif i == len(days) - 1:
                sell(close, "end_mark")
            elif protect:
                stop = next_stop(entry, h, stop, rule, mult)
        equity = cash + (units * close if sym else 0.0)
        marks.append((day, held, invested / opening, equity))
    c = pd.DataFrame(
        marks, columns=["date", "held", "open_weight", "equity"]
    ).set_index("date")
    t = pd.DataFrame(trades)
    assert np.isclose(sum(x["pnl"] for x in trades), c.equity.iloc[-1] - BASE)
    return metrics(c, t), c, t


def metrics(c, t):
    eq = np.r_[BASE, c.equity]
    returns = np.diff(eq) / eq[:-1]
    dd = eq / np.maximum.accumulate(eq) - 1
    c["drawdown_pct"] = 100 * dd[1:]
    low = dd.argmin()
    peak = eq[: low + 1].argmax()
    dates = ["initial"] + list(c.index.strftime("%Y-%m-%d"))
    recovered = np.flatnonzero(eq[low + 1 :] >= eq[peak])
    pnl = t.pnl.to_numpy() if len(t) else np.array([])
    ann = (eq[-1] / BASE) ** (252 / len(c)) - 1
    return {
        "start": dates[1],
        "end": dates[-1],
        "sessions": len(c),
        "ending": eq[-1],
        "net_pct": 100 * (eq[-1] / BASE - 1),
        "annual_pct": 100 * ann,
        "maxdd_pct": dd.min() * 100,
        "peak": dates[peak],
        "trough": dates[low],
        "recovery": dates[low + 1 + recovered[0]] if len(recovered) else "open",
        "trades": len(t),
        "win_pct": 100 * (pnl > 0).mean() if len(t) else 0.0,
        "profit_factor": pnl[pnl > 0].sum() / -pnl[pnl < 0].sum()
        if (pnl < 0).any()
        else None,
        "sharpe": returns.mean() / returns.std(ddof=1) * np.sqrt(252)
        if returns.std()
        else 0.0,
        "invested_days_pct": 100 * (c.open_weight > 0).mean(),
        "avg_weight_pct": c.open_weight.mean() * 100,
        "score": 100 * (ann + 0.5 * dd.min()),
    }


def prepare(d, trend, eff):
    f = features(d, trend, eff)
    for s in SYMS:
        f = f.join(d[s][["Open", "High", "Low", "Close"]].add_prefix(s + "_"))
    return f


def passive(d, window, s):
    p = d[s].loc[slice(*window)]
    fee = P["bps"] / 10000
    units = 0.10 * BASE / (p.Open.iloc[0] * (1 + fee))
    eq = 0.90 * BASE + units * p.Close
    eq.iloc[-1] -= units * p.Close.iloc[-1] * fee
    dd = eq / eq.cummax().clip(lower=BASE) - 1
    return {"net_pct": (eq.iloc[-1] / BASE - 1) * 100, "maxdd_pct": 100 * dd.min()}


def main():
    d = load()
    rows = []
    for trend, eff in itertools.product(P["trend_days"], P["efficiency"]):
        f = prepare(d, trend, eff)
        for mult in P["trail_multiplier"]:
            m, _, _ = simulate(f, P["train"], mult)
            rows.append(dict(trend=trend, eff=eff, mult=mult, **m))
    pd.DataFrame(rows).to_csv(HERE / "grid.csv", index=False)
    winner = max((x for x in rows if x["trades"] >= 30), key=lambda x: x["score"])
    params = {k: winner[k] for k in ("trend", "eff", "mult")}
    print("Locked", params, flush=True)
    lock = {
        "params": params,
        "protocol": P,
        "inputs": {
            x.name: hashlib.sha256(x.read_bytes()).hexdigest()
            for x in sorted((HERE / "prices").glob("*.csv"))
        },
    }
    path = HERE / "selection.json"
    if path.exists() and json.loads(path.read_text()) != lock:
        raise ValueError("Inputs or choices changed")
    path.write_text(json.dumps(lock, indent=2))
    f = prepare(d, params["trend"], params["eff"])
    no_filter = prepare(d, params["trend"], 0)
    scores = []
    benchmarks = []
    for label in ("train", "validation", "holdout", "prior_training", "prior_holdout"):
        window = P[label]
        for s in ("QQQ", "TQQQ"):
            benchmarks.append(dict(period=label, asset=s, **passive(d, window, s)))
        for model, options in [
            ("redesign", {}),
            ("fixed_size", {"scaled": False}),
            ("no_lock", {"protect": False}),
            ("no_filter", {}),
            ("TQQQ_only", {"allowed": ("TQQQ",)}),
            ("SQQQ_only", {"allowed": ("SQQQ",)}),
            ("cost_20bp", {"bps": 20}),
        ]:
            m, c, t = simulate(
                no_filter if model == "no_filter" else f,
                window,
                params["mult"],
                **options,
            )
            scores.append(dict(period=label, model=model, **m))
            if model == "redesign":
                c.to_csv(HERE / f"{label}_daily.csv")
                t.to_csv(HERE / f"{label}_trades.csv", index=False)
    pd.DataFrame(benchmarks).to_csv(HERE / "benchmarks.csv", index=False)
    table = pd.DataFrame(scores)
    table.to_csv(HERE / "summary.csv", index=False)
    print(table.query("model=='redesign'").round(3).to_string(index=False))
    years = []
    for year in range(2011, 2027):
        m, _, _ = simulate(
            f, (str(year) + "-01-01", str(year) + "-12-31"), params["mult"]
        )
        years.append(m)
    pd.DataFrame(years).to_csv(HERE / "annual.csv", index=False)


if __name__ == "__main__":
    main()
