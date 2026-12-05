import asyncio

import httpx
import pytest

from lca.binance import Binance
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
