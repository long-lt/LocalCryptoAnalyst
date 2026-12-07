import asyncio
from decimal import Decimal
import hashlib
import hmac
from urllib.parse import parse_qs

import httpx
import pytest
from fastapi.testclient import TestClient

from lca.api import create_app
from lca.binance import Binance, DataError, parse_symbol_filters
from lca.config import Settings
from lca.execution import BinanceFuturesBroker, ExecutionError, PaperBroker, SymbolRules
from lca.store import Store
from lca.trader import EntryBlocked, Trader
from test_modules import _TradeBinance, _trade_signal


def test_symbol_rules_quantization_and_min_notional():
    filters = parse_symbol_filters({
        "symbol": "BTCUSDT",
        "filters": [
            {"filterType": "PRICE_FILTER", "tickSize": "0.10"},
            {"filterType": "LOT_SIZE", "stepSize": "0.001", "minQty": "0.001", "maxQty": "100"},
            {"filterType": "MIN_NOTIONAL", "notional": "5.0"},
        ],
    })
    rules = SymbolRules.from_exchange_info(filters)
    assert rules.quantize_price(65432.17) == Decimal("65432.2")
    assert rules.quantize_qty(0.1239) == Decimal("0.123")
    q_px, q_qty = rules.validate_order(65000.04, 0.0029)
    assert q_px == Decimal("65000.0")
    assert q_qty == Decimal("0.002")
    with pytest.raises(ExecutionError, match="nhỏ hơn mức tối thiểu"):
        rules.validate_order(65000.0, 0.0005)
    with pytest.raises(ExecutionError, match="minNotional"):
        rules.validate_order(100.0, 0.01)


def test_binance_signed_computes_valid_hmac_and_never_leaks_secret():
    captured = {}

    def handler(request):
        if request.url.path == "/fapi/v1/time":
            return httpx.Response(200, json={"serverTime": 1_700_000_000_000})
        if request.url.path == "/fapi/v1/order":
            captured["headers"] = dict(request.headers)
            captured["query"] = request.url.query.decode("utf-8")
            return httpx.Response(400, json={"code": -2019, "msg": "Margin is insufficient."})
        raise AssertionError(request.url.path)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            unconfigured = Binance(http, min_interval=0)
            with pytest.raises(DataError, match="Chưa cấu hình khóa API"):
                await unconfigured.signed("POST", "/fapi/v1/order", symbol="BTCUSDT")

            client = Binance(http, min_interval=0, api_key="pub_key_123", api_secret="super_secret_xyz")
            with pytest.raises(DataError, match="-2019") as exc_info:
                await client.signed("POST", "/fapi/v1/order", symbol="BTCUSDT", side="BUY", type="MARKET", quantity="0.01")
            assert "super_secret_xyz" not in str(exc_info.value)

    asyncio.run(run())
    assert captured["headers"]["x-mbx-apikey"] == "pub_key_123"
    params = parse_qs(captured["query"])
    sig = params["signature"][0]
    raw_without_sig = "&".join(p for p in captured["query"].split("&") if not p.startswith("signature="))
    expected_sig = hmac.new(b"super_secret_xyz", raw_without_sig.encode("utf-8"), hashlib.sha256).hexdigest()
    assert sig == expected_sig


def test_paper_broker_applies_adverse_slippage_and_tp_limit_fill():
    broker = PaperBroker(slippage_bps=10.0, fee_bps=5.0)
    opened = asyncio.run(broker.open_position(
        "BTCUSDT", "LONG",
        mark_price=100.0, quantity=2.0, leverage=2.0,
        stop=95.0, target=110.0, tp1=105.0,
    ))
    assert opened["fill_price"] == pytest.approx(100.1)
    assert opened["execution_mode"] == "paper"

    sl_close = asyncio.run(broker.close_position(
        {"direction": "LONG", "quantity": 2.0}, mark_price=95.0, reason="SL", fee_bps=5.0,
    ))
    assert sl_close["exit_price"] == pytest.approx(95.0 * (1 - 0.001))

    tp_close = asyncio.run(broker.close_position(
        {"direction": "LONG", "quantity": 2.0}, mark_price=110.0, reason="TP", fee_bps=5.0,
    ))
    assert tp_close["exit_price"] == 110.0


def test_binance_futures_broker_lifecycle_and_sl_failsafe():
    calls = []

    def make_handler(*, fail_sl=False):
        algos = {}

        def handler(request):
            path = request.url.path
            params = {k: v[0] for k, v in parse_qs(request.url.query.decode("utf-8")).items()}
            calls.append((request.method, path, params))
            if path == "/fapi/v1/time":
                return httpx.Response(200, json={"serverTime": 1_700_000_000_000})
            if path == "/fapi/v1/exchangeInfo":
                return httpx.Response(200, json={"symbols": [{
                    "symbol": "BTCUSDT",
                    "filters": [
                        {"filterType": "PRICE_FILTER", "tickSize": "0.10"},
                        {"filterType": "LOT_SIZE", "stepSize": "0.001", "minQty": "0.001"},
                        {"filterType": "MIN_NOTIONAL", "notional": "5.0"},
                    ],
                }]})
            if path == "/fapi/v1/positionSide/dual":
                return httpx.Response(200, json={"dualSidePosition": False})
            if path == "/fapi/v1/marginType":
                return httpx.Response(400, json={"code": -4046, "msg": "No need to change margin type."})
            if path == "/fapi/v1/leverage":
                return httpx.Response(200, json={"leverage": int(params["leverage"])})
            if path == "/fapi/v1/order" and request.method == "POST":
                otype = params.get("type")
                if otype == "MARKET" and params.get("reduceOnly") != "true":
                    return httpx.Response(200, json={"orderId": 1001, "avgPrice": "50000.0", "executedQty": "0.010"})
                if otype == "MARKET" and params.get("reduceOnly") == "true":
                    return httpx.Response(200, json={"orderId": 1099, "avgPrice": "49990.0", "executedQty": "0.010"})
            if path == "/fapi/v1/algoOrder" and request.method == "POST":
                if fail_sl and params["type"] == "STOP_MARKET":
                    return httpx.Response(400, json={"code": -2021, "msg": "Order would immediately trigger."})
                algo_id = 1002 + len(algos)
                algos[str(algo_id)] = {"algoId": algo_id, "clientAlgoId": params["clientAlgoId"], "algoStatus": "NEW"}
                return httpx.Response(200, json=algos[str(algo_id)])
            if path == "/fapi/v1/algoOrder" and request.method == "GET":
                row = algos.get(params.get("algoId"))
                if row is None:
                    return httpx.Response(400, json={"code": -2013, "msg": "Order does not exist."})
                return httpx.Response(200, json=row)
            if path == "/fapi/v1/algoOrder" and request.method == "DELETE":
                if params.get("algoId") not in algos:
                    return httpx.Response(400, json={"code": -2013, "msg": "Order does not exist."})
                return httpx.Response(200, json={"algoId": int(params["algoId"])})
            if path == "/fapi/v1/order" and request.method == "DELETE":
                return httpx.Response(200, json={"orderId": int(params["orderId"])})
            if path == "/fapi/v1/order" and request.method == "GET":
                return httpx.Response(400, json={"code": -2013, "msg": "Order does not exist."})
            if path in ("/fapi/v1/openAlgoOrders", "/fapi/v1/openOrders"):
                return httpx.Response(200, json=[])
            if path == "/fapi/v2/positionRisk":
                return httpx.Response(200, json=[{"symbol": "BTCUSDT", "positionAmt": "0.0", "entryPrice": "50000"}])
            if path == "/fapi/v2/balance":
                return httpx.Response(200, json=[{"asset": "USDT", "balance": "1020.0", "availableBalance": "1020.0"}])
            if path == "/fapi/v1/userTrades":
                return httpx.Response(200, json=[{"price": "51500.0", "commission": "0.25"}])
            raise AssertionError(f"Unhandled {request.method} {path}")
        return handler

    async def exercise():
        # 1. Live mode refuses to trade when live_trading_armed=False
        async with httpx.AsyncClient(transport=httpx.MockTransport(make_handler())) as http:
            client = Binance(http, min_interval=0, api_key="k", api_secret="s")
            unarmed = BinanceFuturesBroker(client, mode="live", live_trading_armed=False)
            with pytest.raises(ExecutionError, match="LIVE_TRADING_ARMED"):
                await unarmed.open_position(
                    "BTCUSDT", "LONG", mark_price=50000, quantity=0.01, leverage=2, stop=49000, target=52000,
                )

        # 2. Testnet full order lifecycle + move_stop + reconcile
        calls.clear()
        async with httpx.AsyncClient(transport=httpx.MockTransport(make_handler())) as http:
            client = Binance(http, min_interval=0, api_key="k", api_secret="s")
            broker = BinanceFuturesBroker(client, mode="testnet")
            opened = await broker.open_position(
                "BTCUSDT", "LONG", mark_price=50000, quantity=0.01, leverage=2,
                stop=49000, target=52000, tp1=51000, client_id="sig123",
            )
            assert opened["execution_mode"] == "testnet"
            assert opened["exchange_order_id"] == "1001"
            assert opened["sl_order_id"] == "algo:1002"
            assert opened["tp_order_id"] == "algo:1003"
            assert opened["tp1_order_id"] == "algo:1004"

            moved = await broker.move_stop({"symbol": "BTCUSDT", "direction": "LONG", "sl_order_id": "algo:1002"}, 50000.0)
            assert moved["sl_order_id"] == "algo:1005"
            assert any(m == "DELETE" and p == "/fapi/v1/algoOrder" and q.get("algoId") == "1002" for m, p, q in calls)

            rec = await broker.reconcile([{
                "id": "p1", "symbol": "BTCUSDT", "direction": "LONG", "quantity": 0.01, "entry": 50000.0,
            }])
            # A latest trade that cannot be tied to this position must never become its exit.
            assert rec["exchange_closed"] == []
            assert rec["unverified_closes"][0]["pos_id"] == "p1"
            assert rec["entries_blocked"] is True
            assert rec["balance"]["wallet"] == 1020.0

        # 3. Fail-safe: if STOP_MARKET fails, emergency reduceOnly MARKET close executes immediately
        calls.clear()
        async with httpx.AsyncClient(transport=httpx.MockTransport(make_handler(fail_sl=True))) as http:
            client = Binance(http, min_interval=0, api_key="k", api_secret="s")
            broker = BinanceFuturesBroker(client, mode="testnet")
            with pytest.raises(ExecutionError, match="đóng khẩn vị thế"):
                await broker.open_position(
                    "BTCUSDT", "LONG", mark_price=50000, quantity=0.01, leverage=2, stop=49000, target=52000,
                )
            emergency_closes = [
                params for m, p, params in calls
                if m == "POST" and p == "/fapi/v1/order" and params.get("reduceOnly") == "true" and params.get("type") == "MARKET"
            ]
            assert len(emergency_closes) == 1 and emergency_closes[0]["quantity"] == "0.01"

    asyncio.run(exercise())


def test_kill_switch_closes_positions_blocks_entries_and_persists(tmp_path):
    db_path = tmp_path / "ks.sqlite3"
    store = Store(db_path)
    sig_id = store.save("analysis", "BTCUSDT", {
        "regime": {"regime": "TRENDING_UP", "risk_multiplier": 1.0},
        "decision": _trade_signal(),
    })
    sig_id2 = store.save("analysis", "ETHUSDT", {
        "regime": {"regime": "TRENDING_UP", "risk_multiplier": 1.0},
        "decision": _trade_signal(),
    })
    binance = _TradeBinance(prices=(100.0, 102.0))
    trader = Trader(binance, store, live_quotes=binance)

    async def run():
        pos = await trader.open_from_analysis(sig_id, force=True)
        assert pos is not None and len(store.list_positions(status="OPEN")) == 1

        state = await trader.set_kill_switch(True, close_positions=True, reason="Biến động bất thường")
        assert state["kill_switch"] is True
        assert state["circuit_breaker"]["state"] == "KILL_SWITCH"
        assert state["open_positions"] == []
        assert state["closed_positions"][0]["close_reason"] == "KILL_SWITCH"

        with pytest.raises(EntryBlocked, match="Kill Switch"):
            await trader.open_from_analysis(sig_id2, force=True)

        # Persists across restart
        restarted_store = Store(db_path)
        assert restarted_store.trader_account()["kill_switch"] is True

    asyncio.run(run())

    with TestClient(create_app(Settings(db=db_path), transport=httpx.MockTransport(lambda _: httpx.Response(503)))) as client:
        assert client.get("/api/trader").json()["kill_switch"] is True
        off = client.post("/api/trader/kill-switch", json={"active": False, "close_positions": False, "reason": "Reset"})
        assert off.status_code == 200
        assert off.json()["kill_switch"] is False
        assert off.json()["circuit_breaker"]["state"] == "ACTIVE"


def test_evaluate_trade_intent_kill_switch_returns_consistent_schema():
    from lca.risk import evaluate_trade_intent

    result = evaluate_trade_intent(
        payload={"regime": {"regime": "TRENDING_UP", "risk_multiplier": 1.0}},
        decision={"entry": 100.0, "stop": 98.0, "target": 106.0, "risk_reward": 3.0},
        account={
            "cash": 1000.0,
            "risk_profile": "balanced",
            "kill_switch": True,
            "kill_switch_reason": "Emergency halt",
        },
        open_positions=[],
    )
    assert result["approved"] is False
    assert "circuit_breaker" in result
    assert result["circuit_breaker"]["state"] == "KILL_SWITCH"
    assert any("Emergency halt" in reason for reason in result["reasons"])


def test_monitor_cli_uses_testnet_market_url_in_testnet_mode(tmp_path, monkeypatch):
    import sys
    from lca import monitor
    from lca.binance import TESTNET_URL

    captured = {"binance_urls": []}

    class DummyBinance:
        def __init__(self, http, base_url=None, **kwargs):
            self.base_url = base_url
            captured["binance_urls"].append(base_url)

    async def fake_run_automation(fixed, store, market, *args, **kwargs):
        captured["ran"] = True
        captured["market_client_url"] = market.client.base_url
        captured["archive_network"] = market.archive.network

    monkeypatch.setattr(sys, "argv", ["lca.monitor", "--once"])
    monkeypatch.setattr(monitor.Settings, "load", classmethod(lambda cls: Settings(db=tmp_path / "m.db", execution_mode="testnet")))
    monkeypatch.setattr(monitor, "Binance", DummyBinance)
    monkeypatch.setattr(monitor, "run_automation", fake_run_automation)

    asyncio.run(monitor.main())
    assert captured["ran"] is True
    assert captured["market_client_url"] == TESTNET_URL
    assert captured["archive_network"] == "testnet"
    assert captured["binance_urls"][0] == TESTNET_URL


def test_candle_archive_partitions_networks_and_ignores_legacy_table(tmp_path):
    import json
    from lca.archive import CandleArchive
    from lca.binance import INTERVALS

    store = Store(tmp_path / "archive.db")
    step = INTERVALS["15m"]
    opened = 1_700_000_000_000 // step * step
    as_of = opened + step * 2
    legacy_row = [opened, "100", "105", "99", "102", "10", opened + step - 1, "0", 0, "5"]
    mainnet_row = [opened, "200", "205", "199", "202", "10", opened + step - 1, "0", 0, "5"]
    testnet_row = [opened, "300", "305", "299", "302", "10", opened + step - 1, "0", 0, "5"]

    # Seed unpartitioned legacy contract_candles table
    with store.connection() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS contract_candles(
            symbol TEXT NOT NULL, interval TEXT NOT NULL, opened INTEGER NOT NULL,
            raw TEXT NOT NULL, PRIMARY KEY(symbol, interval, opened)) WITHOUT ROWID""")
        for tf in ("1d", "4h", "1h", "15m"):
            db.execute(
                "INSERT INTO contract_candles VALUES(?,?,?,?)",
                ("BTCUSDT", tf, opened, json.dumps(legacy_row)),
            )

    main_arch = CandleArchive(store, network="mainnet")
    test_arch = CandleArchive(store, network="testnet")
    # Legacy unpartitioned cache must not leak into either network
    assert main_arch.read("BTCUSDT", "15m", opened, opened) == []
    assert test_arch.read("BTCUSDT", "15m", opened, opened) == []

    main_arch.save("BTCUSDT", "15m", [mainnet_row], as_of)
    assert main_arch.read("BTCUSDT", "15m", opened, opened) == [mainnet_row]
    assert test_arch.read("BTCUSDT", "15m", opened, opened) == []

    test_arch.save("BTCUSDT", "15m", [testnet_row], as_of)
    assert main_arch.read("BTCUSDT", "15m", opened, opened) == [mainnet_row]
    assert test_arch.read("BTCUSDT", "15m", opened, opened) == [testnet_row]


def test_futures_archive_partitions_networks_and_replay_reports_legacy_candles(tmp_path):
    import json
    from lca.archive import CandleArchive
    from lca.binance import INTERVALS
    from lca.futures_archive import FuturesArchive
    from research.tsfm_bench.decision_replay import _HistoricalSeries

    store = Store(tmp_path / "futures.db")
    main_fut = FuturesArchive(store, network="mainnet")
    test_fut = FuturesArchive(store, network="testnet")
    main_fut.save("BTCUSDT", [("mark", 1000, 100.0)])
    test_fut.save("BTCUSDT", [("mark", 1000, 999.0), ("mark", 2000, 888.0)])

    with store.connection() as db:
        main_rows = [tuple(r) for r in db.execute(
            "SELECT at, value FROM futures_history_v2 WHERE network='mainnet' AND symbol='BTCUSDT' ORDER BY at"
        ).fetchall()]
        test_rows = [tuple(r) for r in db.execute(
            "SELECT at, value FROM futures_history_v2 WHERE network='testnet' AND symbol='BTCUSDT' ORDER BY at"
        ).fetchall()]
    assert main_rows == [(1000, 100.0)]
    assert test_rows == [(1000, 999.0), (2000, 888.0)]

    # Legacy-only candle table alongside empty v2 table raises explicit re-sync guidance
    step = INTERVALS["15m"]
    opened = 1_700_000_000_000 // step * step
    legacy_row = [opened, "100", "105", "99", "102", "10", opened + step - 1, "0", 0, "5"]
    CandleArchive(store, network="mainnet")  # creates empty contract_candles_v2
    with store.connection() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS contract_candles(
            symbol TEXT NOT NULL, interval TEXT NOT NULL, opened INTEGER NOT NULL,
            raw TEXT NOT NULL, PRIMARY KEY(symbol, interval, opened)) WITHOUT ROWID""")
        for tf in ("1d", "4h", "1h", "15m"):
            db.execute(
                "INSERT INTO contract_candles VALUES(?,?,?,?)",
                ("BTCUSDT", tf, opened, json.dumps(legacy_row)),
            )
    with pytest.raises(ValueError, match="re-sync mainnet candles into contract_candles_v2"):
        _HistoricalSeries(tmp_path, "BTCUSDT", store.path)

    # Legacy-only futures_history alongside empty futures_history_v2 raises explicit re-sync guidance
    legacy_fut_store = Store(tmp_path / "legacy_futures.db")
    FuturesArchive(legacy_fut_store, network="mainnet")  # creates empty futures_history_v2
    with legacy_fut_store.connection() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS futures_history(
            symbol TEXT NOT NULL, source TEXT NOT NULL, at INTEGER NOT NULL, value REAL NOT NULL,
            PRIMARY KEY(symbol,source,at)) WITHOUT ROWID""")
        db.execute("INSERT INTO futures_history VALUES(?,?,?,?)", ("BTCUSDT", "funding", 1000, 0.0001))
    with pytest.raises(ValueError, match="re-sync mainnet futures data into futures_history_v2"):
        _HistoricalSeries(tmp_path, "BTCUSDT", legacy_fut_store.path)
