import asyncio
from collections import OrderedDict
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import datetime, timezone
import hmac
import inspect
import logging
from pathlib import Path
import sys
import time
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import __version__
from .agents import AgentCouncil, AgentError, LLMClient
from .archive import CandleArchive
from .backtest import Backtester, BacktestSpec
from .binance import Binance, DataError, INTERVALS, MAINNET_URL, TESTNET_URL, VENUE, analysis_symbol
from .chatgpt_auto import ChatGPTAutoRunner
from .chatgpt_web import (
    CHATGPT_WEB_MODEL_LABEL,
    CHATGPT_WEB_URL,
    ChatGPTWebBridge,
    build_qa_prompt,
)
from .cockpit_desktop import (
    clear_desktop_chatgpt_threads,
    ensure_desktop_chatgpt_project,
    extract_chatgpt_project_url,
    fetch_desktop_chatgpt_status,
)
from .config import LOCAL_HOSTS, Settings, mask_api_key, persist_env_updates
from .decision import eligible_deterministic_plans, plans
from .execution import BinanceFuturesBroker
from .live import LIVE_BASE_URL, LiveQuotes, TESTNET_LIVE_BASE_URL
from .market import Market, TIMEFRAMES
from .monitor import build_broker, run_automation
from .notifications import Telegram
from .pipeline import Pipeline
from .portfolio_risk import btc_baseline_return, compute_quant_metrics, evaluate_portfolio_risk
from .preflight import PreflightInstaller, run_preflight_checks
from .regime import detect_regime, filter_plans_by_regime
from .risk import evaluate_circuit_breaker
from .sleeves import SLEEVE_ORDER, active_sleeve_symbols, compute_sleeve_metrics, sleeve_for_symbol, validate_sleeves
from .store import Store
from .trader import Trader, TraderConfigRequest
from .user_stream import BinanceUserStream
from .trader_backup import MAX_BACKUP_BYTES, TraderBackup

WEB = (
    Path(sys._MEIPASS) / "lca" / "web"
    if hasattr(sys, "_MEIPASS")
    else Path(__file__).parent / "web"
)
log = logging.getLogger("lca")
PUBLIC = (
    "watchlist_symbols",
    "trading_style",
    "deterministic_strict",
    "futures_oi_mark_filter",
    "min_rr",
    "paper_slippage_bps",
    "monitor_interval_seconds",
    "auto_manage_open_positions",
    "telegram_notify_no_trade",
    "ai_provider",
    "ai_periodic_scope",
    "ai_fallback_to_deterministic",
    "ollama_url",
    "ollama_model",
    "ollama_think",
    "openai_base_url",
    "openai_model",
    "gemini_model",
    "ai_timeout",
    "ai_max_revisions",
)
CoreInterval = Literal["15m", "1h", "4h", "1d"]


class AnalysisRequest(BaseModel):
    symbol: str = Field(default="BTCUSDT", max_length=24)
    notify: bool = False

    @field_validator("symbol")
    @classmethod
    def allowed_symbol(cls, value: str) -> str:
        return analysis_symbol(value)


class ChatGPTAutoSignalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbol: str = Field(default="BTCUSDT", max_length=24)
    browser: str = Field(default="auto", max_length=32)
    notify: bool = False

    @field_validator("symbol")
    @classmethod
    def allowed_symbol(cls, value: str) -> str:
        return analysis_symbol(value)


class ChatGPTAutoQARequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbol: str = Field(default="BTCUSDT", max_length=24)
    question: str = Field(min_length=2, max_length=2000)
    include_market: bool = True
    include_trader: bool = True
    include_risk: bool = True
    browser: str = Field(default="auto", max_length=32)

    @field_validator("symbol")
    @classmethod
    def allowed_symbol(cls, value: str) -> str:
        return analysis_symbol(value)


class ChatGPTSignalApplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    bridge_id: str = Field(min_length=8, max_length=64)
    raw_response: str = Field(min_length=2, max_length=60000)
    notify: bool = False


class ChatGPTProjectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_url: str | None = Field(default=None, max_length=512)
    project_name: str | None = Field(default=None, max_length=120)


class ChatGPTAutoSignalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbol: str = Field(default="BTCUSDT", max_length=24)
    notify: bool = False

    @field_validator("symbol")
    @classmethod
    def allowed_symbol(cls, value: str) -> str:
        return analysis_symbol(value)


class ChatGPTAutoQARequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbol: str = Field(default="BTCUSDT", max_length=24)
    question: str = Field(min_length=2, max_length=2000)
    include_market: bool = True
    include_trader: bool = True
    include_risk: bool = True

    @field_validator("symbol")
    @classmethod
    def allowed_symbol(cls, value: str) -> str:
        return analysis_symbol(value)


class Flag(BaseModel):
    enabled: bool | None = None
    notify_analysis: bool | None = None
    notify_trader: bool | None = None


class KillSwitchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    active: bool
    close_positions: bool = True
    reason: str = Field(default="Manual Kill Switch", min_length=1, max_length=200)


class SleevesUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sleeves: dict[str, dict]
    sync_watchlist: bool = True


class SettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    watchlist_symbols: str | None = None
    trading_style: Literal["intraday", "pullback", "retest"] | None = None
    deterministic_strict: bool | None = None
    futures_oi_mark_filter: bool | None = None
    min_rr: float | None = None
    paper_slippage_bps: float | None = None
    monitor_interval_seconds: int | None = None
    auto_manage_open_positions: bool | None = None
    telegram_notify_no_trade: bool | None = None
    ai_provider: Literal["off", "ollama", "openai", "gemini", "chatgpt_web"] | None = None
    ai_periodic_scope: Literal["eligible", "candidates", "all"] | None = None
    ai_fallback_to_deterministic: bool | None = None
    ollama_url: str | None = None
    ollama_model: str | None = None
    ollama_think: bool | None = None
    openai_base_url: str | None = None
    openai_model: str | None = None
    gemini_model: str | None = None
    ai_timeout: float | None = None
    ai_max_revisions: int | None = None


class BinanceDemoTestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    api_key: str | None = Field(default=None, max_length=256)
    api_secret: str | None = Field(default=None, max_length=256)


class BinanceDemoConfigRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    api_key: str | None = Field(default=None, max_length=256)
    api_secret: str | None = Field(default=None, max_length=256)
    enabled: bool = True
    allow_entries: bool = True
    verify: bool = True
    clear_credentials: bool = False


class PreflightInstallRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[str] = Field(min_length=1, max_length=10)


def create_app(config=None, transport=None, binance_interval=0.45, env_path=None):
    @asynccontextmanager
    async def lifespan(app):
        state = app.state
        state.base = config or Settings.load()
        if not hasattr(state, "remote_manager"):
            state.remote_manager = None
        state.store = Store(state.base.db)
        state.transport = transport
        state.env_path = Path(env_path) if env_path is not None else (Path(".env") if transport is None else None)
        state.user_stream_task = None
        state.locks = {name: asyncio.Lock() for name in ("analysis", "backtest")}
        state.jobs = OrderedDict()
        state.job_tasks = set()
        state.preflight = PreflightInstaller()
        try:
            eff = Settings.model_validate({**state.base.model_dump(), **state.store.settings()})
        except (ValueError, TypeError):
            eff = state.base
        async with httpx.AsyncClient(timeout=12, trust_env=False, transport=transport) as http:
            state.http = http
            network = "testnet" if eff.execution_mode == "testnet" else "mainnet"
            market_url = TESTNET_URL if network == "testnet" else MAINNET_URL
            state.binance = Binance(http, min_interval=binance_interval, base_url=market_url)
            state.archive = CandleArchive(state.store, network=network)
            state.market = Market(state.binance, state.archive)
            state.telegram = Telegram(http, state.store)
            state.llm = LLMClient(http, state.store)
            state.agent_council = AgentCouncil(state.llm)
            state.chatgpt_bridge = ChatGPTWebBridge()
            state.chatgpt_auto = ChatGPTAutoRunner()
            state.pipeline = Pipeline(state.market, state.store, agent_council=state.agent_council)
            state.backtester = Backtester(state.binance, state.store, archive=state.archive)
            open_syms = [p["symbol"] for p in state.store.list_positions(status="OPEN")]
            ws_base = TESTNET_LIVE_BASE_URL if eff.execution_mode == "testnet" else LIVE_BASE_URL
            state.live = LiveQuotes(symbols=(*eff.watchlist(), *open_syms), binance=state.binance, base_url=ws_base)
            state.broker = build_broker(http, state.binance, eff)
            state.trader = Trader(
                state.binance, state.store, state.telegram,
                live_quotes=state.live, broker=state.broker, archive=state.archive,
                require_initial_reconcile=(transport is None),
            )
            live_task = asyncio.create_task(state.live.run()) if transport is None else None
            if transport is None and state.broker.mode != "paper":
                # First reconciliation is a startup gate: never scan/enter before checking venue state.
                try:
                    await state.trader.reconcile_exchange(settings=eff)
                except Exception:
                    log.exception("Startup Binance reconciliation failed; entries remain blocked")
                if state.broker.binance.has_credentials():
                    state.trader.enable_user_stream_gate()
                    user_stream = BinanceUserStream(
                        state.broker.binance,
                        mode=eff.execution_mode,
                        on_event=state.trader.handle_exchange_event,
                        on_reconnect=state.trader.user_stream_connected,
                        on_disconnect=state.trader.user_stream_disconnected,
                    )
                    state.user_stream_task = asyncio.create_task(user_stream.run())
            state.automation = {"state": "inactive", "last_wallet_check": None, "last_cycle_started": None}
            state.automation_trigger = asyncio.Event()
            worker = None
            if transport is None:
                worker_kwargs = {"live_quotes": state.live}
                if "trigger_event" in inspect.signature(run_automation).parameters:
                    worker_kwargs["trigger_event"] = state.automation_trigger
                worker = asyncio.create_task(run_automation(
                    None, state.store, state.market, state.pipeline, state.telegram,
                    state.base, state.trader, state.automation, **worker_kwargs,
                ))
            try:
                yield
            finally:
                await state.chatgpt_auto.shutdown()
                if worker is not None:
                    worker.cancel()
                    await asyncio.gather(worker, return_exceptions=True)
                if live_task is not None:
                    live_task.cancel()
                    await asyncio.gather(live_task, return_exceptions=True)
                if state.user_stream_task is not None:
                    state.user_stream_task.cancel()
                    await asyncio.gather(state.user_stream_task, return_exceptions=True)
                for task in list(state.job_tasks):
                    task.cancel()
                if state.job_tasks:
                    await asyncio.gather(*state.job_tasks, return_exceptions=True)

    app = FastAPI(title="Local Crypto Trading Bot", version=__version__, lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "[::1]", "testserver"])

    @app.middleware("http")
    async def local_origin(request: Request, call_next):
        origin = request.headers.get("origin")
        if request.method in {"POST", "PUT", "PATCH", "DELETE"} and origin:
            expected = request.headers.get("host", "")
            url = urlsplit(origin)
            if url.netloc != expected or url.scheme != request.url.scheme:
                return JSONResponse({"detail": "Yêu cầu cần đến từ dashboard local"}, status_code=403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(DataError)
    async def data_error(_request, exc):
        log.warning("Market data error: %s", exc)
        message = str(exc)
        status = 502 if message.startswith("Binance ") else 422
        return JSONResponse({"detail": message}, status_code=status)

    state = app.state

    def settings():
        try:
            return Settings.model_validate({**state.base.model_dump(), **state.store.settings()})
        except (ValueError, TypeError):
            log.error("Saved local settings are invalid")
            return state.base

    def output_settings(current):
        key, secret = current.active_binance_credentials()
        demo_key = current.binance_testnet_api_key.strip() or current.binance_api_key.strip()
        return {
            **current.model_dump(include=set(PUBLIC)),
            "watchlist": list(current.watchlist()),
            "execution_mode": current.execution_mode,
            "allow_testnet_entries": current.allow_testnet_entries,
            "live_trading_armed": current.live_trading_armed,
            "binance_credentials_configured": bool(key and secret),
            "binance_demo_api_key_masked": mask_api_key(demo_key),
            "telegram_configured": bool(current.telegram_token and current.telegram_chat_id),
            "active_ai_model": current.active_ai_model(),
            "openai_api_key_configured": bool(current.openai_api_key.strip()),
            "gemini_api_key_configured": bool(current.gemini_api_key.strip()),
        }

    def _demo_credentials(current: Settings) -> tuple[str, str]:
        key = current.binance_testnet_api_key.strip() or current.binance_api_key.strip()
        secret = current.binance_testnet_api_secret.strip() or current.binance_api_secret.strip()
        return key, secret

    def _demo_status_payload(current: Settings) -> dict:
        key, secret = _demo_credentials(current)
        configured = bool(key and secret)
        return {
            "execution_mode": current.execution_mode,
            "demo_active": current.execution_mode == "testnet",
            "allow_testnet_entries": bool(current.allow_testnet_entries),
            "credentials_configured": configured,
            "api_key_masked": mask_api_key(key) if configured else "",
            "base_url": TESTNET_URL,
            "wallet": state.trader._exchange_wallet if state.broker.mode == "testnet" else None,
            "entries_enabled": bool(getattr(state.broker, "entries_enabled", False)),
            "entries_blocked": bool(getattr(state.trader, "_exchange_entries_blocked", False))
            if state.broker.mode != "paper" else False,
        }

    async def _probe_binance_demo(api_key: str, api_secret: str) -> dict:
        key = (api_key or "").strip()
        secret = (api_secret or "").strip()
        if not key or not secret:
            raise HTTPException(422, "Vui lòng nhập đầy đủ Binance Demo API Key và API Secret")
        probe = Binance(state.http, min_interval=0, base_url=TESTNET_URL, api_key=key, api_secret=secret)
        try:
            server_time = await probe.clock()
            clock_offset_ms = server_time - (time.time_ns() // 1_000_000)
            balances = await probe.signed("GET", "/fapi/v2/balance")
            dual_resp = await probe.signed("GET", "/fapi/v1/positionSide/dual")
            risk_rows = await probe.signed("GET", "/fapi/v2/positionRisk")
        except DataError as exc:
            msg = str(exc)
            # Never echo secret back; surface exact Binance error message.
            if secret and secret in msg:
                msg = msg.replace(secret, "***")
            status_code = 422 if "HTTP 4" in msg else 502
            raise HTTPException(status_code, msg) from exc

        if not isinstance(balances, list):
            raise HTTPException(502, "Phản hồi số dư từ Binance Demo không đúng định dạng")
        usdt = next((b for b in balances if isinstance(b, dict) and b.get("asset") == "USDT"), None)
        if not usdt:
            raise HTTPException(502, "Tài khoản Binance Demo không trả về số dư ví USDT")
        try:
            wallet_usdt = float(usdt.get("balance"))
            available_usdt = float(usdt.get("availableBalance"))
        except (TypeError, ValueError) as exc:
            raise HTTPException(502, "Số dư USDT từ Binance Demo không hợp lệ") from exc

        dual = dual_resp.get("dualSidePosition") if isinstance(dual_resp, dict) else False
        is_hedge = dual is True or str(dual).strip().lower() == "true"
        open_positions = []
        if isinstance(risk_rows, list):
            for row in risk_rows:
                if not isinstance(row, dict):
                    continue
                try:
                    amt = float(row.get("positionAmt") or 0.0)
                except (TypeError, ValueError):
                    continue
                if abs(amt) > 0:
                    open_positions.append({
                        "symbol": str(row.get("symbol") or ""),
                        "positionAmt": amt,
                        "entryPrice": float(row.get("entryPrice") or 0.0),
                        "unrealizedProfit": float(row.get("unRealizedProfit") or 0.0),
                    })
        assets = []
        for row in balances:
            if not isinstance(row, dict):
                continue
            try:
                bal = float(row.get("balance") or 0.0)
                avail = float(row.get("availableBalance") or 0.0)
            except (TypeError, ValueError):
                continue
            if bal > 0 or row.get("asset") == "USDT":
                assets.append({"asset": str(row.get("asset") or ""), "wallet": bal, "available": avail})
        warning = (
            "Tài khoản Binance Demo đang bật Hedge Mode. Vui lòng chuyển sang One-way Mode trong cài đặt Futures của Binance để bot có thể mở/đóng lệnh an toàn."
            if is_hedge else None
        )
        return {
            "ok": True,
            "base_url": TESTNET_URL,
            "server_time": server_time,
            "clock_offset_ms": clock_offset_ms,
            "wallet_usdt": wallet_usdt,
            "available_usdt": available_usdt,
            "assets": assets,
            "position_mode": "HEDGE" if is_hedge else "ONE_WAY",
            "one_way_ok": not is_hedge,
            "open_exchange_positions": len(open_positions),
            "exchange_positions": open_positions,
            "warning": warning,
        }

    async def _apply_execution_runtime(
        *,
        execution_mode: Literal["paper", "testnet", "live"],
        allow_testnet_entries: bool,
        testnet_api_key: str,
        testnet_api_secret: str,
    ) -> dict | None:
        # Update base settings in-place so background automation & watcher share the new config immediately.
        state.base.execution_mode = execution_mode
        state.base.allow_testnet_entries = bool(allow_testnet_entries)
        state.base.binance_testnet_api_key = testnet_api_key
        state.base.binance_testnet_api_secret = testnet_api_secret

        if state.user_stream_task is not None:
            state.user_stream_task.cancel()
            await asyncio.gather(state.user_stream_task, return_exceptions=True)
            state.user_stream_task = None

        eff = settings()
        network = "testnet" if eff.execution_mode == "testnet" else "mainnet"
        market_url = TESTNET_URL if network == "testnet" else MAINNET_URL
        state.binance.base_url = market_url
        state.binance.cache.clear()
        state.archive.network = network
        if getattr(state.market, "futures_archive", None) is not None:
            state.market.futures_archive.network = network

        ws_base = TESTNET_LIVE_BASE_URL if eff.execution_mode == "testnet" else LIVE_BASE_URL
        if state.live.base_url != ws_base:
            state.live.base_url = ws_base
            if state.live._socket is not None:
                try:
                    await state.live._socket.close()
                except Exception:
                    pass

        new_broker = build_broker(state.http, state.binance, eff)
        if isinstance(new_broker, BinanceFuturesBroker):
            new_broker.close_store = state.store

        async with state.trader._exec_lock:
            state.broker = new_broker
            state.trader.broker = new_broker
            state.trader._exchange_wallet = None
            state.trader._exchange_entries_blocked = (new_broker.mode != "paper")
            state.trader._exchange_stream_required = False
            state.trader._exchange_stream_connected = True
            state.trader.invalidate_cache()

        reconcile_summary = None
        if new_broker.mode != "paper" and new_broker.binance.has_credentials():
            try:
                reconcile_summary = await state.trader.reconcile_exchange(settings=eff)
            except Exception as exc:
                log.warning("Binance Demo reconcile after config update failed: %s", exc)
                reconcile_summary = {"synced": False, "error": str(exc)}
            if state.transport is None:
                state.trader.enable_user_stream_gate()
                user_stream = BinanceUserStream(
                    new_broker.binance,
                    mode=eff.execution_mode,
                    on_event=state.trader.handle_exchange_event,
                    on_reconnect=state.trader.user_stream_connected,
                    on_disconnect=state.trader.user_stream_disconnected,
                )
                state.user_stream_task = asyncio.create_task(user_stream.run())

        state.store.add_log(
            "SYSTEM",
            "TRADER",
            f"Cập nhật kết nối Binance Demo · mode={eff.execution_mode.upper()} · "
            f"entries={'BẬT' if getattr(new_broker, 'entries_enabled', False) else 'TẮT'} · "
            f"API Key={'Đã nạp' if new_broker.mode != 'paper' and new_broker.binance.has_credentials() else 'Chưa có'}",
        )
        return reconcile_summary

    async def run_single(kinds, operation, *args):
        names = (kinds,) if isinstance(kinds, str) else tuple(sorted(set(kinds)))
        locks = [state.locks[name] for name in names]
        if any(lock.locked() for lock in locks):
            raise HTTPException(409, "Tác vụ này đang chạy")
        async with AsyncExitStack() as stack:
            for lock in locks:
                await stack.enter_async_context(lock)
            return await operation(*args)

    async def start_job(kind, lock_names, operation, *args):
        names = tuple(sorted(set(lock_names)))
        locks = [state.locks[name] for name in names]
        if any(lock.locked() for lock in locks):
            raise HTTPException(409, "Tác vụ này đang chạy")
        for lock in locks:
            await lock.acquire()
        job_id = uuid4().hex
        job = {
            "id": job_id,
            "kind": kind,
            "status": "running",
            "started_at": time.time_ns() // 1_000_000,
            "finished_at": None,
            "steps": [],
            "result": None,
            "error": None,
        }
        state.jobs[job_id] = job
        while len(state.jobs) > 50:
            state.jobs.popitem(last=False)

        def on_step(steps):
            job["steps"] = steps

        async def runner():
            try:
                job["result"] = await operation(*args, on_step) if kind == "analysis" else await operation(*args)
                job["status"] = "completed"
            except DataError as exc:
                log.warning("Job %s data error: %s", job_id, exc)
                job["error"] = str(exc)
                job["status"] = "failed"
            except Exception:
                log.exception("Job %s failed", job_id)
                job["error"] = "Tác vụ thất bại"
                job["status"] = "failed"
            finally:
                job["finished_at"] = time.time_ns() // 1_000_000
                for lock in reversed(locks):
                    lock.release()

        task = asyncio.create_task(runner())
        state.job_tasks.add(task)
        task.add_done_callback(state.job_tasks.discard)
        return {"id": job_id, "kind": kind, "status": "running", "started_at": job["started_at"]}

    @app.get("/", include_in_schema=False)
    async def index():
        return FileResponse(WEB / "index.html")

    @app.get("/api/health")
    async def health():
        with state.store.connection() as db:
            db.execute("SELECT 1").fetchone()
        return {"status": "ok", "sqlite": "ok", "version": __version__}

    def _remote_status() -> dict:
        mgr = getattr(state, "remote_manager", None)
        if mgr is not None and hasattr(mgr, "snapshot"):
            return mgr.snapshot()
        return {
            "enabled": False,
            "status": "inactive",
            "mode": "disabled",
            "readonly": True,
            "auth_required": False,
            "local_port": None,
            "local_url": None,
            "public_url": None,
            "cloudflared_found": False,
            "detail": "Chạy qua LocalCryptoAnalyst.exe hoặc Desktop App để tự mở cổng xem từ xa (Cloudflare Tunnel).",
        }

    def _is_remote_readonly(request: Request) -> bool:
        if request.scope.get("lca_remote_readonly", False):
            return True
        mgr = getattr(state, "remote_manager", None)
        marker = getattr(mgr, "internal_marker", "") if mgr is not None else ""
        presented = request.headers.get("x-lca-remote-marker", "")
        return bool(marker and presented and hmac.compare_digest(presented, marker))

    @app.get("/api/system")
    async def system(request: Request):
        current = settings()
        return {
            "venue": VENUE,
            "version": __version__,
            "timeframes": TIMEFRAMES,
            "watchlist": list(current.watchlist()),
            "execution_mode": current.execution_mode,
            "live_trading_armed": current.live_trading_armed,
            "remote_readonly": _is_remote_readonly(request),
            "remote": _remote_status(),
            "settings": output_settings(current),
        }

    @app.get("/api/system/connectivity")
    async def connectivity(request: Request):
        current = settings()
        try:
            remote = await state.binance.clock()
            binance = {
                "status": "ok",
                "base_url": state.binance.base_url,
                "server_time": remote,
                "clock_offset_ms": remote - time.time_ns() // 1_000_000,
            }
        except (DataError, ValueError, KeyError, TypeError):
            log.warning("Binance connectivity check failed", exc_info=True)
            binance = {
                "status": "unavailable",
                "base_url": state.binance.base_url,
                "detail": "Binance Futures API tạm thời không khả dụng",
            }
        live_snap = state.live.snapshot()
        live_health = live_snap.get("health") or {}
        key, secret = current.active_binance_credentials()
        ai_health = await state.llm.health(current)
        desk_tab = await fetch_desktop_chatgpt_status(current.db)
        desk_ok = bool(desk_tab and desk_tab.get("logged_in"))
        return {
            "execution_mode": current.execution_mode,
            "allow_testnet_entries": current.allow_testnet_entries,
            "live_trading_armed": current.live_trading_armed,
            "binance_credentials_configured": bool(key and secret),
            "binance_demo_api_key_masked": mask_api_key(key) if (key and secret) else "",
            "remote_readonly": _is_remote_readonly(request),
            "remote": _remote_status(),
            "binance": binance,
            "live_feed": {
                "status": "ok" if live_health.get("connected") else "connecting",
                **live_health,
            },
            "telegram": {
                "status": "ok" if (current.telegram_token and current.telegram_chat_id) else "unconfigured",
            },
            "ai": ai_health,
            "chatgpt_web": {
                "status": "ok" if desk_ok else ("needs_login" if desk_tab else "closed"),
                "url": CHATGPT_WEB_URL,
                "desktop_tab": desk_tab,
                "detail": (
                    f"Tab ChatGPT tích hợp đã đăng nhập · {len((desk_tab or {}).get('threads') or {})} mã có session riêng"
                    if desk_ok
                    else (
                        "Tab ChatGPT đang mở nhưng chưa đăng nhập — hãy đăng nhập 1 lần ở Tab ChatGPT"
                        if desk_tab
                        else "Chưa mở ứng dụng Desktop (lca.cockpit_desktop)"
                    )
                ),
            },
        }

    @app.get("/api/market/overview")
    async def overview():
        watchlist = settings().watchlist()

        async def quote(symbol):
            try:
                data = await state.market.snapshot(symbol, include_futures=False, interval="15m")
                frame = data["timeframes"]["15m"]
                return {"symbol": symbol, "as_of": data["as_of"], **frame["indicators"],
                        "last_closed_at": frame["last_closed_at"]}
            except (DataError, KeyError, ValueError, TypeError):
                return {"symbol": symbol, "error": "Không có dữ liệu Binance hợp lệ"}

        ticks = await asyncio.gather(*(quote(symbol) for symbol in watchlist))
        return {"venue": VENUE, "markets": ticks}

    @app.get("/api/market/live")
    async def market_live():
        return state.live.snapshot()

    @app.get("/api/market/movers")
    async def market_movers(limit: int = Query(default=12, ge=3, le=30)):
        try:
            return await state.market.movers(watchlist=settings().watchlist(), limit=limit)
        except DataError as exc:
            raise HTTPException(502, str(exc)) from exc

    @app.get("/api/market/symbols")
    async def market_symbols():
        try:
            uni = await state.market.universe()
        except DataError as exc:
            raise HTTPException(502, str(exc)) from exc
        symbols = sorted(
            sym for sym, info in uni.items()
            if isinstance(sym, str)
            and sym.endswith("USDT")
            and isinstance(info, dict)
            and info.get("quoteAsset", "USDT") == "USDT"
        )
        return {"symbols": symbols, "count": len(symbols)}

    @app.get("/api/market/regime/{symbol}")
    async def market_regime(symbol: str):
        current = settings()
        try:
            snap = await state.market.snapshot(symbol)
        except DataError as exc:
            raise HTTPException(502, str(exc)) from exc
        regime_state = detect_regime(snap)
        raw_plans = plans(snap, current.min_rr, regime_state["regime"])
        eligible, notes = filter_plans_by_regime(raw_plans, regime_state, snap, current.min_rr)
        return {
            "symbol": snap["symbol"],
            "as_of": snap["as_of"],
            "regime": regime_state,
            "raw_plans": list(raw_plans),
            "eligible_plans": eligible,
            "selector_notes": notes,
        }

    @app.get("/api/automation")
    async def automation_status():
        current = settings()
        watchlist = list(current.watchlist())
        rows = state.automation.get("results", [])
        hydrated = False
        if not rows and not state.automation.get("cycle_running"):
            rows = state.store.latest_analysis_summary(watchlist)
            hydrated = bool(rows)
        executions = state.store.executions([row["id"] for row in rows if row.get("id")])
        return {
            **state.automation,
            "hydrated_from_history": hydrated,
            "ai_provider": current.ai_provider,
            "active_ai_model": current.active_ai_model(),
            "ai_periodic_scope": current.ai_periodic_scope,
            "symbols": watchlist,
            "results": [{**row, "execution": executions.get(row.get("id"))} for row in rows],
            "open_symbols": [p["symbol"] for p in state.store.list_positions(status="OPEN")],
            "auto_trade": state.store.trader_account()["auto_trade"],
        }

    @app.post("/api/automation/run-now", status_code=202)
    async def automation_run_now():
        if state.automation.get("state") == "standby":
            return {
                "triggered": False,
                "already_running": False,
                "detail": "Tiến trình Monitor khác đang giữ quyền quét (worker API đang ở chế độ standby)",
            }
        if state.automation.get("cycle_running"):
            return {"triggered": False, "already_running": True, "detail": "Vòng quét tự động đang chạy"}
        state.automation_trigger.set()
        return {"triggered": True, "already_running": False, "detail": "Đã kích hoạt vòng quét tự động ngay"}

    @app.get("/api/risk/status")
    async def risk_status():
        open_positions = await state.trader.value_open_positions()
        now = time.time_ns() // 1_000_000
        return evaluate_circuit_breaker(
            state.store.trader_account(),
            open_positions,
            closed_stats=state.store.closed_stats(now),
            now_ms=now,
        )

    @app.get("/api/risk/portfolio")
    async def risk_portfolio():
        now = time.time_ns() // 1_000_000
        snap = state.store.portfolio_snapshot(now)
        account = snap["account"]
        raw_open = snap["open_positions"]
        open_positions = [await state.trader.value_position(pos) for pos in raw_open]
        stored_sleeves = snap["sleeves_cfg"]
        active_syms = active_sleeve_symbols(stored_sleeves) if stored_sleeves else settings().watchlist()
        open_syms = [p["symbol"] for p in open_positions if p.get("symbol")]
        pr = evaluate_portfolio_risk(
            state.archive,
            active_syms,
            correlation_symbols=open_syms,
            open_positions=open_positions,
            now_ms=now,
        )

        all_closed = snap["closed_metrics"]
        period_times = [
            t for p in (*all_closed, *open_positions)
            for t in (p.get("opened_at"), p.get("closed_at"))
            if isinstance(t, int) and t > 0
        ]
        period_start = min(period_times) if period_times else None
        btc_base = btc_baseline_return(state.archive, start_ms=period_start, now_ms=now)

        valuation_complete = all(p.get("unrealized_pnl") is not None for p in open_positions)
        if valuation_complete:
            used_margin = sum(float(p["margin"]) for p in open_positions)
            price_pnl = sum(float(p.get("price_pnl", p["unrealized_pnl"])) for p in open_positions)
            cur_eq = account["cash"] + used_margin + price_pnl
        else:
            cur_eq = None

        quant_metrics = compute_quant_metrics(
            account["initial_capital"],
            cur_eq,
            all_closed,
            btc_baseline_return_pct=btc_base,
            valuation_complete=valuation_complete,
        )
        sleeves_data = compute_sleeve_metrics(
            stored_sleeves,
            account,
            open_positions,
            closed_agg=snap["sleeve_closed_agg"],
            now_ms=now,
        )
        sleeve_quant = {}
        for key in SLEEVE_ORDER:
            s_item = sleeves_data["items"][key]
            s_closed = [
                p for p in all_closed
                if (p.get("sleeve") or sleeve_for_symbol(sleeves_data["items"], p.get("symbol", ""))[0]) == key
            ]
            s_open = [
                p for p in open_positions
                if (p.get("sleeve") or sleeve_for_symbol(sleeves_data["items"], p.get("symbol", ""))[0]) == key
            ]
            s_enabled = bool(s_item.get("enabled")) and float(s_item.get("allocation_pct") or 0) > 0
            s_init = account["initial_capital"] * (float(s_item["allocation_pct"]) / 100.0) if s_enabled else None
            s_val_ok = s_enabled and all(p.get("unrealized_pnl") is not None for p in s_open)
            s_eq = (
                s_init
                + float(s_item.get("total_realized_pnl") or 0.0)
                + sum(float(p.get("tp1_realized_pnl") or 0.0) for p in s_open)
                + float(s_item.get("unrealized_pnl") or 0.0)
                if s_val_ok and s_init is not None else None
            )
            sleeve_quant[key] = compute_quant_metrics(
                s_init,
                s_eq,
                s_closed,
                btc_baseline_return_pct=btc_base,
                valuation_complete=s_val_ok,
            )

        return {
            "version": pr["version"],
            "turbulence": pr["turbulence"],
            "top_correlated_pairs": pr["top_correlated_pairs"],
            "correlation_matrix": pr["correlation_matrix"],
            "quant_metrics": quant_metrics,
            "sleeve_metrics": sleeve_quant,
        }

    @app.get("/api/sleeves")
    async def get_sleeves():
        open_positions = await state.trader.value_open_positions()
        now = time.time_ns() // 1_000_000
        stored = state.store.get_sleeves()
        return {
            **compute_sleeve_metrics(
                stored,
                state.store.trader_account(),
                open_positions,
                closed_agg=state.store.sleeve_closed_stats(now),
                now_ms=now,
            ),
            "configured": stored is not None,
        }

    @app.delete("/api/sleeves")
    async def clear_sleeves():
        state.store.clear_sleeves()
        state.trader.invalidate_cache()
        return {"cleared": True}

    @app.put("/api/sleeves")
    async def update_sleeves(req: SleevesUpdateRequest):
        try:
            validated = validate_sleeves(req.sleeves)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        async with state.trader._exec_lock:
            state.store.save_sleeves(validated)
            if req.sync_watchlist:
                syms = active_sleeve_symbols(validated)
                if syms:
                    current_saved = state.store.settings()
                    state.store.save_settings({**current_saved, "watchlist_symbols": ",".join(syms)})
                    if hasattr(state.live, "set_symbols"):
                        open_syms = [p["symbol"] for p in state.store.list_positions(status="OPEN")]
                        state.live.set_symbols((*syms, *open_syms))
            state.store.add_log("SYSTEM", "RISK", "Đã cập nhật cấu hình phân bổ vốn 4 rổ chiến lược")
        open_positions = await state.trader.value_open_positions()
        now = time.time_ns() // 1_000_000
        return {
            **compute_sleeve_metrics(
                validated,
                state.store.trader_account(),
                open_positions,
                closed_agg=state.store.sleeve_closed_stats(now),
                now_ms=now,
            ),
            "configured": True,
        }

    @app.post("/api/archive/{symbol}/futures/{source}")
    async def archive_futures(symbol: str, source: Literal["funding", "oi", "mark"], start: int, end: int):
        return await state.market.futures_archive.sync(state.binance, symbol, source, start, end)

    @app.get("/api/archive/{symbol}/audit")
    async def archive_audit(symbol: str, interval: CoreInterval, start: int, end: int):
        return state.market.archive.audit(symbol, interval, start, end)

    @app.post("/api/archive/{symbol}/repair")
    async def archive_repair(symbol: str, interval: CoreInterval, start: int, end: int):
        return await state.market.archive.repair(state.binance, symbol, interval, start, end)

    @app.get("/api/market/{symbol}")
    async def market(symbol: str):
        return await state.market.snapshot(symbol)

    async def _run_analysis(body: AnalysisRequest, current: Settings, on_step=None):
        result = await state.pipeline.analyze(body.symbol, current, on_step=on_step)
        if body.notify:
            result["notification"] = await state.telegram.analysis(current, result, dedup=False)
        return result

    @app.post("/api/analysis")
    async def analyze(body: AnalysisRequest):
        current = settings()
        return await run_single("analysis", _run_analysis, body, current)

    @app.post("/api/jobs/analysis", status_code=202)
    async def start_analysis_job(body: AnalysisRequest):
        current = settings()
        return await start_job("analysis", ("analysis",), _run_analysis, body, current)

    @app.get("/api/jobs/{job_id}")
    async def job_status(job_id: str):
        job = state.jobs.get(job_id)
        if not job:
            raise HTTPException(404, "Không tìm thấy tác vụ")
        return job

    @app.post("/api/backtest")
    async def backtest(body: BacktestSpec):
        return await run_single("backtest", state.backtester.run, body)

    @app.get("/api/history")
    async def history(
        kind: Literal["analysis", "backtest", "alert"] = "analysis",
        limit: int = Query(20, ge=1, le=100),
        offset: int = Query(0, ge=0),
        symbol: str = Query("", max_length=24),
        decision: str = Query("", max_length=24),
    ):
        return state.store.history(kind, limit, offset, symbol=symbol, decision=decision)

    @app.get("/api/history/{record_id}")
    async def history_detail(record_id: str):
        record = state.store.get(record_id)
        if not record:
            raise HTTPException(404, "Không tìm thấy bản ghi")
        if record["kind"] == "analysis":
            record["execution"] = state.store.executions([record_id]).get(record_id)
        return record

    @app.get("/api/logs")
    async def get_logs(symbol: str = Query("", max_length=24), limit: int = Query(150, ge=1, le=500)):
        return state.store.list_logs(symbol=symbol, limit=limit)

    @app.get("/api/agent/turns")
    async def get_agent_turns(
        session: str = Query("", max_length=64),
        limit: int = Query(20, ge=1, le=100),
    ):
        if session.strip():
            return state.store.session_turns(session.strip())
        return state.store.agent_turns(2**62, limit)

    @app.get("/api/chatgpt-web/status")
    async def chatgpt_web_status():
        current = settings()
        desk = await fetch_desktop_chatgpt_status(current.db)
        return {
            "url": CHATGPT_WEB_URL,
            "desktop_tab": desk,
            "threads": state.store.list_chatgpt_sessions(),
            "watchlist": list(current.watchlist()),
            "active_sessions": state.chatgpt_bridge.active_count(),
            "recent_qa_count": len(state.store.history("agent_qa", 20)),
        }

    @app.put("/api/chatgpt-web/threads/{symbol}/project")
    async def chatgpt_web_set_project(symbol: str, body: ChatGPTProjectRequest):
        sym = analysis_symbol(symbol)
        raw_url = (body.project_url or "").strip()
        canonical = extract_chatgpt_project_url(raw_url) if raw_url else None
        if raw_url and canonical is None:
            raise HTTPException(
                422,
                "URL Project ChatGPT không hợp lệ (phải có dạng https://chatgpt.com/g/g-p-.../project)",
            )
        entry = state.store.set_chatgpt_project(sym, canonical, project_name=body.project_name)
        return {"entry": entry, "threads": state.store.list_chatgpt_sessions()}

    @app.post("/api/chatgpt-web/threads/{symbol}/project/auto")
    async def chatgpt_web_auto_create_project(symbol: str):
        current = settings()
        sym = analysis_symbol(symbol)
        try:
            res = await ensure_desktop_chatgpt_project(symbol=sym, db_path=current.db)
        except (RuntimeError, TimeoutError) as exc:
            raise HTTPException(502, str(exc)) from exc
        return {
            "result": res,
            "entry": state.store.get_chatgpt_session(sym),
            "threads": state.store.list_chatgpt_sessions(),
        }

    @app.post("/api/chatgpt-web/projects/sync")
    async def chatgpt_web_sync_watchlist_projects():
        current = settings()
        symbols = list(current.watchlist())
        results = []
        created_count = 0
        reused_count = 0
        failed_count = 0
        for sym in symbols:
            try:
                res = await ensure_desktop_chatgpt_project(symbol=sym, db_path=current.db)
                if res.get("created"):
                    created_count += 1
                else:
                    reused_count += 1
                results.append(res)
            except (RuntimeError, TimeoutError) as exc:
                failed_count += 1
                results.append({"ok": False, "symbol": sym, "error": str(exc)})
        return {
            "symbols": symbols,
            "created_count": created_count,
            "reused_count": reused_count,
            "failed_count": failed_count,
            "results": results,
            "threads": state.store.list_chatgpt_sessions(),
        }

    @app.delete("/api/chatgpt-web/threads")
    async def chatgpt_web_clear_all_threads(keep_project: bool = Query(True)):
        current = settings()
        return await clear_desktop_chatgpt_threads(None, db_path=current.db, keep_project=keep_project)

    @app.delete("/api/chatgpt-web/threads/{symbol}")
    async def chatgpt_web_clear_symbol_thread(symbol: str, keep_project: bool = Query(True)):
        current = settings()
        sym = analysis_symbol(symbol)
        return await clear_desktop_chatgpt_threads(sym, db_path=current.db, keep_project=keep_project)

    @app.post("/api/chatgpt-web/signal/apply")
    async def chatgpt_web_signal_apply(body: ChatGPTSignalApplyRequest):
        current = settings()
        try:
            return await state.chatgpt_bridge.apply_signal(
                body.bridge_id,
                body.raw_response,
                market=state.market,
                store=state.store,
                telegram=state.telegram,
                settings=current,
                notify=body.notify,
            )
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc
        except AgentError as exc:
            raise HTTPException(422, str(exc)) from exc

    async def _build_qa_context_and_prompt(body: ChatGPTAutoQARequest) -> dict:
        current = settings()
        sym = body.symbol
        market_ctx = None
        trader_ctx = None
        risk_ctx = None
        summary_parts: list[str] = []

        if body.include_market:
            snap = await state.market.snapshot(sym)
            regime_state = detect_regime(snap)
            raw_plans = plans(snap, current.min_rr, regime_state["regime"])
            filtered_plans, _ = filter_plans_by_regime(raw_plans, regime_state, snap, current.min_rr)
            eligible, _, _ = eligible_deterministic_plans(
                filtered_plans,
                regime_state,
                snap,
                strict_mode=current.deterministic_strict,
                futures_oi_mark_filter=current.futures_oi_mark_filter,
            )
            frames = snap.get("timeframes") or {}
            market_ctx = {
                "as_of": snap.get("as_of"),
                "regime": regime_state,
                "timeframes": {
                    tf: {
                        "last_closed_at": frame.get("last_closed_at"),
                        "indicators": frame.get("indicators") or {},
                        "bias": (frame.get("structure") or {}).get("bias"),
                        "latest_event": ((frame.get("structure") or {}).get("events") or [None])[-1],
                    }
                    for tf, frame in frames.items()
                    if isinstance(frame, dict)
                },
                "futures": {
                    k: v
                    for k, v in (snap.get("futures") or {}).items()
                    if k in ("funding", "oi_context", "taker", "order_book") and v is not None
                },
                "eligible_plans": {
                    pid: {
                        "direction": p.get("direction"),
                        "trigger_kind": p.get("trigger_kind"),
                        "entry": p.get("entry"),
                        "stop": p.get("stop"),
                        "tp1": p.get("tp1"),
                        "target": p.get("target"),
                        "risk_reward": p.get("risk_reward"),
                    }
                    for pid, p in eligible.items()
                },
            }
            close_15m = ((frames.get("15m") or {}).get("indicators") or {}).get("close")
            summary_parts.append(
                f"Thị trường {sym} (Close 15m: {close_15m} · Regime: {regime_state.get('regime')} · {len(eligible)} kịch bản đạt lọc)"
            )

        if body.include_trader:
            t_state = await state.trader.state(max_age=0.75)
            acc = t_state.get("account") or {}
            summary = t_state.get("summary") or {}
            open_pos = t_state.get("open_positions") or []
            trader_ctx = {
                "execution_mode": current.execution_mode,
                "account": {
                    "cash": acc.get("cash"),
                    "equity": summary.get("equity"),
                    "initial_capital": acc.get("initial_capital"),
                    "auto_trade": acc.get("auto_trade"),
                    "risk_profile": acc.get("risk_profile"),
                    "max_risk_pct": acc.get("max_risk_pct"),
                    "max_leverage": acc.get("max_leverage"),
                    "kill_switch": acc.get("kill_switch"),
                },
                "open_positions": [
                    {
                        "symbol": p.get("symbol"),
                        "direction": p.get("direction"),
                        "entry": p.get("entry"),
                        "stop": p.get("stop"),
                        "target": p.get("target"),
                        "mark_price": p.get("mark_price"),
                        "unrealized_pnl": p.get("unrealized_pnl"),
                        "tp1_hit": p.get("tp1_hit"),
                    }
                    for p in open_pos
                ],
            }
            summary_parts.append(
                f"Ví Trader ({current.execution_mode.upper()} · {len(open_pos)} vị thế mở)"
            )

        if body.include_risk:
            open_positions = await state.trader.value_open_positions()
            now_ms = time.time_ns() // 1_000_000
            risk_ctx = evaluate_circuit_breaker(
                state.store.trader_account(),
                open_positions,
                closed_stats=state.store.closed_stats(now_ms),
                now_ms=now_ms,
            )
            summary_parts.append("Risk Guard")

        prompt = build_qa_prompt(
            symbol=sym,
            question=body.question,
            market_context=market_ctx,
            trader_context=trader_ctx,
            risk_context=risk_ctx,
        )
        return {
            "symbol": sym,
            "question": body.question.strip(),
            "prompt": prompt,
            "char_count": len(prompt),
            "context_summary": " · ".join(summary_parts) or "Không đính kèm ngữ cảnh bổ sung",
            "chatgpt_url": CHATGPT_WEB_URL,
            "created_at": time.time_ns() // 1_000_000,
        }

    @app.post("/api/chatgpt-web/auto/signal", status_code=202)
    async def chatgpt_web_auto_signal(body: ChatGPTAutoSignalRequest):
        current = settings()
        try:
            return await state.chatgpt_auto.start_signal_job(
                symbol=body.symbol,
                notify=body.notify,
                settings=current,
                market=state.market,
                store=state.store,
                bridge=state.chatgpt_bridge,
                telegram=state.telegram,
            )
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/api/chatgpt-web/auto/qa", status_code=202)
    async def chatgpt_web_auto_qa(body: ChatGPTAutoQARequest):
        current = settings()
        prep = await _build_qa_context_and_prompt(body)
        try:
            return await state.chatgpt_auto.start_qa_job(
                symbol=prep["symbol"],
                question=prep["question"],
                prompt=prep["prompt"],
                prep=prep,
                store=state.store,
                db_path=current.db,
            )
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/api/chatgpt-web/auto/{job_id}")
    async def chatgpt_web_auto_status(job_id: str):
        job = state.chatgpt_auto.get_job(job_id)
        if not job:
            raise HTTPException(404, "Không tìm thấy phiên Tab ChatGPT")
        return job

    @app.post("/api/chatgpt-web/auto/{job_id}/cancel")
    async def chatgpt_web_auto_cancel(job_id: str):
        try:
            return await state.chatgpt_auto.cancel_job(job_id)
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.get("/api/chatgpt-web/qa/history")
    async def chatgpt_web_qa_history(
        symbol: str = Query("", max_length=24),
        limit: int = Query(20, ge=1, le=50),
    ):
        rows = state.store.history("agent_qa", limit, 0, symbol=symbol)
        items = []
        for row in rows:
            detail = state.store.get(row["id"])
            payload = (detail or {}).get("payload") or {}
            items.append({
                "id": row["id"],
                "symbol": row["symbol"],
                "created_at": row["created_at"],
                "question": payload.get("question") or "",
                "answer": payload.get("answer") or "",
                "prompt": payload.get("prompt") or "",
                "model": payload.get("model") or CHATGPT_WEB_MODEL_LABEL,
            })
        return items

    @app.delete("/api/chatgpt-web/qa/{record_id}", status_code=204)
    async def chatgpt_web_qa_delete(record_id: str):
        if not state.store.delete_record(record_id, kind="agent_qa"):
            raise HTTPException(404, "Không tìm thấy bản ghi hỏi đáp")

    @app.delete("/api/logs", status_code=204)
    async def delete_logs():
        state.store.clear_logs()

    def _users_payload():
        users = state.store.list_subscribers()
        return {
            "total": len(users),
            "active": sum(1 for u in users if u["active"]),
            "analysis_active": sum(1 for u in users if u["active"] and u.get("notify_analysis", True)),
            "trader_active": sum(1 for u in users if u["active"] and u.get("notify_trader", True)),
            "users": users,
        }

    @app.get("/api/telegram/users")
    async def telegram_users():
        return _users_payload()

    @app.post("/api/telegram/users/sync")
    async def sync_telegram_users():
        summary = await state.telegram.sync_subscribers(settings())
        return {**summary, **_users_payload()}

    @app.patch("/api/telegram/users")
    async def flag_all_telegram_users(body: Flag):
        updated = state.store.set_all_subscribers_active(
            body.enabled,
            notify_analysis=body.notify_analysis,
            notify_trader=body.notify_trader,
        )
        return {"updated": updated, **_users_payload()}

    @app.patch("/api/telegram/users/{chat_id}")
    async def flag_telegram_user(chat_id: str, body: Flag):
        if not state.store.set_subscriber_active(
            chat_id,
            body.enabled,
            notify_analysis=body.notify_analysis,
            notify_trader=body.notify_trader,
        ):
            raise HTTPException(404, "Không tìm thấy user Telegram")
        users = {u["chat_id"]: u for u in state.store.list_subscribers()}
        return users.get(str(chat_id), {"chat_id": chat_id, "active": bool(body.enabled)})

    @app.delete("/api/telegram/users/{chat_id}", status_code=204)
    async def remove_telegram_user(chat_id: str):
        if not state.store.delete_subscriber(chat_id):
            raise HTTPException(404, "Không tìm thấy user Telegram")

    @app.get("/api/trader")
    async def get_trader():
        payload = await state.trader.state(max_age=0.75)
        return {**payload, "watchlist": list(settings().watchlist())}

    @app.get("/api/trader/backup")
    async def download_trader_backup():
        backup = state.store.trader_backup()
        content = backup.model_dump_json().encode("utf-8")
        if len(content) > MAX_BACKUP_BYTES:
            raise HTTPException(413, "Bản sao lưu Trader vượt quá 16 MB")
        stamp = datetime.fromtimestamp(backup.exported_at / 1000, timezone.utc).strftime("%Y%m%d-%H%M%SZ")
        return Response(content, media_type="application/json", headers={
            "Content-Disposition": f'attachment; filename="trader-backup-{stamp}.json"',
        })

    @app.post("/api/trader/restore")
    async def restore_trader_backup(request: Request, preview: bool = True):
        content = bytearray()
        async for chunk in request.stream():
            if len(content) + len(chunk) > MAX_BACKUP_BYTES:
                raise HTTPException(413, "Tệp sao lưu Trader vượt quá 16 MB")
            content.extend(chunk)
        try:
            backup = TraderBackup.model_validate_json(content)
        except ValidationError as exc:
            raise HTTPException(422, "Tệp sao lưu Trader không hợp lệ hoặc sai phiên bản") from exc
        if not preview:
            if getattr(state.trader.broker, "mode", "paper") != "paper":
                raise HTTPException(409, "Chỉ cho phép khôi phục sao lưu Trader ở chế độ Paper")
            async with state.trader._exec_lock:
                state.store.restore_trader(backup)
                state.trader.invalidate_cache()
        return backup.summary()

    def _valid_ws_origin(websocket: WebSocket) -> bool:
        scheme = "https" if websocket.url.scheme == "wss" else "http"
        expected = f"{scheme}://{websocket.headers.get('host', '')}"
        return websocket.headers.getlist("origin") == [expected]

    @app.websocket("/api/trader/ws")
    async def trader_websocket(websocket: WebSocket):
        if not _valid_ws_origin(websocket):
            await websocket.close(code=1008)
            return
        await websocket.accept()
        try:
            while True:
                payload = await state.trader.state(max_age=0.75)
                await websocket.send_json(payload)
                try:
                    await asyncio.wait_for(websocket.receive_text(), timeout=1.0)
                except TimeoutError:
                    pass
        except WebSocketDisconnect:
            return
        except Exception:
            return

    @app.put("/api/trader/config")
    async def update_trader_config(body: TraderConfigRequest):
        current = settings()
        try:
            await state.trader.configure(body, settings=current)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return await state.trader.state()

    @app.post("/api/trader/kill-switch")
    async def toggle_kill_switch(body: KillSwitchRequest):
        current = settings()
        try:
            return await state.trader.set_kill_switch(
                body.active,
                close_positions=body.close_positions,
                reason=body.reason,
                settings=current,
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/api/trader/reconcile")
    async def reconcile_trader_exchange():
        try:
            return await state.trader.reconcile_exchange(settings=settings())
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/api/trader/open/{analysis_id}")
    async def open_trader_position(analysis_id: str):
        try:
            pos = await state.trader.open_from_analysis(analysis_id, settings=settings(), force=True)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if pos is None:
            raise HTTPException(409, "Tín hiệu đã được dùng hoặc tài khoản vừa thay đổi")
        return {"position": pos, "state": await state.trader.state()}

    @app.post("/api/trader/close/{pos_id}")
    async def close_trader_position(pos_id: str):
        try:
            closed = await state.trader.close_position(pos_id, reason="MANUAL", settings=settings())
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"position": closed, "state": await state.trader.state()}

    @app.get("/api/preflight/check")
    async def preflight_check():
        current = settings()
        return await run_preflight_checks(
            http=state.http,
            settings=current,
            llm=state.llm,
            env_path=state.env_path,
        )

    @app.post("/api/preflight/install", status_code=202)
    async def preflight_install(body: PreflightInstallRequest):
        current = settings()

        def _after_install(installed_ids: list[str]):
            if "cloudflared" in installed_ids:
                mgr = getattr(state, "remote_manager", None)
                if mgr is not None and mgr.snapshot().get("status") == "missing_cloudflared":
                    mgr.stop()
                    mgr.start()

        try:
            return await state.preflight.start_install(
                body.items,
                http=state.http,
                settings=current,
                llm=state.llm,
                env_path=state.env_path,
                on_after_install=_after_install,
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get("/api/preflight/install/{job_id}")
    async def preflight_install_status(job_id: str):
        job = state.preflight.get_job(job_id)
        if not job:
            raise HTTPException(404, "Không tìm thấy tiến trình cài đặt")
        return job

    @app.get("/api/binance/demo")
    async def get_binance_demo():
        return _demo_status_payload(settings())

    @app.post("/api/binance/demo/test")
    async def test_binance_demo(body: BinanceDemoTestRequest):
        current = settings()
        existing_key, existing_secret = _demo_credentials(current)
        key = (body.api_key or "").strip() or existing_key
        secret = (body.api_secret or "").strip() or existing_secret
        return await _probe_binance_demo(key, secret)

    @app.put("/api/binance/demo")
    async def update_binance_demo(body: BinanceDemoConfigRequest):
        async with settings_lock:
            current = settings()
            existing_key, existing_secret = _demo_credentials(current)
            if body.clear_credentials:
                next_key = ""
                next_secret = ""
            else:
                next_key = (body.api_key or "").strip() if body.api_key is not None and body.api_key.strip() else existing_key
                next_secret = (body.api_secret or "").strip() if body.api_secret is not None and body.api_secret.strip() else existing_secret
                if (body.api_key and body.api_key.strip()) and not next_secret:
                    raise HTTPException(422, "Vui lòng nhập kèm Binance Demo API Secret khi thay đổi API Key")

            # Always keep Binance Demo (testnet) mode; never fall back to fake paper wallet.
            next_mode: Literal["paper", "testnet", "live"] = "testnet"
            next_allow_entries = bool(body.enabled and body.allow_entries and next_key and next_secret)

            check_result = None
            if body.verify and not body.clear_credentials and body.enabled:
                check_result = await _probe_binance_demo(next_key, next_secret)

            if state.env_path is not None:
                persist_env_updates(
                    {
                        "EXECUTION_MODE": next_mode,
                        "ALLOW_TESTNET_ENTRIES": "true" if next_allow_entries else "false",
                        "BINANCE_TESTNET_API_KEY": next_key,
                        "BINANCE_TESTNET_API_SECRET": next_secret,
                    },
                    env_path=state.env_path,
                )

            reconcile_summary = await _apply_execution_runtime(
                execution_mode=next_mode,
                allow_testnet_entries=next_allow_entries,
                testnet_api_key=next_key,
                testnet_api_secret=next_secret,
            )
            payload = _demo_status_payload(settings())
            return {
                **payload,
                "check": check_result,
                "reconcile": reconcile_summary,
            }

    @app.get("/api/settings")
    async def get_settings():
        return output_settings(settings())

    settings_lock = asyncio.Lock()

    @app.put("/api/settings")
    async def update_settings(body: SettingsRequest):
        async with settings_lock:
            prev = settings()
            try:
                current = Settings.model_validate({**prev.model_dump(), **body.model_dump(exclude_none=True)})
            except ValidationError as exc:
                detail = [{k: v for k, v in error.items() if k in {"loc", "msg", "type"}} for error in exc.errors()]
                raise HTTPException(422, detail) from exc
            # URL checks apply only to a URL changed through the API; values from .env or already saved
            # stay usable. Both are already parseable by the Settings validators.
            for field, allowed, message in (
                ("ollama_url", LOCAL_HOSTS, "OLLAMA_URL qua API chỉ cho phép localhost / 127.0.0.1"),
                ("openai_base_url", {"api.openai.com"} | LOCAL_HOSTS,
                 "OPENAI_BASE_URL qua API chỉ cho phép api.openai.com hoặc localhost"),
            ):
                if getattr(current, field) == getattr(prev, field):
                    continue
                url = urlsplit(getattr(current, field))
                if url.hostname not in allowed:
                    raise HTTPException(422, message)
                try:
                    url.port  # urlsplit only validates the port when it is read.
                except ValueError as exc:
                    raise HTTPException(422, f"{field.upper()} có port không hợp lệ") from exc
            state.store.save_settings(current.model_dump(include=set(PUBLIC)))
            open_syms = [p["symbol"] for p in state.store.list_positions(status="OPEN")]
            state.live.set_symbols((*current.watchlist(), *open_syms))
            if getattr(state.broker, "mode", "paper") == "paper":
                state.broker.default_slippage_bps = current.paper_slippage_bps
        return output_settings(current)

    app.mount("/assets", StaticFiles(directory=WEB), name="assets")
    return app


app = create_app()
