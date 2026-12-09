"""System preflight checker and one-click installer for LocalCryptoAnalyst.

Inspects real local prerequisites (runtime files, cloudflared binary, desktop webview,
Binance Demo network & credentials, and optional AI provider readiness) and installs
selected missing components without any mocked results.
"""
from __future__ import annotations

import asyncio
from collections import OrderedDict
import importlib.util
import logging
import os
from pathlib import Path
import platform
import shutil
import stat
import subprocess
import sys
import time
from uuid import uuid4

import httpx

from .binance import Binance, DataError, TESTNET_URL
from .cockpit_desktop import fetch_desktop_chatgpt_status
from .config import Settings, mask_api_key
from .remote_tunnel import find_cloudflared

log = logging.getLogger("lca.preflight")

CLOUDFLARED_RELEASE_BASE = "https://github.com/cloudflare/cloudflared/releases/latest/download"

DEFAULT_ENV_TEMPLATE = """# LocalCryptoAnalyst — cấu hình mặc định Binance Demo (Futures Testnet)
EXECUTION_MODE=testnet
LIVE_TRADING_ARMED=false
ALLOW_TESTNET_ENTRIES=true
WATCHLIST_SYMBOLS=BTCUSDT,ETHUSDT,BNBUSDT,XRPUSDT,SOLUSDT,LINKUSDT,ADAUSDT,AVAXUSDT,1000PEPEUSDT,TRXUSDT
MIN_RR=1.5
TRADING_STYLE=intraday
DETERMINISTIC_STRICT=true
MONITOR_INTERVAL_SECONDS=600
AI_PROVIDER=off
REMOTE_VIEW_ENABLED=true
REMOTE_PORT=8080
REMOTE_ACCESS_TOKEN=
CLOUDFLARE_TUNNEL_TOKEN=
CLOUDFLARE_PUBLIC_URL=
"""


def _app_base_dir(env_path: Path | None = None) -> Path:
    if env_path is not None:
        return Path(env_path).resolve().parent
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path.cwd()


def _cloudflared_download_spec(base_dir: Path) -> tuple[str, Path] | None:
    """Return (download_url, destination_path) for the current OS/arch, or None if unsupported."""
    system = platform.system().lower()
    machine = platform.machine().lower()
    if system == "windows":
        asset = "cloudflared-windows-amd64.exe" if ("64" in machine or machine in ("amd64", "x86_64")) else "cloudflared-windows-386.exe"
        return f"{CLOUDFLARED_RELEASE_BASE}/{asset}", base_dir / "cloudflared.exe"
    if system == "linux":
        if machine in ("aarch64", "arm64"):
            asset = "cloudflared-linux-arm64"
        else:
            asset = "cloudflared-linux-amd64"
        return f"{CLOUDFLARED_RELEASE_BASE}/{asset}", base_dir / "bin" / "cloudflared"
    if system == "darwin":
        if machine in ("arm64", "aarch64"):
            asset = "cloudflared-darwin-arm64.tgz"
        else:
            asset = "cloudflared-darwin-amd64.tgz"
        return f"{CLOUDFLARED_RELEASE_BASE}/{asset}", base_dir / "bin" / "cloudflared"
    return None


async def run_preflight_checks(
    *,
    http: httpx.AsyncClient,
    settings: Settings,
    llm=None,
    env_path: Path | None = None,
) -> dict:
    """Run real local environment checks and return structured status items."""
    base_dir = _app_base_dir(env_path)
    target_env = Path(env_path) if env_path is not None else (base_dir / ".env")
    data_dir = settings.db.parent if settings.db.is_absolute() else (base_dir / settings.db.parent)
    frozen = bool(getattr(sys, "frozen", False))

    items: list[dict] = []

    # 1. Runtime files (.env & data/)
    env_ok = target_env.exists()
    data_ok = data_dir.exists()
    runtime_ok = env_ok and data_ok
    missing_parts = [p for p, ok in ((".env", env_ok), ("data/", data_ok)) if not ok]
    items.append({
        "id": "runtime_env",
        "name": "Cấu hình hệ thống (.env & thư mục data/)",
        "category": "system",
        "required": True,
        "status": "ok" if runtime_ok else "missing",
        "installable": not runtime_ok,
        "default_selected": not runtime_ok,
        "detail": (
            f"Đã sẵn sàng tại {base_dir}"
            if runtime_ok
            else f"Chưa có {', '.join(missing_parts)} — sẽ tự khởi tạo mặc định Binance Demo."
        ),
        "action_label": "Khởi tạo cấu hình mặc định" if not runtime_ok else None,
        "action_route": None,
    })

    # 2. Cloudflare Tunnel (cloudflared)
    cf_bin = find_cloudflared(settings.cloudflared_path, base_dir)
    cf_ok = bool(cf_bin)
    items.append({
        "id": "cloudflared",
        "name": "Cloudflare Tunnel (cloudflared · Xem từ xa)",
        "category": "remote",
        "required": False,
        "status": "ok" if cf_ok else "missing",
        "installable": not cf_ok,
        "default_selected": (not cf_ok) and bool(settings.remote_view_enabled),
        "detail": (
            f"Đã cài đặt: {cf_bin}"
            if cf_ok
            else "Chưa tìm thấy cloudflared trên máy — cần để tự tạo link xem từ xa qua Cloudflare."
        ),
        "action_label": "Tải & cài cloudflared tự động" if not cf_ok else None,
        "action_route": None,
    })

    # 3. Desktop WebView (pywebview) for integrated ChatGPT 2-tab mode
    if not frozen:
        has_webview = importlib.util.find_spec("webview") is not None
        need_webview = settings.ai_provider == "chatgpt_web"
        items.append({
            "id": "desktop_webview",
            "name": "Desktop App 2 Tab (pywebview · Tab ChatGPT)",
            "category": "desktop",
            "required": need_webview,
            "status": "ok" if has_webview else "missing",
            "installable": not has_webview,
            "default_selected": (not has_webview) and need_webview,
            "detail": (
                "Đã cài đặt pywebview — sẵn sàng chạy ứng dụng Desktop 2 tab (Cockpit + ChatGPT)."
                if has_webview
                else "Chưa cài thư viện pywebview — cần nếu muốn dùng Tab ChatGPT tích hợp."
            ),
            "action_label": "Cài đặt pywebview (pip)" if not has_webview else None,
            "action_route": None,
        })

    # 4. Binance Demo network connectivity
    net_probe = Binance(http, min_interval=0, base_url=TESTNET_URL)
    try:
        server_ms = await net_probe.clock()
        offset_ms = server_ms - (time.time_ns() // 1_000_000)
        items.append({
            "id": "binance_network",
            "name": "Kết nối máy chủ Binance Demo (demo-fapi.binance.com)",
            "category": "network",
            "required": True,
            "status": "ok",
            "installable": False,
            "default_selected": False,
            "detail": f"Kết nối ổn định · Lệch đồng hồ: {offset_ms} ms.",
            "action_label": None,
            "action_route": None,
        })
    except DataError as exc:
        items.append({
            "id": "binance_network",
            "name": "Kết nối máy chủ Binance Demo (demo-fapi.binance.com)",
            "category": "network",
            "required": True,
            "status": "error",
            "installable": False,
            "default_selected": False,
            "detail": f"Không kết nối được tới Binance Demo: {exc}",
            "action_label": None,
            "action_route": None,
        })

    # 5. Binance Demo API Credentials & Wallet Verification
    key, secret = settings.active_binance_credentials()
    if not (key and secret):
        items.append({
            "id": "binance_demo_credentials",
            "name": "Tài khoản Binance Demo (API Key & Ví Futures)",
            "category": "account",
            "required": True,
            "status": "needs_action",
            "installable": False,
            "default_selected": False,
            "detail": "Chưa có Binance Demo API Key/Secret — cần nhập trong mục Cài đặt để lấy ví và giao dịch.",
            "action_label": "Mở Cài đặt Binance Demo",
            "action_route": "#settings",
        })
    else:
        auth_probe = Binance(http, min_interval=0, base_url=TESTNET_URL, api_key=key, api_secret=secret)
        try:
            balances = await auth_probe.signed("GET", "/fapi/v2/balance")
            dual = await auth_probe.signed("GET", "/fapi/v1/positionSide/dual")
            usdt = next((b for b in (balances if isinstance(balances, list) else []) if isinstance(b, dict) and b.get("asset") == "USDT"), None)
            wallet_val = float(usdt["balance"]) if usdt and usdt.get("balance") is not None else None
            is_hedge = isinstance(dual, dict) and (
                dual.get("dualSidePosition") is True or str(dual.get("dualSidePosition")).strip().lower() == "true"
            )
            if is_hedge:
                items.append({
                    "id": "binance_demo_credentials",
                    "name": "Tài khoản Binance Demo (API Key & Ví Futures)",
                    "category": "account",
                    "required": True,
                    "status": "needs_action",
                    "installable": False,
                    "default_selected": False,
                    "detail": (
                        f"API Key {mask_api_key(key)} hợp lệ"
                        + (f" (Ví {wallet_val:,.2f} USDT)" if wallet_val is not None else "")
                        + " nhưng đang bật Hedge Mode — cần chuyển sang One-way Mode trên Binance Demo."
                    ),
                    "action_label": "Kiểm tra trong Cài đặt",
                    "action_route": "#settings",
                })
            else:
                items.append({
                    "id": "binance_demo_credentials",
                    "name": "Tài khoản Binance Demo (API Key & Ví Futures)",
                    "category": "account",
                    "required": True,
                    "status": "ok",
                    "installable": False,
                    "default_selected": False,
                    "detail": (
                        f"Đã xác thực ({mask_api_key(key)}) · One-way Mode"
                        + (f" · Ví: {wallet_val:,.2f} USDT" if wallet_val is not None else "")
                        + f" · Mở lệnh mới: {'BẬT' if settings.allow_testnet_entries else 'TẮT'}."
                    ),
                    "action_label": None,
                    "action_route": None,
                })
        except DataError as exc:
            err_msg = str(exc)
            if secret and secret in err_msg:
                err_msg = err_msg.replace(secret, "***")
            items.append({
                "id": "binance_demo_credentials",
                "name": "Tài khoản Binance Demo (API Key & Ví Futures)",
                "category": "account",
                "required": True,
                "status": "error",
                "installable": False,
                "default_selected": False,
                "detail": f"API Key {mask_api_key(key)} lỗi xác thực: {err_msg}",
                "action_label": "Cập nhật API Key",
                "action_route": "#settings",
            })

    # 6. Optional AI provider check (ChatGPT Web / Ollama)
    if settings.ai_provider == "chatgpt_web":
        desk = await fetch_desktop_chatgpt_status(settings.db)
        logged_in = bool(desk and desk.get("logged_in"))
        items.append({
            "id": "chatgpt_login",
            "name": "Đăng nhập tài khoản ChatGPT (Tab 2 Desktop)",
            "category": "ai",
            "required": False,
            "status": "ok" if logged_in else "needs_action",
            "installable": False,
            "default_selected": False,
            "detail": (
                "Tab ChatGPT đã đăng nhập sẵn sàng."
                if logged_in
                else (
                    "Tab ChatGPT đang mở nhưng chưa đăng nhập — hãy đăng nhập 1 lần ở Tab ChatGPT."
                    if desk
                    else "Đang bật AI ChatGPT Web — hãy mở ứng dụng bằng Desktop App 2 tab và đăng nhập ChatGPT."
                )
            ),
            "action_label": "Mở mục Trợ lý AI" if not logged_in else None,
            "action_route": "#agent" if not logged_in else None,
        })
    elif settings.ai_provider == "ollama" and llm is not None:
        ai_h = await llm.health(settings)
        ok_ai = ai_h.get("status") == "ok"
        items.append({
            "id": "ollama_local",
            "name": f"Ollama Local ({settings.ollama_model})",
            "category": "ai",
            "required": False,
            "status": "ok" if ok_ai else "needs_action",
            "installable": False,
            "default_selected": False,
            "detail": ai_h.get("detail") or ("Ollama sẵn sàng." if ok_ai else "Chưa kết nối được Ollama Local."),
            "action_label": "Xem Cài đặt AI" if not ok_ai else None,
            "action_route": "#settings" if not ok_ai else None,
        })

    installable_ids = [item["id"] for item in items if item["installable"]]
    missing_required = [item["id"] for item in items if item["required"] and item["status"] != "ok"]
    all_ready = all(item["status"] == "ok" for item in items)

    return {
        "checked_at": time.time_ns() // 1_000_000,
        "platform": platform.system(),
        "arch": platform.machine(),
        "frozen": frozen,
        "all_ready": all_ready,
        "required_ready": len(missing_required) == 0,
        "installable_count": len(installable_ids),
        "installable_ids": installable_ids,
        "missing_required_ids": missing_required,
        "items": items,
    }


async def _install_runtime_env(base_dir: Path, env_path: Path | None, db_path: Path) -> str:
    data_dir = db_path.parent if db_path.is_absolute() else (base_dir / db_path.parent)
    data_dir.mkdir(parents=True, exist_ok=True)
    target_env = Path(env_path) if env_path is not None else (base_dir / ".env")
    created = []
    if not target_env.exists():
        target_env.write_text(DEFAULT_ENV_TEMPLATE, encoding="utf-8")
        created.append(".env")
    created.append(str(data_dir.name) + "/")
    return f"Đã khởi tạo {', '.join(created)} tại {base_dir}."


async def _install_cloudflared(http: httpx.AsyncClient, base_dir: Path) -> str:
    existing = find_cloudflared("", base_dir)
    if existing:
        return f"Đã có sẵn cloudflared tại {existing}."

    # On macOS, prefer Homebrew if present, otherwise download official tarball from Cloudflare GitHub releases.
    if platform.system().lower() == "darwin" and shutil.which("brew"):
        proc = await asyncio.create_subprocess_exec(
            "brew", "install", "cloudflared",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        out, _ = await proc.communicate()
        if proc.returncode == 0:
            found = find_cloudflared("", base_dir)
            return f"Đã cài cloudflared qua Homebrew ({found or 'cloudflared'})."
        # Fall through to direct official release download if brew failed.
        log.warning("brew install cloudflared failed (%s), falling back to official release", proc.returncode)

    spec = _cloudflared_download_spec(base_dir)
    if spec is None:
        raise RuntimeError(f"Hệ điều hành {platform.system()}/{platform.machine()} chưa hỗ trợ cài cloudflared tự động.")
    url, dest = spec
    dest.parent.mkdir(parents=True, exist_ok=True)

    async with httpx.AsyncClient(timeout=120, follow_redirects=True) as dl_client:
        resp = await dl_client.get(url)
        if not resp.is_success:
            raise RuntimeError(f"Tải cloudflared thất bại: HTTP {resp.status_code} ({url})")
        data = resp.content

    if url.endswith(".tgz"):
        import io
        import tarfile

        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
            member = next((m for m in tf.getmembers() if m.isfile() and Path(m.name).name == "cloudflared"), None)
            if member is None:
                raise RuntimeError("Gói tải về từ Cloudflare không chứa file thực thi cloudflared.")
            extracted = tf.extractfile(member)
            assert extracted is not None
            tmp_dest = dest.with_suffix(".tmp")
            tmp_dest.write_bytes(extracted.read())
            tmp_dest.replace(dest)
    else:
        tmp_dest = dest.with_suffix(".tmp")
        tmp_dest.write_bytes(data)
        tmp_dest.replace(dest)

    if os.name != "nt":
        dest.chmod(dest.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return f"Đã tải và cài cloudflared thành công tại {dest}."


async def _install_desktop_webview() -> str:
    if getattr(sys, "frozen", False):
        raise RuntimeError("Bản .exe độc lập không hỗ trợ pip install trực tiếp.")
    if importlib.util.find_spec("webview") is not None:
        return "Thư viện pywebview đã được cài sẵn."
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "pip", "install", "pywebview",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    out, _ = await proc.communicate()
    if proc.returncode != 0:
        tail = (out.decode("utf-8", errors="replace").strip().splitlines() or ["pip install thất bại"])[-1]
        raise RuntimeError(f"Cài pywebview thất bại (code {proc.returncode}): {tail}")
    return "Đã cài đặt pywebview thành công."


ALLOWED_INSTALL_IDS = frozenset({"runtime_env", "cloudflared", "desktop_webview"})


class PreflightInstaller:
    """Runs selected one-click installations sequentially in a tracked background job."""

    def __init__(self) -> None:
        self._jobs: OrderedDict[str, dict] = OrderedDict()
        self._lock = asyncio.Lock()

    def get_job(self, job_id: str) -> dict | None:
        return self._jobs.get(job_id)

    async def start_install(
        self,
        item_ids: list[str],
        *,
        http: httpx.AsyncClient,
        settings: Settings,
        llm=None,
        env_path: Path | None = None,
        on_after_install=None,
    ) -> dict:
        clean_ids = []
        for raw in item_ids:
            key = str(raw).strip()
            if key not in ALLOWED_INSTALL_IDS:
                raise ValueError(f"Hạng mục không hỗ trợ cài tự động: {key}")
            if key not in clean_ids:
                clean_ids.append(key)
        if not clean_ids:
            raise ValueError("Chưa chọn hạng mục nào để cài đặt")
        if self._lock.locked():
            raise RuntimeError("Đang có một tiến trình cài đặt chạy; vui lòng chờ hoàn tất")

        job_id = uuid4().hex
        job = {
            "id": job_id,
            "status": "running",
            "started_at": time.time_ns() // 1_000_000,
            "finished_at": None,
            "items": [{"id": i, "status": "pending", "message": "Chờ cài đặt…"} for i in clean_ids],
            "logs": [],
            "recheck": None,
            "error": None,
        }
        self._jobs[job_id] = job
        while len(self._jobs) > 20:
            self._jobs.popitem(last=False)

        base_dir = _app_base_dir(env_path)

        async def _runner():
            async with self._lock:
                any_failed = False
                for entry in job["items"]:
                    item_id = entry["id"]
                    entry["status"] = "running"
                    entry["message"] = "Đang cài đặt…"
                    job["logs"].append(f"Bắt đầu cài đặt: {item_id}")
                    try:
                        if item_id == "runtime_env":
                            msg = await _install_runtime_env(base_dir, env_path, settings.db)
                        elif item_id == "cloudflared":
                            msg = await _install_cloudflared(http, base_dir)
                        elif item_id == "desktop_webview":
                            msg = await _install_desktop_webview()
                        else:
                            raise RuntimeError(f"Không hỗ trợ cài {item_id}")
                        entry["status"] = "done"
                        entry["message"] = msg
                        job["logs"].append(f"✓ {item_id}: {msg}")
                    except Exception as exc:
                        any_failed = True
                        entry["status"] = "failed"
                        entry["message"] = str(exc)
                        job["logs"].append(f"✕ {item_id}: {exc}")

                if on_after_install is not None:
                    try:
                        res = on_after_install(clean_ids)
                        if asyncio.iscoroutine(res):
                            await res
                    except Exception as exc:
                        job["logs"].append(f"! Lưu ý sau cài đặt: {exc}")

                try:
                    job["recheck"] = await run_preflight_checks(
                        http=http,
                        settings=settings,
                        llm=llm,
                        env_path=env_path,
                    )
                except Exception as exc:
                    job["logs"].append(f"! Không thể kiểm tra lại tự động: {exc}")

                job["status"] = "failed" if any_failed else "completed"
                job["finished_at"] = time.time_ns() // 1_000_000

        asyncio.create_task(_runner())
        return job
