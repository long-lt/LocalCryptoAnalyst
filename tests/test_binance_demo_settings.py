import asyncio
import types

import httpx
import pytest
from fastapi.testclient import TestClient

from lca import trader as trader_module
from lca.api import create_app
from lca.binance import TESTNET_URL
from lca.config import Settings, mask_api_key, persist_env_updates
from lca.execution import BinanceFuturesBroker
from lca.store import Store
from lca.trader import Trader
from tests.test_algo_execution import FakeBinance


def test_default_settings_use_binance_demo_mode():
    cfg = Settings()
    assert cfg.execution_mode == "testnet"
    assert cfg.allow_testnet_entries is True
    assert mask_api_key("") == ""
    assert mask_api_key("short") == "••••"
    assert mask_api_key("abcdefgh12345678") == "abcd••••5678"


def test_persist_env_updates_preserves_comments_and_other_keys(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("# Header comment\nMIN_RR=1.5\nEXECUTION_MODE=paper\n", encoding="utf-8")
    persist_env_updates(
        {
            "EXECUTION_MODE": "testnet",
            "ALLOW_TESTNET_ENTRIES": "true",
            "BINANCE_TESTNET_API_KEY": "demo_key_12345678",
        },
        env_path=env_file,
    )
    content = env_file.read_text(encoding="utf-8")
    assert "# Header comment" in content
    assert "MIN_RR=1.5" in content
    assert "EXECUTION_MODE=testnet" in content
    assert "ALLOW_TESTNET_ENTRIES=true" in content
    assert "BINANCE_TESTNET_API_KEY=demo_key_12345678" in content
    with pytest.raises(ValueError):
        persist_env_updates({"BINANCE_TESTNET_API_KEY": "bad\nvalue"}, env_path=env_file)


def test_binance_demo_test_save_hot_reload_and_clear(tmp_path):
    state = {
        "dual": False,
        "reject_auth": False,
        "wallet": "5250.50",
        "available": "4800.25",
    }
    seen_hosts: list[str] = []

    def handler(request: httpx.Request):
        seen_hosts.append(f"{request.url.scheme}://{request.url.host}")
        path = request.url.path
        if path == "/fapi/v1/time":
            return httpx.Response(200, json={"serverTime": 1_700_000_000_000})
        if state["reject_auth"]:
            return httpx.Response(401, json={"code": -2015, "msg": "Invalid API-key, IP, or permissions for action."})
        if path == "/fapi/v2/balance":
            return httpx.Response(200, json=[
                {"asset": "USDT", "balance": state["wallet"], "availableBalance": state["available"]},
                {"asset": "BNB", "balance": "1.5", "availableBalance": "1.5"},
            ])
        if path == "/fapi/v1/positionSide/dual":
            return httpx.Response(200, json={"dualSidePosition": state["dual"]})
        if path == "/fapi/v2/positionRisk":
            return httpx.Response(200, json=[
                {"symbol": "BTCUSDT", "positionAmt": "0.0", "entryPrice": "0.0", "unRealizedProfit": "0.0"},
            ])
        if path in ("/fapi/v1/openAlgoOrders", "/fapi/v1/openOrders"):
            return httpx.Response(200, json=[])
        raise AssertionError(f"Unexpected path: {request.method} {path}")

    env_file = tmp_path / ".env"
    cfg = Settings(db=tmp_path / "demo.db", execution_mode="testnet", allow_testnet_entries=False)
    app = create_app(cfg, transport=httpx.MockTransport(handler), binance_interval=0, env_path=env_file)

    with TestClient(app) as client:
        # 1. Initial status: no credentials, no fake wallet
        status = client.get("/api/binance/demo")
        assert status.status_code == 200
        body = status.json()
        assert body["execution_mode"] == "testnet"
        assert body["credentials_configured"] is False
        assert body["api_key_masked"] == ""
        assert body["wallet"] is None

        trader_before = client.get("/api/trader").json()
        assert trader_before["mode"] == "testnet"
        assert trader_before["credentials_configured"] is False
        assert trader_before["summary"]["cash"] is None
        assert trader_before["summary"]["equity"] is None

        # 2. Test without keys -> 422
        missing = client.post("/api/binance/demo/test", json={})
        assert missing.status_code == 422

        # 3. Test with valid keys (One-way Mode)
        ok_test = client.post("/api/binance/demo/test", json={
            "api_key": "demoKeyABCDEF1234",
            "api_secret": "superSecretDemoXYZ999",
        })
        assert ok_test.status_code == 200
        res = ok_test.json()
        assert res["ok"] is True
        assert res["base_url"] == TESTNET_URL
        assert res["wallet_usdt"] == pytest.approx(5250.50)
        assert res["available_usdt"] == pytest.approx(4800.25)
        assert res["position_mode"] == "ONE_WAY"
        assert res["one_way_ok"] is True
        assert "superSecretDemoXYZ999" not in ok_test.text
        assert all(host == TESTNET_URL for host in seen_hosts)

        # 4. Test detects Hedge Mode warning
        state["dual"] = True
        hedge_res = client.post("/api/binance/demo/test", json={
            "api_key": "demoKeyABCDEF1234",
            "api_secret": "superSecretDemoXYZ999",
        }).json()
        assert hedge_res["position_mode"] == "HEDGE"
        assert hedge_res["one_way_ok"] is False
        assert hedge_res["warning"]
        state["dual"] = False

        # 5. Auth rejection fails cleanly & never persists or leaks secret
        state["reject_auth"] = True
        bad_save = client.put("/api/binance/demo", json={
            "api_key": "badKey12345678",
            "api_secret": "secretShouldNotLeak",
            "enabled": True,
            "allow_entries": True,
            "verify": True,
        })
        assert bad_save.status_code == 422
        assert "-2015" in bad_save.text
        assert "secretShouldNotLeak" not in bad_save.text
        assert not env_file.exists()
        state["reject_auth"] = False

        # 6. Save & connect hot-reloads broker, persists .env, and reconciles real wallet
        saved = client.put("/api/binance/demo", json={
            "api_key": "demoKeyABCDEF1234",
            "api_secret": "superSecretDemoXYZ999",
            "enabled": True,
            "allow_entries": True,
            "verify": True,
        })
        assert saved.status_code == 200
        saved_body = saved.json()
        assert saved_body["credentials_configured"] is True
        assert saved_body["api_key_masked"] == "demo••••1234"
        assert saved_body["entries_enabled"] is True
        assert saved_body["wallet"]["wallet"] == pytest.approx(5250.50)
        assert saved_body["wallet"]["available"] == pytest.approx(4800.25)
        assert "superSecretDemoXYZ999" not in saved.text
        assert env_file.exists()
        env_text = env_file.read_text(encoding="utf-8")
        assert "EXECUTION_MODE=testnet" in env_text
        assert "ALLOW_TESTNET_ENTRIES=true" in env_text
        assert "BINANCE_TESTNET_API_KEY=demoKeyABCDEF1234" in env_text

        trader_after = client.get("/api/trader").json()
        assert trader_after["credentials_configured"] is True
        assert trader_after["entries_enabled"] is True
        assert trader_after["summary"]["cash"] == pytest.approx(4800.25)
        assert trader_after["summary"]["equity"] == pytest.approx(5250.50)

        # 7. Clear credentials disconnects & clears .env keys
        cleared = client.put("/api/binance/demo", json={
            "enabled": False,
            "allow_entries": False,
            "verify": False,
            "clear_credentials": True,
        })
        assert cleared.status_code == 200
        cleared_body = cleared.json()
        assert cleared_body["credentials_configured"] is False
        assert cleared_body["entries_enabled"] is False
        assert cleared_body["wallet"] is None
        env_after_clear = env_file.read_text(encoding="utf-8")
        assert "BINANCE_TESTNET_API_KEY=\n" in env_after_clear
        assert "BINANCE_TESTNET_API_SECRET=\n" in env_after_clear


def test_testnet_sizing_uses_real_exchange_balance_not_fake_local_cap(tmp_path, monkeypatch):
    class RichDemoVenue(FakeBinance):
        async def signed(self, method, route, **params):
            if route == "/fapi/v2/balance":
                return [{"asset": "USDT", "balance": "5000.0", "availableBalance": "5000.0"}]
            return await super().signed(method, route, **params)

    store = Store(tmp_path / "rich_demo.db")
    venue = RichDemoVenue()
    broker = BinanceFuturesBroker(venue, mode="testnet", entries_enabled=True)
    quotes = types.SimpleNamespace(
        mark_quote=lambda symbol: asyncio.sleep(0, result={"mark_price": 100.0, "event_at": 10**13}),
    )
    trader = Trader(None, store, live_quotes=quotes, broker=broker)

    async def confirmed(*args):
        return 100.0, 90.0, 130.0, 3.0, types.SimpleNamespace(end=899_999, close=100.0), 1_000_000, 1_000_000

    trader.confirmed_fill = confirmed
    seen_accounts = []

    def fake_eval(payload, decision, account, **kwargs):
        seen_accounts.append(dict(account))
        return {"approved": False, "reasons": ["stop_after_inspect"]}

    monkeypatch.setattr(trader_module, "evaluate_trade_intent", fake_eval)
    sig_id = store.save("analysis", "BTCUSDT", {"decision": {
        "direction": "LONG", "entry": 100.0, "stop": 90.0, "target": 130.0, "tp1": 110.0,
    }})

    with pytest.raises(trader_module.EntryBlocked, match="stop_after_inspect"):
        asyncio.run(trader.open_from_analysis(sig_id, force=True))

    # Local SQLite default is 1000 USDT, but exchange has 5000 USDT — sizing must use real 5000 USDT.
    assert seen_accounts and seen_accounts[0]["cash"] == pytest.approx(5000.0)
