"""Render self-contained comparisons from the archived simulation ledgers."""
from html import escape
import hashlib
import pandas as pd
from .v3 import OUT, DATA, ROOT, THRESHOLDS

samples = {
    "combined": "All stocks together · 2025–26",
    "fresh": "New tickers · 2025–26",
    "prior": "V1 and V2 watchlists · 2025–26",
    "original": "Original 124 · 2025–26",
    "secondary": "Second 87 · 2025–26",
    "train": "Training · 2020–24",
    "fresh_early": "New tickers · 2020–24",
}
colors = ["#176d9b","#d47621","#00836d"]


def chart(series, dates, title):
    lo=min(0,min(x.min() for x in series))
    hi=max(.001,max(x.max() for x in series))
    y=lambda n: 15+145*(hi-n)/(hi-lo)
    x=lambda i: 77+797*i/(len(dates)-1)
    parts=[f'<h3>{title}</h3><svg role="img" aria-label="{title}" viewBox="0 0 932 198">']
    for n in (hi,(hi+lo)/2,lo):
        parts.append(f'<text x="0" y="{y(n)+5}">{n:.2f}%</text><path d="M77 {y(n)}H874" stroke="#d8dfe7"/>')
    for i in (0,len(dates)//2,len(dates)-1):
        parts.append(f'<text x="{x(i)}" y="186" text-anchor="middle">{dates[i]}</text>')
    for vals,col,cut in zip(series,colors,THRESHOLDS):
        points=' '.join(f"{x(i):.1f},{y(n):.2f}" for i,n in enumerate(vals))
        parts.append(f'<polyline class="p{cut}" fill="none" stroke="{col}" stroke-width="2" points="{points}"/>')
    return ''.join(parts)+'</svg>'


html="""<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>V3 • Swing threshold comparison</title>
<style>body{max-width:960px;margin:32px auto;background:#f3f6fa;padding:0 16px;color:#163045;font:16px/1.5 system-ui}
section{background:white;border-radius:12px;padding:19px;border:1px solid #d1dfe8;margin-top:18px}svg{width:100%}
table{width:100%;border-collapse:collapse}th,td{text-align:right;padding:9px;white-space:nowrap}tr:nth-child(even){background:#f0f6fb}
select,label{font:inherit;padding:8px;background:white;border:1px solid #dae4ea;border-radius:8px;cursor:pointer}
h1{margin:5px 0}h3{font-size:16px}small{color:#007060;letter-spacing:1px}text{font:13px system-ui;fill:#415970}
summary{cursor:pointer;font-weight:600}div.scroll{overflow:auto}details{padding:10px 0}</style>
<small>DRY RUN / EARNINGS BREAKOUTS</small><h1>V3 threshold comparison</h1>
<p>80 points ranked first in training. Disclosure coverage prevented entries in 2020–21. All three thresholds are shown for comparison.
Each panel starts with $100,000. The combined panel enforces one shared three-position limit.</p>
<select aria-label="Sample" onchange="document.querySelectorAll('section').forEach(s=>s.hidden=s.id!==this.value)">"""
html+=''.join(f'<option value="{k}">{v}</option>' for k,v in samples.items())+'</select>'
for cut,col in zip(THRESHOLDS,colors):
    html+=f""" <label style="color:{col}"><input type="checkbox" checked onchange="document.querySelectorAll('.p{cut}').forEach(p=>p.style.display=this.checked?'':'none')">{cut}</label>"""
tables=[]
for name,title in samples.items():
    tab=pd.read_csv(OUT/f"{name}_summary.csv")
    tables.append(tab)
    base=tab[tab.fee==.005].copy()
    base["stress"]=tab[tab.fee==.01].return_pct.values
    shown=base[["threshold","trades","wins","win_pct","return_pct","max_dd_pct","profit_factor","stress"]].copy()
    shown.columns=["Points","Trades","Wins","Win %","Net %","Max DD %","Profit factor","Stress net %"]
    html+=f'<section id="{name}" {"" if name=="combined" else "hidden"}><b>{escape(title)}</b><div class="scroll">'
    html+=shown.round(2).to_html(index=False,border=0,na_rep="—")+'</div>'
    paths=[]
    details=''
    for row in base.itertuples():
        prefix=OUT/f"{name}_{row.threshold}"
        d=pd.read_csv(str(prefix)+"_daily.csv")
        t=pd.read_csv(str(prefix)+"_trades.csv")
        assert d.positions.max()<=3 and len(t)==row.trades
        assert abs(t.pnl.sum()+100000-row.ending)<.001
        assert abs(d.drawdown.min()-row.max_dd_pct)<1e-7
        if len(t):
            assert (t.score>=row.threshold).all() and (t.signal<t.opened).all()
            t=t[["symbol","score","breakout","signal","opened","closed","reason","pnl"]]
        paths.append(d)
        details+=f'<details><summary>{row.threshold} points · {len(t)} trades</summary><div class="scroll">'+t.round(2).to_html(index=False,border=0)+'</div></details>'
    html+=chart([d.equity/1000-100 for d in paths],paths[0].date,"Cumulative return")
    html+=chart([d.drawdown for d in paths],paths[0].date,"Closing drawdown")+details+'</section>'
html+="""<p>Costs are 0.5% per side, doubled for stress. Drawdown uses closing values. The new watchlist tests different stocks in overlapping dates. Prior watchlists have already been examined. Missing disclosures, delisted names and a hand-picked sample limit generalization.</p>"""
(OUT/"report.html").write_text(html)
pd.concat(tables).to_csv(OUT/"results.csv",index=False)
paths=sorted(DATA.rglob("*.csv"))+[ROOT.parent/"phase3b/prices/QQQ.csv"]
(OUT/"inputs.sha256").write_text("".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(ROOT.parent)}\n" for p in paths))
