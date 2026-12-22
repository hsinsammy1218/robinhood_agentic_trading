"""Fixed US issuer watchlist. Cache public data only."""
from pathlib import Path
import time
import pandas as pd
import yfinance as yf

ROOT = Path(__file__).parent
DATA = ROOT / "data"
NAMES = """PLUG FCEL BLNK CHPT EVGO HYLN QS MVST STEM ENVX SLDP AMPX
OPEN BBAI SOUN AI PATH UPST LCID RIVN JOBY ACHR CLNE BE RUN NOVA
MARA RIOT CLSK BTBT HIVE WULF CIFR HUT CORZ BITF CAN IREN APLD
AMC GME KOSS FUBO BARK WISH PTON BYND PLBY HNST REAL GRPN BB
SIRI LUMN NOK SENS MVIS VUZI OUST INVZ LAZR AEVA KOPN HIMX
OCGN BNGO SAVA EDIT CRSP NTLA BEAM DNA PACB NVAX INO MRNA VXRT
SRNE ADMA MNKD TTOO AGEN ATRA KPTI BCRX BLUE CERS CRMD GERON GERN
RIG BORR PBR HL CDE AG EXK UEC DNN URG UUUU TELL KOS REI CLF
TLRY SNDL ACB CGC CURLF MSOS WKHS NKLA GOEV FSR SPCE RKT SOFI
CLOV OSCR OPK NNDM LIDR RGTI QBTS QUBT BKSY RDW LUNR ASTS RKLB
PSNY FFIE ARBE REKR EOSE GEVO AMTX PSEC MPW NYCB HBI OCGN""".split()


def main():
    DATA.mkdir(exist_ok=True)
    names=sorted(set(NAMES)-{"GERON","MSOS","CURLF"})
    for ticker in names:
        f=DATA/(ticker+"_events.csv")
        p=DATA/(ticker+".csv")
        try:
            stock=yf.Ticker(ticker)
            if not p.exists():
                prices=stock.history(start="2019-09-01",end="2026-12-22",auto_adjust=False,actions=True,timeout=15)
                if prices.empty:
                    continue
                prices.index=prices.index.tz_localize(None)
                prices.to_csv(p)
            if not f.exists():
                dates=stock.get_earnings_dates(limit=40)
                if dates is not None:
                    dates.dropna(subset=["Reported EPS"]).to_csv(f)
            time.sleep(.25)
        except Exception as exc:
            print(ticker,str(exc)[:100],flush=True)
            if "Too Many Requests" in str(exc):
                break
    print("events",len(list(DATA.glob("*_events.csv"))))


if __name__=="__main__":
    main()
