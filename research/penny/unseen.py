"""Separate, fixed validation watchlist. Never train on this directory."""
from . import download, study, events_v2, disclosures
from concurrent.futures import ThreadPoolExecutor
import pandas as pd

NAMES = """ARQT IOVA TGTX RXRX FATE XERS ABUS VSTM ARDX AKBA APLT APLS MREO
ATOS CABA GOSS INSM SNDX SANA ALLO CRBU PRME VERV RLAY KURA ARWR IMVT
DVAX DYN RIGL PRTA EBS PGEN AUPH TNYA OMER SMMT RXST VYGR RGNX BMEA
CDNA CRSP RXT LPSN BBAI STEM SOUN GRAB DLO LZ DOCN HIMS BFLY
SKLZ VLD NNOX OLO OPAD AUR LAES ARQQ SERV KULR SES QS EVEX VLN
BTDR HUT IONQ HYLN CENN CABA APPS BNGO PL MDXG VNET WULF LILM
SOUN JMIA ZIM HNST FVRR RBLX KGC NG NGD SAND FSM ORLA EGY VTLE
NAT PBF HLX MTDR CLMT PBI GPRO GRPN WOOF COTY BHC SABR JBLU UAA
AAL SAVE BZFD YEXT REAL OLO WISH BMBL DNUT PRCH UP ARLO""".split()
EXTRA=download.DATA/"unseen"


def universe():
    return sorted(set(NAMES)-set(download.NAMES))


if __name__=="__main__":
    download.DATA=study.DATA=events_v2.DATA=disclosures.DATA=EXTRA
    download.NAMES=universe()
    download.main()
    f,_=study.load()
    f.groupby("symbol").size().to_csv(EXTRA/"coverage.csv")
    events_v2.ROOT=EXTRA
    pool=study.candidates(f,study.Rules(10,1.5,5,10))
    with ThreadPoolExecutor(3) as workers:
        docs=workers.map(disclosures.download,[(s,d.index) for s,d in pool.groupby("symbol")])
        events_v2.main()
        list(docs)
