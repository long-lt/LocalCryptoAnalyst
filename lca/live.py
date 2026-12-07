import asyncio
from collections import deque
import json
import logging
from math import isfinite
import ssl
from statistics import median
import time

try:
    import certifi
except ImportError:
    certifi = None

import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from .binance import ANALYSIS_SYMBOLS, DataError

log = logging.getLogger(__name__)
LIVE_BASE_URL = "wss://fstream.binance.com/market/stream?streams="
TESTNET_LIVE_BASE_URL = "wss://stream.binancefuture.com/market/stream?streams="
STREAMS = "/".join(f"{symbol.lower()}@markPrice@1s" for symbol in ANALYSIS_SYMBOLS)
LIVE_URL = LIVE_BASE_URL + STREAMS
LOCAL_LIVE_URL = "http://127.0.0.1:8000/api/market/live"
STALE_MS = 10_000


def _ws_ssl_context() -> ssl.SSLContext:
    if certifi is not None:
        return ssl.create_default_context(cafile=certifi.where())
    return ssl.create_default_context()


def parse_mark_update(message, allowed_symbols=ANALYSIS_SYMBOLS):
    try:
        event = json.loads(message)["data"]
        symbol, at = event["s"], event["E"]
        mark = float(event["p"])
        if (event["e"] != "markPriceUpdate" or symbol not in allowed_symbols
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
    def __init__(self, symbols=ANALYSIS_SYMBOLS, binance=None, base_url=LIVE_BASE_URL):
        self.symbols = tuple(dict.fromkeys(symbols)) or ANALYSIS_SYMBOLS
        self.binance = binance
        self.base_url = base_url or LIVE_BASE_URL
        self.connected = False
        self.rest_connected = False
        self.quotes = {}
        self.reconnects = 0
        self.messages = 0
        self.last_event_at = None
        self.started_at = time.time()
        self._latencies = deque(maxlen=200)
        self._socket = None

    def stream_url(self):
        streams = "/".join(f"{symbol.lower()}@markPrice@1s" for symbol in self.symbols)
        return self.base_url + streams

    async def poll_rest_once(self) -> bool:
        if self.binance is None:
            return False
        try:
            rows = await self.binance.get("/fapi/v1/premiumIndex")
            if isinstance(rows, dict):
                rows = [rows]
            if not isinstance(rows, list):
                self.rest_connected = False
                return False
            now = time.time_ns() // 1_000_000
            updated = False
            for row in rows:
                if not isinstance(row, dict):
                    continue
                symbol = row.get("symbol")
                if symbol not in self.symbols:
                    continue
                mark = float(row["markPrice"])
                if not isfinite(mark) or mark <= 0:
                    continue
                raw_ts = row.get("time")
                event_at = raw_ts if isinstance(raw_ts, int) and -1_000 <= now - raw_ts <= STALE_MS else now
                self.quotes[symbol] = {"symbol": symbol, "mark_price": mark, "event_at": event_at}
                updated = True
            if updated:
                self.rest_connected = True
                self.last_event_at = now
                self.messages += 1
                return True
            self.rest_connected = False
            return False
        except (DataError, KeyError, TypeError, ValueError):
            self.rest_connected = False
            return False

    def set_symbols(self, symbols):
        next_syms = tuple(dict.fromkeys(symbols))
        if next_syms and next_syms != self.symbols:
            self.symbols = next_syms
            self.quotes = {s: q for s, q in self.quotes.items() if s in next_syms}
            if self._socket is not None:
                try:
                    asyncio.create_task(self._socket.close())
                except RuntimeError:
                    pass

    def snapshot(self):
        now = time.time_ns() // 1_000_000
        active = self.connected or self.rest_connected
        quotes = []
        for symbol in self.symbols:
            quote = self.quotes.get(symbol)
            if quote:
                age = now - quote["event_at"]
                is_live = active and -1_000 <= age <= STALE_MS
                quotes.append({**quote, "status": "live" if is_live else "stale"})
            else:
                quotes.append({"symbol": symbol, "mark_price": None, "event_at": None, "status": "connecting"})
        lat = round(median(self._latencies), 1) if self._latencies else None
        transport = "ws" if self.connected else ("rest_fallback" if self.rest_connected else "disconnected")
        source = "Binance USDⓈ-M REST Fallback" if (self.rest_connected and not self.connected) else "Binance USDⓈ-M WebSocket"
        return {
            "source": source,
            "quotes": quotes,
            "health": {
                "connected": active,
                "transport": transport,
                "reconnects": self.reconnects,
                "messages": self.messages,
                "last_event_at": self.last_event_at,
                "latency_ms": lat,
                "uptime_seconds": max(0, int(time.time() - self.started_at)),
            },
        }

    async def mark_quote(self, symbol):
        return verified_mark(self.snapshot(), symbol)

    async def run(self):
        delay = 1
        ssl_ctx = _ws_ssl_context()
        while True:
            try:
                async with connect(
                    self.stream_url(),
                    open_timeout=8,
                    close_timeout=2,
                    proxy=None,
                    ssl=ssl_ctx,
                ) as socket:
                    self._socket = socket
                    self.connected = True
                    self.rest_connected = False
                    while True:
                        raw = await asyncio.wait_for(socket.recv(), timeout=12)
                        update = parse_mark_update(raw, allowed_symbols=self.symbols)
                        if update is None:
                            continue
                        now = time.time_ns() // 1_000_000
                        lag = now - update["event_at"]
                        if 0 <= lag < 60_000:
                            self._latencies.append(float(lag))
                        self.messages += 1
                        self.last_event_at = now
                        previous = self.quotes.get(update["symbol"])
                        if previous is None or update["event_at"] > previous["event_at"]:
                            self.quotes[update["symbol"]] = update
                            delay = 1
            except (OSError, TimeoutError, WebSocketException) as exc:
                self.reconnects += 1
                log.warning("Binance live connection interrupted: %s", type(exc).__name__)
                if self.binance is not None:
                    await self.poll_rest_once()
            finally:
                self._socket = None
                self.connected = False
            if self.rest_connected:
                await asyncio.sleep(3)
            else:
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30)
