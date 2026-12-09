import asyncio
import runpy
import time
from pathlib import Path

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from lca.api import create_app
from lca.binance import DataError
from lca.config import Settings
from lca.store import Store
from lca.trader import EntryBlocked, Trader
from test_modules import _TradeBinance, _trade_signal


def open_position(store, direction="LONG"):
    store.trader_account()
    sign = 1 if direction == "LONG" else -1
    return store.create_position({
        "analysis_id": "open", "symbol": "BTCUSDT", "direction": direction,
        "entry": 100, "stop": 100 - 20 * sign, "target": 100 + 40 * sign,
        "quantity": 5, "margin": 200, "leverage": 2.5, "entry_fee": 0.25,
        "opened_at": 900010, "confirmation_at": 900000, "confirmation_close": 101,
        "risk_reward": 2, "mark_event_at": 900005,
    }, fee_bps=5, risk_pct=1.5, force=True)


class Quotes:
    def __init__(self, mark):
        self.mark = mark

    async def mark_quote(self, symbol):
        if symbol == "BTCUSDT" and self.mark is None:
            raise DataError("missing")
        return {"mark_price": self.mark if symbol == "BTCUSDT" else 100, "event_at": 900001}


@pytest.mark.parametrize("mark,reason", [(90, "ngưỡng lỗ ngày"), (None, "Thiếu mark price")])
def test_new_entry_respects_dashboard_risk_state(tmp_path, mark, reason):
    store = Store(tmp_path / "wallet.db")
    open_position(store)
    analysis = store.save("analysis", "ETHUSDT", {"decision": _trade_signal()})
    trader = Trader(_TradeBinance(), store, live_quotes=Quotes(mark))
    state = asyncio.run(trader.state())
    assert state["circuit_breaker"]["state"] == "PAUSED"
    with pytest.raises(EntryBlocked, match=reason):
        asyncio.run(trader.open_from_analysis(analysis, force=True))
    assert len(store.list_positions()) == 1


def api(tmp_path):
    settings = Settings(db=tmp_path / "wallet.db", execution_mode="paper")
    return TestClient(create_app(settings, transport=httpx.MockTransport(
        lambda request: pytest.fail(f"Unexpected network request: {request.url.path}")
    )))


def test_capital_withdrawal_is_atomic(tmp_path):
    with api(tmp_path) as client:
        store = client.app.state.store
        pos = open_position(store)
        before = store.trader_account()
        config = {"initial_capital": 100, "auto_trade": False, "risk_profile": "safe"}
        assert client.put("/api/trader/config", json=config).status_code == 422
        assert store.trader_account() == before
        assert store.get_position(pos["id"]) == pos
        for capital, cash in [(800, 599.75), (1000, 799.75)]:
            response = client.put("/api/trader/config", json={**config, "initial_capital": capital})
            assert response.status_code == 200
            assert response.json()["account"]["cash"] == cash


def test_trader_websocket_requires_dashboard_origin(tmp_path):
    with api(tmp_path) as client:
        for origin in [None, "null", "http://example.invalid", "https://testserver", "http://testserver:9000"]:
            headers = {"origin": origin} if origin else {}
            with pytest.raises(WebSocketDisconnect) as denied:
                with client.websocket_connect("/api/trader/ws", headers=headers):
                    pytest.fail("Connection should have been rejected before acceptance")
            assert denied.value.code == 1008
        with client.websocket_connect("/api/trader/ws", headers={"origin": "http://testserver"}) as ws:
            assert ws.receive_json()["mode"] == "paper"


def test_app_version_matches_package(tmp_path):
    from lca import __version__

    with api(tmp_path) as client:
        assert client.app.version == __version__


def test_equity_at_unchanged_mark_charges_one_entry_fee(tmp_path):
    store = Store(tmp_path / "wallet.db")
    open_position(store)
    trader = Trader(None, store, live_quotes=Quotes(100))
    state = asyncio.run(trader.state())
    assert state["open_positions"][0]["unrealized_pnl"] == -0.25
    assert state["summary"]["equity"] == state["circuit_breaker"]["equity"] == 999.75


@pytest.mark.parametrize("direction,mark", [("LONG", 70), ("SHORT", 130), ("LONG", 50)])
def test_stop_gap_fills_observed_mark_and_reconciles_cash(tmp_path, direction, mark):
    store = Store(tmp_path / "wallet.db")
    open_position(store, direction)
    state = asyncio.run(Trader(None, store, live_quotes=Quotes(mark)).state(execute=True))
    closed, = state["closed_now"]
    assert (closed["close_reason"], closed["exit_price"]) == ("SL", mark)
    assert closed["exit_fee"] == pytest.approx(mark * 5 * 0.0005)
    assert state["summary"]["cash"] == pytest.approx(1000 + closed["realized_pnl"])


def test_account_metrics_and_daily_risk_include_older_positions(tmp_path):
    store = Store(tmp_path / "wallet.db")
    pos = open_position(store)
    store.close_position(pos["id"], 100, 0, -100, "SL", 100)
    now = time.time_ns() // 1_000_000
    yesterday = now - 86_400_000
    with store.connection() as db:
        db.executemany("""
            INSERT INTO trader_positions
            (id,analysis_id,symbol,direction,status,entry,stop,target,quantity,margin,leverage,
             entry_fee,opened_at,closed_at,realized_pnl)
            VALUES (?,?,'ETHUSDT','LONG','CLOSED',100,98,106,1,50,2,0,?,?,1)
        """, [(str(i), str(i), yesterday - 100 + i, yesterday) for i in range(50)])
    state = asyncio.run(Trader(None, store, live_quotes=Quotes(100)).state())
    summary = state["summary"]
    assert len(state["closed_positions"]) == 50 and state["closed_positions"][0]["id"] == pos["id"]
    assert summary["closed_count"] == 51 and summary["realized_pnl"] == -50
    assert summary["win_rate_pct"] == pytest.approx(100 * 50 / 51)
    assert state["circuit_breaker"]["daily_pnl"] == -100
    assert state["circuit_breaker"]["state"] == "PAUSED"


def test_risk_status_uses_cash_after_settlement(tmp_path):
    with api(tmp_path) as client:
        store = client.app.state.store
        open_position(store)
        client.app.state.trader.live_quotes = Quotes(70)
        # GET /api/risk/status must be read-only and must not close positions on its own
        pre_risk = client.get("/api/risk/status").json()
        assert pre_risk["open_count"] == 1
        # Only background sync_positions settles SL/TP
        asyncio.run(client.app.state.trader.sync_positions())
        risk = client.get("/api/risk/status").json()
        assert risk["open_count"] == 0
        assert risk["equity"] == pytest.approx(store.trader_account()["cash"], abs=0.01)


def test_dashboard_reads_do_not_mutate_account_across_tab_counts(tmp_path):
    """Same price feed with 0, 1, or 5 dashboard readers must produce identical trade history."""
    histories = []
    for tab_count in (0, 1, 5):
        sub_dir = tmp_path / f"tabs_{tab_count}"
        sub_dir.mkdir()
        with api(sub_dir) as client:
            store = client.app.state.store
            open_position(store, "LONG")
            # Price hits SL (70 <= 80), but dashboard reads alone must NOT close it.
            client.app.state.trader.live_quotes = Quotes(70)
            for _ in range(tab_count):
                resp = client.get("/api/trader")
                assert resp.status_code == 200
                assert resp.json()["summary"]["open_count"] == 1
            if tab_count > 0:
                with client.websocket_connect("/api/trader/ws", headers={"origin": "http://testserver"}) as ws:
                    assert ws.receive_json()["summary"]["open_count"] == 1
            assert len(store.list_positions(status="OPEN")) == 1

            # Worker executes once -> settles position identically for all tab counts
            asyncio.run(client.app.state.trader.sync_positions())
            closed = store.list_positions(status="CLOSED")
            assert len(closed) == 1
            histories.append((closed[0]["close_reason"], closed[0]["exit_price"], round(closed[0]["realized_pnl"], 6)))
    assert histories[0] == histories[1] == histories[2]


def test_missing_live_quote_marks_valuation_incomplete_instead_of_zero(tmp_path):
    store = Store(tmp_path / "missing.db")
    open_position(store, "LONG")
    trader = Trader(None, store, live_quotes=Quotes(None))
    state = asyncio.run(trader.state())
    summary = state["summary"]
    assert summary["valuation_complete"] is False
    assert summary["equity"] is None
    assert summary["unrealized_pnl"] is None
    assert summary["total_return_pct"] is None
    assert summary["valuation_at"] is None
    assert summary["missing_price_symbols"] == ["BTCUSDT"]
    assert state["circuit_breaker"]["state"] == "PAUSED"
    assert state["circuit_breaker"]["valuation_complete"] is False
    assert state["circuit_breaker"]["equity"] is None


def test_trader_shared_snapshot_cache_avoids_redundant_signal_unpack(tmp_path, monkeypatch):
    store = Store(tmp_path / "cache.db")
    open_position(store, "LONG")
    calls = 0
    orig = store.recent_signals

    def counting_recent_signals(*args, **kwargs):
        nonlocal calls
        calls += 1
        return orig(*args, **kwargs)

    monkeypatch.setattr(store, "recent_signals", counting_recent_signals)
    trader = Trader(None, store, live_quotes=Quotes(101))

    async def exercise():
        s1 = await trader.state(max_age=2.0)
        s2 = await trader.state(max_age=2.0)
        s3 = await trader.state(max_age=2.0)
        assert s1 is s2 is s3
        assert calls == 1
        trader.invalidate_cache()
        s4 = await trader.state(max_age=2.0)
        assert s4 is not s1
        assert calls == 2

    asyncio.run(exercise())


def test_replay_confirmation_candle_exact_timestamp_alignment():
    from research.tsfm_bench.decision_replay import _HistoricalSeries

    step = 900_000
    ready_at = 1_800_000
    # Candle 0 closes at ready_at - 1 (exact confirmation candle); Candle 1 closes 15m later.
    def _make_series(c0_close, c1_close):
        series = object.__new__(_HistoricalSeries)
        series.symbol = "BTCUSDT"
        series.raw = {
            "15m": [
                [ready_at - step, 100.0, 103.0, 99.5, c0_close, 10.0, ready_at - 1],
                [ready_at, 100.0, 104.0, 99.5, c1_close, 10.0, ready_at + step - 1],
                [ready_at + step, 102.0, 109.0, 101.0, 107.0, 10.0, ready_at + 2 * step - 1],
            ]
        }
        series.close_times = {"15m": [int(r[6]) for r in series.raw["15m"]]}
        series.funding = []
        return series

    plan = {
        "direction": "LONG",
        "trigger_kind": "breakout",
        "entry": 101.0,
        "stop": 98.0,
        "target": 109.0,
        "confirmation_at": ready_at,
        "expires_at": ready_at + step,
    }

    # Case 1: exact confirmation candle passes (102 > 101), next candle fails (100 < 101) -> MUST fill at exact candle
    res_pass = _make_series(102.0, 100.0).simulate_plan(plan)
    assert res_pass is not None
    assert res_pass["fill_time"] == ready_at - 1
    assert res_pass["exit_reason"] == "take_profit"

    # This post-slippage fill is between 1.5 and 1.8 despite a planned R/R above 1.8.
    assert _make_series(102.0, 100.0).simulate_plan({**plan, "regime": "HIGH_VOLATILITY"}) is None

    # Raising the requested threshold rejects this same confirmed fill.
    assert _make_series(102.0, 100.0).simulate_plan(plan, min_rr=2.0) is None

    # Exactly 1.5 passes; adverse slippage moves the actual ratio below the floor.
    boundary = {**plan, "target": 108.0}
    series = _make_series(102.0, 100.0)
    assert series.simulate_plan(boundary, slippage=0.0) is not None
    assert series.simulate_plan(boundary, min_rr=1.0) is None

    # Case 2: exact confirmation candle fails (100 < 101), next candle passes (103 > 101) -> MUST NOT fill late
    res_fail = _make_series(100.0, 103.0).simulate_plan(plan)
    assert res_fail is None


def test_confirmation_reason_is_saved_with_original_signal(tmp_path):
    settings = Settings(db=tmp_path / "wallet.db")
    store = Store(settings.db)
    confirmation = time.time_ns() // 1_000_000 // 900_000 * 900_000
    signal = _trade_signal(kind="pullback", confirmation=confirmation)
    ident = store.save("analysis", "ETHUSDT", {"decision": signal})
    quotes = _TradeBinance(now=confirmation + 1, close=99.2)
    trader = Trader(quotes, store, live_quotes=quotes)
    asyncio.run(trader.process_pending(settings))
    with api(tmp_path) as client:
        check = client.get("/api/history/" + ident).json()["execution"]
        assert check["terminal"] and "đóng 99.2" in check["reason"] and "≥ 99.3" in check["reason"]
        assert client.get("/api/trader").json()["recent_signals"][0]["execution"] == check



def test_live_entry_is_rolled_back_when_sqlite_rejects_position(tmp_path):
    store = Store(tmp_path / "orphan.db")
    signal_id = store.save("analysis", "BTCUSDT", {
        "regime": {"regime": "TRENDING_UP", "risk_multiplier": 1.0},
        "snapshot": {"timeframes": {"15m": {"indicators": {"close": 100.0, "atr14": 1.0}}}},
        "decision": _trade_signal(),
    })
    binance = _TradeBinance(prices=(100.0,))
    closes = []

    class Broker:
        mode = "testnet"

        async def available_balance(self):
            return 1000.0

        async def open_position(self, *args, **kwargs):
            return {
                "execution_mode": "testnet",
                "fill_price": 100.0,
                "quantity": 7.5,
                "margin": 250.0,
                "entry_fee": 0.375,
                "stop": 98.0,
                "target": 106.0,
                "tp1": None,
                "sl_order_id": "algo:101",
                "tp_order_id": "algo:102",
                "tp1_order_id": None,
            }

        async def close_position(self, pos, **kwargs):
            closes.append((pos, kwargs))
            return {
                "exit_price": 99.9,
                "exit_fee": 0.375,
                "exchange_order_id": "close-1",
                "warnings": [],
            }

    # Simulate a duplicate/failed persistence result after the venue entry was already filled.
    store.create_position = lambda *args, **kwargs: None
    trader = Trader(binance, store, live_quotes=binance, broker=Broker())

    with pytest.raises(EntryBlocked, match="Entry .* đã khớp nhưng SQLite không nhận vị thế"):
        asyncio.run(trader.open_from_analysis(signal_id, force=True))

    assert len(closes) == 1
    orphan, close_args = closes[0]
    assert orphan["symbol"] == "BTCUSDT"
    assert orphan["direction"] == "LONG"
    assert orphan["quantity"] == pytest.approx(7.5)
    assert orphan["sl_order_id"] == "algo:101"
    assert close_args["reason"] == "UNPERSISTED_ENTRY"
    assert store.list_positions(status="OPEN") == []
