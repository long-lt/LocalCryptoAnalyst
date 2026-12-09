"""Read-only Remote Viewer port and Cloudflare Tunnel (cloudflared) manager.

Runs a second local HTTP/WS listener sharing the primary FastAPI app's live state
(zero duplicate workers or SQLite locks) while enforcing strict read-only access
and optional password authentication, then exposes it via `cloudflared`.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import html
import json
import logging
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import uvicorn
from websockets.asyncio.client import connect as ws_connect

log = logging.getLogger("lca.remote")

TRYCLOUDFLARE_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.IGNORECASE)
REMOTE_COOKIE_NAME = "lca_remote_auth"
BLOCKED_REMOTE_PATHS = frozenset({
    "/api/trader/backup",
})
ALLOWED_REMOTE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
ALLOWED_REMOTE_WS_PATHS = frozenset({"/api/trader/ws"})


def _auth_cookie_value(access_token: str) -> str:
    return hmac.new(
        access_token.encode("utf-8"),
        b"lca-remote-viewer-session-v1",
        hashlib.sha256,
    ).hexdigest()


def _parse_cookies(raw_cookie: str) -> dict[str, str]:
    cookies: dict[str, str] = {}
    for part in (raw_cookie or "").split(";"):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        cookies[k.strip()] = v.strip()
    return cookies


def _get_header(headers: list[tuple[bytes, bytes]], name: bytes) -> str:
    target = name.lower()
    for k, v in headers:
        if k.lower() == target:
            return v.decode("latin-1", errors="ignore")
    return ""


def _normalize_netloc(netloc: str) -> str:
    raw = (netloc or "").strip().lower()
    if raw.endswith(":443"):
        return raw[:-4]
    if raw.endswith(":80"):
        return raw[:-3]
    return raw


def _is_https_request(scope: dict) -> bool:
    headers = scope.get("headers") or []
    proto = _get_header(headers, b"x-forwarded-proto").split(",", 1)[0].strip().lower()
    if proto in ("https", "wss"):
        return True
    cf_visitor = _get_header(headers, b"cf-visitor")
    if '"https"' in cf_visitor.lower():
        return True
    return str(scope.get("scheme") or "").lower() in ("https", "wss")


def _login_html(error: str = "") -> bytes:
    err_html = f'<p class="err">{html.escape(error)}</p>' if error else ""
    body = f"""<!doctype html>
<html lang="vi">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>LocalCryptoAnalyst · Xem từ xa</title>
  <style>
    body {{ margin:0; min-height:100vh; display:grid; place-items:center; background:#0d1117; color:#e6edf3; font:14px/1.5 -apple-system,BlinkMacSystemFont,Segoe UI,sans-serif; }}
    .card {{ width:min(380px,90vw); background:#161b22; border:1px solid #30363d; border-radius:12px; padding:24px; box-sizing:border-box; }}
    h1 {{ margin:0 0 6px; font-size:18px; }}
    p {{ margin:0 0 16px; color:#8b949e; font-size:13px; }}
    .err {{ color:#ff7b72; margin-bottom:12px; }}
    input {{ width:100%; box-sizing:border-box; padding:10px 12px; border-radius:8px; border:1px solid #30363d; background:#0d1117; color:#e6edf3; font-size:14px; margin-bottom:12px; }}
    button {{ width:100%; padding:10px 14px; border:0; border-radius:8px; background:#2f81f7; color:#fff; font-weight:600; font-size:14px; cursor:pointer; }}
    button:hover {{ background:#1f6feb; }}
  </style>
</head>
<body>
  <form class="card" method="post" action="/remote-auth">
    <h1>LocalCryptoAnalyst · Remote View</h1>
    <p>Chế độ chỉ xem từ xa (Read-Only). Nhập mã truy cập (<code>REMOTE_ACCESS_TOKEN</code>) để tiếp tục.</p>
    {err_html}
    <input type="password" name="token" placeholder="Nhập mã truy cập" autofocus required>
    <button type="submit">Mở Dashboard</button>
  </form>
</body>
</html>"""
    return body.encode("utf-8")


async def _send_json(send, status: int, payload: dict, extra_headers: list[tuple[bytes, bytes]] | None = None) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = [
        (b"content-type", b"application/json; charset=utf-8"),
        (b"content-length", str(len(body)).encode("ascii")),
        (b"cache-control", b"no-store"),
        (b"x-content-type-options", b"nosniff"),
    ]
    if extra_headers:
        headers.extend(extra_headers)
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


async def _send_html(send, status: int, body: bytes, extra_headers: list[tuple[bytes, bytes]] | None = None) -> None:
    headers = [
        (b"content-type", b"text/html; charset=utf-8"),
        (b"content-length", str(len(body)).encode("ascii")),
        (b"cache-control", b"no-store"),
        (b"x-content-type-options", b"nosniff"),
    ]
    if extra_headers:
        headers.extend(extra_headers)
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


async def _read_body(receive, max_bytes: int = 8192) -> bytes:
    buf = bytearray()
    while True:
        msg = await receive()
        chunk = msg.get("body") or b""
        if len(buf) + len(chunk) > max_bytes:
            return bytes(buf[:max_bytes])
        buf.extend(chunk)
        if not msg.get("more_body", False):
            break
    return bytes(buf)


def create_remote_app(
    primary_app,
    *,
    access_token: str = "",
    upstream_url: str | None = None,
    internal_marker: str = "",
):
    """Wrap `primary_app` (or proxy to `upstream_url`) in a strict read-only ASGI app for remote viewing."""
    clean_token = (access_token or "").strip()
    expected_cookie = _auth_cookie_value(clean_token) if clean_token else ""
    clean_upstream = (upstream_url or "").strip().rstrip("/")
    marker = (internal_marker or "").strip()

    async def _proxy_http(scope: dict, send) -> None:
        path = scope.get("path") or "/"
        qs = (scope.get("query_string") or b"").decode("latin-1", errors="ignore")
        target = f"{path}?{qs}" if qs else path
        headers = {"host": urlsplit(clean_upstream).netloc}
        if marker:
            headers["x-lca-remote-marker"] = marker
        method = str(scope.get("method") or "GET").upper()
        try:
            async with httpx.AsyncClient(base_url=clean_upstream, trust_env=False, timeout=15) as client:
                resp = await client.request(method, target, headers=headers)
        except httpx.HTTPError as exc:
            await _send_json(send, 502, {"detail": f"Cổng chính chưa phản hồi: {exc}"})
            return
        hop_by_hop = {b"connection", b"keep-alive", b"transfer-encoding", b"upgrade", b"content-encoding"}
        out_headers = [
            (k.lower().encode("latin-1"), v.encode("latin-1"))
            for k, v in resp.headers.items()
            if k.lower().encode("latin-1") not in hop_by_hop
        ]
        await send({"type": "http.response.start", "status": resp.status_code, "headers": out_headers})
        await send({"type": "http.response.body", "body": resp.content})

    async def _proxy_ws(scope: dict, receive, send) -> None:
        parsed = urlsplit(clean_upstream)
        ws_scheme = "wss" if parsed.scheme == "https" else "ws"
        path = scope.get("path") or "/api/trader/ws"
        ws_url = f"{ws_scheme}://{parsed.netloc}{path}"
        origin = f"{parsed.scheme}://{parsed.netloc}"
        try:
            async with ws_connect(ws_url, origin=origin, open_timeout=8, close_timeout=2, proxy=None) as upstream:
                await send({"type": "websocket.accept"})

                async def _upstream_to_client():
                    async for msg in upstream:
                        if isinstance(msg, bytes):
                            await send({"type": "websocket.send", "bytes": msg})
                        else:
                            await send({"type": "websocket.send", "text": msg})

                async def _client_to_upstream():
                    while True:
                        event = await receive()
                        etype = event.get("type")
                        if etype == "websocket.disconnect":
                            break
                        if etype == "websocket.receive":
                            if event.get("text") is not None:
                                await upstream.send(event["text"])
                            elif event.get("bytes") is not None:
                                await upstream.send(event["bytes"])

                t1 = asyncio.create_task(_upstream_to_client())
                t2 = asyncio.create_task(_client_to_upstream())
                done, pending = await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, *done, return_exceptions=True)
        except Exception:
            try:
                await send({"type": "websocket.close", "code": 1011})
            except Exception:
                pass

    def _is_authenticated(scope: dict) -> bool:
        if not clean_token:
            return True
        headers = scope.get("headers") or []
        cookies = _parse_cookies(_get_header(headers, b"cookie"))
        cookie_val = cookies.get(REMOTE_COOKIE_NAME, "")
        if cookie_val and hmac.compare_digest(cookie_val, expected_cookie):
            return True
        auth = _get_header(headers, b"authorization").strip()
        if auth.lower().startswith("bearer "):
            presented = auth[7:].strip()
            if presented and hmac.compare_digest(presented, clean_token):
                return True
        return False

    def _forwarded_scope(scope: dict, *, is_ws: bool = False) -> dict:
        orig_headers = list(scope.get("headers") or [])
        new_headers: list[tuple[bytes, bytes]] = []
        for k, v in orig_headers:
            kl = k.lower()
            if kl == b"host":
                continue
            if is_ws and kl == b"origin":
                continue
            new_headers.append((k, v))
        new_headers.append((b"host", b"127.0.0.1"))
        if is_ws:
            ws_scheme = "https" if str(scope.get("scheme") or "") == "wss" else "http"
            new_headers.append((b"origin", f"{ws_scheme}://127.0.0.1".encode("ascii")))
        return {
            **scope,
            "headers": new_headers,
            "lca_remote_readonly": True,
        }

    async def remote_asgi(scope, receive, send):
        stype = scope.get("type")
        if stype == "lifespan":
            # Share primary_app's already-running lifespan; never double-start workers or SQLite locks.
            while True:
                message = await receive()
                if message["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                elif message["type"] == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return
            return

        path = scope.get("path") or "/"

        if stype == "websocket":
            if path not in ALLOWED_REMOTE_WS_PATHS:
                await send({"type": "websocket.close", "code": 1008})
                return
            if not _is_authenticated(scope):
                await send({"type": "websocket.close", "code": 1008})
                return
            headers = scope.get("headers") or []
            origin = _get_header(headers, b"origin").strip()
            host = _get_header(headers, b"host").strip()
            if origin and host:
                parsed = urlsplit(origin)
                if _normalize_netloc(parsed.netloc) != _normalize_netloc(host):
                    await send({"type": "websocket.close", "code": 1008})
                    return
            if clean_upstream:
                await _proxy_ws(scope, receive, send)
            else:
                await primary_app(_forwarded_scope(scope, is_ws=True), receive, send)
            return

        if stype != "http":
            return

        method = str(scope.get("method") or "GET").upper()

        # Optional login endpoint when REMOTE_ACCESS_TOKEN is configured.
        if path == "/remote-auth" and clean_token:
            if method == "GET":
                await _send_html(send, 200, _login_html())
                return
            if method == "POST":
                raw = await _read_body(receive)
                form = parse_qs(raw.decode("utf-8", errors="ignore"))
                token_in = (form.get("token") or [""])[0].strip()
                if token_in and hmac.compare_digest(token_in, clean_token):
                    secure_flag = "; Secure" if _is_https_request(scope) else ""
                    cookie = f"{REMOTE_COOKIE_NAME}={expected_cookie}; Path=/; HttpOnly; SameSite=Lax{secure_flag}"
                    await send({
                        "type": "http.response.start",
                        "status": 303,
                        "headers": [
                            (b"location", b"/"),
                            (b"set-cookie", cookie.encode("ascii")),
                            (b"cache-control", b"no-store"),
                        ],
                    })
                    await send({"type": "http.response.body", "body": b""})
                    return
                await _send_html(send, 401, _login_html("Mã truy cập không đúng."))
                return

        if path in BLOCKED_REMOTE_PATHS:
            await _send_json(send, 403, {"detail": "Đường dẫn này bị chặn trên cổng xem từ xa (Read-Only)."})
            return

        if method not in ALLOWED_REMOTE_METHODS:
            await _send_json(
                send,
                403,
                {"detail": "Cổng xem từ xa chỉ hỗ trợ chế độ xem (Read-Only). Mọi thao tác ghi hoặc đặt lệnh bị chặn."},
            )
            return

        if not _is_authenticated(scope):
            if path == "/" or not path.startswith("/api/"):
                await _send_html(send, 401, _login_html())
            else:
                await _send_json(send, 401, {"detail": "Yêu cầu xác thực REMOTE_ACCESS_TOKEN để xem từ xa."})
            return

        if clean_upstream:
            await _proxy_http(scope, send)
        else:
            await primary_app(_forwarded_scope(scope, is_ws=False), receive, send)

    return remote_asgi


def find_cloudflared(configured_path: str = "", base_dir: Path | None = None) -> str | None:
    """Locate the `cloudflared` executable next to the app or on PATH."""
    candidates: list[Path] = []
    if configured_path and configured_path.strip():
        candidates.append(Path(configured_path.strip()).expanduser())
    if base_dir is not None:
        names = ("cloudflared.exe", "cloudflared") if os.name == "nt" else ("cloudflared", "cloudflared.exe")
        for name in names:
            candidates.append(base_dir / name)
            candidates.append(base_dir / "bin" / name)
    for cand in candidates:
        if cand.is_file():
            return str(cand.resolve())
    return shutil.which("cloudflared")


def _find_free_port(host: str, preferred: int, *, exclude: set[int] | None = None, max_tries: int = 30) -> int:
    skip = exclude or set()
    for port in range(preferred, min(65535, preferred + max_tries)):
        if port in skip:
            continue
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((host, port))
                return port
            except OSError:
                continue
    return preferred


class RemoteViewerManager:
    """Manages the secondary read-only Uvicorn port and optional `cloudflared` tunnel."""

    def __init__(
        self,
        primary_app,
        *,
        enabled: bool = True,
        remote_port: int = 8080,
        primary_port: int = 8000,
        access_token: str = "",
        tunnel_token: str = "",
        public_url: str = "",
        cloudflared_path: str = "",
        base_dir: Path | None = None,
    ):
        self.primary_app = primary_app
        self.enabled = bool(enabled)
        self.preferred_port = int(remote_port)
        self.primary_port = int(primary_port)
        self.access_token = (access_token or "").strip()
        self.tunnel_token = (tunnel_token or "").strip()
        self.configured_public_url = (public_url or "").strip().rstrip("/")
        self.cloudflared_path = (cloudflared_path or "").strip()
        self.base_dir = base_dir
        self.internal_marker = secrets.token_hex(16)

        self._lock = threading.Lock()
        self._port: int | None = None
        self._server: uvicorn.Server | None = None
        self._server_thread: threading.Thread | None = None
        self._proc: subprocess.Popen | None = None
        self._reader_thread: threading.Thread | None = None
        self._public_url: str | None = self.configured_public_url or None
        self._status: str = "disabled" if not self.enabled else "starting"
        self._mode: str = "disabled" if not self.enabled else "local_only"
        self._detail: str = ""
        self._cloudflared_bin: str | None = None

    def snapshot(self) -> dict:
        with self._lock:
            local_url = f"http://127.0.0.1:{self._port}" if self._port else None
            return {
                "enabled": self.enabled,
                "status": self._status,
                "mode": self._mode,
                "readonly": True,
                "auth_required": bool(self.access_token),
                "local_port": self._port,
                "local_url": local_url,
                "public_url": self._public_url,
                "cloudflared_found": bool(self._cloudflared_bin),
                "detail": self._detail,
            }

    def start(self) -> dict:
        if not self.enabled:
            with self._lock:
                self._status = "disabled"
                self._detail = "Cổng xem từ xa đang tắt (REMOTE_VIEW_ENABLED=false)."
            return self.snapshot()

        port = _find_free_port("127.0.0.1", self.preferred_port, exclude={self.primary_port})
        upstream_url = f"http://127.0.0.1:{self.primary_port}" if self.primary_port > 0 else None
        remote_app = create_remote_app(
            self.primary_app,
            access_token=self.access_token,
            upstream_url=upstream_url,
            internal_marker=self.internal_marker,
        )
        config = uvicorn.Config(
            remote_app,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            access_log=False,
        )
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, name="lca-remote-http", daemon=True)
        thread.start()

        # Wait briefly for the secondary listener to bind.
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not server.started:
            if not thread.is_alive():
                break
            time.sleep(0.05)

        if not server.started:
            server.should_exit = True
            with self._lock:
                self._port = None
                self._server = None
                self._status = "error"
                self._mode = "disabled"
                self._detail = f"Không thể mở cổng xem từ xa tại 127.0.0.1:{port}."
            return self.snapshot()

        with self._lock:
            self._port = port
            self._server = server
            self._server_thread = thread
            self._status = "local_only"
            self._mode = "local_only"
            self._detail = f"Cổng Read-Only đang lắng nghe tại http://127.0.0.1:{port}."

        cf_bin = find_cloudflared(self.cloudflared_path, self.base_dir)
        with self._lock:
            self._cloudflared_bin = cf_bin

        if not cf_bin:
            with self._lock:
                self._status = "missing_cloudflared"
                self._detail = (
                    f"Cổng Read-Only đã mở tại http://127.0.0.1:{port}, nhưng chưa tìm thấy cloudflared. "
                    "Hãy cài cloudflared hoặc đặt cloudflared.exe cạnh file .exe để tự động tạo link Cloudflare."
                )
            return self.snapshot()

        env = os.environ.copy()
        if self.tunnel_token:
            cmd = [cf_bin, "tunnel", "--no-autoupdate", "run"]
            env["TUNNEL_TOKEN"] = self.tunnel_token
            mode = "named_tunnel"
        else:
            cmd = [cf_bin, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}"]
            mode = "quick_tunnel"

        popen_kwargs: dict = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "env": env,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        try:
            proc = subprocess.Popen(cmd, **popen_kwargs)
        except OSError as exc:
            with self._lock:
                self._status = "error"
                self._detail = f"Không khởi chạy được cloudflared: {exc}"
            return self.snapshot()

        with self._lock:
            self._proc = proc
            self._mode = mode
            self._status = "connecting" if mode == "quick_tunnel" else "ok"
            if mode == "named_tunnel":
                self._detail = (
                    f"Cloudflare Named Tunnel đang chạy → trỏ về http://127.0.0.1:{port}."
                    + (f" ({self.configured_public_url})" if self.configured_public_url else "")
                )
            else:
                self._detail = f"Đang khởi tạo Cloudflare Quick Tunnel tới http://127.0.0.1:{port}…"

        def _watch_output():
            assert proc.stdout is not None
            for line in proc.stdout:
                text = line.strip()
                if not text:
                    continue
                match = TRYCLOUDFLARE_RE.search(text)
                if match:
                    url = match.group(0)
                    with self._lock:
                        self._public_url = url
                        self._status = "ok"
                        self._detail = f"Cloudflare Tunnel sẵn sàng (Read-Only): {url}"
                    log.info("Cloudflare Remote View URL: %s", url)
                    print(f"  Remote View (Cloudflare Read-Only): {url}", flush=True)
                elif mode == "named_tunnel" and "Registered tunnel connection" in text:
                    with self._lock:
                        self._status = "ok"
                        self._detail = (
                            f"Cloudflare Named Tunnel đã kết nối ({self._public_url or 'custom domain'})."
                        )
            code = proc.poll()
            if code is not None:
                with self._lock:
                    if self._status != "stopped":
                        self._status = "disconnected"
                        self._detail = f"Cloudflare Tunnel đã dừng (exit code {code})."

        reader = threading.Thread(target=_watch_output, name="lca-cloudflared-log", daemon=True)
        reader.start()
        with self._lock:
            self._reader_thread = reader
        return self.snapshot()

    def stop(self) -> None:
        with self._lock:
            self._status = "stopped"
            proc = self._proc
            server = self._server
            self._proc = None
            self._server = None
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        if server is not None:
            server.should_exit = True
