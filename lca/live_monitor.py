from __future__ import annotations

import asyncio
import csv
import json
import logging
import re
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from fastapi import WebSocket
from websockets.asyncio.client import connect as ws_connect

log = logging.getLogger(__name__)

MARKET_WS = "wss://fstream.binance.com/market/stream?streams=!ticker@arr/!markPrice@arr@1s"
DEPTH_WS_BASE = "wss://fstream.binance.com/public/ws"
REST_BASE = "https://fapi.binance.com"
CSV_NAME_RE = re.compile(r"^market_\d{8}\.csv$")
CSV_FIELDS = [
    "received_at_utc", "event_type", "symbol", "event_time_ms",
    "last_price", "price_change_pct", "quote_volume",
    "mark_price", "index_price", "funding_rate", "next_funding_time_ms",
    "event_lag_ms", "source_stream",
]


def now_ms() -> int:
    return int(time.time() * 1000)


def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    vals = sorted(values)
    idx = (len(vals) - 1) * p
    lo = int(idx)
    hi = min(lo + 1, len(vals) - 1)
    return round(vals[lo] + (vals[hi] - vals[lo]) * (idx - lo), 2)


def parse_depth_symbols(raw: str) -> list[str]:
    seen: list[str] = []
    for part in raw.split(","):
        sym = part.strip().upper()
        if sym and sym not in seen:
            seen.append(sym)
    return seen or ["BTCUSDT", "ETHUSDT", "BNBUSDT"]


class LiveMonitor:
    """Binance USD-M Futures WebSocket Live Monitor (all perpetuals + depth sequence checks + CSV logs)."""

    def __init__(
        self,
        http: httpx.AsyncClient,
        log_dir: Path,
        depth_symbols: list[str] | None = None,
        latency_window: int = 5000,
        csv_enabled: bool = True,
    ):
        self.csv_enabled = csv_enabled
        self.http = http
        self.log_dir = Path(log_dir)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.depth_symbols = list(depth_symbols or ["BTCUSDT", "ETHUSDT", "BNBUSDT"])
        self.latency_window = max(100, int(latency_window))

        self.symbols: dict[str, dict[str, Any]] = {}
        self.latencies: deque[float] = deque(maxlen=self.latency_window)
        self.clients: set[WebSocket] = set()
        self.broadcast_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=20000)
        self.csv_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=50000)
        self._tasks: list[asyncio.Task] = []
        self._depth_last_u: dict[str, int] = {}

        self.stats: dict[str, Any] = {
            "started_at": time.time(),
            "market_connected": False,
            "depth_connected": {sym: False for sym in self.depth_symbols},
            "market_reconnects": 0,
            "depth_reconnects": {sym: 0 for sym in self.depth_symbols},
            "depth_gaps": {sym: 0 for sym in self.depth_symbols},
            "last_market_event": None,
            "last_depth_event": {},
            "market_messages": 0,
            "depth_messages": {sym: 0 for sym in self.depth_symbols},
            "csv_rows": 0,
            "last_error": None,
            "ping_rtt_ms": None,
        }

    def latency_summary(self) -> dict[str, float | int | None]:
        vals = list(self.latencies)
        return {
            "p50": percentile(vals, 0.50),
            "p95": percentile(vals, 0.95),
            "p99": percentile(vals, 0.99),
            "samples": len(vals),
        }

    def public_stats(self) -> dict[str, Any]:
        depth_reconnects = dict(self.stats["depth_reconnects"])
        depth_gaps = dict(self.stats["depth_gaps"])
        return {
            "started_at": self.stats["started_at"],
            "uptime_seconds": max(0, int(time.time() - self.stats["started_at"])),
            "market_connected": self.stats["market_connected"],
            "market_reconnects": self.stats["market_reconnects"],
            "market_messages": self.stats["market_messages"],
            "last_market_event": self.stats["last_market_event"],
            "ping_rtt_ms": self.stats["ping_rtt_ms"],
            "latency": self.latency_summary(),
            "symbols_count": len(self.symbols),
            "depth_symbols": list(self.depth_symbols),
            "depth_connected": dict(self.stats["depth_connected"]),
            "depth_reconnects": depth_reconnects,
            "depth_gaps": depth_gaps,
            "depth_messages": dict(self.stats["depth_messages"]),
            "last_depth_event": dict(self.stats["last_depth_event"]),
            "total_reconnects": self.stats["market_reconnects"] + sum(depth_reconnects.values()),
            "total_sequence_gaps": sum(depth_gaps.values()),
            "csv_rows": self.stats["csv_rows"],
            "csv_dir": str(self.log_dir),
            "last_error": self.stats["last_error"],
        }

    def snapshot(self) -> dict[str, Any]:
        symbols = sorted(self.symbols.values(), key=lambda x: x.get("symbol", ""))
        return {"type": "snapshot", "symbols": symbols, "stats": self.public_stats()}

    def update_symbol(self, symbol: str, **fields: Any) -> dict[str, Any]:
        row = self.symbols.setdefault(symbol, {"symbol": symbol})
        row.update(fields)
        return row

    def enqueue_csv(self, row: dict[str, Any]) -> None:
        if not self.csv_enabled:
            return
        try:
            self.csv_queue.put_nowait(row)
        except asyncio.QueueFull:
            self.stats["last_error"] = "Hàng đợi CSV đầy; một số dòng log bị bỏ qua"

    def enqueue_broadcast(self, payload: dict[str, Any]) -> None:
        if not self.clients:
            return
        try:
            self.broadcast_queue.put_nowait(payload)
        except asyncio.QueueFull:
            pass

    def handle_ticker_batch(self, items: list[dict[str, Any]], received: int) -> list[dict[str, Any]]:
        changed: list[dict[str, Any]] = []
        iso_now = datetime.now(timezone.utc).isoformat()
        for item in items:
            if item.get("st", 1) != 1:
                continue
            symbol = item.get("s")
            if not symbol or not symbol.endswith("USDT"):
                continue
            event_time = int(item.get("E", received))
            lag = received - event_time
            if 0 <= lag < 60000:
                self.latencies.append(float(lag))
            row = self.update_symbol(
                symbol,
                last_price=item.get("c"),
                price_change_pct=item.get("P"),
                quote_volume=item.get("q"),
                high_price=item.get("h"),
                low_price=item.get("l"),
                event_time_ms=event_time,
                ticker_received_ms=received,
                ticker_lag_ms=lag,
            )
            changed.append({
                "symbol": symbol,
                "last_price": row.get("last_price"),
                "price_change_pct": row.get("price_change_pct"),
                "quote_volume": row.get("quote_volume"),
                "high_price": row.get("high_price"),
                "low_price": row.get("low_price"),
                "ticker_lag_ms": lag,
            })
            self.enqueue_csv({
                "received_at_utc": iso_now,
                "event_type": "ticker24h",
                "symbol": symbol,
                "event_time_ms": event_time,
                "last_price": item.get("c"),
                "price_change_pct": item.get("P"),
                "quote_volume": item.get("q"),
                "event_lag_ms": lag,
                "source_stream": "!ticker@arr",
            })
        if changed:
            self.stats["market_messages"] += 1
            self.stats["last_market_event"] = received
            self.enqueue_broadcast({"type": "ticker_batch", "items": changed})
        return changed

    def handle_mark_batch(self, items: list[dict[str, Any]], received: int) -> list[dict[str, Any]]:
        changed: list[dict[str, Any]] = []
        iso_now = datetime.now(timezone.utc).isoformat()
        for item in items:
            if item.get("st", 1) != 1:
                continue
            symbol = item.get("s")
            if not symbol or not symbol.endswith("USDT"):
                continue
            event_time = int(item.get("E", received))
            lag = received - event_time
            if 0 <= lag < 60000:
                self.latencies.append(float(lag))
            row = self.update_symbol(
                symbol,
                mark_price=item.get("p"),
                index_price=item.get("i"),
                funding_rate=item.get("r"),
                next_funding_time_ms=item.get("T"),
                mark_event_time_ms=event_time,
                mark_received_ms=received,
                mark_lag_ms=lag,
            )
            changed.append({
                "symbol": symbol,
                "mark_price": row.get("mark_price"),
                "index_price": row.get("index_price"),
                "funding_rate": row.get("funding_rate"),
                "next_funding_time_ms": row.get("next_funding_time_ms"),
                "mark_lag_ms": lag,
            })
            self.enqueue_csv({
                "received_at_utc": iso_now,
                "event_type": "markPrice",
                "symbol": symbol,
                "event_time_ms": event_time,
                "mark_price": item.get("p"),
                "index_price": item.get("i"),
                "funding_rate": item.get("r"),
                "next_funding_time_ms": item.get("T"),
                "event_lag_ms": lag,
                "source_stream": "!markPrice@arr@1s",
            })
        if changed:
            self.stats["last_market_event"] = received
            self.enqueue_broadcast({"type": "mark_batch", "items": changed})
        return changed

    def handle_depth_update(self, symbol: str, data: dict[str, Any], received: int) -> bool:
        if data.get("e") != "depthUpdate":
            return False
        first_id = int(data.get("U", 0))
        final_id = int(data.get("u", 0))
        previous_final = data.get("pu")
        last_u = self._depth_last_u.get(symbol)
        gap = False
        if last_u is not None and previous_final is not None:
            gap = int(previous_final) != last_u
        elif last_u is not None:
            gap = first_id > last_u + 1
        if gap:
            self.stats["depth_gaps"][symbol] = self.stats["depth_gaps"].get(symbol, 0) + 1
            self.enqueue_broadcast({
                "type": "depth_gap",
                "symbol": symbol,
                "count": self.stats["depth_gaps"][symbol],
                "expected_previous": last_u,
                "received_previous": previous_final,
            })
        self._depth_last_u[symbol] = final_id
        event_time = int(data.get("E", received))
        lag = received - event_time
        self.stats["depth_messages"][symbol] = self.stats["depth_messages"].get(symbol, 0) + 1
        self.stats["last_depth_event"][symbol] = received
        self.enqueue_csv({
            "received_at_utc": datetime.now(timezone.utc).isoformat(),
            "event_type": "depthUpdate",
            "symbol": symbol,
            "event_time_ms": event_time,
            "event_lag_ms": lag,
            "source_stream": f"{symbol.lower()}@depth@100ms",
        })
        self.enqueue_broadcast({
            "type": "depth_status",
            "symbol": symbol,
            "lag_ms": lag,
            "messages": self.stats["depth_messages"][symbol],
            "sequence_gaps": self.stats["depth_gaps"].get(symbol, 0),
        })
        return gap

    def list_csv_files(self) -> list[dict[str, Any]]:
        files = sorted(self.log_dir.glob("market_*.csv"), key=lambda p: p.stat().st_mtime, reverse=True)
        return [
            {
                "name": path.name,
                "size_bytes": path.stat().st_size,
                "modified_at": int(path.stat().st_mtime * 1000),
            }
            for path in files
            if CSV_NAME_RE.fullmatch(path.name)
        ]

    def latest_csv(self) -> Path | None:
        files = sorted(
            (p for p in self.log_dir.glob("market_*.csv") if CSV_NAME_RE.fullmatch(p.name)),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        return files[0] if files else None

    def csv_file(self, filename: str) -> Path | None:
        if not CSV_NAME_RE.fullmatch(filename):
            return None
        path = (self.log_dir / filename).resolve()
        if path.parent != self.log_dir.resolve() or not path.exists():
            return None
        return path

    async def _csv_writer(self) -> None:
        current_day: str | None = None
        handle = None
        writer = None
        try:
            while True:
                row = await self.csv_queue.get()
                day = datetime.now(timezone.utc).strftime("%Y%m%d")
                if day != current_day:
                    if handle:
                        handle.close()
                    path = self.log_dir / f"market_{day}.csv"
                    new_file = not path.exists()
                    handle = path.open("a", newline="", encoding="utf-8")
                    writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS, extrasaction="ignore")
                    if new_file:
                        writer.writeheader()
                    current_day = day
                writer.writerow(row)
                handle.flush()
                self.stats["csv_rows"] += 1
                self.csv_queue.task_done()
        finally:
            if handle:
                handle.close()

    async def _broadcaster(self) -> None:
        while True:
            payload = await self.broadcast_queue.get()
            if self.clients:
                dead: list[WebSocket] = []
                message = json.dumps(payload, separators=(",", ":"))
                for client in tuple(self.clients):
                    try:
                        await client.send_text(message)
                    except Exception:
                        dead.append(client)
                for client in dead:
                    self.clients.discard(client)
            self.broadcast_queue.task_done()

    async def _ping_monitor(self, ws) -> None:
        while True:
            await asyncio.sleep(25)
            started = time.perf_counter()
            pong_waiter = await ws.ping()
            await asyncio.wait_for(pong_waiter, timeout=10)
            self.stats["ping_rtt_ms"] = round((time.perf_counter() - started) * 1000, 2)

    async def bootstrap_market_universe(self) -> None:
        try:
            info_resp, ticker_resp, prem_resp = await asyncio.gather(
                self.http.get(f"{REST_BASE}/fapi/v1/exchangeInfo"),
                self.http.get(f"{REST_BASE}/fapi/v1/ticker/24hr"),
                self.http.get(f"{REST_BASE}/fapi/v1/premiumIndex"),
            )
            info_resp.raise_for_status()
            ticker_resp.raise_for_status()
            prem_resp.raise_for_status()
            exchange_info = info_resp.json()
            tickers = ticker_resp.json()
            premiums = prem_resp.json()

            eligible = {
                item["symbol"]
                for item in exchange_info.get("symbols", [])
                if item.get("status") == "TRADING"
                and item.get("contractType") == "PERPETUAL"
                and item.get("quoteAsset") == "USDT"
            }
            for item in tickers:
                symbol = item.get("symbol")
                if symbol not in eligible:
                    continue
                self.update_symbol(
                    symbol,
                    last_price=item.get("lastPrice"),
                    price_change_pct=item.get("priceChangePercent"),
                    quote_volume=item.get("quoteVolume"),
                    high_price=item.get("highPrice"),
                    low_price=item.get("lowPrice"),
                )
            for item in premiums:
                symbol = item.get("symbol")
                if symbol not in eligible:
                    continue
                self.update_symbol(
                    symbol,
                    mark_price=item.get("markPrice"),
                    index_price=item.get("indexPrice"),
                    funding_rate=item.get("lastFundingRate"),
                    next_funding_time_ms=item.get("nextFundingTime"),
                )
            self.enqueue_broadcast(self.snapshot())
        except Exception as exc:
            self.stats["last_error"] = f"REST bootstrap: {type(exc).__name__}: {exc}"
            log.warning("LiveMonitor REST bootstrap failed: %s", exc)

    async def _market_stream_worker(self) -> None:
        await self.bootstrap_market_universe()
        delay = 1
        while True:
            try:
                async with ws_connect(
                    MARKET_WS,
                    ping_interval=None,
                    open_timeout=10,
                    close_timeout=5,
                    max_size=8 * 1024 * 1024,
                    max_queue=4096,
                    proxy=None,
                ) as ws:
                    self.stats["market_connected"] = True
                    self.stats["last_error"] = None
                    self.enqueue_broadcast({"type": "status", "stats": self.public_stats()})
                    delay = 1
                    ping_task = asyncio.create_task(self._ping_monitor(ws))
                    try:
                        async for raw in ws:
                            received = now_ms()
                            packet = json.loads(raw)
                            data = packet.get("data", packet)
                            stream = packet.get("stream", "")
                            if isinstance(data, list):
                                if "ticker" in stream or (data and data[0].get("e") == "24hrTicker"):
                                    self.handle_ticker_batch(data, received)
                                elif "markPrice" in stream or (data and data[0].get("e") == "markPriceUpdate"):
                                    self.handle_mark_batch(data, received)
                            elif isinstance(data, dict) and data.get("e") == "24hrTicker":
                                self.handle_ticker_batch([data], received)
                    finally:
                        ping_task.cancel()
                        await asyncio.gather(ping_task, return_exceptions=True)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.stats["market_connected"] = False
                self.stats["market_reconnects"] += 1
                self.stats["last_error"] = f"Market stream: {type(exc).__name__}: {exc}"
                self.enqueue_broadcast({"type": "status", "stats": self.public_stats()})
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30)
            finally:
                self.stats["market_connected"] = False

    async def _depth_stream_worker(self, symbol: str) -> None:
        uri = f"{DEPTH_WS_BASE}/{symbol.lower()}@depth@100ms"
        delay = 1
        while True:
            try:
                async with ws_connect(
                    uri,
                    ping_interval=None,
                    open_timeout=10,
                    close_timeout=5,
                    max_queue=2048,
                    proxy=None,
                ) as ws:
                    self.stats["depth_connected"][symbol] = True
                    self._depth_last_u.pop(symbol, None)
                    delay = 1
                    ping_task = asyncio.create_task(self._ping_monitor(ws))
                    try:
                        async for raw in ws:
                            self.handle_depth_update(symbol, json.loads(raw), now_ms())
                    finally:
                        ping_task.cancel()
                        await asyncio.gather(ping_task, return_exceptions=True)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.stats["depth_connected"][symbol] = False
                self.stats["depth_reconnects"][symbol] = self.stats["depth_reconnects"].get(symbol, 0) + 1
                self.stats["last_error"] = f"{symbol} depth: {type(exc).__name__}: {exc}"
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30)
            finally:
                self.stats["depth_connected"][symbol] = False

    def start(self) -> None:
        if self._tasks:
            return
        if self.csv_enabled:
            self._tasks.append(asyncio.create_task(self._csv_writer()))
        self._tasks.append(asyncio.create_task(self._broadcaster()))
        self._tasks.append(asyncio.create_task(self._market_stream_worker()))
        for symbol in self.depth_symbols:
            self._tasks.append(asyncio.create_task(self._depth_stream_worker(symbol)))

    async def stop(self) -> None:
        if not self._tasks:
            return
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
