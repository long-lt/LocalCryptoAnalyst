import asyncio

import pytest

from lca.binance import DataError
from lca.execution import BinanceFuturesBroker, ExecutionError, ExecutionUnknown


class FakeBinance:
    def __init__(self):
        self.calls = []
        self.algos = {}
        self.orders = {}
        self.user_trades = []
        self.next_algo_id = 100
        self.next_order_id = 500
        self.fail_algo_types = set()
        self.position_amt = 1.0
        self.dual_side = False
        self.fail_reduce_market = False

    def has_credentials(self):
        return True

    async def symbol_filters(self, symbol):
        return {
            "symbol": symbol,
            "tick_size": "0.1",
            "step_size": "0.001",
            "min_qty": "0.001",
            "max_qty": "100000",
            "min_notional": "5",
        }

    async def signed(self, method, route, **params):
        self.calls.append((method, route, params.copy()))
        if route == "/fapi/v1/positionSide/dual" and method == "GET":
            return {"dualSidePosition": self.dual_side}

        if route in ("/fapi/v1/marginType", "/fapi/v1/leverage"):
            return {"ok": True}

        if route == "/fapi/v1/order" and method == "POST":
            order_id = self.next_order_id
            self.next_order_id += 1
            if params.get("type") == "MARKET" and params.get("reduceOnly") and self.fail_reduce_market:
                raise DataError("Binance /fapi/v1/order: HTTP 503 (simulated close outage)")
            if params.get("type") == "MARKET" and not params.get("reduceOnly"):
                row = {
                    "orderId": order_id,
                    "symbol": params.get("symbol"),
                    "side": params.get("side"),
                    "type": "MARKET",
                    "status": "FILLED",
                    "executedQty": params.get("quantity", "1"),
                    "avgPrice": "100",
                    "clientOrderId": params.get("newClientOrderId", ""),
                }
                self.orders[str(order_id)] = row
                self.user_trades.append({
                    "orderId": order_id, "side": params["side"], "qty": row["executedQty"],
                    "price": "100", "commission": "0.002252", "commissionAsset": "USDT",
                })
                return row.copy()
            row = {
                "orderId": order_id,
                "symbol": params.get("symbol"),
                "side": params.get("side"),
                "type": params.get("type"),
                "status": "FILLED",
                "executedQty": params.get("quantity", "1"),
                "avgPrice": "111",
                "clientOrderId": params.get("newClientOrderId", ""),
            }
            self.orders[str(order_id)] = row
            if params.get("type") == "MARKET" and params.get("reduceOnly"):
                self.user_trades.append({
                    "orderId": order_id, "side": params.get("side"),
                    "qty": params.get("quantity", "1"), "price": "111",
                    "commission": "0.00555", "commissionAsset": "USDT", "time": 1,
                })
                self.position_amt = 0.0
            return row.copy()

        if route == "/fapi/v1/order" and method == "GET":
            if params.get("origClientOrderId"):
                for value in self.orders.values():
                    if value.get("clientOrderId") == params["origClientOrderId"]:
                        return value.copy()
                raise DataError("Binance /fapi/v1/order: HTTP 400 (-2013: Order does not exist)")
            return self.orders[str(params["orderId"])].copy()

        if route == "/fapi/v1/order" and method == "DELETE":
            return {"orderId": params["orderId"], "status": "CANCELED"}

        if route == "/fapi/v1/algoOrder" and method == "POST":
            order_type = params["type"]
            if order_type in self.fail_algo_types:
                raise DataError("Binance /fapi/v1/algoOrder: HTTP 400 (-1000: rejected)")
            algo_id = self.next_algo_id
            self.next_algo_id += 1
            row = {
                "algoId": algo_id,
                "clientAlgoId": params["clientAlgoId"],
                "symbol": params["symbol"],
                "orderType": order_type,
                "algoStatus": "NEW",
                "triggerPrice": params["triggerPrice"],
                "quantity": params.get("quantity"),
                "closePosition": params.get("closePosition") == "true",
                "reduceOnly": params.get("reduceOnly") == "true",
                "actualOrderId": "",
            }
            self.algos[str(algo_id)] = row
            return row.copy()

        if route == "/fapi/v1/algoOrder" and method == "GET":
            if params.get("algoId") is not None:
                return self.algos[str(params["algoId"])].copy()
            for row in self.algos.values():
                if row["clientAlgoId"] == params.get("clientAlgoId"):
                    return row.copy()
            raise DataError("Binance /fapi/v1/algoOrder: HTTP 400 (-2013: Order does not exist)")

        if route == "/fapi/v1/algoOrder" and method == "DELETE":
            row = self.algos.get(str(params.get("algoId")))
            if row is None:
                raise DataError("Binance /fapi/v1/algoOrder: HTTP 400 (-2013: Order does not exist)")
            row["algoStatus"] = "CANCELED"
            return {"algoId": row["algoId"], "code": 200}

        if route == "/fapi/v1/userTrades":
            if params.get("orderId") is not None:
                return [row for row in self.user_trades if str(row.get("orderId")) == str(params["orderId"])]
            return self.user_trades

        if route == "/fapi/v1/openAlgoOrders":
            return [row.copy() for row in self.algos.values() if row.get("algoStatus") == "NEW"]

        if route == "/fapi/v1/openOrders":
            return [row.copy() for row in self.orders.values() if row.get("status") == "NEW"]

        if route == "/fapi/v2/positionRisk":
            return [{
                "symbol": "BTCUSDT",
                "positionAmt": str(self.position_amt),
                "entryPrice": "100",
                "unRealizedProfit": "0",
            }]

        if route == "/fapi/v2/balance":
            return [{"asset": "USDT", "balance": "1000", "availableBalance": "800"}]

        raise AssertionError(f"Unexpected Binance call: {method} {route} {params}")


def _broker(client=None):
    return BinanceFuturesBroker(client or FakeBinance(), mode="testnet")


def test_live_entry_routes_sl_tp_and_tp1_through_algo_service():
    client = FakeBinance()
    broker = _broker(client)

    result = asyncio.run(broker.open_position(
        "BTCUSDT",
        "LONG",
        mark_price=100,
        quantity=1,
        leverage=2,
        stop=90,
        target=120,
        tp1=110,
        client_id="analysis-123",
    ))

    algo_posts = [
        params for method, route, params in client.calls
        if method == "POST" and route == "/fapi/v1/algoOrder"
    ]
    assert [row["type"] for row in algo_posts] == [
        "STOP_MARKET", "TAKE_PROFIT_MARKET", "TAKE_PROFIT_MARKET"
    ]
    assert all(row["algoType"] == "CONDITIONAL" for row in algo_posts)
    assert all(row["workingType"] == "MARK_PRICE" for row in algo_posts)
    assert all("triggerPrice" in row and "stopPrice" not in row for row in algo_posts)
    assert algo_posts[0]["closePosition"] == "true"
    assert algo_posts[1]["closePosition"] == "true"
    assert algo_posts[2]["reduceOnly"] == "true"
    assert algo_posts[2]["quantity"] == "0.5"

    plain_order_types = [
        params.get("type") for method, route, params in client.calls
        if method == "POST" and route == "/fapi/v1/order"
    ]
    assert plain_order_types == ["MARKET"]
    assert result["sl_order_id"] == "algo:100"
    assert result["tp_order_id"] == "algo:101"
    assert result["tp1_order_id"] == "algo:102"
    assert result["entry_fee"] == 0.002252
    assert result["tp1"] == 110.0
    assert result["warnings"] == []


def test_move_stop_places_and_verifies_new_stop_before_canceling_legacy_stop():
    client = FakeBinance()
    broker = _broker(client)
    pos = {
        "id": "position-1",
        "symbol": "BTCUSDT",
        "direction": "LONG",
        "sl_order_id": "77",  # pre-migration plain orderId
    }

    result = asyncio.run(broker.move_stop(pos, 101))

    relevant = [
        (method, route, params)
        for method, route, params in client.calls
        if route in ("/fapi/v1/algoOrder", "/fapi/v1/order")
    ]
    post_index = next(i for i, item in enumerate(relevant)
                      if item[0] == "POST" and item[1] == "/fapi/v1/algoOrder")
    verify_index = next(i for i, item in enumerate(relevant)
                        if item[0] == "GET" and item[1] == "/fapi/v1/algoOrder")
    legacy_cancel_index = next(i for i, item in enumerate(relevant)
                               if item[0] == "DELETE" and item[1] == "/fapi/v1/order")
    assert post_index < verify_index < legacy_cancel_index
    assert not any(item[0] == "DELETE" and item[1] == "/fapi/v1/algoOrder" for item in relevant)
    assert result["stop"] == 101
    assert result["sl_order_id"] == "algo:100"


def test_failed_replacement_keeps_old_stop_and_does_not_cancel_it():
    client = FakeBinance()
    client.fail_algo_types.add("STOP_MARKET")
    broker = _broker(client)

    with pytest.raises(ExecutionError, match="Không tạo hoặc truy vấn được Algo STOP_MARKET"):
        asyncio.run(broker.move_stop({
            "id": "position-1",
            "symbol": "BTCUSDT",
            "direction": "LONG",
            "sl_order_id": "77",
        }, 101))

    assert not any(method == "DELETE" for method, _, _ in client.calls)
    assert not any(route == "/fapi/v1/order" and params.get("orderId") == "77"
                   for _, route, params in client.calls)


def test_tp1_is_booked_only_after_actual_order_and_user_trade_are_visible():
    client = FakeBinance()
    client.algos["900"] = {
        "algoId": 900,
        "symbol": "BTCUSDT",
        "algoStatus": "FINISHED",
        "actualOrderId": "501",
        "actualPrice": "111.2",
    }
    client.orders["501"] = {
        "orderId": 501,
        "status": "FILLED",
        "executedQty": "0.4",
        "avgPrice": "111.2",
    }
    client.user_trades = [{
        "orderId": 501,
        "qty": "0.4",
        "commission": "0.002",
        "commissionAsset": "USDT",
    }]
    broker = _broker(client)

    result = asyncio.run(broker.confirm_tp1_fill({
        "symbol": "BTCUSDT",
        "direction": "LONG",
        "quantity": 1.0,
        "tp1_order_id": "algo:900",
    }, fee_bps=5))

    assert result == {
        "fill_price": 111.2,
        "closed_qty": 0.4,
        "exit_fee": 0.002,
        "exchange_order_id": "501",
    }


def test_pending_tp1_order_does_not_create_a_local_partial_fill():
    client = FakeBinance()
    client.algos["901"] = {
        "algoId": 901,
        "symbol": "BTCUSDT",
        "algoStatus": "NEW",
        "actualOrderId": "",
    }
    broker = _broker(client)

    result = asyncio.run(broker.confirm_tp1_fill({
        "symbol": "BTCUSDT",
        "direction": "LONG",
        "quantity": 1.0,
        "tp1_order_id": "algo:901",
    }, fee_bps=5))

    assert result is None
    assert not any(route == "/fapi/v1/userTrades" for _, route, _ in client.calls)


def test_close_only_cancels_bot_owned_orders_and_checks_exchange_quantity():
    client = FakeBinance()
    broker = _broker(client)

    result = asyncio.run(broker.close_position({
        "id": "position-1",
        "symbol": "BTCUSDT",
        "direction": "LONG",
        "quantity": 1.0,
        "sl_order_id": None,
        "tp_order_id": None,
        "tp1_order_id": None,
    }, mark_price=100, reason="MANUAL", fee_bps=5))

    assert result["exit_price"] == 111
    assert result["warnings"] == []
    assert not any(route == "/fapi/v1/allOpenOrders" for _, route, _ in client.calls)
    close_orders = [
        params for method, route, params in client.calls
        if method == "POST" and route == "/fapi/v1/order"
    ]
    assert len(close_orders) == 1
    assert close_orders[0]["reduceOnly"] == "true"
    assert close_orders[0]["quantity"] == "1"


def test_close_refuses_to_overwrite_unmanaged_exchange_quantity():
    client = FakeBinance()
    client.position_amt = 1.75
    broker = _broker(client)

    with pytest.raises(ExecutionError, match="lệch vị thế bot"):
        asyncio.run(broker.close_position({
            "id": "position-1",
            "symbol": "BTCUSDT",
            "direction": "LONG",
            "quantity": 1.0,
            "sl_order_id": "88",
            "tp_order_id": None,
            "tp1_order_id": None,
        }, mark_price=100, reason="MANUAL", fee_bps=5))

    assert not any(method == "DELETE" for method, _, _ in client.calls)
    assert not any(method == "POST" and route == "/fapi/v1/order"
                   for method, route, _ in client.calls)



def test_live_entry_fails_closed_when_account_is_in_hedge_mode():
    client = FakeBinance()
    client.dual_side = True
    broker = _broker(client)

    with pytest.raises(ExecutionError, match="chỉ hỗ trợ Binance One-way Mode"):
        asyncio.run(broker.open_position(
            "BTCUSDT",
            "LONG",
            mark_price=100,
            quantity=1,
            leverage=2,
            stop=90,
            target=120,
            tp1=110,
            client_id="analysis-hedge",
        ))

    assert not any(method == "POST" and route in (
        "/fapi/v1/order", "/fapi/v1/algoOrder"
    ) for method, route, _ in client.calls)



def test_failed_market_exit_keeps_the_exchange_stop_active():
    client = FakeBinance()
    client.fail_reduce_market = True
    client.algos["700"] = {
        "algoId": 700,
        "clientAlgoId": "lca_sl_existing",
        "symbol": "BTCUSDT",
        "orderType": "STOP_MARKET",
        "algoStatus": "NEW",
        "actualOrderId": "",
    }
    broker = _broker(client)

    with pytest.raises(ExecutionUnknown, match="Không rõ trạng thái lệnh đóng"):
        asyncio.run(broker.close_position({
            "id": "position-1",
            "symbol": "BTCUSDT",
            "direction": "LONG",
            "quantity": 1.0,
            "sl_order_id": "algo:700",
            "tp_order_id": None,
            "tp1_order_id": None,
        }, mark_price=100, reason="MANUAL", fee_bps=5))

    assert client.algos["700"]["algoStatus"] == "NEW"
    assert not any(method == "DELETE" and route == "/fapi/v1/algoOrder"
                   for method, route, _ in client.calls)


def test_reconcile_requires_bot_owned_close_order_and_exact_user_trades():
    from lca.execution import exit_client_order_id

    client = FakeBinance()
    client.position_amt = 0.0
    # An unrelated most-recent trade must not be mistaken for this position's exit.
    client.user_trades = [{
        "orderId": 123, "side": "SELL", "qty": "1", "price": "999",
        "commission": "0.01", "commissionAsset": "USDT", "time": 999,
    }]
    broker = _broker(client)
    pos = {
        "id": "position-1", "symbol": "BTCUSDT", "direction": "LONG",
        "quantity": 1.0, "stop": 90.0, "execution_mode": "testnet",
        "sl_order_id": "algo:700", "tp_order_id": None, "tp1_order_id": None,
    }
    client.algos["700"] = {
        "algoId": 700, "symbol": "BTCUSDT", "side": "SELL",
        "orderType": "STOP_MARKET", "algoStatus": "CANCELED",
        "actualOrderId": "",
    }

    report = asyncio.run(broker.reconcile([pos]))

    assert report["entries_blocked"] is True
    assert report["exchange_closed"] == []
    assert report["unverified_closes"][0]["pos_id"] == "position-1"


def test_reconcile_uses_deterministic_market_close_and_actual_fee():
    from lca.execution import exit_client_order_id

    client = FakeBinance()
    client.position_amt = 0.0
    cid = exit_client_order_id("position-1")
    client.orders["801"] = {
        "orderId": 801, "symbol": "BTCUSDT", "side": "SELL", "type": "MARKET",
        "status": "FILLED", "executedQty": "1", "avgPrice": "105",
        "clientOrderId": cid,
    }
    client.user_trades = [{
        "orderId": 801, "side": "SELL", "qty": "1", "price": "105",
        "commission": "0.0525", "commissionAsset": "USDT", "time": 100,
    }]
    pos = {
        "id": "position-1", "symbol": "BTCUSDT", "direction": "LONG",
        "quantity": 1.0, "stop": 90.0, "execution_mode": "testnet",
        "sl_order_id": None, "tp_order_id": None, "tp1_order_id": None,
    }

    report = asyncio.run(_broker(client).reconcile([pos]))

    assert report["entries_blocked"] is False
    assert report["exchange_closed"][0]["exit_price"] == 105.0
    assert report["exchange_closed"][0]["exit_fee"] == 0.0525
    assert report["exchange_closed"][0]["exchange_order_id"] == "801"


def test_reconcile_detects_missing_or_mismatched_native_stop():
    client = FakeBinance()
    client.position_amt = 1.0
    client.algos["700"] = {
        "algoId": 700, "symbol": "BTCUSDT", "side": "SELL",
        "orderType": "STOP_MARKET", "algoStatus": "NEW",
        "triggerPrice": "89", "closePosition": True,
    }
    pos = {
        "id": "position-1", "symbol": "BTCUSDT", "direction": "LONG",
        "quantity": 1.0, "stop": 90.0, "execution_mode": "testnet",
        "sl_order_id": "algo:700", "tp_order_id": None, "tp1_order_id": None,
    }

    report = asyncio.run(_broker(client).reconcile([pos]))

    assert report["entries_blocked"] is True
    assert report["unprotected_positions"][0]["stop_state"] == "invalid"


def test_reconcile_detects_untracked_exchange_exposure_without_touching_it():
    client = FakeBinance()
    client.position_amt = 0.0
    client.extra_positions = [{
        "symbol": "ETHUSDT", "positionAmt": "0.25",
        "entryPrice": "3000", "unRealizedProfit": "5",
    }]
    original = client.signed

    async def signed(method, route, **params):
        if route == "/fapi/v2/positionRisk":
            return [
                {"symbol": "BTCUSDT", "positionAmt": "0"},
                *client.extra_positions,
            ]
        return await original(method, route, **params)

    client.signed = signed
    report = asyncio.run(_broker(client).reconcile([]))

    assert report["entries_blocked"] is True
    assert report["untracked_exchange_positions"][0]["symbol"] == "ETHUSDT"
    assert not any(method in ("POST", "DELETE") for method, _, _ in client.calls)


def test_exit_client_order_id_is_deterministic_and_exchange_safe():
    from lca.execution import exit_client_order_id

    first = exit_client_order_id("position-1")
    assert first == exit_client_order_id("position-1")
    assert first.startswith("lca_x_")
    assert len(first) <= 36


def test_pending_close_survives_restart_and_waits_for_fills(tmp_path, monkeypatch):
    from lca.execution import exit_client_order_id
    from lca.store import Store

    async def no_delay(_):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_delay)

    class DelayedClose(FakeBinance):
        visible = False
        fills_ready = False

        async def signed(self, method, route, **params):
            if route.endswith("/order") and method == "POST":
                order = await super().signed(method, route, **params)
                self.position_amt = 1  # stale positionRisk on the next invocation
                return {**order, "status": "NEW", "executedQty": "0", "avgPrice": "0"}
            if route.endswith("/order") and method == "GET":
                assert params["origClientOrderId"] == exit_client_order_id("p")
                if not self.visible:
                    raise DataError("HTTP 400 (-2013: Order does not exist)")
            if route.endswith("/userTrades") and not self.fills_ready:
                self.fills_ready = True
                return []
            return await super().signed(method, route, **params)

    client = DelayedClose()
    pos = {"id": "p", "symbol": "BTCUSDT", "direction": "LONG", "quantity": 1}
    async def attempt():
        broker = _broker(client)
        broker.close_store = Store(tmp_path / "db")
        return await broker.close_position(pos, mark_price=100, reason="MANUAL", fee_bps=5)

    with pytest.raises(ExecutionUnknown):
        asyncio.run(attempt())
    client.visible = True
    client.user_trades[0]["realizedPnl"] = "10.99999999"
    confirmed = asyncio.run(attempt())
    assert confirmed["exit_price"] == 111
    assert confirmed["exit_fee"] == 0.00555
    assert confirmed["gross_pnl"] == 10.99999999
    assert len([1 for method, route, _ in client.calls if method == "POST" and route.endswith("/order")]) == 1


def test_market_close_ack_without_fill_resolves_in_same_call():
    class Acknowledged(FakeBinance):
        async def signed(self, method, route, **params):
            order = await super().signed(method, route, **params)
            if route.endswith("/order") and method == "POST":
                return {"orderId": order["orderId"], "executedQty": "0", "status": "NEW"}
            return order

    client = Acknowledged()
    pos = {"id": "p", "symbol": "BTCUSDT", "direction": "LONG", "quantity": 1}
    result = asyncio.run(_broker(client).close_position(pos, mark_price=100, reason="MANUAL", fee_bps=5))
    assert result["exit_price"] == 111 and result["exit_fee"] == 0.00555
    posts = [p for m, r, p in client.calls if m == "POST" and r.endswith("/order")]
    lookups = [p for m, r, p in client.calls if m == "GET" and r.endswith("/order")]
    assert len(posts) == 1
    assert lookups == [{"symbol": "BTCUSDT", "origClientOrderId": posts[0]["newClientOrderId"]}]
