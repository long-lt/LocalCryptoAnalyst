"""Historical funding, open interest (contract quantity), and closed 15m mark prices."""
from bisect import bisect_right
from math import isfinite

from .archive import VALID_NETWORKS
from .binance import DataError, INTERVALS, OI_HISTORY_ROUTE, analysis_symbol
from .funding import funding_events

STEP = INTERVALS["15m"]


class FuturesArchive:
    def __init__(self, store, *, network: str = "mainnet"):
        if network not in VALID_NETWORKS:
            raise ValueError(f"Mạng archive không hợp lệ: {network}")
        self.store = store
        self.network = network
        with store.connection() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS futures_history_v2(
                network TEXT NOT NULL, symbol TEXT NOT NULL, source TEXT NOT NULL,
                at INTEGER NOT NULL, value REAL NOT NULL,
                PRIMARY KEY(network,symbol,source,at)) WITHOUT ROWID""")

    def save(self, symbol, points, *, network=None):
        with self.store.connection() as db:
            db.executemany("INSERT OR IGNORE INTO futures_history_v2 VALUES(?,?,?,?,?)",
                           ((network or self.network, symbol, source, at, value) for source, at, value in points))

    async def collect_mark(self, client, symbol, end):
        with self.store.connection() as db:
            last, = db.execute(
                "SELECT MAX(at) FROM futures_history_v2 WHERE network=? AND symbol=? AND source='mark'",
                (self.network, symbol),
            ).fetchone()
        start = max(0, end - 349 * STEP) if last is None else last + STEP
        if start <= end:
            await self.sync(client, symbol, "mark", start, min(end, start + 499 * STEP))

    async def sync(self, client, symbol, source, start, end):
        symbol = analysis_symbol(symbol)
        if not 0 <= start <= end or end - start > 366 * 86_400_000:
            raise DataError("Khoảng lịch sử không hợp lệ (tối đa 366 ngày)")
        if end > await client.clock():
            raise DataError("Khoảng lịch sử vượt giờ máy chủ")
        count = 0
        if source == "funding":
            events = await funding_events(client, symbol, start, end)
            self.save(symbol, [(source, at, rate) for at, rate, _ in events])
            return {"received": len(events)}
        mark = source == "mark"
        route = "/fapi/v1/markPriceKlines" if mark else OI_HISTORY_ROUTE
        extra = {"interval": "15m"} if mark else {"period": "15m"}
        cursor = start
        while cursor <= end:
            # Binance bounds mark requests by open time. Archive availability uses close time.
            page_end = min(end, cursor + 499 * STEP)
            lower = max(0, cursor - STEP + 1) if mark else cursor
            upper = page_end - STEP + 1 if mark else page_end
            if upper < lower:
                cursor = page_end + 1
                continue
            rows = await client.get(route, symbol=symbol, startTime=lower, endTime=upper,
                                    limit=500, **extra)
            if not isinstance(rows, list):
                raise DataError("Lịch sử Futures sai định dạng")
            points = []
            last = cursor - 1
            for row in rows:
                try:
                    if mark:
                        at, value = row[6], float(row[4])
                        if type(row[0]) is not int or row[0] % STEP or at != row[0] + STEP - 1:
                            raise ValueError
                    else:
                        at, value = row["timestamp"], float(row["sumOpenInterest"])
                        if row.get("symbol", symbol) != symbol:
                            raise ValueError
                    if type(at) is not int or not last < at <= page_end or not isfinite(value) or value <= 0:
                        raise ValueError
                except (TypeError, ValueError, KeyError, IndexError, OverflowError) as exc:
                    raise DataError("Quan sát Futures không hợp lệ") from exc
                points.append((source, at, value))
                last = at
            self.save(symbol, points, network=self.network if mark else "mainnet")
            count += len(points)
            cursor = page_end + 1
        return {"received": count, "network": self.network if mark else "mainnet"}


class HistoricalFutures:
    def __init__(self, points):
        self.times = {}
        self.values = {}
        for source in ("oi", "mark", "funding"):
            rows = sorted(points.get(source, {}).items())
            self.times[source] = [at for at, _ in rows]
            self.values[source] = [v for _, v in rows]

    def snapshot(self, close_at, candles):
        result = {"data_quality": {}}
        for source, max_age in (("funding", 8 * 3_600_000), ("oi", 3 * STEP), ("mark", 0)):
            times = self.times[source]
            i = bisect_right(times, close_at) - 1
            fresh = i >= 0 and close_at - times[i] <= max_age
            result["data_quality"][source] = "fresh" if fresh else "stale" if i >= 0 else "missing"
            if not fresh:
                continue
            at, value = times[i], self.values[source][i]
            if source == "funding":
                result["funding"] = {"at": at, "rate": value}
            elif source == "mark":
                result["mark_price"] = value
                result["mark_basis_bps"] = (value / candles[-1].close - 1) * 10000
            else:
                result["open_interest"] = {"at": at, "quantity": value}
                if i and at - times[i-1] == STEP:
                    prices = {c.end + 1: c.close for c in candles}
                    prev = times[i-1]
                    result["oi_context"] = {
                        "from": prev, "to": at, "oi_change": value / self.values[source][i-1] - 1,
                        "price_change": prices[at]/prices[prev]-1 if at in prices and prev in prices else None,
                    }
        return result
