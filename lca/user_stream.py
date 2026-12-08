"""Resilient Binance USD-M private User Data Stream."""
from __future__ import annotations

import asyncio
import json
import logging
import ssl
from urllib.parse import quote

import certifi
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from .binance import DataError

log = logging.getLogger(__name__)


def user_stream_url(listen_key: str, *, mode: str) -> str:
    """Use Binance's current routed Mainnet endpoint and the dedicated UM Testnet host."""
    if not isinstance(listen_key, str) or not listen_key.strip():
        raise ValueError("listenKey không hợp lệ")
    key = quote(listen_key.strip(), safe="")
    if mode == "live":
        return f"wss://fstream.binance.com/private/ws/{key}"
    if mode == "testnet":
        return f"wss://stream.binancefuture.com/ws/{key}"
    raise ValueError("User Data Stream chỉ hỗ trợ testnet hoặc live")


def decode_user_event(raw: str | bytes) -> dict | None:
    """Decode direct events and combined-stream envelopes without trusting malformed payloads."""
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError, UnicodeDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    event = payload.get("data", payload)
    if not isinstance(event, dict) or not isinstance(event.get("e"), str):
        return None
    return event


class BinanceUserStream:
    """Manage a listenKey, keep it alive, reconnect and dispatch private account events."""

    def __init__(
        self,
        client,
        *,
        mode: str,
        on_event,
        on_reconnect=None,
        on_disconnect=None,
        keepalive_seconds: float = 30 * 60,
        connect_fn=None,
    ):
        if mode not in ("testnet", "live"):
            raise ValueError("mode phải là testnet hoặc live")
        self.client = client
        self.mode = mode
        self.on_event = on_event
        self.on_reconnect = on_reconnect
        self.on_disconnect = on_disconnect
        self.keepalive_seconds = max(5.0, float(keepalive_seconds))
        self.connect_fn = connect_fn or connect
        self.reconnects = 0

    async def _call_callback(self, callback, *args):
        if callback is None:
            return
        result = callback(*args)
        if asyncio.iscoroutine(result):
            await result

    async def _keepalive(self, listen_key: str, socket):
        while True:
            await asyncio.sleep(self.keepalive_seconds)
            try:
                await self.client.user_stream_request("PUT", listen_key)
            except asyncio.CancelledError:
                raise
            except Exception:
                # A lost keepalive must force a new listenKey rather than leave a dead stream.
                await socket.close()
                raise

    async def run(self) -> None:
        delay = 1.0
        while True:
            keepalive_task = None
            try:
                created = await self.client.user_stream_request("POST")
                listen_key = (created or {}).get("listenKey") if isinstance(created, dict) else None
                if not isinstance(listen_key, str) or not listen_key:
                    raise DataError("Binance không trả listenKey hợp lệ")
                url = user_stream_url(listen_key, mode=self.mode)
                async with self.connect_fn(
                    url,
                    open_timeout=10,
                    close_timeout=3,
                    ping_interval=20,
                    ping_timeout=20,
                    proxy=None,
                    ssl=ssl.create_default_context(cafile=certifi.where()),
                ) as socket:
                    delay = 1.0
                    keepalive_task = asyncio.create_task(self._keepalive(listen_key, socket))
                    await self._call_callback(self.on_reconnect)
                    while True:
                        raw = await socket.recv()
                        if keepalive_task.done():
                            await keepalive_task
                        event = decode_user_event(raw)
                        if event is None:
                            continue
                        await self._call_callback(self.on_event, event)
                        if event.get("e") == "listenKeyExpired":
                            raise DataError("Binance listenKeyExpired")
            except asyncio.CancelledError:
                raise
            except (OSError, TimeoutError, WebSocketException, DataError, ValueError) as exc:
                self.reconnects += 1
                await self._call_callback(self.on_disconnect)
                log.warning(
                    "Binance User Data Stream disconnected (%s); reconnecting in %.0fs",
                    type(exc).__name__, delay,
                )
            except Exception as exc:
                self.reconnects += 1
                await self._call_callback(self.on_disconnect)
                log.exception("Unexpected Binance User Data Stream error: %s", type(exc).__name__)
            finally:
                if keepalive_task is not None:
                    keepalive_task.cancel()
                    await asyncio.gather(keepalive_task, return_exceptions=True)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30.0)
