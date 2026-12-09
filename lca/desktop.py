"""Standalone Windows / Desktop launcher for LocalCryptoAnalyst (.exe entrypoint).

When frozen with PyInstaller, sets the working directory next to the executable so
`.env` and `data/analyst.sqlite3` persist alongside `LocalCryptoAnalyst.exe`,
creates a safe fail-closed `.env` on first run, opens the local web cockpit in the
default browser, and serves the FastAPI app via Uvicorn.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import socket
import sys
import threading
import time
import webbrowser

import certifi
import uvicorn

from lca.api import create_app
from lca.config import Settings
from lca.remote_tunnel import RemoteViewerManager

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000

DEFAULT_ENV_TEMPLATE = """# LocalCryptoAnalyst — cấu hình mặc định Binance Demo (Futures Testnet)
EXECUTION_MODE=testnet
LIVE_TRADING_ARMED=false
ALLOW_TESTNET_ENTRIES=true
WATCHLIST_SYMBOLS=BTCUSDT,ETHUSDT,BNBUSDT,XRPUSDT,SOLUSDT,LINKUSDT,ADAUSDT,AVAXUSDT,1000PEPEUSDT,TRXUSDT
MIN_RR=1.5
TRADING_STYLE=intraday
DETERMINISTIC_STRICT=true
MONITOR_INTERVAL_SECONDS=120
AI_PROVIDER=off
REMOTE_VIEW_ENABLED=true
REMOTE_PORT=8080
REMOTE_ACCESS_TOKEN=
CLOUDFLARE_TUNNEL_TOKEN=
CLOUDFLARE_PUBLIC_URL=
"""


def app_base_dir() -> Path:
    """Directory where persistent `.env` and `data/` live."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path.cwd()


def ensure_runtime_files(base_dir: Path) -> Path:
    """Ensure `data/` directory and a safe default `.env` exist next to the app."""
    (base_dir / "data").mkdir(parents=True, exist_ok=True)
    env_path = base_dir / ".env"
    if not env_path.exists():
        env_path.write_text(DEFAULT_ENV_TEMPLATE, encoding="utf-8")
    return env_path


def find_available_port(host: str, preferred: int, max_tries: int = 20) -> int:
    """Return `preferred` if bindable, otherwise the first free port nearby."""
    for port in range(preferred, preferred + max_tries):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((host, port))
                return port
            except OSError:
                continue
    return preferred


def _open_browser_when_ready(url: str, delay: float = 1.2) -> None:
    time.sleep(delay)
    try:
        webbrowser.open(url)
    except Exception:
        pass


def acquire_instance_lock(base_dir: Path):
    """Ensure only one launcher instance runs per data directory (prevents duplicate manual entries)."""
    lock_path = base_dir / "data" / ".desktop.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(lock_path, "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            if lock_path.stat().st_size == 0:
                fh.write(b"0")
                fh.flush()
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fh
    except OSError:
        fh.close()
        return None


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="LocalCryptoAnalyst Standalone Launcher")
    parser.add_argument("--host", default=DEFAULT_HOST, help="Bind host (default: 127.0.0.1)")
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("LCA_PORT", str(DEFAULT_PORT))),
        help="Preferred TCP port (default: 8000)",
    )
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open the web browser")
    parser.add_argument("--no-remote", action="store_true", help="Disable the read-only remote viewer & Cloudflare Tunnel")
    parser.add_argument("--remote-port", type=int, default=None, help="Override local port for read-only remote viewer")
    args = parser.parse_args(argv)

    base_dir = app_base_dir()
    os.chdir(base_dir)
    ensure_runtime_files(base_dir)

    lock_handle = acquire_instance_lock(base_dir)
    url_file = base_dir / "data" / ".desktop.url"
    if lock_handle is None:
        existing_url = (
            url_file.read_text(encoding="utf-8").strip()
            if url_file.exists()
            else f"http://{args.host}:{args.port}/"
        )
        print(f"LocalCryptoAnalyst đã đang chạy tại {existing_url}")
        if not args.no_browser:
            try:
                webbrowser.open(existing_url)
            except Exception:
                pass
        return

    # Guarantee trusted CA bundle for HTTPS & WebSockets on fresh Windows machines.
    os.environ.setdefault("SSL_CERT_FILE", certifi.where())

    port = find_available_port(args.host, args.port)
    url = f"http://{args.host}:{port}/"
    try:
        url_file.write_text(url, encoding="utf-8")
    except OSError:
        pass

    cfg = Settings.load()
    remote_enabled = (not args.no_remote) and bool(cfg.remote_view_enabled)
    remote_port = int(args.remote_port if args.remote_port is not None else cfg.remote_port)

    app = create_app(cfg)
    remote_mgr = RemoteViewerManager(
        app,
        enabled=remote_enabled,
        remote_port=remote_port,
        primary_port=port,
        access_token=cfg.remote_access_token,
        tunnel_token=cfg.cloudflare_tunnel_token,
        public_url=cfg.cloudflare_public_url,
        cloudflared_path=cfg.cloudflared_path,
        base_dir=base_dir,
    )
    app.state.remote_manager = remote_mgr
    remote_info = remote_mgr.start()

    print("=" * 60)
    print("  LocalCryptoAnalyst — Binance USD-M Futures Cockpit")
    print(f"  Data dir : {base_dir / 'data'}")
    print(f"  Web UI   : {url}")
    if remote_info.get("enabled") and remote_info.get("local_url"):
        print(f"  Remote   : {remote_info['local_url']} (Read-Only · Cloudflare Tunnel)")
        if remote_info.get("public_url"):
            print(f"  CF URL   : {remote_info['public_url']}")
        elif not remote_info.get("cloudflared_found"):
            print("  CF Note  : Chưa tìm thấy cloudflared (đặt cloudflared.exe cạnh file .exe)")
    print("  Press Ctrl+C to stop.")
    print("=" * 60)

    if not args.no_browser:
        threading.Thread(target=_open_browser_when_ready, args=(url,), daemon=True).start()

    try:
        uvicorn.run(app, host=args.host, port=port, log_level="info")
    finally:
        remote_mgr.stop()
        try:
            lock_handle.close()
        except OSError:
            pass


if __name__ == "__main__":
    main()
