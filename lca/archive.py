"""Archive of closed USD-M contract candles. Range bounds are inclusive open times."""
import json

from .binance import DataError, INTERVALS, analysis_symbol
from .indicators import normalize


VALID_NETWORKS = ("mainnet", "testnet")


class CandleArchive:
    def __init__(self, store, *, network: str = "mainnet"):
        if network not in VALID_NETWORKS:
            raise ValueError(f"Mạng archive không hợp lệ: {network}")
        self.store = store
        self.network = network
        with store.connection() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS contract_candles_v2(
                network TEXT NOT NULL, symbol TEXT NOT NULL, interval TEXT NOT NULL, opened INTEGER NOT NULL,
                raw TEXT NOT NULL, PRIMARY KEY(network, symbol, interval, opened)) WITHOUT ROWID""")

    def save(self, symbol, interval, rows, as_of):
        closed, _ = normalize(rows, interval, as_of, minimum=0, live=False)
        valid = {c.start for c in closed}
        with self.store.connection() as db:
            db.executemany("INSERT OR IGNORE INTO contract_candles_v2 VALUES(?,?,?,?,?)", (
                (self.network, symbol, interval, r[0], json.dumps(r, allow_nan=False)) for r in rows if r[0] in valid
            ))

    def read(self, symbol, interval, start, end):
        with self.store.connection() as db:
            return [json.loads(row[0]) for row in db.execute("""
                SELECT raw FROM contract_candles_v2
                WHERE network=? AND symbol=? AND interval=? AND opened BETWEEN ? AND ?
                ORDER BY opened""", (self.network, symbol, interval, start, end))]

    async def recent(self, client, symbol, interval, as_of, limit):
        step = INTERVALS[interval]
        end = as_of // step * step - step
        start = max(0, end - (limit - 1) * step)
        rows = self.read(symbol, interval, start, end)
        if not rows:
            rows = await client.candles(symbol, interval, limit=limit, endTime=end + step - 1)
            self.save(symbol, interval, rows, as_of)
            return rows
        if len(rows) < (end - start) // step + 1:
            await self.repair(client, symbol, interval, start, end, as_of=as_of)
            rows = self.read(symbol, interval, start, end)
        return rows

    def audit(self, symbol, interval, start, end):
        symbol = analysis_symbol(symbol)
        step = INTERVALS[interval]
        if start < 0 or start > end or start % step or end % step or end - start >= 100_000 * step:
            raise DataError("Khoảng kiểm tra cần khớp đầu nến và tối đa 100.000 nến")
        with self.store.connection() as db:
            times = db.execute("""SELECT opened FROM contract_candles_v2
                WHERE network=? AND symbol=? AND interval=?
                AND opened BETWEEN ? AND ? ORDER BY opened""", (self.network, symbol, interval, start, end))
            cursor = start
            gaps = []
            for (opened,) in times:
                if opened > cursor:
                    gaps.append([cursor, opened - step])
                cursor = opened + step
            if cursor <= end:
                gaps.append([cursor, end])
        return {"symbol": symbol, "interval": interval, "missing_ranges": gaps,
                "missing": sum((b-a)//step + 1 for a, b in gaps)}

    async def repair(self, client, symbol, interval, start, end, *, as_of=None):
        audit = self.audit(symbol, interval, start, end)
        symbol = audit["symbol"]
        step = INTERVALS[interval]
        now = as_of if as_of is not None else await client.clock()
        if end + step > now:
            raise DataError("Kho chỉ lưu nến đã đóng")
        for first, last in audit["missing_ranges"]:
            while first <= last:
                page_end = min(last, first + 499 * step)
                rows = await client.candles(symbol, interval, startTime=first, endTime=page_end + step - 1,
                                            limit=(page_end-first)//step + 1)
                if not isinstance(rows, list) or not rows:
                    break
                candles, _ = normalize(rows, interval, now, live=False)
                if candles[0].start < first or candles[-1].start > page_end:
                    raise DataError("Nến nằm ngoài khoảng yêu cầu")
                self.save(symbol, interval, rows, now)
                first = candles[-1].start + step
        return self.audit(symbol, interval, start, end)
