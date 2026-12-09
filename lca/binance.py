import asyncio
from collections import OrderedDict
import hashlib
import hmac
import re
import time
from urllib.parse import urlencode

import httpx

VENUE = "Binance USDⓈ-M Futures"
MAINNET_URL = "https://fapi.binance.com"
TESTNET_URL = "https://demo-fapi.binance.com"
OI_CURRENT_ROUTE = "/fapi/v1/openInterest"
OI_HISTORY_ROUTE = "/futures/data/openInterestHist"
BASE_URL = MAINNET_URL
INTERVALS = {"15m": 900_000, "1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}
ANALYSIS_SYMBOLS = (
    "BTCUSDT",
    "ETHUSDT",
    "BNBUSDT",
    "XRPUSDT",
    "SOLUSDT",
    "LINKUSDT",
    "ADAUSDT",
    "AVAXUSDT",
    "1000PEPEUSDT",
    "TRXUSDT",
)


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


def parse_symbol_filters(info: dict) -> dict:
    """Parse PRICE_FILTER, LOT_SIZE, and MIN_NOTIONAL from a Binance exchangeInfo symbol entry."""
    filters = {f.get("filterType"): f for f in (info.get("filters") or []) if isinstance(f, dict)}
    price_f = filters.get("PRICE_FILTER") or {}
    lot_f = filters.get("LOT_SIZE") or {}
    min_notional_f = filters.get("MIN_NOTIONAL") or {}
    return {
        "symbol": info.get("symbol", ""),
        "tick_size": str(price_f.get("tickSize") or "0.00000001"),
        "step_size": str(lot_f.get("stepSize") or "0.00000001"),
        "min_qty": str(lot_f.get("minQty") or "0.00000001"),
        "max_qty": str(lot_f["maxQty"]) if lot_f.get("maxQty") is not None else None,
        "min_notional": str(min_notional_f.get("notional") or "0"),
    }


class Binance:
    def __init__(
        self,
        http: httpx.AsyncClient,
        min_interval: float = 0.45,
        *,
        base_url: str = BASE_URL,
        api_key: str = "",
        api_secret: str = "",
    ):
        self.http = http
        self.min_interval = max(0.0, float(min_interval))
        self.base_url = (base_url or BASE_URL).rstrip("/")
        self._api_key = (api_key or "").strip()
        self._api_secret = (api_secret or "").strip()
        self.gate = asyncio.Lock()
        self.concurrent = asyncio.Semaphore(6)
        self.next_request = 0.0
        self.pause_until = 0.0
        self.cache = OrderedDict()
        self._clock_offset_ms = 0
        self._clock_synced_at = 0.0

    def has_credentials(self) -> bool:
        return bool(self._api_key and self._api_secret)

    async def user_stream_request(self, method: str, listen_key: str | None = None):
        """Call the API-key-only USD-M listenKey endpoints (no HMAC signature)."""
        verb = str(method).upper()
        if verb not in ("POST", "PUT", "DELETE"):
            raise ValueError("User stream chỉ hỗ trợ POST, PUT hoặc DELETE")
        if not self._api_key:
            raise DataError("Chưa cấu hình Binance API Key cho User Data Stream")
        if verb != "POST" and not listen_key:
            raise ValueError("listenKey là bắt buộc cho PUT/DELETE")
        params = {"listenKey": listen_key} if listen_key else {}
        headers = {"X-MBX-APIKEY": self._api_key}
        route = "/fapi/v1/listenKey"
        async with self.concurrent:
            async with self.gate:
                if self.pause_until > time.monotonic():
                    raise DataError("Binance đang giới hạn yêu cầu")
                if self.min_interval > 0:
                    await asyncio.sleep(max(0, self.next_request - time.monotonic()))
                    if self.pause_until > time.monotonic():
                        raise DataError("Binance đang giới hạn yêu cầu")
                    self.next_request = time.monotonic() + self.min_interval
            try:
                response = await self.http.request(
                    verb, self.base_url + route, params=params, headers=headers
                )
                self._update_rate_limit(response)
                if not response.is_success:
                    detail = ""
                    try:
                        payload = response.json()
                        if isinstance(payload, dict) and payload.get("code") is not None:
                            detail = f" ({payload['code']}: {payload.get('msg', '')})"
                    except ValueError:
                        pass
                    raise DataError(f"Binance {route}: HTTP {response.status_code}{detail}")
                value = response.json()
                return value if isinstance(value, dict) else {}
            except DataError:
                raise
            except (httpx.HTTPError, ValueError) as exc:
                raise DataError(f"Binance {route}: lỗi User Data Stream") from exc

    def _update_rate_limit(self, response: httpx.Response) -> None:
        if response.status_code in (418, 429):
            retry = response.headers.get("Retry-After", "")
            seconds = int(retry) if retry.isdecimal() and len(retry) <= 10 else (
                120 if response.status_code == 418 else 60
            )
            self.pause_until = max(self.pause_until, time.monotonic() + max(1, seconds))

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
                # Keep both public OI series on the same market. Signed requests use the broker URL.
                base = MAINNET_URL if self.base_url == TESTNET_URL and route in (OI_CURRENT_ROUTE, OI_HISTORY_ROUTE) else self.base_url
                response = await self.http.get(base + route, params=params)
                self._update_rate_limit(response)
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

    async def signed(self, method: str, route: str, *, before_send=None, **params):
        """Execute an HMAC-SHA256 signed request against Binance USD-M Futures."""
        if not self.has_credentials():
            raise DataError("Chưa cấu hình khóa API Binance Futures")
        if (time.monotonic() - self._clock_synced_at) > 60.0 or self._clock_synced_at == 0.0:
            try:
                server_ms = await self.clock()
                self._clock_offset_ms = server_ms - (time.time_ns() // 1_000_000)
                self._clock_synced_at = time.monotonic()
            except DataError:
                pass
        clean = {k: v for k, v in params.items() if v is not None}
        clean.setdefault("recvWindow", 5000)
        clean["timestamp"] = (time.time_ns() // 1_000_000) + self._clock_offset_ms
        query = urlencode(sorted(clean.items()))
        signature = hmac.new(self._api_secret.encode("utf-8"), query.encode("utf-8"), hashlib.sha256).hexdigest()
        signed_query = f"{query}&signature={signature}"
        headers = {"X-MBX-APIKEY": self._api_key}
        async with self.concurrent:
            async with self.gate:
                if self.pause_until > time.monotonic():
                    raise DataError("Binance đang giới hạn yêu cầu")
                if self.min_interval > 0:
                    await asyncio.sleep(max(0, self.next_request - time.monotonic()))
                    self.next_request = time.monotonic() + self.min_interval
                if before_send is not None:
                    before_send()
            try:
                response = await self.http.request(
                    method.upper(),
                    f"{self.base_url}{route}?{signed_query}",
                    headers=headers,
                )
                self._update_rate_limit(response)
                if not response.is_success:
                    detail = ""
                    try:
                        payload = response.json()
                        if isinstance(payload, dict) and payload.get("code") is not None:
                            detail = f" ({payload['code']}: {payload.get('msg', '')})"
                    except ValueError:
                        pass
                    raise DataError(f"Binance {route}: HTTP {response.status_code}{detail}")
                return response.json()
            except DataError:
                raise
            except (httpx.HTTPError, ValueError) as exc:
                raise DataError(f"Binance {route}: lỗi kết nối hoặc dữ liệu không hợp lệ") from exc

    async def clock(self):
        response = await self.get("/fapi/v1/time")
        value = response.get("serverTime") if isinstance(response, dict) else None
        if type(value) is not int or value <= 0:
            raise DataError("Timestamp Binance không hợp lệ")
        return value

    async def candles(self, symbol, interval, **params):
        return await self.get("/fapi/v1/klines", ttl=30, symbol=symbol, interval=interval, **params)

    async def symbol_filters(self, symbol: str) -> dict:
        target = normalize_symbol(symbol)
        info = await self.get("/fapi/v1/exchangeInfo", ttl=600)
        for row in (info.get("symbols") or []):
            if row.get("symbol") == target:
                return parse_symbol_filters(row)
        raise DataError(f"Không tìm thấy quy chuẩn lệnh cho {target}")
