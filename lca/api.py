import asyncio
import logging
import time
from collections import OrderedDict
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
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
from .model_setup import catalog, hardware, installed_details, installed_models, recommendations
from .regime import detect_regime, filter_plans_by_regime
from .risk import evaluate_circuit_breaker
from .decision import plans
from .agents import MODEL_TEST_SNAPSHOT, ANALYST, AgentError, Thesis, Ollama, active_model_label, check_agy_cli, list_agy_models
from .backtest import Backtester, BacktestSpec
from .archive import CandleArchive
from .binance import ANALYSIS_SYMBOLS, Binance, DataError, INTERVALS, VENUE, analysis_symbol, normalize_symbol
from .contract_scanner import scan_contracts
from .calibration import CalibrationRequest, fit_calibration
from .config import Settings
from .indicators import indicators, normalize
from .live import LiveQuotes
from .live_monitor import LiveMonitor, parse_depth_symbols
from .market import Market, TIMEFRAMES
from .monitor import run_automation
from .notifications import Telegram
from .pipeline import Pipeline
from .scanner import Scanner
from .skills import NAME, Skills
from .store import Store
from .trader import Trader, TraderConfigRequest
from .trader_backup import MAX_BACKUP_BYTES, TraderBackup

WEB = Path(__file__).parent / "web"
log = logging.getLogger("lca")
PUBLIC = ("ai_provider", "ollama_url", "ollama_model", "ollama_timeout",
          "agy_bin", "agy_model", "agy_effort", "agy_timeout",
          "scan_min_quote_volume", "scan_max_symbols", "scan_ai_limit", "min_rr",
          "monitor_skip_no_setup", "telegram_notify_no_trade")
CoreInterval = Literal["15m", "1h", "4h", "1d"]
RawInterval = Literal["1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d", "3d", "1w", "1M"]


def indicator_summary(candles):
    last = candles[-1]
    fields = indicators(candles)
    interval_data = {key: fields[key] for key in ("close", "volume", "ema20", "ema50", "ema200", "rsi14",
                                                  "macd", "macd_signal", "atr14", "volume_sma20", "volume_ratio")}
    interval_data.update(open=last.open, high=last.high, low=last.low, macd_hist=fields["macd_histogram"],
                         support20=fields["support"], resistance20=fields["resistance"])
    return {"status": "ok", "rows": len(candles),
            "timestamp": datetime.fromtimestamp(last.start / 1000, timezone.utc).isoformat(),
            "interval_data": interval_data}


class AnalysisRequest(BaseModel):
    symbol: str = Field(default=ANALYSIS_SYMBOLS[0], max_length=24)
    notify: bool = False

    @field_validator("symbol")
    @classmethod
    def allowed_symbol(cls, value: str) -> str:
        return analysis_symbol(value)


class ScanRequest(BaseModel):
    scope: Literal["watchlist", "perpetual"] = "watchlist"
    contract_limit: int = Field(default=20, ge=1, le=100)
    notify: bool = False
    ai_limit: int | None = Field(default=None, ge=0, le=5)


class SkillRequest(BaseModel):
    text: str = Field(max_length=12_000)
    enabled: bool = True


class Flag(BaseModel):
    enabled: bool | None = None
    notify_analysis: bool | None = None
    notify_trader: bool | None = None


class SettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ai_provider: Literal["ollama", "agy"] | None = None
    ollama_url: str | None = None
    ollama_model: str | None = None
    ollama_timeout: int | None = None
    agy_bin: str | None = None
    agy_model: str | None = None
    agy_effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None
    agy_timeout: int | None = None
    scan_min_quote_volume: float | None = None
    scan_max_symbols: int | None = None
    scan_ai_limit: int | None = None
    min_rr: float | None = None
    monitor_skip_no_setup: bool | None = None
    telegram_notify_no_trade: bool | None = None


def create_app(config=None, transport=None, binance_interval=0.45):
    @asynccontextmanager
    async def lifespan(app):
        state = app.state
        state.base = config or Settings.load()
        state.store = Store(state.base.db)
        state.skills = Skills(state.base.skills, state.store)
        state.locks = {name: asyncio.Lock() for name in ("scan", "analysis", "backtest")}
        state.jobs = OrderedDict()
        state.job_tasks = set()
        async with httpx.AsyncClient(timeout=12, trust_env=False, transport=transport) as http:
            state.binance = Binance(http, min_interval=binance_interval)
            state.market = Market(state.binance, CandleArchive(state.store))
            state.agents = Ollama(http, state.store)
            state.telegram = Telegram(http, state.store)
            state.pipeline = Pipeline(state.market, state.agents, state.skills, state.store)
            state.scanner = Scanner(state.market, state.pipeline, state.telegram, state.store)
            state.backtester = Backtester(state.binance, state.store)
            state.live = LiveQuotes()
            state.live_monitor = LiveMonitor(
                http,
                log_dir=state.base.live_log_dir,
                depth_symbols=parse_depth_symbols(state.base.live_depth_symbols),
                latency_window=state.base.live_latency_window,
                csv_enabled=state.base.live_csv_enabled,
            )
            state.trader = Trader(state.binance, state.store, state.telegram, live_quotes=state.live)
            live_task = asyncio.create_task(state.live.run()) if transport is None else None
            state.automation = {"state": "inactive", "last_wallet_check": None, "last_cycle_started": None}
            worker = None
            if transport is None:
                state.live_monitor.start()
                worker = asyncio.create_task(run_automation(
                    ANALYSIS_SYMBOLS, state.store, state.market, state.pipeline, state.telegram,
                    state.base, state.trader, state.automation,
                ))
            try:
                yield
            finally:
                if worker is not None:
                    worker.cancel()
                    await asyncio.gather(worker, return_exceptions=True)
                try:
                    await state.live_monitor.stop()
                finally:
                    if live_task is not None:
                        live_task.cancel()
                        await asyncio.gather(live_task, return_exceptions=True)
                    for task in list(state.job_tasks):
                        task.cancel()
                    if state.job_tasks:
                        await asyncio.gather(*state.job_tasks, return_exceptions=True)

    app = FastAPI(title="Local Crypto Analyst", version=__version__, lifespan=lifespan)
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
        return {**current.model_dump(include=set(PUBLIC)),
                "telegram_configured": bool(current.telegram_token and current.telegram_chat_id)}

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
        job = {"id": job_id, "kind": kind, "status": "running",
               "started_at": time.time_ns() // 1_000_000, "finished_at": None,
               "steps": [], "result": None, "error": None}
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
        return {"status": "ok", "sqlite": "ok"}

    @app.get("/api/system")
    async def system():
        return {"venue": VENUE, "timeframes": TIMEFRAMES, "settings": output_settings(settings())}

    @app.get("/api/system/connectivity")
    async def connectivity():
        async def binance_status():
            try:
                remote = await state.binance.clock()
                return {"status": "ok", "server_time": remote,
                        "clock_offset_ms": remote - time.time_ns() // 1_000_000}
            except (DataError, ValueError, KeyError, TypeError) as exc:
                return {"status": "unavailable", "detail": str(exc) if isinstance(exc, DataError)
                        else "Timestamp Binance không hợp lệ"}

        async def ollama_status():
            current = settings()
            try:
                response = await state.agents.http.get(current.ollama_url + "/api/tags", timeout=5)
                response.raise_for_status()
                models = [item["name"] for item in response.json()["models"]]
                return {"status": "ok" if current.ollama_model in models else "model_missing", "models": models}
            except (httpx.HTTPError, ValueError, KeyError, TypeError):
                return {"status": "unavailable"}

        async def agy_status():
            current = settings()
            return await check_agy_cli(current.agy_bin)

        binance, ollama, agy = await asyncio.gather(binance_status(), ollama_status(), agy_status())
        current = settings()
        return {
            "active_provider": current.ai_provider,
            "active_model": active_model_label(current),
            "binance": binance,
            "ollama": ollama,
            "agy": agy,
        }

    @app.get("/api/system/agy-models")
    async def agy_models():
        current = settings()
        try:
            return {"models": await list_agy_models(current.agy_bin)}
        except AgentError as exc:
            raise HTTPException(503, str(exc)) from exc

    def local_settings(url):
        current = settings()
        if url is None:
            return current
        try:
            return Settings.model_validate({**current.model_dump(), "ollama_url": url})
        except ValidationError as exc:
            raise HTTPException(422, "Địa chỉ Ollama phải trỏ về máy đang chạy ứng dụng.") from exc

    @app.get("/api/system/local-models")
    async def local_models(url: str | None = None):
        current = local_settings(url)
        machine = await asyncio.to_thread(hardware)
        try:
            models = await installed_models(state.agents.http, current.ollama_url)
            error = None
        except ValueError as exc:
            models, error = [], str(exc)
        details, reg_catalog = await asyncio.gather(
            installed_details(state.agents.http, current.ollama_url, models, machine) if models else asyncio.sleep(0, result=[]),
            catalog(state.agents.http),
        )
        return {"hardware": machine, "models": models, "installed_details": details, "error": error,
                "recommendations": recommendations(machine, models, reg_catalog)}

    @app.post("/api/system/test-local-model")
    async def test_local_model(model: str = Query(min_length=1, max_length=120), url: str | None = None):
        current = local_settings(url)
        try:
            installed = await installed_models(state.agents.http, current.ollama_url)
        except ValueError as exc:
            raise HTTPException(503, str(exc)) from exc
        if model not in installed:
            raise HTTPException(422, "Chọn một model local đã cài trong Ollama.")
        selected = current.model_copy(update={"ai_provider": "ollama", "ollama_model": model})
        started = time.monotonic()
        try:
            reply = await state.agents.chat(selected, Thesis, ANALYST, MODEL_TEST_SNAPSHOT)
        except AgentError as exc:
            raise HTTPException(502, str(exc)) from exc
        passed = (reply.direction == "NO TRADE" and reply.plan_id is None
                  and set(reply.supporting_evidence) <= {"DATA_STALE"})
        return {"model": model, "passed": passed, "seconds": round(time.monotonic() - started, 2),
                "direction": reply.direction}

    @app.post("/api/system/test-agy-model")
    async def test_agy_model(
        model: str = Query(min_length=1, max_length=120),
        effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None,
    ):
        current = settings()
        available = {item["id"] for item in await list_agy_models(current.agy_bin)}
        if model not in available:
            raise HTTPException(422, "Chọn một model hợp lệ từ danh sách Agy CLI.")
        updates = {"ai_provider": "agy", "agy_model": model}
        if effort is not None:
            updates["agy_effort"] = effort
        selected = current.model_copy(update=updates)
        started = time.monotonic()
        try:
            reply = await state.agents.chat(selected, Thesis, ANALYST, MODEL_TEST_SNAPSHOT)
        except AgentError as exc:
            raise HTTPException(502, str(exc)) from exc
        passed = (reply.direction == "NO TRADE" and reply.plan_id is None
                  and set(reply.supporting_evidence) <= {"DATA_STALE"})
        return {"model": model, "passed": passed, "seconds": round(time.monotonic() - started, 2),
                "direction": reply.direction}

    @app.get("/api/market/overview")
    async def overview():
        async def quote(symbol):
            try:
                data = await state.market.snapshot(symbol, include_futures=False, interval="15m")
                frame = data["timeframes"]["15m"]
                return {"symbol": symbol, "as_of": data["as_of"], **frame["indicators"],
                        "last_closed_at": frame["last_closed_at"]}
            except (DataError, KeyError, ValueError, TypeError):
                return {"symbol": symbol, "error": "Không có dữ liệu Binance hợp lệ"}

        ticks = await asyncio.gather(*(quote(symbol) for symbol in ANALYSIS_SYMBOLS))
        return {"venue": VENUE, "markets": ticks}

    @app.get("/api/market/live")
    async def market_live():
        return state.live.snapshot()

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
        return {**state.automation, "symbols": ANALYSIS_SYMBOLS,
                "open_symbols": [p["symbol"] for p in state.store.list_positions(status="OPEN")],
                "auto_trade": state.store.trader_account()["auto_trade"]}

    @app.get("/api/risk/status")
    async def risk_status():
        open_positions = await state.trader.value_open_positions()
        now = time.time_ns() // 1_000_000
        return evaluate_circuit_breaker(state.store.trader_account(), open_positions,
                                        closed_stats=state.store.closed_stats(now), now_ms=now)

    @app.get("/api/live-monitor/health")
    async def live_monitor_health():
        stats = state.live_monitor.public_stats()
        return {
            "ok": stats["csv_error"] is None,
            "market_connected": stats["market_connected"],
            "symbols_count": stats["symbols_count"],
            "stats": stats,
        }

    @app.get("/api/live-monitor/snapshot")
    async def live_monitor_snapshot():
        return state.live_monitor.snapshot()

    @app.get("/api/live-monitor/csv/files")
    async def live_monitor_csv_files():
        return {
            "dir": str(state.live_monitor.log_dir),
            "csv_rows": state.live_monitor.stats["csv_rows"],
            "files": state.live_monitor.list_csv_files(),
        }

    @app.get("/api/live-monitor/csv/latest")
    async def live_monitor_csv_latest():
        latest = state.live_monitor.latest_csv()
        if not latest:
            raise HTTPException(404, "Chưa có file CSV log. Hãy để Live Monitor chạy vài giây.")
        return FileResponse(latest, filename=latest.name, media_type="text/csv")

    @app.get("/api/live-monitor/csv/{filename}")
    async def live_monitor_csv_download(filename: str):
        path = state.live_monitor.csv_file(filename)
        if not path:
            raise HTTPException(404, "Không tìm thấy file CSV yêu cầu.")
        return FileResponse(path, filename=path.name, media_type="text/csv")

    def _valid_ws_origin(websocket: WebSocket) -> bool:
        scheme = "https" if websocket.url.scheme == "wss" else "http"
        expected = f"{scheme}://{websocket.headers.get('host', '')}"
        return websocket.headers.getlist("origin") == [expected]

    @app.websocket("/ws/live-monitor")
    async def live_monitor_ws(websocket: WebSocket):
        if not _valid_ws_origin(websocket):
            await websocket.close(code=1008)
            return
        await websocket.accept()
        await state.live_monitor.serve_client(websocket)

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
            result["notification"] = await state.telegram.analysis(current, result)
        return result

    @app.post("/api/analysis")
    async def analyze(body: AnalysisRequest):
        current = settings()
        return await run_single("analysis", _run_analysis, body, current)

    @app.post("/api/calibration/fit")
    async def calibrate(body: CalibrationRequest):
        try:
            return fit_calibration(body)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    def scan_operation(body):
        current = settings()
        if body.scope == "perpetual":
            if body.notify or body.ai_limit:
                raise HTTPException(422, "Quét toàn thị trường chỉ hỗ trợ xếp hạng kỹ thuật")
            return ("scan",), scan_contracts, state.market, state.store, current.scan_min_quote_volume, body.contract_limit
        if body.ai_limit is not None:
            current = current.model_copy(update={"scan_ai_limit": min(body.ai_limit, len(ANALYSIS_SYMBOLS))})
        locks = ("scan", "analysis") if current.scan_ai_limit > 0 else ("scan",)
        return locks, state.scanner.scan, current, body.notify

    @app.post("/api/scanner")
    async def scan(body: ScanRequest):
        return await run_single(*scan_operation(body))

    @app.post("/api/jobs/analysis", status_code=202)
    async def start_analysis_job(body: AnalysisRequest):
        current = settings()
        return await start_job("analysis", ("analysis",), _run_analysis, body, current)

    @app.post("/api/jobs/scanner", status_code=202)
    async def start_scanner_job(body: ScanRequest):
        return await start_job("scan", *scan_operation(body))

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
    async def history(kind: Literal["analysis", "scan", "backtest", "alert", "analyst_benchmark"] = "analysis",
                      limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0),
                      symbol: str = Query("", max_length=24)):
        return state.store.history(kind, limit, offset, symbol=symbol)

    @app.get("/api/history/{record_id}")
    async def history_detail(record_id: str):
        record = state.store.get(record_id)
        if not record:
            raise HTTPException(404, "Không tìm thấy bản ghi")
        if record["kind"] == "analysis":
            record["execution"] = state.store.executions([record_id]).get(record_id)
            record["turns"] = state.store.session_turns(record["payload"].get("agent_session"))
        return record

    @app.get("/api/agent-turns")
    async def agent_turns(before: int = Query(2**63 - 1, ge=1, le=2**63 - 1),
                          prompt_sha256: str | None = Query(None, pattern=r"^[a-f0-9]{64}$")):
        return state.store.agent_turns(before, 30, prompt_sha256)

    @app.get("/api/agent-turns/{turn_id}")
    async def agent_turn(turn_id: int):
        transcript = state.store.agent_transcript(turn_id)
        if transcript is None:
            raise HTTPException(404, "Không tìm thấy lượt trao đổi.")
        return transcript

    @app.get("/api/logs")
    async def get_logs(symbol: str = Query("", max_length=24), limit: int = Query(150, ge=1, le=500)):
        return state.store.list_logs(symbol=symbol, limit=limit)

    @app.delete("/api/logs", status_code=204)
    async def delete_logs():
        state.store.clear_logs()

    @app.get("/api/skills")
    async def list_skills():
        return state.skills.all()

    @app.put("/api/skills/{name}")
    async def write_skill(name: str, body: SkillRequest):
        try:
            return state.skills.write(name, body.text, body.enabled)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.patch("/api/skills/{name}")
    async def flag_skill(name: str, body: Flag):
        if not NAME.fullmatch(name) or not any(item["name"] == name for item in state.skills.all()):
            raise HTTPException(404, "Không tìm thấy Skill")
        state.store.set_skill_flag(name, body.enabled)
        return {"name": name, "enabled": body.enabled}

    @app.delete("/api/skills/{name}", status_code=204)
    async def remove_skill(name: str):
        try:
            state.skills.remove(name)
        except FileNotFoundError as exc:
            raise HTTPException(404, "Không tìm thấy bản tùy chỉnh") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/api/settings")
    async def get_settings():
        return output_settings(settings())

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
        return await state.trader.state(max_age=0.75)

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
            state.store.restore_trader(backup)
            state.trader.invalidate_cache()
        return backup.summary()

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

    @app.put("/api/settings")
    async def update_settings(body: SettingsRequest):
        try:
            current = Settings.model_validate({**settings().model_dump(), **body.model_dump(exclude_none=True)})
        except ValidationError as exc:
            detail = [{k: v for k, v in error.items() if k in {"loc", "msg", "type"}} for error in exc.errors()]
            raise HTTPException(422, detail) from exc
        state.store.save_settings(current.model_dump(include=set(PUBLIC)))
        return output_settings(current)

    @app.get("/health", tags=["Phase 2"])
    async def previous_health():
        await health()
        return {"status": "ok", "app": app.title, "version": app.version}

    @app.get("/api/v1/system", tags=["Phase 2"])
    async def previous_system():
        return {"app_name": app.title, "environment": "local", "market_data": VENUE,
                "ai_runtime": "Ollama", "configured_model": settings().ollama_model,
                "execution_mode": "read-only / alert-only", "live_trading_enabled": False}

    @app.get("/api/v1/market/price/{symbol}", tags=["Phase 2"])
    async def previous_price(symbol: str):
        return await state.binance.get("/fapi/v1/premiumIndex", symbol=normalize_symbol(symbol))

    @app.get("/api/v1/market/klines/{symbol}", tags=["Phase 2"])
    async def previous_klines(symbol: str, interval: RawInterval = "1h", limit: int = Query(100, ge=1, le=1500)):
        return await state.binance.get("/fapi/v1/klines", symbol=normalize_symbol(symbol), interval=interval, limit=limit)

    async def summary_at(symbol, interval, limit, as_of):
        step = INTERVALS[interval]
        rows = await state.binance.candles(symbol, interval, limit=limit, endTime=as_of // step * step - 1)
        if not rows:
            return {"status": "empty", "rows": 0}
        candles, _ = normalize(rows, interval, as_of)
        return indicator_summary(candles)

    @app.get("/api/v1/analysis/indicators/{symbol}", tags=["Phase 2"])
    async def previous_indicators(symbol: str, interval: CoreInterval = "1h", limit: int = Query(300, ge=1, le=1500)):
        return await summary_at(analysis_symbol(symbol), interval, limit, await state.binance.clock())

    @app.get("/api/v1/analysis/multi-timeframe/{symbol}", tags=["Phase 2"])
    async def previous_multi_timeframe(symbol: str):
        symbol = analysis_symbol(symbol)
        as_of = await state.binance.clock()
        frames = await asyncio.gather(*(summary_at(symbol, interval, 300, as_of)
                                        for interval in TIMEFRAMES), return_exceptions=True)
        return {"symbol": symbol, "timeframes": {
            interval: {"status": "error", "message": str(frame)} if isinstance(frame, DataError)
            else {"status": "error", "message": "Dữ liệu không hợp lệ"} if isinstance(frame, Exception)
            else frame for interval, frame in zip(TIMEFRAMES, frames)
        }}

    app.mount("/assets", StaticFiles(directory=WEB), name="assets")
    return app


app = create_app()
