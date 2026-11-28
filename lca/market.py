import asyncio
from dataclasses import asdict

from .binance import DataError, INTERVALS, VENUE, analysis_symbol
from .futures import futures_snapshot
from .indicators import METHOD_VERSION, indicators, normalize
from .structure import structure

TIMEFRAMES = ("1d", "4h", "1h", "15m")


class Market:
    def __init__(self, client):
        self.client = client

    async def universe(self):
        exchange = await self.client.get("/fapi/v1/exchangeInfo", ttl=600)
        try:
            return {row["symbol"]: row for row in exchange["symbols"]
                    if row["status"] == "TRADING" and row["contractType"] == "PERPETUAL"}
        except (KeyError, TypeError) as exc:
            raise DataError("Binance exchangeInfo: định dạng symbol không hợp lệ") from exc

    async def snapshot(self, symbol, include_futures=True, universe=None, interval=None):
        symbol = analysis_symbol(symbol)
        if symbol not in (await self.universe() if universe is None else universe):
            raise DataError("Symbol không có trong danh sách Binance USDⓈ-M perpetual đang giao dịch")
        as_of = await self.client.clock()
        frames = {}
        all_candles = {}
        intervals = (interval,) if interval else TIMEFRAMES
        rows = await asyncio.gather(*(self.client.candles(symbol, tf, limit=350, endTime=as_of // INTERVALS[tf] * INTERVALS[tf] - 1)
                                      for tf in intervals))
        for tf, raw in zip(intervals, rows):
            candles, _ = normalize(raw, tf, as_of, minimum=200)
            all_candles[tf] = candles
            frames[tf] = {
                "last_closed_at": candles[-1].end + 1, "age_ms": as_of - candles[-1].end - 1,
                "forming_since": as_of // INTERVALS[tf] * INTERVALS[tf],
                "indicators": indicators(candles), "structure": structure(candles),
                "candles": [asdict(c) for c in candles],
            }
        futures = await futures_snapshot(self.client, symbol, as_of, all_candles["15m"]) if include_futures else None
        return {"symbol": symbol, "venue": VENUE, "as_of": as_of, "timeframes": frames,
                "indicator_method": METHOD_VERSION, "futures": futures}
