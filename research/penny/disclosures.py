"""Extract dated public disclosures from Yahoo's SEC filing archive."""
import re
import time
import html
from concurrent.futures import ThreadPoolExecutor
import requests
import yfinance as yf
from .study import DATA, load, candidates, Rules, pd


def classify(raw):
    text = " ".join(html.unescape(re.sub(r"<[^>]*>", " ", raw)).lower().split())
    def matches(pattern):
        return bool(re.search(pattern,text))
    return dict(
        funding=matches(r"at.the.market (offering|sales|issuance)|registered direct offering|private placement|public offering of|convertible (notes|debentures)|equity distribution agreement|securities purchase agreement|unregistered sales of equity securities"),
        fda=matches(r"(?:received|granted|announced|obtained).{0,50}fda (?:approval|clearance)|fda (?:has )?(?:approved|granted|cleared)"),
        contract=matches(r"(?:awarded|signed|executed|entered into|secured).{0,65}(?:supply agreement|purchase order|commercial agreement|sales contract|government contract|distribution agreement|license agreement)"),
        regulatory=matches(r"(?:received|obtained|granted).{0,40}(?:marketing authorization|regulatory approval|breakthrough therapy designation)")
    )


def public_float(raw):
    tag=re.search(r'<ix:nonfraction\b([^>]*name="dei:EntityPublicFloat"[^>]*)>(.*?)</ix:nonfraction>',raw,re.I|re.S)
    if not tag:
        return None
    scale=re.search(r'scale="(-?\d+)"',tag[1],re.I)
    value=re.sub(r'<[^>]*>|,','',tag[2]).strip()
    if not re.fullmatch(r'\d+(?:\.\d+)?',value):
        return None
    return float(value)*10**(int(scale[1]) if scale else 0)


def fetch(url,limit):
    if not url.startswith("https://cdn.yahoofinance.com/prod/sec-filings/"):
        raise ValueError("Unrecognized document")
    with requests.get(url,timeout=12,stream=True) as response:
        response.raise_for_status()
        raw=bytearray()
        for block in response.iter_content(65536):
            raw.extend(block)
            if len(raw)>=limit or (b'EntityPublicFloat' in raw and limit>500000):
                break
        return raw.decode("utf8",errors="replace")


def download(pair, folder=None, records=None):
    sym,dates=pair
    path=(folder or DATA)/(sym+"_docs.csv")
    if path.exists():
        return
    out=[]
    try:
        forms=records if records is not None else (yf.Ticker(sym).sec_filings or [])
        for r in forms:
            day=pd.Timestamp(r["date"])
            kind=r["type"]
            if kind not in ("10-K","8-K","6-K"):
                continue
            age=(dates-day).days
            if not ((age>=0)&(age<=(550 if kind=="10-K" else 38))).any():
                continue
            url=r.get("exhibits",{}).get(kind)
            row=dict(date=day,type=kind,url=url,ok=False)
            try:
                if kind=="10-K":
                    row["float_usd"]=public_float(fetch(url,900000))
                else:
                    row.update(classify(fetch(url,460000)))
                row["ok"]=True
            except Exception:
                pass
            out.append(row)
            time.sleep(.15)
    except Exception as e:
        print(sym,str(e)[:60],flush=True)
    if out:
        pd.DataFrame(out).to_csv(path,index=False)


if __name__=="__main__":
    frame,_=load()
    pool=candidates(frame,Rules(10,1.5,5,10))
    with ThreadPoolExecutor(4) as workers:
        list(workers.map(download,[(sym,f.index) for sym,f in pool.groupby("symbol")]))
