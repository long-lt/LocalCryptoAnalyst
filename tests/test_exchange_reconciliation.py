import asyncio

import httpx
import pytest

from lca.binance import Binance, DataError
from lca.user_stream import decode_user_event, user_stream_url
from tests.test_algo_execution import FakeBinance, _broker


def test_usdm_private_stream_uses_current_mainnet_and_testnet_paths():
    assert user_stream_url("key/value", mode="live") == (
        "wss://fstream.binance.com/private/ws/key%2Fvalue"
    )
    assert user_stream_url("key/value", mode="testnet") == (
        "wss://stream.binancefuture.com/ws/key%2Fvalue"
    )


def test_user_stream_decodes_direct_and_combined_algo_update_events():
    direct = decode_user_event('{"e":"ALGO_UPDATE","o":{"s":"BTCUSDT","X":"NEW"}}')
    combined = decode_user_event('{"stream":"private","data":{"e":"ALGO_UPDATE","o":{"s":"ETHUSDT"}}}')
    assert direct["e"] == "ALGO_UPDATE" and direct["o"]["s"] == "BTCUSDT"
    assert combined["e"] == "ALGO_UPDATE" and combined["o"]["s"] == "ETHUSDT"
    assert decode_user_event("not-json") is None
    assert decode_user_event("[]") is None


def test_listen_key_request_uses_api_key_without_hmac_signature():
    seen = {}

    async def handler(request):
        seen["method"] = request.method
        seen["url"] = str(request.url)
        seen["api_key"] = request.headers.get("X-MBX-APIKEY")
        return httpx.Response(200, json={"listenKey": "abc123"})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            client = Binance(http, min_interval=0, base_url="https://testnet.binancefuture.com",
                             api_key="test-key", api_secret="test-secret")
            return await client.user_stream_request("POST")

    result = asyncio.run(run())
    assert result == {"listenKey": "abc123"}
    assert seen["method"] == "POST"
    assert seen["api_key"] == "test-key"
    assert "signature=" not in seen["url"]
    assert "timestamp=" not in seen["url"]


def test_reconcile_accepts_a_live_native_stop_with_matching_price():
    client = FakeBinance()
    client.position_amt = 1.0
    client.algos["700"] = {
        "algoId": 700, "symbol": "BTCUSDT", "side": "SELL",
        "orderType": "STOP_MARKET", "algoStatus": "NEW",
        "triggerPrice": "90", "closePosition": True,
    }
    pos = {
        "id": "position-1", "symbol": "BTCUSDT", "direction": "LONG",
        "quantity": 1.0, "stop": 90.0, "execution_mode": "testnet",
        "sl_order_id": "algo:700", "tp_order_id": None, "tp1_order_id": None,
    }

    report = asyncio.run(_broker(client).reconcile([pos]))

    assert report["synced"] is True
    assert report["entries_blocked"] is False
    assert report["unprotected_positions"] == []


@pytest.mark.parametrize("rows", [[], [{"symbol": "BTCUSDT"}]])
def test_missing_position_data_preserves_stop_and_local_position(rows):
    from lca.execution import ExecutionUnknown

    class MissingPosition(FakeBinance):
        async def signed(self, method, route, **params):
            if route.endswith("/positionRisk"):
                return rows
            return await super().signed(method, route, **params)

    venue = MissingPosition()
    broker = _broker(venue)
    pos = {"id": "p", "symbol": "BTCUSDT", "quantity": 1, "direction": "LONG", "sl_order_id": "algo:700"}
    report = asyncio.run(broker.reconcile([pos]))
    assert report["entries_blocked"] and not report["exchange_closed"]
    with pytest.raises(ExecutionUnknown):
        asyncio.run(broker.close_position(pos, mark_price=100, reason="MANUAL", fee_bps=5))
    assert all(method != "DELETE" for method, _, _ in venue.calls)


def test_reconcile_rejects_under_sized_reduce_only_and_unbounded_legacy_stops():
    client = FakeBinance()
    client.position_amt = 2.0
    client.algos["701"] = {
        "algoId": 701, "symbol": "BTCUSDT", "side": "SELL",
        "orderType": "STOP_MARKET", "algoStatus": "NEW",
        "triggerPrice": "90", "closePosition": False, "reduceOnly": True, "quantity": "1.0",
    }
    pos_algo = {
        "id": "p-algo", "symbol": "BTCUSDT", "direction": "LONG",
        "quantity": 2.0, "stop": 90.0, "execution_mode": "testnet",
        "sl_order_id": "algo:701", "tp_order_id": None, "tp1_order_id": None,
    }
    rep_algo = asyncio.run(_broker(client).reconcile([pos_algo]))
    assert rep_algo["entries_blocked"] is True
    assert rep_algo["unprotected_positions"]

    class LegacyStop(FakeBinance):
        async def signed(self, method, route, **params):
            if route == "/fapi/v1/openOrders":
                return [
                    {
                        "orderId": 88, "symbol": "ETHUSDT", "side": "SELL",
                        "type": "STOP_MARKET", "status": "NEW",
                        "stopPrice": "90", "closePosition": True,
                    },
                    {
                        "orderId": 88, "symbol": "BTCUSDT", "side": "SELL",
                        "type": "STOP_MARKET", "status": "NEW",
                        "stopPrice": "90", "closePosition": False, "reduceOnly": False,
                    },
                ]
            return await super().signed(method, route, **params)

    pos_legacy = {
        "id": "p-legacy", "symbol": "BTCUSDT", "direction": "LONG",
        "quantity": 2.0, "stop": 90.0, "execution_mode": "testnet",
        "sl_order_id": "88", "tp_order_id": None, "tp1_order_id": None,
    }
    legacy_client = LegacyStop()
    legacy_client.position_amt = 2.0
    rep_legacy = asyncio.run(_broker(legacy_client).reconcile([pos_legacy]))
    assert rep_legacy["entries_blocked"] is True
    assert rep_legacy["unprotected_positions"]


def test_reconcile_rejects_malformed_position_risk_and_confirms_market_close_with_window():
    from lca.execution import ExecutionError

    class BadSchema(FakeBinance):
        async def signed(self, method, route, **params):
            if route.endswith("/positionRisk"):
                return {"unexpected": "dict"}
            return await super().signed(method, route, **params)

    with pytest.raises(ExecutionError):
        asyncio.run(_broker(BadSchema()).reconcile([]))

    class MarketClose503Sl(FakeBinance):
        async def signed(self, method, route, **params):
            if route == "/fapi/v1/order" and method == "GET" and params.get("origClientOrderId"):
                return {
                    "orderId": 9001, "symbol": "BTCUSDT", "side": "SELL",
                    "status": "FILLED", "executedQty": "1.0", "updateTime": 1_700_000_000_000,
                }
            if route == "/fapi/v1/algoOrder" and method == "GET":
                raise DataError("Binance /fapi/v1/algoOrder: HTTP 503")
            if route == "/fapi/v1/userTrades":
                self.calls.append((method, route, params))
                return [{
                    "orderId": 9001, "side": "SELL", "qty": "1.0", "price": "105.0",
                    "commission": "0.05", "commissionAsset": "USDT",
                }]
            return await super().signed(method, route, **params)

    venue = MarketClose503Sl()
    pos = {
        "id": "pos-close-1", "symbol": "BTCUSDT", "direction": "LONG",
        "quantity": 1.0, "stop": 90.0, "execution_mode": "testnet",
        "sl_order_id": "algo:700", "tp_order_id": None, "tp1_order_id": None,
    }
    summary = asyncio.run(_broker(venue)._confirmed_close_execution(pos, 1.0, 5.0))
    assert summary is not None and summary["exit_price"] == 105.0
    ut_params = next(p for _, r, p in venue.calls if r == "/fapi/v1/userTrades")
    assert "startTime" in ut_params and "endTime" in ut_params and "fromId" not in ut_params
    assert ut_params["endTime"] - ut_params["startTime"] <= 7 * 86_400_000


def test_confirmed_close_continues_to_tp_when_sl_lookup_errors_and_rejects_bad_open_algos():
    from lca.execution import ExecutionError

    class Sl503TpOk(FakeBinance):
        async def signed(self, method, route, **params):
            if route == "/fapi/v1/algoOrder" and method == "GET":
                if params.get("algoId") == 700:
                    raise DataError("Binance /fapi/v1/algoOrder: HTTP 503")
                return {"algoId": 701, "actualOrderId": "9002"}
            if route == "/fapi/v1/order" and method == "GET" and params.get("orderId") == 9002:
                return {"orderId": 9002, "symbol": "BTCUSDT", "side": "SELL", "status": "FILLED", "executedQty": "1.0"}
            if route == "/fapi/v1/userTrades":
                return [{
                    "orderId": 9002, "side": "SELL", "qty": "1.0", "price": "112.0",
                    "commission": "0.06", "commissionAsset": "USDT",
                }]
            return await super().signed(method, route, **params)

    pos = {
        "id": "pos-tp-close", "symbol": "BTCUSDT", "direction": "LONG",
        "quantity": 1.0, "stop": 90.0, "execution_mode": "testnet",
        "sl_order_id": "algo:700", "tp_order_id": "algo:701", "tp1_order_id": None,
    }
    res = asyncio.run(_broker(Sl503TpOk())._confirmed_close_execution(pos, 1.0, 5.0))
    assert res is not None and res["exit_price"] == 112.0

    class BadAlgos(FakeBinance):
        async def signed(self, method, route, **params):
            if route == "/fapi/v1/openAlgoOrders":
                return {}
            return await super().signed(method, route, **params)

    with pytest.raises(ExecutionError):
        asyncio.run(_broker(BadAlgos()).reconcile([]))

    class MissingUntrackedAmt(FakeBinance):
        async def signed(self, method, route, **params):
            if route.endswith("/positionRisk"):
                return [{"symbol": "SOLUSDT"}]
            return await super().signed(method, route, **params)

    rep = asyncio.run(_broker(MissingUntrackedAmt()).reconcile([]))
    assert rep["entries_blocked"] is True and rep["synced"] is False
