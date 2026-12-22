"""Generate a static report and validate saved dry-run accounts."""
from .v2 import OUT, DATA, EXTRA, pd
import hashlib

summary = pd.concat([pd.read_csv(OUT/(s+"_summary.csv"),index_col=0) for s in ("original","unseen")])
html = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Earnings breakout retests · dry run</title>
<style>body{max-width:940px;margin:40px auto;background:#f6f8fa;padding:0 16px;color:#173243;font:16px/1.55 system-ui}
h1,h2{line-height:1.2}section{background:white;padding:18px;margin:16px 0;border:1px solid #d6e0e4;border-radius:14px}
svg{width:100%}text{font:14px system-ui;fill:#405764}td,th{padding:7px;text-align:right;white-space:nowrap}
tr:nth-child(even){background:#eef4f6}div{overflow:auto}summary{cursor:pointer}small{letter-spacing:1px;color:#086854}</style>
<small>DRY RUN / US EQUITIES / VERSION 2</small>
<h1>Post-earnings momentum retests</h1>
<p>Each evaluation starts at $100,000. Few trades survived the filters. Returns include 0.5% friction on each side. Stress uses 1% per side. Drawdowns use daily closing equity. A dash means the statistic is undefined.</p>
<p>The original dates were previously studied. The second universe was held out by ticker, with the same market dates. No forward results are included. Float represents the reported market value held by non-affiliates, not a count of tradable shares.</p>"""
for key,title in [("test","Original stocks · previously viewed"),("unseen","Separate stocks · excluded from fitting"),("train","Original stocks · training"),("unseen_early","Separate stocks · training-era diagnostic")]:
    d = pd.read_csv(OUT/(key+"_v2_daily.csv"))
    t = pd.read_csv(OUT/(key+"_v2_trades.csv"))
    assert abs(t.pnl.sum()+100000-d.equity.iloc[-1])<.001
    if len(t):
        assert (t.catalyst<t.signal).all() and (t.signal<t.opened).all()
    html += f'<section><h2>{title}</h2><p>{d.date.iloc[0]} to {d.date.iloc[-1]}</p>'
    tab = summary.loc[[key+"_"+k for k in ("v1","v2","stress")],["trades","wins","win_pct","return_pct","max_dd_pct","profit_factor","ending"]].copy()
    tab.index=["V1","V2","V2 stress"]
    tab.columns=["Trades","Wins","Win %","Net %","Max DD %","Profit factor","End $"]
    html += "<div>"+tab.round(3).to_html(index=True,border=0,na_rep="—")+"</div>"
    for vals,label,color in [(d.equity/1000-100,"V2 cumulative return","#08786b"),(d.drawdown,"V2 closing drawdown","#b44d35")]:
        hi,lo=max(.001,vals.max()),min(0,vals.min())
        y=lambda v: 18+115*(hi-v)/(hi-lo)
        x=lambda i: 78+770*i/(len(vals)-1)
        html += f'<h3>{label}</h3><svg viewBox="0 0 910 170">'
        for n in [hi,(hi+lo)/2,lo]:
            html+=f'<text x="0" y="{y(n)+5}">{n:.2f}%</text><path d="M78 {y(n)}H848" stroke="#dae4eb"/>'
        pts=" ".join(f"{x(i):.2f},{y(n):.2f}" for i,n in enumerate(vals))
        html+=f'<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="2"/>'
        for i in [0,len(vals)//2,len(vals)-1]:
            html+=f'<text x="{x(i)}" y="160" text-anchor="middle">{d.date[i]}</text>'
        html+='</svg>'
    html+='<details><summary>V2 ledger</summary><div>'+t.round(3).to_html(index=False,border=0)+'</div></details></section>'
html+="""<p>Selection tested 16 configurations. All fell short of 10 training trades. Among configurations with the most trades, the tie-breaker was net return less maximum drawdown magnitude. Do not treat this as validation of a durable edge.</p>"""
(OUT/"report.html").write_text(html)
(OUT/"inputs.sha256").write_text("".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(DATA)}\n" for p in sorted(DATA.rglob("*.csv"))))
