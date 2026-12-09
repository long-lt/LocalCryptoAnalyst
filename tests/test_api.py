from datetime import datetime, timezone
import json

import httpx
from fastapi.testclient import TestClient

from lca.api import create_app
from lca.binance import INTERVALS
from lca.config import Settings
from lca.market import build_market_movers
from lca.store import Store
from test_market import row


def test_trader_backup_restores_into_another_database(tmp_path):
    source_settings = Settings(db=tmp_path / "source.db", execution_mode="paper")
    target_settings = Settings(db=tmp_path / "target.db", execution_mode="paper")
    source = Store(source_settings.db)
    source.upsert_subscriber("1111", "private", "source-user", "Source User")
    source.save_trader_account(2000, 2000, 1.5, 2, 5, False, risk_profile="safe")
    entry = {
        "analysis_id": "analysis-open", "symbol": "BTCUSDT", "direction": "LONG",
        "entry": 100, "stop": 98, "target": 106, "quantity": 2, "margin": 100,
        "leverage": 2, "entry_fee": 0.10, "opened_at": 900010, "confirmation_at": 900000,
        "confirmation_close": 101, "risk_reward": 3, "mark_event_at": 900005,
    }
    source.create_position(entry, risk_pct=1.5, fee_bps=5, force=True)
    closed = source.create_position({**entry, "analysis_id": "analysis-closed", "symbol": "ETHUSDT"},
                                    risk_pct=1.5, fee_bps=5, force=True)
    source.close_position(closed["id"], 106, 0.11, 11.79, "TP", 111.89)
    target = Store(target_settings.db)
    target.upsert_subscriber("2222", "private", "target-user", "Target User")
    target.create_position(entry, risk_pct=1, fee_bps=5, force=True)

    def offline(request):
        raise AssertionError("Backup và restore không cần truy cập mạng")

    transport = httpx.MockTransport(offline)
    with TestClient(create_app(source_settings, transport=transport)) as client:
        download = client.get("/api/trader/backup")
        assert download.status_code == 200
        assert download.headers["content-disposition"].startswith('attachment; filename="trader-backup-')
        backup = download.json()
        assert set(backup) == {"format", "version", "exported_at", "account", "positions"}
        assert "source-user" not in download.text

    with TestClient(create_app(target_settings, transport=transport)) as client:
        before = client.get("/api/trader/backup").json()
        summary = client.post("/api/trader/restore", content=download.content)
        assert summary.status_code == 200
        assert summary.json()["cash"] == backup["account"]["cash"]
        assert summary.json()["open_positions"] == summary.json()["closed_positions"] == 1
        apply = "/api/trader/restore?preview=false"
        for invalid in ({**backup, "version": 2},
                        {**backup, "positions": backup["positions"] * 2}):
            assert client.post(apply, json=invalid).status_code == 422
        unchanged = client.get("/api/trader/backup").json()
        assert unchanged["positions"] == before["positions"]
        assert unchanged["account"] == before["account"]
        for _ in range(2):
            assert client.post(apply, content=download.content).status_code == 200
        restored = client.get("/api/trader/backup").json()
        assert restored["account"] == backup["account"]
        assert restored["positions"] == backup["positions"]
        assert [user["chat_id"] for user in target.list_subscribers()] == ["2222"]


def test_http_routes_and_audit(tmp_path):
    now = int(datetime(2026, 11, 27, 1, 10, tzinfo=timezone.utc).timestamp() * 1000)
    symbols = [{"symbol": s, "status": "TRADING", "contractType": "PERPETUAL", "quoteAsset": "USDT"}
               for s in ("BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT")]

    notices = []

    def upstream(request):
        url = request.url
        if url.path == "/fapi/v1/time":
            result = {"serverTime": now}
        elif url.path == "/fapi/v1/exchangeInfo":
            result = {"symbols": symbols}
        elif url.path == "/fapi/v1/klines":
            step = INTERVALS[url.params["interval"]]
            last = int(url.params["endTime"]) // step
            count = int(url.params["limit"])
            first = int(url.params["startTime"]) // step if "startTime" in url.params else last - count + 1
            result = [row(i, step, 100 + i % 70) for i in range(first, min(first + count, last + 1))]
        elif url.path == "/fapi/v1/premiumIndex":
            result = {"time": now, "lastFundingRate": "0.0001", "markPrice": "126", "nextFundingTime": now + 3600_000}
        elif url.path == "/fapi/v1/openInterest":
            result = {"time": now, "openInterest": "1000"}
        elif url.path == "/fapi/v1/fundingRate":
            result = [{"fundingRate": "0.0001", "fundingTime": now - 60_000}]
        elif url.path == "/futures/data/openInterestHist":
            end = now // 900_000 * 900_000
            result = [{"sumOpenInterest": "900", "timestamp": end - 900_000}, {"sumOpenInterest": "1000", "timestamp": end}]
        elif url.path == "/fapi/v1/depth":
            result = {"T": now, "bids": [["125", "100"]], "asks": [["126", "80"]]}
        elif url.path.endswith("/getUpdates"):
            result = {"ok": True, "result": [
                {"update_id": 101, "message": {"chat": {"id": 55501, "type": "private", "username": "alice", "first_name": "Alice"}, "text": "/start"}},
            ]}
        elif url.path.endswith("/sendMessage"):
            notices.append(json.loads(request.content))
            result = {"ok": True}
        else:
            raise AssertionError(url)
        return httpx.Response(200, json=result)

    settings = Settings(db=tmp_path / "app.db", watchlist_symbols="BTCUSDT,ETHUSDT,BNBUSDT",
                        telegram_token="123:test", telegram_chat_id="98765", telegram_notify_no_trade=True)
    with TestClient(create_app(settings, transport=httpx.MockTransport(upstream), binance_interval=0)) as client:
        assert client.get("/").status_code == 200
        for asset in ("core.js", "market.js", "analysis.js", "trader.js", "agent.js", "settings.js", "app.js"):
            assert client.get(f"/assets/{asset}").status_code == 200
        assert client.get("/api/health").json()["sqlite"] == "ok"
        assert client.get("/api/system/connectivity").json()["execution_mode"] == "testnet"
        assert "123:test" not in client.get("/api/settings").text
        assert client.put("/api/settings", json={"watchlist_symbols": "INVALID"}).status_code == 422
        assert client.put("/api/settings", json={"min_rr": 2}).json()["min_rr"] == 2
        assert client.post("/api/analysis", json={}, headers={"origin": "https://example.com"}).status_code == 403
        overview = client.get("/api/market/overview").json()["markets"]
        assert [item["symbol"] for item in overview] == ["BTCUSDT", "ETHUSDT", "BNBUSDT"]
        assert all("error" not in item for item in overview)
        live = client.get("/api/market/live")
        assert live.status_code == 200
        assert [item["symbol"] for item in live.json()["quotes"]] == ["BTCUSDT", "ETHUSDT", "BNBUSDT"]
        data = client.get("/api/market/BTCUSDT").json()
        assert len(data["timeframes"]) == 4 and not data["futures"]["issues"]
        sol_data = client.get("/api/market/SOLUSDT").json()
        assert sol_data["symbol"] == "SOLUSDT" and len(sol_data["timeframes"]) == 4
        assert client.get("/api/market/BTCUSDC").status_code == 422
        assert client.get("/api/market/FAKEUSDT").status_code == 422
        for route in ("/api/analysis", "/api/jobs/analysis"):
            assert client.post(route, json={"symbol": "BTCUSDC"}).status_code == 422
        sol_run = client.post("/api/analysis", json={"symbol": "SOLUSDT"}).json()
        assert sol_run["symbol"] == "SOLUSDT" and sol_run["decision"]["direction"] == "NO TRADE"
        run = client.post("/api/analysis", json={"symbol": "BTCUSDT"}).json()
        assert run["decision"]["direction"] == "NO TRADE"
        assert client.get("/api/history/" + run["id"]).json()["payload"]["model"] == "Deterministic Core"
        hist_all = client.get("/api/history?kind=analysis").json()
        assert len(hist_all) >= 2
        assert all("decision_mode" in item and "regime" in item and "summary" in item for item in hist_all)
        assert all(item["decision"] == "NO TRADE" for item in client.get("/api/history?kind=analysis&decision=NO+TRADE").json())
        assert client.get("/api/history?kind=analysis&decision=TRADE").json() == []
        result = client.post("/api/analysis", json={"symbol": "ETHUSDT", "notify": True}).json()
        assert result["notification"] == "sent"
        assert any("ETHUSDT | NO TRADE" in n["text"] for n in notices)
        assert len(client.get("/api/history?kind=alert").json()) == 1
        users_resp = client.get("/api/telegram/users").json()
        assert users_resp["total"] == 2 and users_resp["active"] == 2
        assert client.patch("/api/telegram/users", json={"enabled": False}).json()["active"] == 0
        assert client.patch("/api/telegram/users", json={"enabled": True}).json()["active"] == 2
        assert client.patch("/api/telegram/users/55501", json={"enabled": False}).json()["active"] is False
        assert client.delete("/api/telegram/users/55501").status_code == 204
        logs_all = client.get("/api/logs").json()
        assert "ETHUSDT" in logs_all["symbols"] and logs_all["logs"]
        logs_eth = client.get("/api/logs?symbol=ETHUSDT").json()
        assert all(item["symbol"] == "ETHUSDT" for item in logs_eth["logs"])
        assert client.delete("/api/logs").status_code == 204
        assert client.get("/api/logs").json()["logs"] == []

        backtest = client.post("/api/backtest", json={
            "symbol": "BTCUSDT", "interval": "4h",
            "start": "2026-10-01T00:00:00Z", "end": "2026-11-01T00:00:00Z",
        })
        assert backtest.status_code == 200
        assert backtest.json()["out_of_sample"]["equity_curve"]

        job = client.post("/api/jobs/analysis", json={"symbol": "BNB"})
        assert job.status_code == 202
        job_id = job.json()["id"]
        for _ in range(50):
            polled = client.get(f"/api/jobs/{job_id}").json()
            if polled["status"] != "running":
                break
        assert polled["status"] == "completed"
        assert polled["result"]["symbol"] == "BNBUSDT"
        assert client.get("/api/jobs/nonexistent").status_code == 404

        # /api/automation hydrates latest analysis summary from SQLite when live cycle results are empty
        auto_res = client.get("/api/automation")
        assert auto_res.status_code == 200
        auto_body = auto_res.json()
        assert auto_body["hydrated_from_history"] is True
        by_sym = {item["symbol"]: item for item in auto_body["results"]}
        assert set(by_sym) == {"BTCUSDT", "ETHUSDT", "BNBUSDT"}
        assert all(
            "regime" in item and "confidence" in item and "risk_reward" in item and "plans_count" in item
            for item in by_sym.values()
        )


def test_legacy_settings_and_database_load_cleanly(tmp_path):
    db_path = tmp_path / "legacy_v04.sqlite3"
    store = Store(db_path)
    store.save_settings({
        "ai_provider": "ollama",
        "ollama_model": "qwen3.5:4b",
        "scan_max_symbols": 3,
        "min_rr": 2.2,
        "deterministic_strict": False,
    })
    with TestClient(create_app(Settings(db=db_path), transport=httpx.MockTransport(lambda _: httpx.Response(503)))) as client:
        res = client.get("/api/settings")
        assert res.status_code == 200
        body = res.json()
        assert body["min_rr"] == 2.2
        assert body["deterministic_strict"] is False


def test_market_movers_route_and_ranking(tmp_path):
    exchange_info = {
        "symbols": [
            {"symbol": "BTCUSDT", "status": "TRADING", "contractType": "PERPETUAL", "quoteAsset": "USDT"},
            {"symbol": "SOLUSDT", "status": "TRADING", "contractType": "PERPETUAL", "quoteAsset": "USDT"},
            {"symbol": "SUIUSDT", "status": "TRADING", "contractType": "PERPETUAL", "quoteAsset": "USDT"},
            {"symbol": "OLDUSDT", "status": "SETTLING", "contractType": "PERPETUAL", "quoteAsset": "USDT"},
            {"symbol": "BTCUSDC", "status": "TRADING", "contractType": "PERPETUAL", "quoteAsset": "USDC"},
        ]
    }
    tickers = [
        {"symbol": "BTCUSDT", "lastPrice": "52000", "priceChangePercent": "2.4", "quoteVolume": "8000000000", "highPrice": "52500", "lowPrice": "50500"},
        {"symbol": "SOLUSDT", "lastPrice": "188", "priceChangePercent": "9.5", "quoteVolume": "2500000000", "highPrice": "190", "lowPrice": "170"},
        {"symbol": "SUIUSDT", "lastPrice": "2.1", "priceChangePercent": "-7.2", "quoteVolume": "900000000", "highPrice": "2.35", "lowPrice": "2.05"},
        {"symbol": "OLDUSDT", "lastPrice": "5.0", "priceChangePercent": "50.0", "quoteVolume": "9999999999", "highPrice": "5", "lowPrice": "3"},
        {"symbol": "BTCUSDC", "lastPrice": "52000", "priceChangePercent": "15.0", "quoteVolume": "9999999999", "highPrice": "53000", "lowPrice": "50000"},
    ]
    premiums = [
        {"symbol": "BTCUSDT", "markPrice": "52010", "lastFundingRate": "0.0001"},
        {"symbol": "SOLUSDT", "markPrice": "188.2", "lastFundingRate": "0.00045"},
        {"symbol": "SUIUSDT", "markPrice": "2.09", "lastFundingRate": "-0.0008"},
    ]
    movers = build_market_movers(tickers, premiums=premiums, exchange_info=exchange_info, watchlist=("BTCUSDT",), limit=5)
    assert movers["market_breadth"]["total_active"] == 3
    assert movers["market_breadth"]["gainers_count"] == 2
    assert movers["market_breadth"]["losers_count"] == 1
    assert [r["symbol"] for r in movers["gainers"]] == ["SOLUSDT", "BTCUSDT"]
    assert movers["losers"][0]["symbol"] == "SUIUSDT"
    assert movers["trending"][0]["symbol"] == "SOLUSDT"
    assert movers["trending"][0]["trend_tag"] == "Tăng mạnh"
    assert movers["volume"][0]["symbol"] == "BTCUSDT"
    assert movers["funding"][0]["symbol"] == "SUIUSDT"
    assert movers["volume"][0]["in_watchlist"] is True

    def upstream(request):
        if request.url.path == "/fapi/v1/ticker/24hr":
            return httpx.Response(200, json=tickers)
        if request.url.path == "/fapi/v1/premiumIndex":
            return httpx.Response(200, json=premiums)
        if request.url.path == "/fapi/v1/exchangeInfo":
            return httpx.Response(200, json=exchange_info)
        return httpx.Response(404)

    settings = Settings(db=tmp_path / "movers.db")
    with TestClient(create_app(settings, transport=httpx.MockTransport(upstream))) as client:
        res = client.get("/api/market/movers?limit=5")
        assert res.status_code == 200
        payload = res.json()
        assert payload["market_breadth"]["total_active"] == 3
        assert payload["gainers"][0]["symbol"] == "SOLUSDT"
        assert payload["losers"][0]["symbol"] == "SUIUSDT"
