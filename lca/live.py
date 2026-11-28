import asyncio
import json
import logging
from math import isfinite
import time

import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from .binance import ANALYSIS_SYMBOLS, DataError

log = logging.getLogger(__name__)
STREAMS = "/".join(f"{symbol.lower()}@markPrice@1s" for symbol in ANALYSIS_SYMBOLS)
LIVE_URL = "wss://fstream.binance.com/market/stream?streams=" + STREAMS
LOCAL_LIVE_URL = "http://127.0.0.1:8000/api/market/live"
STALE_MS = 10_000


def parse_mark_update(message):
    try:
        event = json.loads(message)["data"]
        symbol, at = event["s"], event["E"]
        mark = float(event["p"])
        if (event["e"] != "markPriceUpdate" or symbol not in ANALYSIS_SYMBOLS
                or type(at) is not int or at <= 0 or not isfinite(mark) or mark <= 0):
            return None
        return {"symbol": symbol, "mark_price": mark, "event_at": at}
    except (ValueError, KeyError, TypeError, OverflowError):
        return None


def verified_mark(data, symbol):
    try:
        quote = next((row for row in data["quotes"] if row["symbol"] == symbol), None)
        if quote and quote["status"] == "live":
            at, mark = quote["event_at"], float(quote["mark_price"])
            age = time.time_ns() // 1_000_000 - at if type(at) is int else None
            if age is not None and -1_000 <= age <= STALE_MS and isfinite(mark) and mark > 0:
                return {"event_at": at, "mark_price": mark}
    except (ValueError, TypeError, KeyError, OverflowError):
        pass
    raise DataError(f"Mark price live của {symbol} chưa có hoặc đã cũ")


class LocalLiveQuotes:
    def __init__(self, http):
        self.http = http

    async def mark_quote(self, symbol):
        try:
            response = await self.http.get(LOCAL_LIVE_URL, timeout=3)
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise DataError("API giá live local chưa phản hồi") from exc
        return verified_mark(data, symbol)


class LiveQuotes:
    def __init__(self):
        self.connected = False
        self.quotes = {}

    def snapshot(self):
        now = time.time_ns() // 1_000_000
        quotes = []
        for symbol in ANALYSIS_SYMBOLS:
            quote = self.quotes.get(symbol)
            if quote:
                age = now - quote["event_at"]
                is_live = self.connected and -1_000 <= age <= STALE_MS
                quotes.append({**quote, "status": "live" if is_live else "stale"})
            else:
                quotes.append({"symbol": symbol, "mark_price": None, "event_at": None, "status": "connecting"})
        return {"source": "Binance USDⓈ-M WebSocket", "quotes": quotes}

    async def mark_quote(self, symbol):
        return verified_mark(self.snapshot(), symbol)

    async def run(self):
        delay = 1
        while True:
            try:
                async with connect(LIVE_URL, open_timeout=8, close_timeout=2, proxy=None) as socket:
                    self.connected = True
                    while True:
                        update = parse_mark_update(await asyncio.wait_for(socket.recv(), timeout=12))
                        if update is None:
                            continue
                        previous = self.quotes.get(update["symbol"])
                        if previous is None or update["event_at"] > previous["event_at"]:
                            self.quotes[update["symbol"]] = update
                            delay = 1
            except (OSError, TimeoutError, WebSocketException) as exc:
                log.warning("Binance live connection interrupted: %s", type(exc).__name__)
            finally:
                self.connected = False
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)
