import argparse
import asyncio
from contextlib import closing
from datetime import datetime
import logging
import sqlite3
import time

import httpx

from .agents import AgentCouncil, LLMClient
from .archive import CandleArchive
from .binance import ANALYSIS_SYMBOLS, Binance, DataError, MAINNET_URL, TESTNET_URL, analysis_symbol
from .config import Settings
from .decision import MIN_AUTO_TRADE_RR
from .execution import BinanceFuturesBroker, PaperBroker
from .funding import reconcile_wallet
from .live import LocalLiveQuotes
from .market import Market
from .notifications import Telegram
from .pipeline import Pipeline
from .sleeves import sleeve_for_symbol
from .store import Store
from .trader import Trader

log = logging.getLogger("lca.monitor")
DEFAULT_INTERVAL = 600


def _load_effective_settings(base: Settings, store: Store) -> Settings:
    try:
        return Settings.model_validate({**base.model_dump(), **store.settings()})
    except (ValueError, TypeError):
        return base


async def run_cycle(symbols, store, market, pipeline, telegram, base_settings, trader=None, progress=None):
    settings = _load_effective_settings(base_settings, store)
    updates = {"min_rr": max(settings.min_rr, MIN_AUTO_TRADE_RR)}
    settings = settings.model_copy(update=updates)
    if trader is not None:
        try:
            await trader.sync_positions(settings=settings)
        except Exception:
            log.exception("Trader sync_positions failed")

    if progress is not None:
        progress["results"] = []
        progress["current"] = None
    universe = await market.universe()
    requested = settings.watchlist() if symbols is None else symbols
    selected = [symbol for symbol in requested if symbol in universe]

    now_str = datetime.now().strftime("%H:%M %d/%m")
    model_label = settings.active_ai_model() if hasattr(settings, "active_ai_model") else "Deterministic Core"
    store.add_log("SYSTEM", "MONITOR", f"Bắt đầu vòng quét {len(selected)} mã · {', '.join(selected) or 'Không có mã hợp lệ'} · {model_label}")

    scanned = 0
    candidates = 0
    analyzed = 0
    signals_sent = 0
    deduplicated = 0
    pending_signals = 0
    rotation_ctx = None
    if selected and hasattr(market, "rotation"):
        try:
            rotation_ctx = await market.rotation()
        except Exception:
            rotation_ctx = None
    sleeves_cfg = store.get_sleeves() if hasattr(store, "get_sleeves") else None

    for sym in selected:
        try:
            sym_settings = settings
            sym_sleeve = None
            if sleeves_cfg:
                s_key, sleeve_cfg = sleeve_for_symbol(sleeves_cfg, sym)
                if sleeve_cfg and sleeve_cfg.get("enabled") and hasattr(settings, "model_copy"):
                    sym_sleeve = s_key
                    sym_settings = settings.model_copy(update={
                        "trading_style": sleeve_cfg["trading_style"],
                        "min_rr": max(settings.min_rr, sleeve_cfg["min_rr"]),
                    })
            options = {}
            if isinstance(pipeline, Pipeline):
                options["sleeve"] = sym_sleeve
            elif sym_sleeve:
                options["sleeve"] = sym_sleeve
            if rotation_ctx:
                options["rotation"] = rotation_ctx
            if progress is not None:
                current = {
                    "symbol": sym,
                    "step": "Đang lấy dữ liệu",
                    "started_at": time.time_ns() // 1_000_000,
                }
                progress["current"] = current

                def update_step(steps):
                    step = steps[-1]
                    current["methods"] = {
                        item["id"].split(":")[1]: {"state": item["status"], "output": item["summary"]}
                        for item in steps if item.get("kind") == "method"
                    }
                    current["trace"] = [dict(item) for item in steps if item.get("kind") != "method"]
                    current["step"] = step["title"]
                    current["output"] = step.get("summary", "")

                options["on_step"] = update_step
            result = await pipeline.analyze(sym, sym_settings, universe=universe, periodic=True, **options)
            scanned += bool(result.get("snapshot"))
            candidates += bool(result.get("plans"))
            analyzed += bool(result.get("snapshot"))
            direction = result["decision"]["direction"]
            row = {
                "symbol": sym,
                "id": result.get("id"),
                "direction": direction,
                "decision_mode": result.get("decision_mode"),
                "model": result.get("model"),
                "regime": (result.get("regime") or {}).get("regime"),
                "risk_reward": result["decision"].get("risk_reward"),
                "confidence": result["decision"].get("confidence"),
                "plans_count": len(result.get("plans") or {}),
                "duration_ms": result.get("duration_ms"),
                "summary": result.get("summary") or "; ".join(result["decision"].get("unresolved_issues") or []),
                "expires_at": result["decision"].get("expires_at"),
                "telegram": "pending",
            }
            if progress is not None:
                progress["results"].append(row)
            if telegram is not None:
                row["telegram"] = "failed"
                status = await telegram.analysis(settings, result, dedup=True)
                row["telegram"] = status
                signals_sent += status == "sent"
                deduplicated += status == "deduplicated"
            else:
                row["telegram"] = "disabled"
            if direction in ("LONG", "SHORT"):
                pending_signals += 1
                store.add_log(sym, "TRADER", f"Tín hiệu {direction} chờ kiểm tra nến xác nhận 15m trước khi khớp theo mark price WebSocket")
                if trader is not None:
                    try:
                        await trader.process_pending(settings, (sym,))
                    except Exception:
                        log.exception("Trader immediate process_pending failed")
            if trader is not None:
                try:
                    await trader.sync_positions(settings=settings)
                except Exception:
                    log.exception("Trader sync_positions failed")
        except Exception:
            if progress is not None and not any(row["symbol"] == sym for row in progress["results"]):
                progress["results"].append({"symbol": sym, "error": "Phân tích thất bại"})
            log.exception("Monitor analyze error on %s", sym)
        finally:
            if progress is not None:
                progress["current"] = None

    summary_line = (
        f"Quét xong {scanned}/{len(selected)} mã · "
        f"Phân tích hoàn tất: {analyzed}/{len(selected)}"
        + f" · Setup đạt R/R: {candidates} · "
        f"Tín hiệu Tele đã gửi: {signals_sent}"
        + (f" · Lọc trùng Tele: {deduplicated}" if deduplicated else "")
        + f" · Tín hiệu chờ xác nhận: {pending_signals}"
    )
    store.add_log("SYSTEM", "MONITOR", summary_line)
    print(f"[{now_str}] {summary_line}", flush=True)
    return {
        "scanned": scanned,
        "analyzed": analyzed,
        "candidates": candidates,
        "signals": signals_sent,
        "deduplicated": deduplicated,
        "pending": pending_signals,
    }


async def watch_entries(trader, store, settings, symbols, status, live_quotes=None):
    store.add_log("SYSTEM", "TRADER", "Theo dõi tín hiệu mỗi 1 giây · xác nhận nến 15m, theo dõi SL/TP và can thiệp lệnh mở")
    reconcile_needed = False
    reconcile_retry_after = 0.0
    reconcile_backoff = 1.0
    while True:
        try:
            eff = _load_effective_settings(settings, store)
            active_symbols = eff.watchlist() if symbols is None else symbols
            if live_quotes is not None and hasattr(live_quotes, "set_symbols"):
                open_symbols = (pos["symbol"] for pos in store.list_positions(status="OPEN"))
                live_quotes.set_symbols((*active_symbols, *open_symbols))
            if hasattr(trader, "consume_exchange_reconcile_request") and await trader.consume_exchange_reconcile_request():
                reconcile_needed = True
                reconcile_retry_after = 0.0
                reconcile_backoff = 1.0
            if reconcile_needed and time.monotonic() >= reconcile_retry_after:
                try:
                    rec_report = await trader.reconcile_exchange(settings=eff)
                    pending_cleanups = isinstance(rec_report, dict) and (
                        bool(rec_report.get("pending_order_cleanups_count"))
                        or bool(rec_report.get("pending_order_cleanups"))
                    )
                    if pending_cleanups:
                        reconcile_needed = True
                        reconcile_retry_after = time.monotonic() + reconcile_backoff
                        reconcile_backoff = min(reconcile_backoff * 2.0, 30.0)
                    else:
                        reconcile_needed = False
                        reconcile_backoff = 1.0
                except Exception:
                    log.exception("Private User Data event reconciliation failed")
                    reconcile_retry_after = time.monotonic() + reconcile_backoff
                    reconcile_backoff = min(reconcile_backoff * 2.0, 30.0)
            sync_result = await trader.sync_positions(settings=eff)
            closed_now = sync_result[1] if isinstance(sync_result, tuple) and len(sync_result) == 2 else ()
            await trader.process_pending(eff, active_symbols)
            if hasattr(trader, "publish_state"):
                await trader.publish_state(closed_now=closed_now)
            status["last_wallet_check"] = time.time_ns() // 1_000_000
        except Exception:
            log.exception("Không kiểm tra được tín hiệu hoặc vị thế realtime")
        await asyncio.sleep(1)


async def run_automation(symbols, store, market, pipeline, telegram, settings, trader,
                         status, *, interval=None, once=False, live_quotes=None, trigger_event=None):
    # A separate SQLite file holds the process lock without blocking wallet transactions.
    with closing(sqlite3.connect(str(settings.db.resolve()) + ".monitor.sqlite3", timeout=0)) as lock:
        while True:
            try:
                lock.execute("BEGIN IMMEDIATE")
                break
            except sqlite3.OperationalError as exc:
                if getattr(exc, "sqlite_errorcode", None) != sqlite3.SQLITE_BUSY:
                    raise
                status["state"] = "standby"
                if once:
                    raise RuntimeError("Một Monitor khác đang quản lý ví này") from exc
                await asyncio.sleep(5)

        status["state"] = "running"
        skip_first_reconcile = False
        if not once and getattr(getattr(trader, "broker", None), "mode", "paper") != "paper":
            eff_boot = _load_effective_settings(settings, store)
            try:
                await trader.reconcile_exchange(settings=eff_boot)
                status.pop("exchange_sync_error", None)
                skip_first_reconcile = True
            except Exception as exc:
                status["exchange_sync_error"] = type(exc).__name__
                log.exception("Initial exchange reconciliation failed")
        watcher = None if once else asyncio.create_task(
            watch_entries(trader, store, settings, symbols, status, live_quotes=live_quotes)
        )
        try:
            while True:
                eff = _load_effective_settings(settings, store)
                eff_interval = int(interval if interval is not None else getattr(eff, "monitor_interval_seconds", DEFAULT_INTERVAL))
                status["interval_seconds"] = eff_interval
                selected = eff.watchlist() if symbols is None else symbols
                started = time.monotonic()
                status["next_cycle_at"] = None
                status["last_cycle_started"] = time.time_ns() // 1_000_000
                status["cycle_running"] = True
                status["results"] = []
                status["current"] = None
                try:
                    if getattr(getattr(trader, "broker", None), "mode", "paper") == "paper":
                        try:
                            await reconcile_wallet(
                                market.client,
                                store,
                                time.time_ns() // 1_000_000,
                                lock=getattr(trader, "_exec_lock", None),
                                on_updated=getattr(trader, "invalidate_cache", None),
                            )
                            status.pop("funding_error", None)
                        except Exception as exc:
                            status["funding_error"] = type(exc).__name__
                            log.exception("Funding reconciliation failed")
                    elif skip_first_reconcile:
                        skip_first_reconcile = False
                    else:
                        try:
                            await trader.reconcile_exchange(settings=eff)
                            status.pop("exchange_sync_error", None)
                        except Exception as exc:
                            status["exchange_sync_error"] = type(exc).__name__
                            log.exception("Exchange reconciliation failed")
                    summary = await run_cycle(selected, store, market, pipeline, telegram, settings,
                                              trader=trader if once else None, progress=status)
                    status["last_cycle"] = summary
                    if market.futures_archive is not None:
                        try:
                            now = await market.client.clock()
                            end = now // 900_000 * 900_000 - 1
                            for symbol in selected:
                                await market.futures_archive.collect_mark(market.client, symbol, end)
                            status.pop("mark_archive_error", None)
                        except Exception as exc:
                            status["mark_archive_error"] = type(exc).__name__
                            log.exception("Mark price archive sync failed")
                    status["last_cycle_finished"] = time.time_ns() // 1_000_000
                    status.pop("cycle_error", None)
                except Exception as exc:
                    status["cycle_error"] = type(exc).__name__
                    log.exception("Monitor cycle failed")
                finally:
                    status["cycle_running"] = False
                if once:
                    await trader.process_pending(eff, selected)
                    return
                delay = max(0, eff_interval - (time.monotonic() - started))
                status["next_cycle_at"] = int((time.time() + delay) * 1000)
                if trigger_event is not None:
                    try:
                        await asyncio.wait_for(trigger_event.wait(), timeout=delay)
                    except TimeoutError:
                        pass
                    trigger_event.clear()
                else:
                    await asyncio.sleep(delay)
        finally:
            if watcher is not None:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)
            status["state"] = "stopped"


def build_broker(http: httpx.AsyncClient, market_client: Binance, settings: Settings):
    if settings.execution_mode == "paper":
        return PaperBroker(market_client, slippage_bps=settings.paper_slippage_bps)
    api_key, api_secret = settings.active_binance_credentials()
    trade_url = TESTNET_URL if settings.execution_mode == "testnet" else MAINNET_URL
    exec_client = Binance(http, base_url=trade_url, api_key=api_key, api_secret=api_secret)
    return BinanceFuturesBroker(
        exec_client,
        mode=settings.execution_mode,
        live_trading_armed=settings.live_trading_armed,
        # Live entries stay blocked until the execution layer has passed testnet verification.
        # Closing and protecting existing positions remains available in every mode.
        entries_enabled=settings.execution_mode == "testnet" and settings.allow_testnet_entries,
    )


async def main():
    parser = argparse.ArgumentParser(description="Local Crypto Trading Bot monitor")
    parser.add_argument("--symbols", default="", help="Optional comma-separated symbols (default: WATCHLIST_SYMBOLS)")
    parser.add_argument("--interval", type=int, default=None, help="Interval in seconds (default from settings)")
    parser.add_argument("--once", action="store_true", help="Run a single cycle and exit")
    args = parser.parse_args()

    try:
        fixed = tuple(analysis_symbol(symbol) for symbol in args.symbols.split(",") if symbol.strip()) if args.symbols else None
    except DataError as exc:
        parser.error(str(exc))
    base = Settings.load()
    store = Store(base.db)

    async with httpx.AsyncClient(timeout=15, trust_env=False) as http:
        network = "testnet" if base.execution_mode == "testnet" else "mainnet"
        market_url = TESTNET_URL if network == "testnet" else MAINNET_URL
        client = Binance(http, base_url=market_url)
        market = Market(client, CandleArchive(store, network=network))
        telegram = Telegram(http, store)
        pipeline = Pipeline(market, store, agent_council=AgentCouncil(LLMClient(http, store)))
        broker = build_broker(http, client, base)
        trader = Trader(
            client, store, telegram, live_quotes=LocalLiveQuotes(http),
            broker=broker, archive=market.archive, require_initial_reconcile=True,
        )

        await run_automation(fixed, store, market, pipeline, telegram, base, trader, {},
                             interval=args.interval, once=args.once)


if __name__ == "__main__":
    asyncio.run(main())
