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

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000

DEFAULT_ENV_TEMPLATE = """# LocalCryptoAnalyst — cấu hình mặc định an toàn (Fail-Closed: Paper Mode)
EXECUTION_MODE=paper
LIVE_TRADING_ARMED=false
ALLOW_TESTNET_ENTRIES=false
WATCHLIST_SYMBOLS=BTCUSDT,ETHUSDT,BNBUSDT,XRPUSDT,SOLUSDT,LINKUSDT,ADAUSDT,AVAXUSDT,1000PEPEUSDT,TRXUSDT
MIN_RR=1.5
TRADING_STYLE=intraday
DETERMINISTIC_STRICT=true
MONITOR_INTERVAL_SECONDS=120
AI_PROVIDER=off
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
    args = parser.parse_args(argv)

    base_dir = app_base_dir()
    os.chdir(base_dir)
    ensure_runtime_files(base_dir)

    # Guarantee trusted CA bundle for HTTPS & WebSockets on fresh Windows machines.
    os.environ.setdefault("SSL_CERT_FILE", certifi.where())

    port = find_available_port(args.host, args.port)
    url = f"http://{args.host}:{port}/"

    print("=" * 60)
    print("  LocalCryptoAnalyst — Binance USD-M Futures Cockpit")
    print(f"  Data dir : {base_dir / 'data'}")
    print(f"  Web UI   : {url}")
    print("  Press Ctrl+C to stop.")
    print("=" * 60)

    if not args.no_browser:
        threading.Thread(target=_open_browser_when_ready, args=(url,), daemon=True).start()

    app = create_app()
    uvicorn.run(app, host=args.host, port=port, log_level="info")


if __name__ == "__main__":
    main()
