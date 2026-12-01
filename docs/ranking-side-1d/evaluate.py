"""Run from repository root with PYTHONPATH=. using NumPy and the cached Binance data."""
import asyncio
import csv
import gzip
import json
import math
from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from statistics import mean

import numpy as np

from lca.binance import INTERVALS
from lca.contract_scanner import scan_contracts

OUT = Path(__file__).resolve().parent
ORIGINAL = "BTC ETH BNB SOL XRP DOGE".split()
ADDED = "ADA AVAX LINK LTC BCH TRX DOT ATOM ETC NEAR FIL UNI".split()
START = date(2024, 12, 1)
END = date(2026, 12, 1)
DAY = 86400000


def read(path):
    with path.open() as f:
        return list(csv.DictReader(f))


def write(name, rows):
    with (OUT / name).open("w") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)


def load(symbol, interval):
    caches = ["calibration-walkforward", "calibration-2026-12-01"] if symbol[:-4] in ORIGINAL else ["ranking-side-1d"]
    values = {}
    for cache in caches:
        with gzip.open(Path("data")/cache/f"{symbol}-{interval}.json.gz", "rt") as f:
            for row in json.load(f):
                key = row["fundingTime"] if interval == "funding" else row[0]
                if key in values:
                    assert row == values[key]
                values[key] = row
    return values


class SymbolReplay:
    """Per-symbol replay of the production scanner; pooling all qualifiers needs no top-N truncation."""
    def __init__(self, symbol):
        self.symbol = symbol
        self.data = {tf:load(symbol,tf) for tf in INTERVALS}
        self.client = self

    async def universe(self):
        return {self.symbol: {"quoteAsset":"USDT"}}

    async def clock(self):
        return self.t

    async def get(self, route, **kwargs):
        assert route == "/fapi/v1/ticker/24hr"
        return [{"symbol": self.symbol, "quoteVolume": self.data["1d"][self.t-DAY][7]}]

    async def candles(self, symbol, tf, endTime, limit):
        assert symbol == self.symbol and endTime == self.t-1
        step = INTERVALS[tf]
        return [self.data[tf][k] for k in range(self.t-step*limit,self.t,step)]

    def save(self, *_):
        return None


async def replay(symbol):
    market = SymbolReplay(symbol)
    funding = {}
    for t, event in load(symbol, "funding").items():
        boundary = round(t/3600000)*3600000
        ft = boundary if abs(t-boundary)<=1000 else t
        assert ft not in funding
        funding[ft] = float(event["markPrice"])*float(event["fundingRate"])
    times = sorted(funding)
    rows = []
    for i in range((END-START).days):
        day = START+timedelta(days=i)
        t = (day-date(1970,1,1)).days*DAY
        market.t = t
        scan = await scan_contracts(market,market,10_000_000,1)
        assert not scan["excluded"]
        if not scan["ranking"]:
            continue
        x = scan["ranking"][0]
        side = x["bias"].split()[0]
        row = dict(day=day.isoformat(),symbol=symbol,score=x["score"],side=side,
                   volume=x["quote_volume"],net=None,win=None)
        if side != "NEUTRAL":
            sign = 1 if side=="LONG" else -1
            bar = market.data["1d"][t]
            entry = float(bar[1])*(1+sign*.0002)
            exit_fill = float(bar[4])*(1-sign*.0002)
            cost = sign*sum(funding[k] for k in times[bisect_right(times,t):bisect_left(times,t+DAY)])
            net = (sign*(exit_fill-entry)-.0004*(entry+exit_fill)-cost)/entry
            # Independent timestamps and entry/exit/volume from the intraday candles.
            quarter = market.data["15m"]
            assert float(quarter[t][1])==float(bar[1])
            assert float(quarter[t+DAY-900000][4])==float(bar[4])
            assert math.isclose(sum(float(quarter[k][7]) for k in range(t-DAY,t,900000)),row["volume"],rel_tol=1e-8)
            assert math.isfinite(net)
            row.update(net=net,win=int(net>0))
        rows.append(row)
    return rows


def extremes(items):
    if len({r["score"] for r in items})<2:
        return None
    scores = [r["score"] for r in items]
    high = [r for r in items if r["score"]==max(scores)]
    low = [r for r in items if r["score"]==min(scores)]
    result = dict(candidates=len(items),high_symbols=" ".join(r["symbol"] for r in high),
                  low_symbols=" ".join(r["symbol"] for r in low))
    for key in ["net","win"]:
        result["high_"+key]=mean(r[key] for r in high)
        result["low_"+key]=mean(r[key] for r in low)
        result[key+"_diff"]=result["high_"+key]-result["low_"+key]
    return result


def summary(rows):
    return dict(days=len(rows),**{k:mean(r[k] for r in rows) for k in
                ["high_net","low_net","net_diff","high_win","low_win","win_diff"]})


def compute():
    all_rows=[]
    for name in ORIGINAL+ADDED:
        all_rows.extend(asyncio.run(replay(name+"USDT")))
    write("scans.csv",all_rows)
    lookup={(r["day"],r["symbol"]):r for r in all_rows}
    old=read(Path("docs/calibration-walkforward/scans.csv"))
    for r in old:
        x=lookup[(r["utc_day"],r["symbol"])]
        assert float(r["score"])==x["score"] and r["bias"].split()[0]==x["side"]
        if x["net"] is not None:
            assert math.isclose(float(r["net_return"]),x["net"],abs_tol=1e-10)
    by_day=defaultdict(list)
    for r in all_rows:
        by_day[r["day"]].append(r)
    folds=read(Path("docs/calibration-walkforward/folds.csv"))
    detail=[]; fold_rows=[]; totals=[]
    for scope in ["all","liquid12","original4"]:
        dates={}
        for day,rs in by_day.items():
            candidates=sorted(rs,key=lambda r:(-r["volume"],r["symbol"]))
            if scope=="original4":
                candidates=[r for r in candidates if r["symbol"][:-4] in ORIGINAL][:4]
            if scope=="liquid12":
                candidates=candidates[:12]
            dates[day]=candidates
        for side in ["LONG","SHORT"]:
            spreads={k:s for k,rs in dates.items() if (s:=extremes([r for r in rs if r["side"]==side]))}
            rng=np.random.default_rng(20261201)
            boot=np.zeros((5000,3))
            pooled=[];positive=0
            for f in folds:
                start,end=f["start"],f["end_exclusive"]
                keys=sorted(k for k in dates if start<=k<end)
                assert len(keys)==(date.fromisoformat(end)-date.fromisoformat(start)).days
                train=[s for k,s in spreads.items() if k<start]
                test=[spreads[k] for k in keys if k in spreads]
                for k in keys:
                    if k in spreads:
                        detail.append(dict(scope=scope,side=side,fold=start,day=k,**spreads[k]))
                stats=summary(test)
                fold_rows.append(dict(scope=scope,side=side,start=start,end_exclusive=end,train_days=len(train),
                                      train_net_diff=mean(r["net_diff"] for r in train),**stats))
                pooled.extend(test);positive+=int(stats["net_diff"]>0)
                series=np.array([[spreads[k]["net_diff"],spreads[k]["win_diff"],1] if k in spreads else [0,0,0] for k in keys])
                n=len(keys)
                offsets=rng.integers(n,size=(len(boot),(n+6)//7))
                ix=((offsets[:,:,None]+np.arange(7))%n).reshape(len(boot),-1)[:,:n]
                boot+=series[ix].sum(axis=1)
            totals.append(dict(scope=scope,side=side,**summary(pooled),positive_folds=positive,
                               net_ci=np.quantile(boot[:,0]/boot[:,2],[.025,.975]).tolist(),
                               win_ci=np.quantile(boot[:,1]/boot[:,2],[.025,.975]).tolist()))
    write("daily.csv",detail);write("folds.csv",fold_rows)
    (OUT/"summary.json").write_text(json.dumps(totals,indent=2)+"\n")
    print(json.dumps(totals,indent=2))

if __name__=="__main__":
    compute()
