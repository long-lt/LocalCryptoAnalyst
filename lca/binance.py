import asyncio
import re
import time
from collections import OrderedDict

import httpx

VENUE = "Binance USDⓈ-M Futures"
BASE_URL = "https://fapi.binance.com"
INTERVALS = {"15m": 900_000, "1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}
ANALYSIS_SYMBOLS = ("BTCUSDT", "ETHUSDT", "BNBUSDT")


class DataError(ValueError):
    pass


def normalize_symbol(value: str) -> str:
    symbol = value.strip().upper()
    if not re.fullmatch(r"[A-Z0-9]{5,24}", symbol):
        raise DataError("Symbol không hợp lệ")
    return symbol


def analysis_symbol(value: str) -> str:
    symbol = value.strip().upper()
    if symbol + "USDT" in ANALYSIS_SYMBOLS:
        symbol += "USDT"
    symbol = normalize_symbol(symbol)
    if not symbol.endswith("USDT") or len(symbol) <= 4:
        raise DataError("Chỉ hỗ trợ hợp đồng Perpetual USDT hợp lệ")
    return symbol


class Binance:
    def __init__(self, http: httpx.AsyncClient, min_interval: float = 0.45):
        self.http = http
        self.min_interval = max(0.0, float(min_interval))
        self.gate = asyncio.Lock()
        self.concurrent = asyncio.Semaphore(6)
        self.next_request = 0.0
        self.pause_until = 0.0
        self.cache = OrderedDict()

    async def get(self, route, ttl=0, **params):
        key = (route, tuple(sorted(params.items())))
        async with self.concurrent:
            async with self.gate:
                cached = self.cache.get(key)
                if cached and cached[0] > time.monotonic():
                    self.cache.move_to_end(key)
                    return cached[1]
                if self.pause_until > time.monotonic():
                    raise DataError("Binance đang giới hạn yêu cầu")
                if self.min_interval > 0:
                    await asyncio.sleep(max(0, self.next_request - time.monotonic()))
                    if self.pause_until > time.monotonic():
                        raise DataError("Binance đang giới hạn yêu cầu")
                    self.next_request = time.monotonic() + self.min_interval
            try:
                response = await self.http.get(BASE_URL + route, params=params)
                if response.status_code in (418, 429):
                    retry = response.headers.get("Retry-After", "")
                    seconds = int(retry) if retry.isdecimal() and len(retry) <= 10 else (
                        120 if response.status_code == 418 else 60
                    )
                    self.pause_until = max(self.pause_until, time.monotonic() + max(1, seconds))
                response.raise_for_status()
                value = response.json()
            except (httpx.HTTPError, ValueError) as exc:
                status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
                raise DataError(f"Binance {route}: HTTP {status}" if status else f"Binance {route}: không khả dụng") from exc
            if ttl:
                self.cache[key] = (time.monotonic() + ttl, value)
                self.cache.move_to_end(key)
                if len(self.cache) > 512:
                    self.cache.popitem(last=False)
            return value

    async def clock(self):
        response = await self.get("/fapi/v1/time")
        value = response.get("serverTime") if isinstance(response, dict) else None
        if type(value) is not int or value <= 0:
            raise DataError("Timestamp Binance không hợp lệ")
        return value

    async def candles(self, symbol, interval, **params):
        return await self.get("/fapi/v1/klines", ttl=30, symbol=symbol, interval=interval, **params)
