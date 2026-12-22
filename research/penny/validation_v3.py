"""Additional watchlist held out by symbol from both previous studies."""
from concurrent.futures import ThreadPoolExecutor
from . import download, study, events_v2, disclosures, unseen

FOLDER = download.DATA / "new_v3"
SYMBOLS = """ABEO ACAD AGEN APLM AQST ARCT ARDX ARVN ATNM AVXL BCRX BDSX BNGO
BTAI CABA CDTX CERS CGEM CLLS CLPT CMPS CNTA CRBU CRDF CTMX CVAC DAWN
DCTH DNLI DVAX EBS ELEV EOSE ETON EVH EXAS FATE FDMT FOLD GERN GNPX GTHX
HRTX IMMP INO IOVA ITCI KALA KPTI KROS LCTX LXRX MACK MCRB MNKD MNMD
MRNA NRIX NUVB NVAX OCGN OCS ORIC PGEN PHAT PLRX PRTA PTCT PSTV QURE RCKT
REPL RLAY RYTM SANA SLS SNDX SPRO SRPT STOK TARA TGTX TNYA TVTX VSTM
WVE XENE ZNTL ABEV AMRN APLE BBD BDN BTE BTG CIG COTY CPE CRON DHT EGO
ERIC ET ETWO EXPR FUBO GGB GOL GTE HBI HIVE HUT IAG IBRX ITUB JOBY
KOS LAC LYG LTHM LYFT MUX NAK NIO NLY NOK NU PBR PDD PINS PK PTON
RIG RITM RKT SBSW SDC SLDP SNAP SOUN STNE SWN TALO TEF TLRY TME
TWO VALE VALE VFC VNET WBD WDH WIT WULF XPEV YMM ZETA ZI""".split()
WATCH = sorted(set(SYMBOLS)-set(download.NAMES)-set(unseen.NAMES))

if __name__ == "__main__":
    download.DATA=study.DATA=events_v2.DATA=disclosures.DATA=FOLDER
    download.NAMES=WATCH
    download.main()
    f,_=study.load()
    f.groupby("symbol").size().to_csv(FOLDER/"coverage.csv")
    events_v2.ROOT=FOLDER
    pool=study.candidates(f,study.Rules(10,1.5,5,10))
    with ThreadPoolExecutor(3) as workers:
        docs=workers.map(disclosures.download,[(s,d.index) for s,d in pool.groupby("symbol")])
        events_v2.main()
        list(docs)
