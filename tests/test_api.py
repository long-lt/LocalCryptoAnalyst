from datetime import datetime, timezone
import json

import httpx
from fastapi.testclient import TestClient

from lca.api import create_app
from lca.binance import INTERVALS
from lca.config import Settings
from lca.store import Store
from test_market import row


def test_trader_backup_restores_into_another_database(tmp_path):
    source_settings = Settings(db=tmp_path / "source.db")
    target_settings = Settings(db=tmp_path / "target.db")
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
        elif url.path == "/api/tags":
            result = {"models": []}
        elif url.path == "/api/chat":
            body = json.loads(request.content)
            assert body["stream"] is False and body["format"]["type"] == "object"
            prompt = json.loads(body["messages"][1]["content"])
            schema = body["format"]["title"]
            if prompt.get("symbol") == "BTCUSDT":
                return httpx.Response(404)
            messages = {
                "Thesis": {"direction": "NO TRADE", "plan_id": None, "thesis": "Đan xen",
                           "supporting_evidence": [], "counter_thesis": "Có biến động",
                           "activation": "Chờ thêm nến", "invalidation": "Thiếu kế hoạch", "confidence": "LOW"},
                "Review": {"verdict": "ACCEPT", "blocking_issues": [], "non_blocking_issues": [],
                           "counter_thesis": "Khung lớn còn đan xen", "corrections": []},
                "Summary": {"summary": "Chờ thêm dữ liệu."},
            }
            result = {"done": True, "message": {"content": json.dumps(messages[schema])}}
        elif url.path.endswith("/getUpdates"):
            result = {"ok": True, "result": [
                {"update_id": 101, "message": {"chat": {"id": 55501, "type": "private", "username": "alice", "first_name": "Alice"}, "text": "/start"}},
            ]}
        elif url.path.endswith("/sendMessage"):
            notices.append(json.loads(request.content))
            result = {"ok": True}
        elif url.path == "/fapi/v1/ticker/24hr":
            assert url.params["symbol"] in {"BTCUSDT", "ETHUSDT", "BNBUSDT"}
            result = {"symbol": url.params["symbol"], "quoteVolume": "150000000"}
        else:
            raise AssertionError(url)
        return httpx.Response(200, json=result)

    settings = Settings(db=tmp_path / "app.db", skills=tmp_path / "skills",
                        scan_max_symbols=1, scan_ai_limit=0, telegram_token="123:test",
                        telegram_chat_id="98765", telegram_notify_no_trade=True)
    with TestClient(create_app(settings, transport=httpx.MockTransport(upstream), binance_interval=0)) as client:
        assert client.get("/").status_code == 200
        for asset in ("core.js", "market.js", "analysis.js", "trader.js", "settings.js", "live_monitor.js", "app.js"):
            assert client.get(f"/assets/{asset}").status_code == 200
        assert client.get("/api/health").json()["sqlite"] == "ok"
        assert client.get("/api/system/connectivity").json()["ollama"]["status"] == "model_missing"
        assert "123:test" not in client.get("/api/settings").text
        assert client.put("/api/settings", json={"ollama_url": "https://example.com"}).status_code == 422
        assert client.put("/api/settings", json={"min_rr": 2}).json()["min_rr"] == 2
        assert client.post("/api/scanner", json={}, headers={"origin": "https://example.com"}).status_code == 403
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
        assert client.get("/api/history/" + run["id"]).json()["payload"]["model"] == settings.ollama_model
        result = client.post("/api/analysis", json={"symbol": "ETHUSDT", "notify": True}).json()
        assert result["summary"] == "Chờ thêm dữ liệu."
        assert result["attempts"][0]["reviewer"]["verdict"] == "ACCEPT"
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
        legacy = client.get("/api/v1/analysis/indicators/BTCUSDT?limit=100").json()
        assert legacy["rows"] == 100 and legacy["interval_data"]["ema200"] is None
        scan = client.post("/api/scanner", json={}).json()
        assert len(scan["ranking"]) == 1
        backtest = client.post("/api/backtest", json={"start": "2026-10-01T00:00:00Z", "end": "2026-11-01T00:00:00Z"})
        assert backtest.status_code == 200
        assert backtest.json()["out_of_sample"]["equity_curve"]

        original = next(item for item in client.get("/api/skills").json() if item["name"] == "trend")
        skill = {"text": original["text"].replace(original["version"], "2.0.1"), "enabled": False}
        saved = client.put("/api/skills/trend", json=skill).json()
        assert saved["version"] == "2.0.1" and not saved["enabled"]
        assert client.patch("/api/skills/trend", json={"enabled": True}).json()["enabled"]
        assert client.delete("/api/skills/trend").status_code == 204
        assert next(item for item in client.get("/api/skills").json() if item["name"] == "trend")["version"] == original["version"]

        job = client.post("/api/jobs/analysis", json={"symbol": "BNB"})
        assert job.status_code == 202
        job_id = job.json()["id"]
        for _ in range(50):
            polled = client.get(f"/api/jobs/{job_id}").json()
            if polled["status"] != "running":
                break
        assert polled["status"] == "completed"
        assert polled["result"]["symbol"] == "BNBUSDT"
        assert polled["result"]["decision"]["direction"] == "NO TRADE"

        scan_job = client.post("/api/jobs/scanner", json={})
        assert scan_job.status_code == 202
        scan_job_id = scan_job.json()["id"]
        for _ in range(50):
            polled_scan = client.get(f"/api/jobs/{scan_job_id}").json()
            if polled_scan["status"] != "running":
                break
        assert polled_scan["status"] == "completed"
        assert len(polled_scan["result"]["ranking"]) == 1
        assert client.get("/api/jobs/nonexistent").status_code == 404


def test_prompt_hash_migrates_and_filters_history(tmp_path):
    import hashlib
    import sqlite3
    path = tmp_path / "old.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("""CREATE TABLE agent_turns (id INTEGER PRIMARY KEY, session TEXT, symbol TEXT,
                   source TEXT, model TEXT, provider TEXT, role TEXT, started_at INTEGER,
                   elapsed_ms INTEGER, success INTEGER, transcript BLOB)""")
        db.execute("INSERT INTO agent_turns (id, transcript) VALUES (1, ?)",
                   (json.dumps({"instructions": "Hướng dẫn cũ"}),))
    expected = hashlib.sha256("Hướng dẫn cũ".encode()).hexdigest()
    store = Store(path)
    store.save_agent_turn("a", "BTCUSDT", "test", "mock", "ollama", "Analyst", 0, 1,
                          {"instructions": "Hướng dẫn mới", "error": None})
    with TestClient(create_app(Settings(db=path), transport=httpx.MockTransport(lambda _: httpx.Response(503)))) as client:
        assert client.get("/api/agent-turns/1").json()["prompt_sha256"] == expected
        filtered = client.get("/api/agent-turns", params={"prompt_sha256": expected}).json()
        assert [r["id"] for r in filtered] == [1]
        assert client.get("/api/agent-turns/2").json()["prompt_sha256"] != expected
