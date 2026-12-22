"""Render a self-contained dry-run performance report from the saved ledgers."""
import json
from pathlib import Path

import pandas as pd

from .download import NAMES

ROOT = Path(__file__).parent
summary = pd.read_csv(ROOT/"summary.csv", index_col=0)
best = json.loads((ROOT/"selected.json").read_text())
symbols = set(pd.read_csv(ROOT/"coverage.csv").symbol)
missing = sorted(set(NAMES)-{"GERON","MSOS","CURLF"}-symbols)
html = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Penny stocks • earnings breakouts</title>
<style>body{max-width:940px;margin:40px auto;background:#f6f8fa;padding:0 16px;color:#173243;font:16px/1.55 system-ui}
h1,h2{line-height:1.2}section{background:white;padding:18px;margin:16px 0;border:1px solid #d6e0e4;border-radius:14px}
svg{width:100%}text{font:14px system-ui;fill:#405764}td,th{padding:7px;text-align:right;white-space:nowrap}
tr:nth-child(even){background:#eef4f6}div{overflow:auto}summary{cursor:pointer}small{letter-spacing:1px;color:#086854}</style>
<small>DRY RUN  /  US STOCKS  /  LONG ONLY</small><h1>Momentum after earnings</h1>"""
html += f"""<p>{len(symbols)} stocks with available price and earnings history. The search tested 24 rules on 2020–2024, maximizing return minus closing drawdown magnitude with at least 30 trades. Each period starts with $100,000.</p>
<section><b>Selected rules</b><p>Close above the prior {best['breakout']}-session high with at least {best['rvol']}× average volume, up 3% or more, in the first {best['catalyst_days']} sessions after earnings. Hold up to {best['hold']} sessions with an 8% stop and a 16% target.</p>
<p>Signal and entry prices from $0.50 to below $5. At least $1M prior median daily dollar volume. Up to three positions. Each order uses the lesser of 5% of equity and 0.1% of median dollar volume at signal prices. Gaps can change realized risk.</p></section>"""
for period,title in [("holdout","Out of sample"),("training","Training")]:
    df = pd.read_csv(ROOT/(period+"_selected_daily.csv"))
    trades = pd.read_csv(ROOT/(period+"_selected_trades.csv"))
    html += f'<section><h2>{title} · {df.date.iloc[0]} to {df.date.iloc[-1]}</h2>'
    tab = summary.loc[summary.index.str.startswith(period),["trades","win_pct","return_pct","max_dd_pct","profit_factor","ending"]].copy()
    tab.index = tab.index.str.split("_").str[-1]
    tab.columns = ["Trades","Wins %","Net %","Max DD %","Profit factor","End $"]
    html += "<div>"+tab.round(2).to_html(border=0)+"</div>"
    for vals,label,color in [(df.equity/1000-100,"Cumulative return","#08786b"),(df.drawdown,"Closing drawdown","#b44d35")]:
        hi,lo=max(.001,vals.max()),min(0,vals.min())
        y=lambda v: 18+115*(hi-v)/(hi-lo)
        x=lambda i: 78+770*i/(len(vals)-1)
        html += f'<h3>{label}</h3><svg viewBox="0 0 910 170">'
        for n in [hi,(hi+lo)/2,lo]:
            html+=f'<text x="0" y="{y(n)+5}">{n:.2f}%</text><path d="M78 {y(n)}H848" stroke="#dae4eb"/>'
        pts=" ".join(f"{x(i):.2f},{y(n):.2f}" for i,n in enumerate(vals))
        html+=f'<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="2"/>'
        for i in [0,len(vals)//2,len(vals)-1]:
            html+=f'<text x="{x(i)}" y="160" text-anchor="middle">{df.date[i]}</text>'
        html+='</svg>'
    html+='<details><summary>Trade ledger</summary><div>'+trades.round(3).to_html(index=False,border=0)+'</div></details></section>'
html+='''<p>Baseline uses 10 days, 1.5× volume, five sessions after earnings and a five-day hold. Baseline and selected runs assume 0.5% per side. Stress doubles the selected rule’s costs. Entry uses the next available scheduled open only. Gap exits use the opening price. Stops take priority within ambiguous candles.</p>
<p>Yahoo Finance daily bars and reported earnings dates, excluding the release day. No dividends, borrowing, spread history, order book, halt or delisting model. The hand-picked watchlist and incomplete historical coverage create selection and survivorship bias.</p>'''
html += "<p>Unavailable watchlist names: "+", ".join(missing)+"</p>"
(ROOT/"report.html").write_text(html)
