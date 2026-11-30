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
    settings = Settings(db=tmp_path / "wallet.db", live_log_dir=tmp_path / "logs")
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
    state = asyncio.run(Trader(None, store, live_quotes=Quotes(mark)).state())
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
        risk = client.get("/api/risk/status").json()
        assert risk["open_count"] == 0
        assert risk["equity"] == pytest.approx(store.trader_account()["cash"], abs=0.01)


def test_standalone_launcher_loads_dotenv_before_binding(tmp_path, monkeypatch):
    launcher = Path(__file__).resolve().parents[1] / "binance_futures_live_monitor/monitor/__main__.py"
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("HOST", raising=False)
    monkeypatch.delenv("PORT", raising=False)
    (tmp_path / ".env").write_text("HOST=localhost\nPORT=8123\n")
    launched = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: launched.append((app, options)))
    runpy.run_path(str(launcher), run_name="__main__")
    assert launched.pop() == ("monitor.app:app", {"host": "localhost", "port": 8123})
    monkeypatch.setenv("PORT", "8124")
    runpy.run_path(str(launcher), run_name="__main__")
    assert launched.pop()[1]["port"] == 8124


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
