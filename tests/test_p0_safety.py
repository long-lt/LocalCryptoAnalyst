import asyncio
import types

import httpx
import pytest

from lca import trader as trader_module
from lca.binance import DataError
from lca.config import Settings
from lca.execution import BinanceFuturesBroker, ExecutionError, ExecutionUnknown
from lca.monitor import build_broker
from lca.store import Store
from lca.trader import EntryBlocked, Trader
from tests.test_algo_execution import FakeBinance


class Venue(FakeBinance):
    """FakeBinance with controllable MARKET entry outcomes and a live position amount."""

    def __init__(self, entry="ok"):
        super().__init__()
        self.entry = entry  # ok | lost_filled | lost_unseen | rejected
        self.position_amt = 0.0
        self.entries = 0

    async def signed(self, method, route, **params):
        if route == "/fapi/v1/order" and method == "POST":
            sign = 1 if params["side"] == "BUY" else -1
            qty = float(params["quantity"])
            if not params.get("reduceOnly"):
                self.entries += 1
                if self.entry == "rejected":
                    raise DataError("Binance /fapi/v1/order: HTTP 400 (-2019: Margin is insufficient.)")
                if self.entry != "lost_unseen":
                    self.position_amt += sign * qty
                    self.orders[params["newClientOrderId"]] = {
                        "orderId": 1, "status": "FILLED", "executedQty": str(qty), "avgPrice": "100",
                    }
                if self.entry.startswith("lost"):
                    raise DataError("Binance /fapi/v1/order: lỗi kết nối hoặc dữ liệu không hợp lệ")
            else:
                self.position_amt += sign * qty
        if route == "/fapi/v1/order" and method == "GET" and "origClientOrderId" in params:
            row = self.orders.get(params["origClientOrderId"])
            if row is None:
                raise DataError("Binance /fapi/v1/order: HTTP 400 (-2013: Order does not exist.)")
            return row
        return await super().signed(method, route, **params)


class Quotes:
    def __init__(self, mark=100.0):
        self.mark = mark

    async def mark_quote(self, symbol):
        return {"mark_price": self.mark, "event_at": 10**13}


def make_trader(tmp_path, monkeypatch, broker, *, quotes=None, quantity=1.0):
    store = Store(tmp_path / "p0.db")
    trader = Trader(None, store, live_quotes=quotes or Quotes(), broker=broker)

    async def confirmed(*args):
        return 100.0, 90.0, 130.0, 3.0, types.SimpleNamespace(end=899_999, close=100.0), 1_000_000, 1_000_000

    trader.confirmed_fill = confirmed
    monkeypatch.setattr(trader_module, "evaluate_trade_intent", lambda *a, **k: {
        "approved": True, "risk_pct": 1.0, "leverage": 2.0, "quantity": quantity,
    })

    def signal(symbol="BTCUSDT"):
        return store.save("analysis", symbol, {"decision": {
            "direction": "LONG", "entry": 100.0, "stop": 90.0, "target": 130.0, "tp1": 110.0,
        }})

    return store, trader, signal


def venue_broker(venue):
    return BinanceFuturesBroker(venue, mode="testnet")


@pytest.mark.parametrize("mode,flag,enabled", [
    ("live", True, False), ("testnet", False, False), ("testnet", True, True),
])
def test_new_entries_are_blocked_except_opted_in_testnet(tmp_path, mode, flag, enabled):
    settings = Settings(db=tmp_path / "x.db", execution_mode=mode, allow_testnet_entries=flag,
                        live_trading_armed=True)
    broker = build_broker(httpx.AsyncClient(), None, settings)
    assert broker.entries_enabled is enabled


def test_blocked_broker_sends_nothing(tmp_path, monkeypatch):
    venue = Venue()
    broker = BinanceFuturesBroker(venue, mode="testnet", entries_enabled=False)
    store, trader, signal = make_trader(tmp_path, monkeypatch, broker)
    with pytest.raises(EntryBlocked, match="bị chặn"):
        asyncio.run(trader.open_from_analysis(signal(), force=True))
    assert venue.calls == [] and store.pending_intents() == []


def test_reopening_a_used_signal_sends_no_order(tmp_path, monkeypatch):
    venue = Venue()
    store, trader, signal = make_trader(tmp_path, monkeypatch, venue_broker(venue))
    ident = signal()

    async def run():
        pos = await trader.open_from_analysis(ident, force=True)
        await trader.close_position(pos["id"])
        assert await trader.open_from_analysis(ident, force=True) is None

    asyncio.run(run())
    assert venue.entries == 1


def test_lost_response_for_a_filled_entry_is_found_by_client_id(tmp_path, monkeypatch):
    venue = Venue("lost_filled")
    store, trader, signal = make_trader(tmp_path, monkeypatch, venue_broker(venue))
    pos = asyncio.run(trader.open_from_analysis(signal(), force=True))
    assert pos["sl_order_id"].startswith("algo:")
    assert venue.entries == 1 and store.pending_intents() == []


def test_unknown_entry_is_never_resent_and_is_flattened_when_it_appears(tmp_path, monkeypatch):
    venue = Venue("lost_unseen")
    store, trader, signal = make_trader(tmp_path, monkeypatch, venue_broker(venue))
    first, second = signal(), signal()

    async def run():
        with pytest.raises(EntryBlocked):
            await trader.open_from_analysis(first, force=True)
        for ident in (first, second):
            with pytest.raises(ValueError, match="chưa đối soát"):
                await trader.open_from_analysis(ident, force=True)
        await trader._resolve_pending_intents(force=True)
        assert len(store.pending_intents()) == 1  # too early to conclude it never arrived
        # The delayed order shows up filled.
        cid = store.pending_intents()[0]["client_order_id"]
        venue.orders[cid] = {"orderId": 9, "status": "FILLED", "executedQty": "1", "avgPrice": "100"}
        venue.position_amt = 1.0
        await trader.sync_positions()
        await trader._resolve_pending_intents(force=True)

    asyncio.run(run())
    assert venue.entries == 1 and venue.position_amt == 0.0
    assert store.pending_intents() == []


def test_recovery_leaves_a_mismatched_exchange_position_alone():
    venue = Venue()
    venue.orders["cid"] = {"orderId": 9, "status": "FILLED", "executedQty": "1", "avgPrice": "100"}
    venue.position_amt = 2.5
    outcome = asyncio.run(venue_broker(venue).recover_entry(
        {"symbol": "BTCUSDT", "direction": "LONG", "client_order_id": "cid",
         "analysis_id": "a", "created_at": 0}, now_ms=10**9,
    ))
    assert outcome == "manual" and venue.position_amt == 2.5


def test_exchange_rejection_is_final_and_not_pending(tmp_path, monkeypatch):
    venue = Venue("rejected")
    store, trader, signal = make_trader(tmp_path, monkeypatch, venue_broker(venue))
    with pytest.raises(EntryBlocked, match="từ chối"):
        asyncio.run(trader.open_from_analysis(signal(), force=True))
    assert store.pending_intents() == []


def test_unprotected_entry_with_failed_rollback_is_unknown():
    venue = Venue()
    venue.fail_algo_types.add("STOP_MARKET")
    original = venue.signed

    async def signed(method, route, **params):
        if params.get("reduceOnly"):
            raise DataError("Binance /fapi/v1/order: HTTP 503")
        return await original(method, route, **params)

    venue.signed = signed
    with pytest.raises(ExecutionUnknown):
        asyncio.run(venue_broker(venue).open_position(
            "BTCUSDT", "LONG", mark_price=100, quantity=1, leverage=2, stop=90, target=130, client_id="a",
        ))


def fill_tp1(venue, pos):
    algo = venue.algos[pos["tp1_order_id"].split(":")[1]]
    algo.update(algoStatus="FINISHED", actualOrderId="9001")
    venue.orders["9001"] = {"orderId": 9001, "status": "FILLED", "executedQty": "0.5", "avgPrice": "110"}
    venue.user_trades = [{"orderId": 9001, "qty": "0.5", "commission": "0.02", "price": "110"}]
    venue.position_amt = 0.5


def test_close_works_when_tp1_filled_before_the_bot_noticed(tmp_path, monkeypatch):
    venue = Venue()
    store, trader, signal = make_trader(tmp_path, monkeypatch, venue_broker(venue))

    async def run():
        pos = await trader.open_from_analysis(signal(), force=True)
        fill_tp1(venue, pos)
        return await trader.close_position(pos["id"])

    closed = asyncio.run(run())
    assert closed["status"] == "CLOSED" and closed["tp1_hit"] == 1
    assert venue.position_amt == 0.0


def test_tp1_wick_is_booked_without_the_mark_crossing(tmp_path, monkeypatch):
    venue = Venue()
    store, trader, signal = make_trader(tmp_path, monkeypatch, venue_broker(venue), quotes=Quotes(105.0))

    async def run():
        pos = await trader.open_from_analysis(signal(), force=True)
        fill_tp1(venue, pos)
        await trader.sync_positions()
        return store.get_position(pos["id"])

    pos = asyncio.run(run())
    # Stage-1 profit-lock after TP1: Entry(100) + 40% * (TP1(110) - 100) = 104.0
    assert pos["tp1_hit"] == 1 and pos["quantity"] == 0.5 and pos["stop"] == pytest.approx(104.0)


@pytest.mark.parametrize("mark_after,closed", [(105.0, False), (99.0, True)])
def test_failed_breakeven_move_is_retried(tmp_path, monkeypatch, mark_after, closed):
    venue = Venue()
    quotes = Quotes(105.0)
    store, trader, signal = make_trader(tmp_path, monkeypatch, venue_broker(venue), quotes=quotes)

    async def run():
        pos = await trader.open_from_analysis(signal(), force=True)
        fill_tp1(venue, pos)
        venue.fail_algo_types.add("STOP_MARKET")
        await trader.sync_positions()
        assert store.get_position(pos["id"])["stop"] == 90.0
        venue.fail_algo_types.clear()
        trader._exchange_checks.clear()
        quotes.mark = mark_after
        await trader.sync_positions()
        return store.get_position(pos["id"])

    pos = asyncio.run(run())
    if closed:
        assert pos["status"] == "CLOSED" and venue.position_amt == 0.0
    else:
        assert pos["status"] == "OPEN" and pos["stop"] == pytest.approx(104.0)


def test_two_stage_trailing_stop_moves_to_tp1_after_halfway_to_tp2(tmp_path, monkeypatch):
    venue = Venue()
    quotes = Quotes(111.0)
    store, trader, signal = make_trader(tmp_path, monkeypatch, venue_broker(venue), quotes=quotes)

    async def run():
        # LONG: entry=100, stop=90, tp1=110, target=130 -> Stage-1 SL=104, Stage-2 trigger=120 -> SL=110 (TP1)
        pos = await trader.open_from_analysis(signal(), force=True)
        fill_tp1(venue, pos)
        await trader.sync_positions()
        stage1 = store.get_position(pos["id"])
        assert stage1["tp1_hit"] == 1 and stage1["stop"] == pytest.approx(104.0)

        # Mark moves to 118 (< 120 halfway): SL stays at 104
        trader._exchange_checks.clear()
        quotes.mark = 118.0
        await trader.sync_positions()
        assert store.get_position(pos["id"])["stop"] == pytest.approx(104.0)

        # Mark moves to 121 (>= 120 halfway TP1->TP2): Stage-2 trails SL up to TP1 (110.0)
        trader._exchange_checks.clear()
        quotes.mark = 121.0
        await trader.sync_positions()
        return store.get_position(pos["id"])

    stage2 = asyncio.run(run())
    assert stage2["status"] == "OPEN" and stage2["stop"] == pytest.approx(110.0)


class FlakyBroker:
    mode = "testnet"

    async def available_balance(self):
        return 1000.0

    def __init__(self, bad):
        self.bad, self.attempts = bad, []

    async def open_position(self, symbol, direction, **k):
        return {"fill_price": 100.0, "quantity": 1.0, "margin": 50.0, "entry_fee": 0.05,
                "stop": 90.0, "target": 130.0, "tp1": None}

    async def close_position(self, pos, **k):
        self.attempts.append(pos["symbol"])
        if pos["symbol"] == self.bad:
            raise ExecutionError("exchange down")
        return {"exit_price": 100.0, "exit_fee": 0.05}


@pytest.mark.parametrize("bad", ["BTCUSDT", "ETHUSDT"])
def test_kill_switch_closes_the_rest_when_one_close_fails(tmp_path, monkeypatch, bad):
    broker = FlakyBroker(bad)
    store, trader, signal = make_trader(tmp_path, monkeypatch, broker)

    async def run():
        for symbol in ("BTCUSDT", "ETHUSDT"):
            await trader.open_from_analysis(signal(symbol), force=True)
        return await trader.set_kill_switch(True)

    state = asyncio.run(run())
    assert list(state["kill_switch_failures"]) == [bad]
    assert [p["symbol"] for p in store.list_positions(status="OPEN")] == [bad]
    assert broker.attempts.count(bad) == 2  # one retry


def test_one_failing_symbol_does_not_stop_other_stops(tmp_path, monkeypatch):
    broker = FlakyBroker("ETHUSDT")
    quotes = Quotes()
    store, trader, signal = make_trader(tmp_path, monkeypatch, broker, quotes=quotes)

    async def run():
        for symbol in ("BTCUSDT", "ETHUSDT"):
            await trader.open_from_analysis(signal(symbol), force=True)
        quotes.mark = 80.0
        await trader.sync_positions()

    asyncio.run(run())
    assert sorted(broker.attempts) == ["BTCUSDT", "ETHUSDT"]
    assert [p["symbol"] for p in store.list_positions(status="OPEN")] == ["ETHUSDT"]
