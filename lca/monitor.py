import argparse
import asyncio
from datetime import datetime
import logging
import time

import httpx

from .agents import Ollama, active_model_label
from .binance import ANALYSIS_SYMBOLS, Binance, DataError, analysis_symbol
from .config import Settings
from .market import Market
from .live import LocalLiveQuotes
from .notifications import Telegram
from .pipeline import Pipeline
from .skills import Skills
from .store import Store
from .trader import MIN_AUTO_TRADE_RR, Trader

log = logging.getLogger("lca.monitor")
MONITOR_MODEL = "qwen3:8b"


def _load_effective_settings(base: Settings, store: Store) -> Settings:
    try:
        return Settings.model_validate({**base.model_dump(), **store.settings()})
    except (ValueError, TypeError):
        return base


async def run_cycle(symbols, store, market, pipeline, telegram, base_settings, trader=None):
    settings = _load_effective_settings(base_settings, store)
    updates = {"min_rr": max(settings.min_rr, MIN_AUTO_TRADE_RR)}
    if settings.ai_provider == "ollama":
        updates["ollama_model"] = MONITOR_MODEL
    settings = settings.model_copy(update=updates)
    if trader is not None:
        try:
            await trader.sync_positions(settings=settings)
        except Exception:
            log.exception("Trader sync_positions failed")

    universe = await market.universe()
    requested = ANALYSIS_SYMBOLS if symbols is None else symbols
    selected = [symbol for symbol in ANALYSIS_SYMBOLS if symbol in requested and symbol in universe]

    now_str = datetime.now().strftime("%H:%M %d/%m")
    store.add_log("SYSTEM", "MONITOR", f"Bắt đầu vòng quét {len(selected)} mã · {', '.join(selected) or 'Không có mã hợp lệ'} · {active_model_label(settings)}")

    scanned = 0
    candidates = 0
    analyzed = 0
    skipped_ai = 0
    signals_sent = 0
    pending_signals = 0

    for sym in selected:
        try:
            result = await pipeline.analyze(sym, settings, universe=universe, periodic=True)
            scanned += bool(result.get("snapshot"))
            candidates += bool(result.get("plans"))
            attempts = result.get("attempts") or []
            analyzed += bool(attempts and attempts[-1].get("reviewer"))
            skipped_ai += bool(result.get("snapshot") and not result.get("plans") and not attempts)
            direction = result["decision"]["direction"]
            if direction in ("LONG", "SHORT"):
                pending_signals += 1
                store.add_log(sym, "TRADER", f"Tín hiệu {direction} chờ kiểm tra nến xác nhận 15m trước khi khớp theo mark price WebSocket")
                if trader is not None:
                    try:
                        await trader.process_pending(settings, (sym,))
                    except Exception:
                        log.exception("Trader immediate process_pending failed")
                status = await telegram.analysis(settings, result)
                signals_sent += status == "sent"
            if trader is not None:
                try:
                    await trader.sync_positions(settings=settings)
                except Exception:
                    log.exception("Trader sync_positions failed")
        except Exception:
            log.exception("Monitor analyze error on %s", sym)

    summary_line = (
        f"Quét xong {scanned}/{len(selected)} mã · "
        f"Phân tích AI hoàn tất: {analyzed}/{len(selected)}"
        + (f" · Bỏ qua AI: {skipped_ai}" if skipped_ai else "")
        + f" · Setup đạt R/R: {candidates} · "
        f"Tín hiệu Tele đã gửi: {signals_sent} · Tín hiệu chờ xác nhận: {pending_signals}"
    )
    store.add_log("SYSTEM", "MONITOR", summary_line)
    print(f"[{now_str}] {summary_line}", flush=True)
    return {"scanned": scanned, "analyzed": analyzed, "candidates": candidates,
            "signals": signals_sent, "pending": pending_signals}


async def watch_entries(trader, store, settings, symbols):
    store.add_log("SYSTEM", "TRADER", "Theo dõi tín hiệu mỗi 2 giây · xác nhận nến 15m, kiểm tra R/R tại mark price WebSocket và theo dõi SL/TP")
    while True:
        try:
            eff = _load_effective_settings(settings, store)
            await trader.sync_positions(settings=eff)
            await trader.process_pending(eff, symbols)
        except Exception:
            log.exception("Không kiểm tra được tín hiệu hoặc vị thế realtime")
        await asyncio.sleep(2)


async def main():
    parser = argparse.ArgumentParser(description="Local Crypto Analyst monitor for " + ", ".join(ANALYSIS_SYMBOLS))
    parser.add_argument("--symbols", default="", help="Optional comma-separated subset of BTC, ETH, BNB")
    parser.add_argument("--interval", type=int, default=240, help="Interval in seconds (default: 240)")
    parser.add_argument("--once", action="store_true", help="Run a single cycle and exit")
    args = parser.parse_args()

    try:
        fixed = {analysis_symbol(symbol) for symbol in args.symbols.split(",")} if args.symbols else None
    except DataError as exc:
        parser.error(str(exc))
    base = Settings.load()
    store = Store(base.db)
    skills = Skills(base.skills, store)

    async with httpx.AsyncClient(timeout=15, trust_env=False) as http:
        client = Binance(http)
        market = Market(client)
        agents = Ollama(http, store)
        telegram = Telegram(http, store)
        pipeline = Pipeline(market, agents, skills, store)
        trader = Trader(client, store, telegram, live_quotes=LocalLiveQuotes(http))

        symbols = fixed if fixed is not None else ANALYSIS_SYMBOLS
        entry_watch = asyncio.create_task(watch_entries(trader, store, base, symbols)) if not args.once else None
        try:
            while True:
                started = time.monotonic()
                try:
                    await run_cycle(fixed, store, market, pipeline, telegram, base, trader=trader)
                except Exception:
                    log.exception("Monitor cycle failed")
                if args.once:
                    await trader.process_pending(_load_effective_settings(base, store), symbols)
                    break
                elapsed = time.monotonic() - started
                wait = max(5.0, args.interval - elapsed)
                print(f"Vòng vừa chạy {elapsed:.0f}s · vòng kế tiếp sau {wait:.0f}s...", flush=True)
                await asyncio.sleep(wait)
        finally:
            if entry_watch is not None:
                entry_watch.cancel()
                await asyncio.gather(entry_watch, return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(main())
