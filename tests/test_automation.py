import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from lca.binance import ANALYSIS_SYMBOLS
from lca.config import Settings
from lca.monitor import run_automation
from lca.store import Store
from lca.notifications import Telegram
import httpx


def test_background_cycle_sends_final_results_without_dashboard_and_has_one_owner(tmp_path):
    async def exercise():
        settings = Settings(db=tmp_path / "wallet.db", telegram_token="1:test", telegram_chat_id="42",
                            telegram_notify_no_trade=True)
        store = Store(settings.db)
        sent = []
        def upstream(request):
            if request.url.path.endswith("getUpdates"):
                return httpx.Response(200, json={"ok": True, "result": []})
            import json
            sent.append(json.loads(request.content)["text"])
            return httpx.Response(200, json={"ok": True})

        reason_tag = ["Chưa có tín hiệu"]

        async def analyze(symbol, settings, **kwargs):
            data = {
                "symbol": symbol,
                "decision": {"direction": "NO TRADE", "unresolved_issues": [reason_tag[0]]},
                "attempts": [],
            }
            return {**data, "id": store.save("analysis", symbol, data)}

        market = SimpleNamespace(client=AsyncMock(), futures_archive=None, universe=AsyncMock(return_value=ANALYSIS_SYMBOLS))
        trader = SimpleNamespace(sync_positions=AsyncMock(), process_pending=AsyncMock())
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
            args = (None, store, market, SimpleNamespace(analyze=analyze), Telegram(http, store), settings, trader)
            status, standby = {}, {}
            owner = asyncio.create_task(run_automation(*args, status))
            second = asyncio.create_task(run_automation(*args, standby))
            try:
                async with asyncio.timeout(10):
                    while not status.get("last_wallet_check") or "last_cycle" not in status or not standby:
                        await asyncio.sleep(.01)
                assert status["last_cycle"]["signals"] == len(ANALYSIS_SYMBOLS)
                assert status["interval_seconds"] == 600
                assert 599_000 <= status["next_cycle_at"] - status["last_cycle_started"] <= 601_000
                assert all(row["direction"] == "NO TRADE" and row["telegram"] == "sent"
                           for row in status["results"])
                assert len(status["results"]) == len(ANALYSIS_SYMBOLS)
                assert standby["state"] == "standby"
                assert len(sent) == len(ANALYSIS_SYMBOLS) and all("NO TRADE" in msg for msg in sent)
                trader.sync_positions.assert_awaited()
                trader.process_pending.assert_awaited()
            finally:
                owner.cancel()
                second.cancel()
                await asyncio.gather(owner, second, return_exceptions=True)
            assert status["state"] == "stopped"

            # Second identical cycle immediately after -> deduplicated (no duplicate Telegram spam)
            dup_status = {}
            await run_automation(*args, dup_status, once=True)
            assert dup_status["last_cycle"]["signals"] == 0
            assert dup_status["last_cycle"]["deduplicated"] == len(ANALYSIS_SYMBOLS)
            assert all(row["telegram"] == "deduplicated" for row in dup_status["results"])
            assert len(sent) == len(ANALYSIS_SYMBOLS)

            # Once the analysis info changes, notifications resume immediately
            reason_tag[0] = "Xu hướng khung lớn chuyển biến"
            changed_status = {}
            await run_automation(*args, changed_status, once=True)
            assert changed_status["last_cycle"]["signals"] == len(ANALYSIS_SYMBOLS)
            assert changed_status["last_cycle"]["deduplicated"] == 0
            assert len(sent) == 2 * len(ANALYSIS_SYMBOLS)
    asyncio.run(exercise())


def test_app_lifespan_starts_and_stops_worker_without_browser(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from lca import api

    async def monitor(symbols, store, market, pipeline, telegram, settings, trader, status, *, live_quotes=None):
        assert symbols is None and tuple(settings.watchlist()) == ANALYSIS_SYMBOLS and settings.db == tmp_path / "app.db"
        assert trader.store is store and pipeline.store is store
        status["state"] = "running"
        try:
            await asyncio.Future()
        finally:
            status["state"] = "stopped"

    async def quiet_quotes(self):
        await asyncio.Future()

    monkeypatch.setattr(api, "run_automation", monitor)
    monkeypatch.setattr(api.LiveQuotes, "run", quiet_quotes)
    app = api.create_app(Settings(db=tmp_path / "app.db"))
    with TestClient(app) as client:
        assert client.get("/api/automation").json()["state"] == "running"
    assert app.state.automation["state"] == "stopped"


def test_trade_notifications_follow_actual_paper_fills(tmp_path):
    import json
    from lca.trader import Trader
    from test_modules import _TradeBinance, _trade_signal

    async def exercise():
        settings = Settings(db=tmp_path / "wallet.db", telegram_token="1:test", telegram_chat_id="42",
                            telegram_notify_no_trade=True)
        store = Store(settings.db)
        analysis_id = store.save("analysis", "BTCUSDT", {
            "regime": {"regime": "TRENDING_UP", "risk_multiplier": 1.0},
            "decision": _trade_signal(),
        })
        quotes = _TradeBinance(prices=(100, 107))
        delivered = []
        def upstream(request):
            if request.url.path.endswith("getUpdates"):
                return httpx.Response(200, json={"ok": True, "result": []})
            delivered.append(json.loads(request.content)["text"])
            return httpx.Response(200, json={"ok": True})

        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
            trader = Trader(quotes, store, Telegram(http, store), live_quotes=quotes)
            opened = await trader.open_from_analysis(analysis_id, settings)
            assert opened["status"] == "OPEN" and "PAPER TRADE OPENED" in delivered[0]
            _, closed = await trader.sync_positions(settings)
            assert closed[0]["close_reason"] == "TP"
            assert len(delivered) == 2 and "CLOSED AT WIN" in delivered[1] and "TỔNG VÍ:" in delivered[1]
            receipts = [store.get(row["id"])["payload"] for row in store.history("alert", 5)]
            assert all(r["status"] == "sent" and r["channel"] == "trader" for r in receipts)
    asyncio.run(exercise())


def test_watcher_tracks_open_positions_outside_entry_watchlist(tmp_path):
    from unittest.mock import Mock
    from lca.monitor import watch_entries

    settings = Settings(db=tmp_path / "wallet.db")
    store = Store(settings.db)
    store.list_positions = Mock(return_value=[{"symbol": "ETHUSDT"}])
    quotes = Mock()
    trader = SimpleNamespace(sync_positions=AsyncMock(), process_pending=AsyncMock(side_effect=asyncio.CancelledError))

    async def exercise():
        try:
            await watch_entries(trader, store, settings, ("BTCUSDT",), {}, quotes)
        except asyncio.CancelledError:
            pass

    asyncio.run(exercise())
    store.list_positions.assert_called_once_with(status="OPEN")
    quotes.set_symbols.assert_called_once_with(("BTCUSDT", "ETHUSDT"))
    assert trader.process_pending.await_args.args[1] == ("BTCUSDT",)
