"""Cache historical Yahoo share observations and filing metadata only."""
import time
import pandas as pd
import yfinance as yf
from .download import DATA,ROOT

def main():
    for symbol in pd.read_csv(ROOT/"coverage.csv").symbol:
        try:
            stock=yf.Ticker(symbol)
            sp=DATA/(symbol+"_shares.csv")
            fp=DATA/(symbol+"_forms.csv")
            if not sp.exists():
                series=stock.get_shares_full(start="2019-01-01")
                if series is not None:
                    series.index=series.index.tz_localize(None)
                    series.rename("shares").to_csv(sp)
            time.sleep(.2)
            if not fp.exists():
                records=stock.sec_filings
                if records:
                    pd.DataFrame(records)[["date","type","title","edgarUrl"]].to_csv(fp,index=False)
            time.sleep(.25)
        except Exception as exc:
            print(symbol,str(exc)[:100],flush=True)
            if "Too Many Requests" in str(exc):
                break


if __name__ == "__main__":
    main()
