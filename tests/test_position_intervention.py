import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from lca.api import create_app
from lca.config import Settings
from lca.notifications import Telegram
from lca.store import Store
from lca.trader import ENTRY_INTERVAL_MS, Trader
from lca.trader_backup import TraderBackup
from test_telegram_lifecycle import _assert_valid_telegram_html


class _ScriptedBinance:
    def __init__(self, *, now, mark_price, event_at=None, low=95.0, high=105.0, close=99.0):
        self.now = now
        self.mark_price = mark_price
        self.event_at = now if event_at is None else event_at
        self.low = low
        self.high = high
        self.close = close
        self.candle_calls = 0

    async def clock(self):
        return self.now

    async def candles(self, symbol, interval, *, limit, startTime, endTime):
        self.candle_calls += 1
        assert interval == "15m" and limit == 1 and endTime - startTime == ENTRY_INTERVAL_MS - 1
        return [[startTime, self.close, self.high, self.low, self.close, 1, endTime, 0, 0, 0]]

    async def mark_quote(self, symbol):
        return {"mark_price": self.mark_price, "event_at": self.event_at}


def _open_long(store: Store, *, opened_at=900_010, analysis_id="open-long-1", symbol="BTCUSDT"):
    store.trader_account()
    return store.create_position({
        "analysis_id": analysis_id,
        "symbol": symbol,
        "direction": "LONG",
        "entry": 100.0,
        "stop": 90.0,
        "target": 120.0,
        "quantity": 5.0,
        "margin": 200.0,
        "leverage": 2.5,
        "entry_fee": 0.25,
        "opened_at": opened_at,
        "confirmation_at": 900_000,
        "confirmation_close": 100.5,
        "risk_reward": 2.0,
        "mark_event_at": opened_at - 5,
    }, fee_bps=5, risk_pct=1.5, force=True)


def _save_short_signal(
    store: Store,
    *,
    symbol="BTCUSDT",
    confirmation_at=1_800_000,
    entry=99.5,
    stop=105.0,
    target=92.0,
    kind="breakout",
    regime="TRENDING_DOWN",
):
    return store.save("analysis", symbol, {
        "symbol": symbol,
        "regime": {"regime": regime, "tradable": True, "risk_multiplier": 1.0},
        "decision": {
            "direction": "SHORT",
            "plan_id": f"short-{kind}",
            "trigger_kind": kind,
            "entry": entry,
            "stop": stop,
            "target": target,
            "risk_reward": abs(target - entry) / abs(stop - entry),
            "confirmation_at": confirmation_at,
            "expires_at": confirmation_at + ENTRY_INTERVAL_MS,
        },
    })


def _save_dislocated(store: Store, *, symbol="BTCUSDT", as_of=1_500_000, reasons=None):
    return store.save("analysis", symbol, {
        "symbol": symbol,
        "snapshot": {"as_of": as_of},
        "regime": {
            "regime": "DISLOCATED",
            "tradable": False,
            "risk_multiplier": 0.0,
            "reasons": reasons or ["Extreme volatility (ATR15m 4.50%)"],
        },
        "decision": {"direction": "NO TRADE", "unresolved_issues": ["Regime DISLOCATED"]},
    })


def test_opposite_signal_waits_for_15m_candle_before_closing(tmp_path):
    store = Store(tmp_path / "wait.sqlite3")
    _open_long(store, opened_at=900_010)
    _save_short_signal(store, confirmation_at=1_800_000)

    # Before 1_800_000: must not close and must not even hit Binance candles
    binance = _ScriptedBinance(now=1_790_000, mark_price=98.0)
    trader = Trader(binance, store, live_quotes=binance)

    open_positions, closed = asyncio.run(trader.sync_positions(settings=Settings(db=tmp_path / "wait.sqlite3")))
    assert len(open_positions) == 1
    assert closed == []
    assert binance.candle_calls == 0


def test_opposite_signal_failed_15m_candle_marks_terminal_and_avoids_repeat_fetches(tmp_path):
    store = Store(tmp_path / "failed_opp.sqlite3")
    _open_long(store, opened_at=900_010)
    sig_id = _save_short_signal(store, confirmation_at=1_800_000, entry=99.5, stop=105.0, target=92.0, kind="breakout")

    # 15m candle closed at 101.0 > 99.5 -> SHORT breakout failed confirmation
    binance = _ScriptedBinance(now=1_800_005, mark_price=98.5, low=99.0, high=102.0, close=101.0)
    trader = Trader(binance, store, live_quotes=binance)
    settings = Settings(db=tmp_path / "failed_opp.sqlite3")

    open_positions, closed = asyncio.run(trader.sync_positions(settings=settings))
    assert len(open_positions) == 1
    assert closed == []
    assert binance.candle_calls == 1
    assert store.executions([sig_id])[sig_id]["terminal"] is True

    # Second sync must NOT call candles() again
    open_positions, closed = asyncio.run(trader.sync_positions(settings=settings))
    assert len(open_positions) == 1
    assert closed == []
    assert binance.candle_calls == 1


def test_opposite_signal_confirmed_closes_without_auto_flip_even_with_low_opp_rr(tmp_path):
    settings = Settings(db=tmp_path / "opp_close.sqlite3", telegram_token="1:test", telegram_chat_id="42")
    store = Store(settings.db)
    pos = _open_long(store, opened_at=900_010)

    # Opposite SHORT signals at the same confirmation_at (main + sibling).
    # At mark=97.0, new SHORT R/R = (97 - 92) / (105 - 97) = 0.625 < 1.5,
    # yet exit MUST STILL trigger because exit is not gated by new-entry R/R.
    sibling_id = _save_short_signal(store, confirmation_at=1_800_000, entry=99.5, stop=105.0, target=92.0, kind="breakout")
    opp_id = _save_short_signal(store, confirmation_at=1_800_000, entry=99.5, stop=105.0, target=92.0, kind="breakout")

    sent = []

    def upstream(request):
        if request.url.path.endswith("getUpdates"):
            return httpx.Response(200, json={"ok": True, "result": []})
        sent.append(json.loads(request.content)["text"])
        return httpx.Response(200, json={"ok": True})

    binance = _ScriptedBinance(now=1_800_005, mark_price=97.0, low=96.5, high=100.0, close=98.0)

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
            tg = Telegram(http, store)
            trader = Trader(binance, store, tg, live_quotes=binance)
            open_positions, closed = await trader.sync_positions(settings=settings)
            # Immediately run process_pending (as watch_entries does) -> MUST NOT auto-flip
            await trader.process_pending(settings)
            return open_positions, closed

    open_positions, closed = asyncio.run(exercise())
    assert open_positions == []
    assert len(closed) == 1
    c = closed[0]
    assert c["id"] == pos["id"]
    assert c["close_reason"] == "OPPOSITE_SIGNAL"
    assert c["exit_price"] == 97.0
    assert c["close_analysis_id"] == opp_id
    assert "SHORT" in (c["close_note"] or "") and "98" in (c["close_note"] or "")

    # Verify no auto-flip occurred and both signals are marked terminal
    assert store.list_positions(status="OPEN") == []
    assert len(store.list_positions()) == 1
    execs = store.executions([opp_id, sibling_id])
    assert execs[opp_id]["terminal"] is True
    assert execs[sibling_id]["terminal"] is True

    # Verify Telegram message HTML & content
    assert len(sent) == 1
    _assert_valid_telegram_html(sent[0])
    assert "Tín hiệu đảo chiều" in sent[0]
    assert "CLOSED AT LOSS" in sent[0]


def test_old_opposite_signal_before_opened_at_is_ignored(tmp_path):
    store = Store(tmp_path / "old_opp.sqlite3")
    _open_long(store, opened_at=1_800_050)
    _save_short_signal(store, confirmation_at=1_800_000, entry=99.5, stop=105.0, target=92.0)

    binance = _ScriptedBinance(now=1_800_060, mark_price=97.0, low=96.0, high=100.0, close=98.0)
    trader = Trader(binance, store, live_quotes=binance)
    open_positions, closed = asyncio.run(trader.sync_positions(settings=Settings(db=tmp_path / "old_opp.sqlite3")))
    assert len(open_positions) == 1
    assert closed == []
    assert binance.candle_calls == 0


def test_dislocated_regime_closes_open_position_immediately_with_telegram(tmp_path):
    settings = Settings(db=tmp_path / "dislocated.sqlite3", telegram_token="1:test", telegram_chat_id="42")
    store = Store(settings.db)
    pos = _open_long(store, opened_at=900_010)
    dis_id = _save_dislocated(store, as_of=1_500_000, reasons=["Extreme volatility (ATR15m 4.50%)"])

    sent = []

    def upstream(request):
        if request.url.path.endswith("getUpdates"):
            return httpx.Response(200, json={"ok": True, "result": []})
        sent.append(json.loads(request.content)["text"])
        return httpx.Response(200, json={"ok": True})

    binance = _ScriptedBinance(now=1_500_500, mark_price=96.5)

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
            tg = Telegram(http, store)
            trader = Trader(binance, store, tg, live_quotes=binance)
            return await trader.sync_positions(settings=settings)

    open_positions, closed = asyncio.run(exercise())
    assert open_positions == []
    assert len(closed) == 1
    assert closed[0]["id"] == pos["id"]
    assert closed[0]["close_reason"] == "REGIME_DISLOCATED"
    assert closed[0]["exit_price"] == 96.5
    assert closed[0]["close_analysis_id"] == dis_id
    assert "Extreme volatility" in (closed[0]["close_note"] or "")

    assert len(sent) == 1
    _assert_valid_telegram_html(sent[0])
    assert "Regime DISLOCATED" in sent[0]
    assert "CLOSED AT LOSS" in sent[0]


def test_dislocated_ignored_when_stale_old_or_superseded_by_tradable_regime(tmp_path):
    # Case 1: DISLOCATED before opened_at -> ignored
    store1 = Store(tmp_path / "d1.sqlite3")
    _open_long(store1, opened_at=1_600_000)
    _save_dislocated(store1, as_of=1_500_000)
    b1 = _ScriptedBinance(now=1_600_500, mark_price=99.0)
    open1, closed1 = asyncio.run(Trader(b1, store1, live_quotes=b1).sync_positions(settings=Settings(db=tmp_path / "d1.sqlite3")))
    assert len(open1) == 1 and closed1 == []

    # Case 2: DISLOCATED older than 30 min (2 * 900_000) -> ignored
    store2 = Store(tmp_path / "d2.sqlite3")
    _open_long(store2, opened_at=900_010)
    _save_dislocated(store2, as_of=1_000_000)
    b2 = _ScriptedBinance(now=1_000_000 + 2 * ENTRY_INTERVAL_MS + 1, mark_price=99.0)
    open2, closed2 = asyncio.run(Trader(b2, store2, live_quotes=b2).sync_positions(settings=Settings(db=tmp_path / "d2.sqlite3")))
    assert len(open2) == 1 and closed2 == []

    # Case 3: DISLOCATED superseded by newer TRENDING_UP -> ignored
    store3 = Store(tmp_path / "d3.sqlite3")
    _open_long(store3, opened_at=900_010)
    _save_dislocated(store3, as_of=1_000_000)
    store3.save("analysis", "BTCUSDT", {
        "symbol": "BTCUSDT",
        "snapshot": {"as_of": 1_200_000},
        "regime": {"regime": "TRENDING_UP", "tradable": True, "risk_multiplier": 1.0},
        "decision": {"direction": "NO TRADE", "unresolved_issues": ["Chờ setup"]},
    })
    b3 = _ScriptedBinance(now=1_200_500, mark_price=99.0)
    open3, closed3 = asyncio.run(Trader(b3, store3, live_quotes=b3).sync_positions(settings=Settings(db=tmp_path / "d3.sqlite3")))
    assert len(open3) == 1 and closed3 == []


def test_auto_manage_toggle_controls_intervention_independently_of_auto_trade(tmp_path):
    # 1. Settings API roundtrip for auto_manage_open_positions
    settings = Settings(db=tmp_path / "api.sqlite3", live_log_dir=tmp_path / "logs")
    with TestClient(create_app(settings, transport=httpx.MockTransport(
        lambda request: pytest.fail(f"Unexpected network request: {request.url.path}")
    ))) as client:
        assert client.get("/api/settings").json()["auto_manage_open_positions"] is True
        updated = client.put("/api/settings", json={"auto_manage_open_positions": False})
        assert updated.status_code == 200
        assert updated.json()["auto_manage_open_positions"] is False
        assert client.get("/api/settings").json()["auto_manage_open_positions"] is False

    # 2. When auto_manage_open_positions=False -> no intervention on DISLOCATED or OPPOSITE_SIGNAL, SL still works
    store = Store(tmp_path / "disabled.sqlite3")
    _open_long(store, opened_at=900_010)
    _save_short_signal(store, confirmation_at=1_800_000, entry=99.5, stop=105.0, target=92.0)
    _save_dislocated(store, as_of=1_800_001)
    disabled_settings = Settings(db=tmp_path / "disabled.sqlite3", auto_manage_open_positions=False)

    b_hold = _ScriptedBinance(now=1_800_005, mark_price=97.0, low=96.0, high=100.0, close=98.0)
    open_p, closed_p = asyncio.run(Trader(b_hold, store, live_quotes=b_hold).sync_positions(settings=disabled_settings))
    assert len(open_p) == 1 and closed_p == []
    assert b_hold.candle_calls == 0

    b_sl = _ScriptedBinance(now=1_800_010, mark_price=89.0)
    open_sl, closed_sl = asyncio.run(Trader(b_sl, store, live_quotes=b_sl).sync_positions(settings=disabled_settings))
    assert open_sl == [] and len(closed_sl) == 1 and closed_sl[0]["close_reason"] == "SL"

    # 3. auto_trade=False but auto_manage_open_positions=True -> still closes open position on DISLOCATED
    store2 = Store(tmp_path / "autotrade_off.sqlite3")
    _open_long(store2, opened_at=900_010)
    store2.configure_trader_account(1000.0, False, False, "balanced", 1.5, 3.0)
    _save_dislocated(store2, as_of=1_500_000)
    b_protect = _ScriptedBinance(now=1_500_500, mark_price=96.0)
    open2, closed2 = asyncio.run(Trader(b_protect, store2, live_quotes=b_protect).sync_positions(
        settings=Settings(db=tmp_path / "autotrade_off.sqlite3", auto_manage_open_positions=True)
    ))
    assert open2 == [] and len(closed2) == 1 and closed2[0]["close_reason"] == "REGIME_DISLOCATED"


def test_sl_and_tp_take_priority_over_dislocated_intervention(tmp_path):
    store = Store(tmp_path / "priority.sqlite3")
    _open_long(store, opened_at=900_010)
    _save_dislocated(store, as_of=1_500_000)
    b = _ScriptedBinance(now=1_500_500, mark_price=88.0)  # <= SL 90.0
    open_p, closed = asyncio.run(Trader(b, store, live_quotes=b).sync_positions(
        settings=Settings(db=tmp_path / "priority.sqlite3")
    ))
    assert open_p == [] and len(closed) == 1
    assert closed[0]["close_reason"] == "SL"


def test_backup_restore_preserves_close_analysis_metadata_and_accepts_legacy(tmp_path):
    store = Store(tmp_path / "backup_src.sqlite3")
    pos = _open_long(store, opened_at=900_010)
    dis_id = _save_dislocated(store, as_of=1_500_000)
    b = _ScriptedBinance(now=1_500_500, mark_price=96.0)
    asyncio.run(Trader(b, store, live_quotes=b).sync_positions(settings=Settings(db=tmp_path / "backup_src.sqlite3")))

    backup = store.trader_backup()
    assert backup.positions[0].close_analysis_id == dis_id
    assert "Extreme volatility" in (backup.positions[0].close_note or "")

    store2 = Store(tmp_path / "backup_dst.sqlite3")
    store2.restore_trader(TraderBackup.model_validate_json(backup.model_dump_json()))
    restored = store2.get_position(pos["id"])
    assert restored["close_analysis_id"] == dis_id
    assert "Extreme volatility" in restored["close_note"]

    # Legacy backup without close_analysis_id / close_note still validates cleanly
    legacy = json.loads(backup.model_dump_json())
    legacy["positions"][0].pop("close_analysis_id", None)
    legacy["positions"][0].pop("close_note", None)
    store3 = Store(tmp_path / "backup_legacy.sqlite3")
    store3.restore_trader(TraderBackup.model_validate_json(json.dumps(legacy)))
    legacy_pos = store3.get_position(pos["id"])
    assert legacy_pos["close_analysis_id"] is None and legacy_pos["close_note"] is None
