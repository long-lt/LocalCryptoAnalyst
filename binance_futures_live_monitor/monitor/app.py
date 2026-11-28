from __future__ import annotations

import asyncio
import csv
import json
import os
import statistics
import time
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import aiohttp
import websockets
from dotenv import load_dotenv
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

load_dotenv()
ROOT = Path(__file__).resolve().parent
LOG_DIR = Path(os.getenv("LOG_DIR", "logs"))
if not LOG_DIR.is_absolute():
    LOG_DIR = Path.cwd() / LOG_DIR
LOG_DIR.mkdir(parents=True, exist_ok=True)

MARKET_WS = "wss://fstream.binance.com/market/stream?streams=!ticker@arr/!markPrice@arr@1s"
DEPTH_WS_BASE = "wss://fstream.binance.com/public/ws"
REST_BASE = "https://fapi.binance.com"
DEPTH_SYMBOLS = [s.strip().upper() for s in os.getenv("DEPTH_SYMBOLS", "BTCUSDT,ETHUSDT,BNBUSDT").split(",") if s.strip()]
LATENCY_WINDOW = max(100, int(os.getenv("LATENCY_WINDOW", "5000")))

state: dict[str, Any] = {
    "symbols": {},
    "stats": {
        "started_at": time.time(),
        "market_connected": False,
        "depth_connected": {},
        "market_reconnects": 0,
        "depth_reconnects": {},
        "sequence_gaps": {},
        "last_market_event": None,
        "last_depth_event": {},
        "market_messages": 0,
        "depth_messages": {},
        "csv_rows": 0,
        "last_error": None,
        "ping_rtt_ms": None,
        "latency": [],
    },
}
latencies: deque[float] = deque(maxlen=LATENCY_WINDOW)
clients: set[WebSocket] = set()
broadcast_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=20000)
csv_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=50000)
tasks: list[asyncio.Task] = []
http_session: aiohttp.ClientSession | None = None


def now_ms() -> int:
    return int(time.time() * 1000)


def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    vals = sorted(values)
    idx = (len(vals) - 1) * p
    lo, hi = int(idx), min(int(idx) + 1, len(vals) - 1)
    return round(vals[lo] + (vals[hi] - vals[lo]) * (idx - lo), 2)


def latency_summary() -> dict[str, float | None]:
    vals = list(latencies)
    return {
        "p50": percentile(vals, 0.50),
        "p95": percentile(vals, 0.95),
        "p99": percentile(vals, 0.99),
        "samples": len(vals),
    }


def enqueue_csv(row: dict[str, Any]) -> None:
    try:
        csv_queue.put_nowait(row)
    except asyncio.QueueFull:
        state["stats"]["last_error"] = "CSV queue full; some log rows were dropped"


def enqueue_broadcast(payload: dict[str, Any]) -> None:
    try:
        broadcast_queue.put_nowait(payload)
    except asyncio.QueueFull:
        # UI updates are best-effort; the market state and CSV pipeline continue.
        pass


def update_symbol(symbol: str, **fields: Any) -> dict[str, Any]:
    row = state["symbols"].setdefault(symbol, {"symbol": symbol})
    row.update(fields)
    return row


async def csv_writer() -> None:
    current_day = None
    handle = None
    writer = None
    fields = [
        "received_at_utc", "event_type", "symbol", "event_time_ms",
        "last_price", "price_change_pct", "quote_volume",
        "mark_price", "index_price", "funding_rate", "next_funding_time_ms",
        "event_lag_ms", "source_stream",
    ]
    try:
        while True:
            row = await csv_queue.get()
            day = datetime.now(timezone.utc).strftime("%Y%m%d")
            if day != current_day:
                if handle:
                    handle.close()
                path = LOG_DIR / f"market_{day}.csv"
                new_file = not path.exists()
                handle = path.open("a", newline="", encoding="utf-8")
                writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
                if new_file:
                    writer.writeheader()
                current_day = day
            writer.writerow(row)
            handle.flush()
            state["stats"]["csv_rows"] += 1
            csv_queue.task_done()
    finally:
        if handle:
            handle.close()


async def broadcaster() -> None:
    while True:
        payload = await broadcast_queue.get()
        dead = []
        message = json.dumps(payload, separators=(",", ":"))
        for client in tuple(clients):
            try:
                await client.send_text(message)
            except Exception:
                dead.append(client)
        for client in dead:
            clients.discard(client)
        broadcast_queue.task_done()


async def ping_monitor(ws) -> None:
    while True:
        await asyncio.sleep(25)
        started = time.perf_counter()
        pong_waiter = await ws.ping()
        await asyncio.wait_for(pong_waiter, timeout=10)
        state["stats"]["ping_rtt_ms"] = round((time.perf_counter() - started) * 1000, 2)


async def bootstrap_market_universe() -> None:
    """Seed the UI with the full active USDT-M perpetual universe before deltas arrive."""
    if http_session is None:
        return
    try:
        async with http_session.get(f"{REST_BASE}/fapi/v1/exchangeInfo") as response:
            response.raise_for_status()
            exchange_info = await response.json()
        eligible = {
            item["symbol"] for item in exchange_info.get("symbols", [])
            if item.get("status") == "TRADING"
            and item.get("contractType") == "PERPETUAL"
            and item.get("quoteAsset") == "USDT"
        }
        async with http_session.get(f"{REST_BASE}/fapi/v1/ticker/24hr") as response:
            response.raise_for_status()
            tickers = await response.json()
        async with http_session.get(f"{REST_BASE}/fapi/v1/premiumIndex") as response:
            response.raise_for_status()
            premiums = await response.json()
        for item in tickers:
            symbol = item.get("symbol")
            if symbol not in eligible:
                continue
            update_symbol(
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
            update_symbol(
                symbol,
                mark_price=item.get("markPrice"),
                index_price=item.get("indexPrice"),
                funding_rate=item.get("lastFundingRate"),
                next_funding_time_ms=item.get("nextFundingTime"),
            )
        enqueue_broadcast({"type": "snapshot", "symbols": list(state["symbols"].values()),
                           "stats": public_stats()})
    except Exception as exc:
        state["stats"]["last_error"] = f"REST bootstrap: {type(exc).__name__}: {exc}"


async def market_stream_worker() -> None:
    await bootstrap_market_universe()
    delay = 1
    while True:
        try:
            async with websockets.connect(
                MARKET_WS, ping_interval=None, close_timeout=5,
                max_size=8 * 1024 * 1024, max_queue=4096,
            ) as ws:
                state["stats"]["market_connected"] = True
                state["stats"]["last_error"] = None
                enqueue_broadcast({"type": "status", "stats": public_stats()})
                delay = 1
                ping_task = asyncio.create_task(ping_monitor(ws))
                try:
                    async for raw in ws:
                        received = now_ms()
                        packet = json.loads(raw)
                        data = packet.get("data", packet)
                        stream = packet.get("stream", "")
                        if isinstance(data, list):
                            if "ticker" in stream or (data and data[0].get("e") == "24hrTicker"):
                                changed = []
                                for item in data:
                                    # !ticker@arr contains changed symbols only.
                                    if item.get("st", 1) != 1:
                                        continue
                                    symbol = item.get("s")
                                    if not symbol or not symbol.endswith("USDT"):
                                        continue
                                    event_time = int(item.get("E", received))
                                    lag = received - event_time
                                    if 0 <= lag < 60000:
                                        latencies.append(float(lag))
                                    row = update_symbol(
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
                                        "symbol": symbol, "last_price": row.get("last_price"),
                                        "price_change_pct": row.get("price_change_pct"),
                                        "quote_volume": row.get("quote_volume"),
                                        "high_price": row.get("high_price"),
                                        "low_price": row.get("low_price"),
                                        "ticker_lag_ms": lag,
                                    })
                                    enqueue_csv({
                                        "received_at_utc": datetime.now(timezone.utc).isoformat(),
                                        "event_type": "ticker24h", "symbol": symbol,
                                        "event_time_ms": event_time, "last_price": item.get("c"),
                                        "price_change_pct": item.get("P"), "quote_volume": item.get("q"),
                                        "event_lag_ms": lag, "source_stream": "!ticker@arr",
                                    })
                                if changed:
                                    state["stats"]["market_messages"] += 1
                                    state["stats"]["last_market_event"] = received
                                    enqueue_broadcast({"type": "ticker_batch", "items": changed})
                            elif "markPrice" in stream or (data and data[0].get("e") == "markPriceUpdate"):
                                changed = []
                                for item in data:
                                    if item.get("st", 1) != 1:
                                        continue
                                    symbol = item.get("s")
                                    if not symbol or not symbol.endswith("USDT"):
                                        continue
                                    event_time = int(item.get("E", received))
                                    lag = received - event_time
                                    if 0 <= lag < 60000:
                                        latencies.append(float(lag))
                                    row = update_symbol(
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
                                        "symbol": symbol, "mark_price": row.get("mark_price"),
                                        "index_price": row.get("index_price"),
                                        "funding_rate": row.get("funding_rate"),
                                        "next_funding_time_ms": row.get("next_funding_time_ms"),
                                        "mark_lag_ms": lag,
                                    })
                                    enqueue_csv({
                                        "received_at_utc": datetime.now(timezone.utc).isoformat(),
                                        "event_type": "markPrice", "symbol": symbol,
                                        "event_time_ms": event_time, "mark_price": item.get("p"),
                                        "index_price": item.get("i"), "funding_rate": item.get("r"),
                                        "next_funding_time_ms": item.get("T"),
                                        "event_lag_ms": lag, "source_stream": "!markPrice@arr@1s",
                                    })
                                if changed:
                                    state["stats"]["last_market_event"] = received
                                    enqueue_broadcast({"type": "mark_batch", "items": changed})
                        elif isinstance(data, dict):
                            # Defensive support if Binance sends a single event.
                            if data.get("e") == "24hrTicker":
                                symbol = data.get("s")
                                if symbol and symbol.endswith("USDT") and data.get("st", 1) == 1:
                                    update_symbol(symbol, last_price=data.get("c"), price_change_pct=data.get("P"),
                                                  quote_volume=data.get("q"))
                        state["stats"]["latency"] = latency_summary()
                finally:
                    ping_task.cancel()
                    await asyncio.gather(ping_task, return_exceptions=True)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            state["stats"]["market_connected"] = False
            state["stats"]["market_reconnects"] += 1
            state["stats"]["last_error"] = f"Market stream: {type(exc).__name__}: {exc}"
            enqueue_broadcast({"type": "status", "stats": public_stats()})
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)
        finally:
            state["stats"]["market_connected"] = False


async def depth_stream_worker(symbol: str) -> None:
    symbol_l = symbol.lower()
    uri = f"{DEPTH_WS_BASE}/{symbol_l}@depth@100ms"
    delay = 1
    last_u: int | None = None
    while True:
        try:
            async with websockets.connect(uri, ping_interval=None, close_timeout=5, max_queue=2048) as ws:
                state["stats"]["depth_connected"][symbol] = True
                state["stats"]["depth_gaps"].setdefault(symbol, 0)
                delay = 1
                ping_task = asyncio.create_task(ping_monitor(ws))
                try:
                    async for raw in ws:
                        received = now_ms()
                        data = json.loads(raw)
                        if data.get("e") != "depthUpdate":
                            continue
                        first_id = int(data.get("U", 0))
                        final_id = int(data.get("u", 0))
                        previous_final = data.get("pu")
                        gap = False
                        if last_u is not None and previous_final is not None:
                            gap = int(previous_final) != last_u
                        elif last_u is not None:
                            gap = first_id > last_u + 1
                        if gap:
                            state["stats"]["depth_gaps"][symbol] = state["stats"]["depth_gaps"].get(symbol, 0) + 1
                            enqueue_broadcast({"type": "depth_gap", "symbol": symbol,
                                               "count": state["stats"]["depth_gaps"][symbol],
                                               "expected_previous": last_u, "received_previous": previous_final})
                        last_u = final_id
                        event_time = int(data.get("E", received))
                        lag = received - event_time
                        state["stats"]["depth_messages"][symbol] = state["stats"]["depth_messages"].get(symbol, 0) + 1
                        state["stats"]["last_depth_event"][symbol] = received
                        enqueue_csv({
                            "received_at_utc": datetime.now(timezone.utc).isoformat(),
                            "event_type": "depthUpdate", "symbol": symbol,
                            "event_time_ms": event_time, "event_lag_ms": lag,
                            "source_stream": f"{symbol_l}@depth@100ms",
                        })
                        enqueue_broadcast({"type": "depth_status", "symbol": symbol,
                                           "lag_ms": lag, "messages": state["stats"]["depth_messages"][symbol],
                                           "sequence_gaps": state["stats"]["depth_gaps"].get(symbol, 0)})
                finally:
                    ping_task.cancel()
                    await asyncio.gather(ping_task, return_exceptions=True)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            state["stats"]["depth_connected"][symbol] = False
            state["stats"]["depth_reconnects"][symbol] = state["stats"]["depth_reconnects"].get(symbol, 0) + 1
            state["stats"]["last_error"] = f"{symbol} depth: {type(exc).__name__}: {exc}"
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)
        finally:
            state["stats"]["depth_connected"][symbol] = False


def public_stats() -> dict[str, Any]:
    started = state["stats"]["started_at"]
    stats = dict(state["stats"])
    stats["uptime_seconds"] = max(0, int(time.time() - started))
    stats["latency"] = latency_summary()
    stats["symbols_count"] = len(state["symbols"])
    stats["depth_symbols"] = DEPTH_SYMBOLS
    stats["depth_connected"] = dict(state["stats"]["depth_connected"])
    stats["depth_reconnects"] = dict(state["stats"]["depth_reconnects"])
    stats["depth_gaps"] = dict(state["stats"].get("depth_gaps", {}))
    return stats


async def snapshot() -> dict[str, Any]:
    symbols = list(state["symbols"].values())
    symbols.sort(key=lambda x: x.get("symbol", ""))
    return {"type": "snapshot", "symbols": symbols, "stats": public_stats()}


@asynccontextmanager
async def lifespan(app: FastAPI):
    global http_session
    timeout = aiohttp.ClientTimeout(total=10)
    http_session = aiohttp.ClientSession(timeout=timeout)
    tasks.append(asyncio.create_task(csv_writer()))
    tasks.append(asyncio.create_task(broadcaster()))
    tasks.append(asyncio.create_task(market_stream_worker()))
    for symbol in DEPTH_SYMBOLS:
        tasks.append(asyncio.create_task(depth_stream_worker(symbol)))
    yield
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    if http_session:
        await http_session.close()


app = FastAPI(title="Binance Futures Live Monitor", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")


@app.get("/", response_class=HTMLResponse)
async def index():
    return FileResponse(ROOT / "static" / "index.html")


@app.get("/api/health")
async def health():
    return JSONResponse({
        "ok": True, "market_connected": state["stats"]["market_connected"],
        "symbols_count": len(state["symbols"]), "stats": public_stats(),
    })


@app.get("/api/snapshot")
async def api_snapshot():
    return await snapshot()


@app.get("/download/latest")
async def download_latest():
    files = sorted(LOG_DIR.glob("market_*.csv"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not files:
        return JSONResponse({"error": "Chưa có CSV log. Hãy để monitor chạy một lúc."}, status_code=404)
    return FileResponse(files[0], filename=files[0].name, media_type="text/csv")


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()
    clients.add(websocket)
    try:
        await websocket.send_text(json.dumps(await snapshot(), separators=(",", ":")))
        while True:
            # Keep socket alive; browser may send pings/commands in future.
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        clients.discard(websocket)
