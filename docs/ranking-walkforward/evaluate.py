"""Reproduce from the project root with NumPy and the two cached Binance downloads."""
import csv
import gzip
import json
from bisect import bisect_right, bisect_left
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean

import numpy as np

OUT = Path(__file__).resolve().parent
SOURCE = Path("docs/calibration-walkforward")
CACHES = [Path("data/calibration-walkforward"), Path("data/calibration-2026-12-01")]
HOUR = 3600000
DAY = 24 * HOUR
HORIZONS = (4, 24, 72)
BANDS = ("25–49", "50–74", "75–100")


def stamp(day):
    return int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp() * 1000)


def read_csv(path):
    with path.open() as stream:
        return list(csv.DictReader(stream))


def write_csv(name, rows):
    with (OUT / name).open("w") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)


def load(symbol, interval):
    records = {}
    for cache in CACHES:
        with gzip.open(cache / f"{symbol}-{interval}.json.gz", "rt") as stream:
            for row in json.load(stream):
                key = row["fundingTime"] if interval == "funding" else row[0]
                if key in records:
                    assert row == records[key]
                records[key] = row
    return records


def label(scans, end):
    result = []
    for symbol in sorted({r["symbol"] for r in scans}):
        bars = load(symbol, "4h")
        settlements = {}
        for t, event in load(symbol, "funding").items():
            boundary = round(t / HOUR) * HOUR
            time = boundary if abs(t - boundary) <= 1000 else t
            assert time not in settlements
            settlements[time] = float(event["markPrice"]) * float(event["fundingRate"])
        times = sorted(settlements)
        for r in scans:
            if r["symbol"] != symbol or r["bias"] == "NEUTRAL":
                continue
            start = stamp(r["utc_day"])
            sign = 1 if r["bias"] == "LONG BIAS" else -1
            score = float(r["score"])
            assert 25 <= score <= 100
            entry = float(bars[start][1]) * (1 + sign * .0002)
            for hours in HORIZONS:
                stop = start + hours * HOUR
                if stop > end:
                    continue
                last = bars[stop - 4 * HOUR]
                assert last[6] == stop - 1
                exit_price = float(last[4]) * (1 - sign * .0002)
                funding = sign * sum(settlements[t] for t in times[bisect_right(times,start):bisect_left(times,stop)])
                net = (sign * (exit_price-entry) - .0004 * (entry+exit_price) - funding) / entry
                if hours == 24:
                    assert abs(net - float(r["net_return"])) < 1e-10
                result.append(dict(day=r["utc_day"], symbol=symbol, side=r["bias"], score=score,
                                   band=BANDS[min(2,int(score//25)-1)], hours=hours, entry=entry,
                                   exit_fill=exit_price, funding_cost=funding, net=net, win=int(net>0)))
    return result


def summarize(rows):
    return dict(n=len(rows), win=mean(r["win"] for r in rows), net=mean(r["net"] for r in rows))


def evaluate():
    folds = read_csv(SOURCE/"folds.csv")
    rows = label(read_csv(SOURCE/"scans.csv"),stamp(folds[-1]["end_exclusive"]))
    bands, pairs, observations = [], [], []
    for f in folds:
        lo, hi = f["start"], f["end_exclusive"]
        for hours in HORIZONS:
            train = [r for r in rows if r["hours"]==hours and stamp(r["day"])+3*DAY<=stamp(lo)]
            valid = [r for r in rows if r["hours"]==hours and lo<=r["day"] and stamp(r["day"])+3*DAY<=stamp(hi)]
            observations.extend(dict(fold=lo,**r) for r in valid)
            for band in BANDS:
                past=summarize([r for r in train if r["band"]==band])
                test=summarize([r for r in valid if r["band"]==band])
                bands.append(dict(fold=lo,hours=hours,band=band,**test,
                                  train_n=past["n"],train_win=past["win"],train_net=past["net"]))
            days=defaultdict(list)
            for r in valid:
                days[r["day"]].append(r)
            for day,items in sorted(days.items()):
                scores=[r["score"] for r in items]
                if min(scores)==max(scores):
                    continue
                high=summarize([r for r in items if r["score"]==max(scores)])
                low=summarize([r for r in items if r["score"]==min(scores)])
                pairs.append(dict(fold=lo,day=day,hours=hours,net_diff=high["net"]-low["net"],
                                  win_diff=high["win"]-low["win"]))
    write_csv("fold-bands.csv",bands)
    write_csv("observations.csv",observations)
    write_csv("daily-spreads.csv",pairs)
    metrics=[]
    for hours in HORIZONS:
        rng=np.random.default_rng(20261201)
        acc=np.zeros((5000,3))
        positive=0
        for f in folds:
            group={r["day"]:r for r in pairs if r["fold"]==f["start"] and r["hours"]==hours}
            positive+=int(mean(r["net_diff"] for r in group.values())>0)
            series=[]
            for t in range(stamp(f["start"]),stamp(f["end_exclusive"])-2*DAY,DAY):
                day=datetime.fromtimestamp(t/1000,timezone.utc).date().isoformat()
                r=group.get(day)
                series.append([r["net_diff"],r["win_diff"],1] if r else [0,0,0])
            n=len(series)
            starts=rng.integers(n,size=(len(acc),(n+6)//7))
            indices=((starts[:,:,None]+np.arange(7))%n).reshape(len(acc),-1)[:,:n]
            acc+=np.asarray(series)[indices].sum(axis=1)
        sample=[r for r in pairs if r["hours"]==hours]
        metrics.append(dict(hours=hours,days=len(sample),net_diff=mean(r["net_diff"] for r in sample),
                            win_diff=mean(r["win_diff"] for r in sample),positive_folds=positive,
                            net_ci=np.quantile(acc[:,0]/acc[:,2],[.025,.975]).tolist(),
                            win_ci=np.quantile(acc[:,1]/acc[:,2],[.025,.975]).tolist(),
                            bands={b:summarize([r for r in observations if r["hours"]==hours and r["band"]==b]) for b in BANDS}))
    (OUT/"summary.json").write_text(json.dumps(metrics,indent=2,ensure_ascii=False)+"\n")
    print(json.dumps(metrics,ensure_ascii=False))
if __name__=="__main__":
    evaluate()
