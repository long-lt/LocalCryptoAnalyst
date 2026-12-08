"""Regression tests for security and execution hardening audit findings (Critical + High + Medium)."""
import asyncio
from urllib.parse import parse_qs

import httpx
import pytest
from fastapi.testclient import TestClient

from lca.api import create_app
from lca.binance import Binance
from lca.config import Settings
from lca.execution import BinanceFuturesBroker, ExecutionUnknown
from lca.funding import reconcile_wallet
from lca.store import Store
from lca.trader import EntryBlocked, Trader


def test_critical_rollback_partial_fill_raises_execution_unknown():
    """If emergency reduceOnly close after SL failure is partially filled or EXPIRED, raise ExecutionUnknown."""
    def handler(request):
        path = request.url.path
        params = {k: v[0] for k, v in parse_qs(request.url.query.decode("utf-8")).items()}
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
            return httpx.Response(400, json={"code": -4046, "msg": "No need"})
        if path == "/fapi/v1/leverage":
            return httpx.Response(200, json={"leverage": 2})
        if path == "/fapi/v1/order" and request.method == "POST":
            if params.get("reduceOnly") != "true":
                return httpx.Response(200, json={"orderId": 1001, "avgPrice": "50000.0", "executedQty": "0.010", "status": "FILLED"})
            # Partial / expired rollback leaves 0.006 BTC naked!
            return httpx.Response(200, json={"orderId": 1099, "avgPrice": "49990.0", "executedQty": "0.004", "status": "EXPIRED"})
        if path == "/fapi/v1/algoOrder" and request.method == "POST":
            return httpx.Response(400, json={"code": -2021, "msg": "Order would immediately trigger."})
        if path == "/fapi/v1/algoOrder" and request.method == "DELETE":
            return httpx.Response(400, json={"code": -2013, "msg": "Order does not exist."})
        raise AssertionError(f"Unhandled {request.method} {path}")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            client = Binance(http, min_interval=0, api_key="k", api_secret="s")
            broker = BinanceFuturesBroker(client, mode="testnet")
            with pytest.raises(ExecutionUnknown, match="chưa khớp đủ"):
                await broker.open_position(
                    "BTCUSDT", "LONG", mark_price=50000, quantity=0.01, leverage=2,
                    stop=49000, target=52000, client_id="sig-rollback",
                )

    asyncio.run(run())


def test_medium_confirm_tp1_fill_estimates_bnb_commission_in_usdt():
    """confirm_tp1_fill must not treat BNB commission as USDT; fallback to configured fee_bps."""
    def handler(request):
        path = request.url.path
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
        if path == "/fapi/v1/algoOrder" and request.method == "GET":
            return httpx.Response(200, json={
                "algoId": 5001, "algoStatus": "FINISHED", "actualOrderId": "9001",
                "actualPrice": "51000.0",
            })
        if path == "/fapi/v1/order" and request.method == "GET":
            return httpx.Response(200, json={
                "orderId": 9001, "status": "FILLED", "avgPrice": "51000.0", "executedQty": "0.010",
            })
        if path == "/fapi/v1/userTrades":
            return httpx.Response(200, json=[{
                "orderId": 9001, "qty": "0.010", "price": "51000.0",
                "commission": "0.0005", "commissionAsset": "BNB",
            }])
        raise AssertionError(f"Unhandled {request.method} {path}")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            client = Binance(http, min_interval=0, api_key="k", api_secret="s")
            broker = BinanceFuturesBroker(client, mode="testnet")
            res = await broker.confirm_tp1_fill(
                {"symbol": "BTCUSDT", "quantity": 0.02, "tp1_order_id": "algo:5001"},
                fee_bps=5.0,
            )
            assert res is not None
            # 51000 * 0.01 * (5 / 10000) = 0.255 USDT (NOT 0.0005 BNB)
            assert res["exit_fee"] == pytest.approx(0.255)

    asyncio.run(run())


def test_high_ssrf_blocked_on_settings_api_and_connectivity_sanitizes_errors(tmp_path):
    def upstream(request):
        return httpx.Response(500, json={"msg": "internal-secret-backend-trace"})

    settings = Settings(db=tmp_path / "sec.db", ollama_url="http://192.168.1.20:11434")
    with TestClient(create_app(settings, transport=httpx.MockTransport(upstream), binance_interval=0)) as client:
        # Unchanged remote URL from .env must still allow saving other settings (e.g. min_rr)
        r_keep = client.put("/api/settings", json={"ollama_url": "http://192.168.1.20:11434", "min_rr": 2.0})
        assert r_keep.status_code == 200 and r_keep.json()["min_rr"] == 2.0

        # Changing URL to a new remote host via API must be rejected (SSRF / key exfiltration)
        r1 = client.put("/api/settings", json={"openai_base_url": "https://attacker.example/v1"})
        assert r1.status_code == 422
        r2 = client.put("/api/settings", json={"ollama_url": "http://169.254.169.254:11434"})
        assert r2.status_code == 422
        # Localhost / official OpenAI host remains allowed
        r3 = client.put("/api/settings", json={"openai_base_url": "https://api.openai.com/v1", "ollama_url": "http://127.0.0.1:11434"})
        assert r3.status_code == 200

        # CodeQL: connectivity must not leak raw Binance DataError route/status details
        conn = client.get("/api/system/connectivity")
        assert conn.status_code == 200
        body = conn.json()
        assert body["binance"]["status"] == "unavailable"
        detail = body["binance"]["detail"]
        assert "/fapi/v1/time" not in detail and "HTTP 500" not in detail


def test_high_trader_require_initial_reconcile_blocks_entries_until_reconciled(tmp_path):
    store = Store(tmp_path / "boot.db")

    class DummyBroker:
        mode = "testnet"

    trader = Trader(None, store, live_quotes=None, broker=DummyBroker(), require_initial_reconcile=True)
    assert trader._exchange_entries_blocked is True
    with pytest.raises(EntryBlocked, match="chưa được đối soát sạch"):
        asyncio.run(trader.open_from_analysis("nonexistent"))


def test_high_reconcile_wallet_uses_lock_and_skips_stale_tp1_position(tmp_path):
    store = Store(tmp_path / "fund.db")
    store.trader_account()
    opened_at = 1_700_000_000_000
    pos_id = "pos-fund-race"
    with store.connection() as db:
        db.execute("""
            INSERT INTO trader_positions
            (id, analysis_id, symbol, direction, entry, stop, target, quantity, initial_quantity, margin, leverage,
             entry_fee, opened_at, status, tp1_hit, funding_net, funding_fallbacks, realized_pnl)
            VALUES (?, 'sig-1', 'BTCUSDT', 'LONG', 100.0, 95.0, 115.0, 10.0, 10.0, 500.0, 2.0, 0.5, ?, 'OPEN', 0, 0.0, 0, 0.0)
        """, (pos_id, opened_at))

    lock = asyncio.Lock()
    invalidated = []

    class MutatingClient:
        async def get(self, route, **params):
            # Simulate TP1 reducing position quantity while funding_events is awaiting network I/O
            with store.connection() as db:
                db.execute("UPDATE trader_positions SET quantity=5.0, tp1_hit=1 WHERE id=?", (pos_id,))
            return [{"symbol": "BTCUSDT", "fundingTime": opened_at + 3_600_000, "fundingRate": "0.0001", "markPrice": "100.0"}]

    asyncio.run(reconcile_wallet(
        MutatingClient(), store, opened_at + 7_200_000, lock=lock, on_updated=lambda: invalidated.append(True)
    ))
    pos = store.list_positions(status="OPEN")[0]
    # Because quantity/tp1_hit changed mid-flight, stale funding delta must NOT be applied.
    assert pos["funding_checked_at"] is None
    assert invalidated == []


def test_medium_save_trader_account_preserves_kill_switch(tmp_path):
    store = Store(tmp_path / "ks.db")
    store.set_kill_switch(True, "Emergency stop")
    acc = store.save_trader_account(1000.0, 900.0, 1.0, 2.0, 4.0, False)
    assert acc["kill_switch"] == 1
    assert acc["kill_switch_reason"] == "Emergency stop"


@pytest.mark.parametrize("field", ["ollama_url", "openai_base_url"])
@pytest.mark.parametrize("url", [
    "https://[::1",               # unbalanced bracket: urlsplit raises
    "https://localhost:abc",      # non-numeric port: httpx rejects it later
    "https://localhost:99999",    # port out of range
])
def test_settings_api_rejects_malformed_url_with_422(tmp_path, field, url):
    def upstream(request):
        raise AssertionError("Lưu cài đặt không cần truy cập mạng")

    settings = Settings(db=tmp_path / "bad-url.db")
    app = create_app(settings, transport=httpx.MockTransport(upstream), binance_interval=0)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.put("/api/settings", json={field: url})
        assert response.status_code == 422
        assert client.get("/api/settings").json()[field] == getattr(settings, field)


def test_saved_url_with_unusual_port_does_not_discard_other_overrides(tmp_path):
    def upstream(request):
        raise AssertionError("Đọc cài đặt không cần truy cập mạng")

    db = tmp_path / "legacy-url.db"
    Store(db).save_settings({"ollama_url": "http://127.0.0.1:+11434", "min_rr": 2.5})
    app = create_app(Settings(db=db), transport=httpx.MockTransport(upstream), binance_interval=0)
    with TestClient(app) as client:
        assert client.get("/api/settings").json()["min_rr"] == 2.5
        # The untouched legacy URL must not block saving another field either.
        saved = client.put("/api/settings", json={"min_rr": 3.0})
        assert saved.status_code == 200 and saved.json()["min_rr"] == 3.0
