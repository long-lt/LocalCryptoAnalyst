from copy import deepcopy
from datetime import datetime, timezone
import json

from fastapi.testclient import TestClient
import httpx
import pytest

from lca.api import create_app
from lca.chatgpt_auto import ChatGPTAutoRunner, detect_human_gate
from lca.chatgpt_web import (
    CHATGPT_WEB_URL,
    browser_status_summary,
    detect_incognito_browsers,
    launch_incognito_browser,
    select_chromium_browser,
    validate_chatgpt_url,
)
from lca.config import Settings
from test_agents import _sample_market


def _make_upstream(*, clock_ms: int, notices: list | None = None):
    def upstream(request: httpx.Request) -> httpx.Response:
        url = request.url
        if url.path == "/fapi/v1/time":
            return httpx.Response(200, json={"serverTime": clock_ms})
        if url.path.endswith("/sendMessage"):
            if notices is not None:
                notices.append(json.loads(request.content))
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(200, json={})

    return upstream


def _council_payload(plan_id: str | None = "long-pullback", direction: str = "LONG", verdict: str = "ACCEPT") -> dict:
    return {
        "analyst": {
            "direction": direction,
            "plan_id": plan_id,
            "thesis": "Xu hướng 4H và 1H tăng đồng thuận, giá giữ vùng hỗ trợ hợp lệ.",
            "supporting_evidence": ["4h.indicators", "1h.indicators", "regime"],
            "counter_thesis": "Rung lắc ngắn hạn quanh vùng kháng cự gần nhất.",
            "activation": "Nến 15m xác nhận giữ trên vùng entry.",
            "invalidation": "Chạm mức SL đã khóa.",
            "confidence": "HIGH",
        },
        "reviewer": {
            "verdict": verdict,
            "blocking_issues": [] if verdict == "ACCEPT" else ["Không đạt kiểm duyệt"],
            "non_blocking_issues": [],
            "counter_thesis": "Theo dõi biến động quanh mốc kháng cự.",
            "corrections": [],
        },
    }


def test_browser_detection_url_allowlist_and_safe_launch():
    assert validate_chatgpt_url(CHATGPT_WEB_URL) == CHATGPT_WEB_URL
    with pytest.raises(ValueError):
        validate_chatgpt_url("https://evil.example.com/?temporary-chat=true")
    with pytest.raises(ValueError):
        validate_chatgpt_url("http://chatgpt.com/")

    mac_browsers = detect_incognito_browsers(
        "darwin",
        path_exists=lambda p: p == "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        which=lambda _: None,
    )
    assert len(mac_browsers) == 1
    assert mac_browsers[0]["id"] == "chrome"
    assert "--incognito" in mac_browsers[0]["args_prefix"]

    linux_browsers = detect_incognito_browsers(
        "linux",
        path_exists=lambda _: False,
        which=lambda cmd: "/usr/bin/firefox" if cmd == "firefox" else None,
    )
    assert len(linux_browsers) == 1
    assert linux_browsers[0]["args_prefix"] == ["--private-window"]

    win_browsers = detect_incognito_browsers(
        "win32",
        path_exists=lambda _: False,
        which=lambda cmd: r"C:\Edge\msedge.exe" if cmd == "msedge.exe" else None,
    )
    assert len(win_browsers) == 1
    assert "--inprivate" in win_browsers[0]["args_prefix"]

    summary = browser_status_summary(mac_browsers)
    assert summary["status"] == "ok"
    assert "binary" not in summary["browsers"][0]

    calls = []

    def fake_popen(cmd, **kwargs):
        calls.append((cmd, kwargs))

    launched = launch_incognito_browser("chrome", launcher=fake_popen, browsers=mac_browsers)
    assert launched["launched"] is True
    assert launched["browser_id"] == "chrome"
    assert calls[0][0][0] == "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    assert calls[0][0][-1] == CHATGPT_WEB_URL
    assert calls[0][1].get("shell") is None

    with pytest.raises(RuntimeError):
        launch_incognito_browser("auto", launcher=fake_popen, browsers=[])


def test_chatgpt_web_signal_bridge_end_to_end_and_trader_open(tmp_path, monkeypatch):
    notices = []
    mkt = _sample_market()
    settings = Settings(
        db=tmp_path / "chatgpt_bridge.db",
        telegram_token="123:test",
        telegram_chat_id="99999",
    )

    app = create_app(settings, transport=httpx.MockTransport(_make_upstream(clock_ms=mkt["as_of"] + 40, notices=notices)), binance_interval=0)
    with TestClient(app) as client:
        async def fake_snapshot(symbol, **kwargs):
            snap = deepcopy(mkt)
            snap["symbol"] = symbol
            return snap

        monkeypatch.setattr(app.state.market, "snapshot", fake_snapshot)

        # CSRF protection check
        csrf = client.post("/api/chatgpt-web/signal/prepare", json={"symbol": "BTCUSDT"}, headers={"origin": "https://evil.test"})
        assert csrf.status_code == 403

        # Open incognito endpoint (mocked launcher & clipboard)
        launched_cmds = []
        monkeypatch.setattr(
            "lca.api.launch_incognito_browser",
            lambda browser, url=CHATGPT_WEB_URL: launched_cmds.append((browser, url)) or {
                "launched": True,
                "browser_id": "chrome",
                "browser_name": "Google Chrome",
                "url": url,
            },
        )
        monkeypatch.setattr("lca.api.copy_text_to_clipboard", lambda text: bool(text))
        open_res = client.post("/api/chatgpt-web/open-incognito", json={"browser": "auto", "copy_text": "hello prompt"})
        assert open_res.status_code == 200
        assert open_res.json()["launched"] is True
        assert open_res.json()["copied"] is True
        assert launched_cmds == [("auto", CHATGPT_WEB_URL)]

        prep_res = client.post("/api/chatgpt-web/signal/prepare", json={"symbol": "BTCUSDT"})
        assert prep_res.status_code == 200
        prep = prep_res.json()
        assert prep["symbol"] == "BTCUSDT"
        assert prep["eligible_plans"]
        assert "BTCUSDT" in prep["prompt"]
        assert prep["chatgpt_url"] == CHATGPT_WEB_URL

        chosen_id, chosen_plan = next(iter(prep["eligible_plans"].items()))

        # Invalid JSON must return 422 and keep bridge_id alive for retry
        bad_apply = client.post("/api/chatgpt-web/signal/apply", json={
            "bridge_id": prep["bridge_id"],
            "raw_response": "not a json response",
        })
        assert bad_apply.status_code == 422

        # Valid JSON wrapped in markdown fence
        wrapped = "```json\n" + json.dumps(
            _council_payload(plan_id=chosen_id, direction=chosen_plan["direction"], verdict="ACCEPT"),
            ensure_ascii=False,
        ) + "\n```"
        apply_res = client.post("/api/chatgpt-web/signal/apply", json={
            "bridge_id": prep["bridge_id"],
            "raw_response": wrapped,
            "notify": True,
        })
        assert apply_res.status_code == 200
        result = apply_res.json()
        assert result["decision_mode"] == "ai_agent"
        assert result["model"] == "chatgpt-web:incognito"
        assert result["decision"]["direction"] == chosen_plan["direction"]
        assert result["decision"]["plan_id"] == chosen_id
        assert result["decision"]["entry"] == chosen_plan["entry"]
        assert result["decision"]["stop"] == chosen_plan["stop"]
        assert result["decision"]["target"] == chosen_plan["target"]
        assert result["notification"] == "sent"
        assert len(notices) == 1

        turns = client.get(f"/api/agent/turns?session={result['agent_session']}").json()
        assert len(turns) == 2
        assert {t["provider"] for t in turns} == {"chatgpt_web"}

        # Can open paper position directly from locked ChatGPT Web signal
        from types import SimpleNamespace

        async def fake_confirmed_fill(record, decision, minimum_rr):
            return (
                float(decision["entry"]),
                float(decision["stop"]),
                float(decision["target"]),
                float(decision["risk_reward"]),
                SimpleNamespace(end=mkt["as_of"] + 900_000, close=float(decision["entry"])),
                mkt["as_of"] + 40,
                mkt["as_of"] + 40,
            )

        monkeypatch.setattr(app.state.trader, "confirmed_fill", fake_confirmed_fill)
        opened = client.post(f"/api/trader/open/{result['id']}")
        assert opened.status_code == 200
        assert opened.json()["position"]["symbol"] == "BTCUSDT"

        # Consumed bridge_id cannot be reused
        reused = client.post("/api/chatgpt-web/signal/apply", json={
            "bridge_id": prep["bridge_id"],
            "raw_response": wrapped,
        })
        assert reused.status_code == 404


def test_chatgpt_web_hard_gate_blocks_hallucinated_plan_and_expiry(tmp_path, monkeypatch):
    mkt = _sample_market()

    async def fake_snapshot(symbol, **kwargs):
        snap = deepcopy(mkt)
        snap["symbol"] = symbol
        return snap

    # 1. Hallucinated plan_id must be rejected even if reviewer says ACCEPT
    app1 = create_app(
        Settings(db=tmp_path / "gate.db"),
        transport=httpx.MockTransport(_make_upstream(clock_ms=mkt["as_of"] + 40)),
        binance_interval=0,
    )
    with TestClient(app1) as client:
        monkeypatch.setattr(app1.state.market, "snapshot", fake_snapshot)
        prep = client.post("/api/chatgpt-web/signal/prepare", json={"symbol": "BTCUSDT"}).json()
        res = client.post("/api/chatgpt-web/signal/apply", json={
            "bridge_id": prep["bridge_id"],
            "raw_response": json.dumps(_council_payload(plan_id="fake-plan-999", direction="LONG", verdict="ACCEPT")),
        })
        assert res.status_code == 200
        body = res.json()
        assert body["decision"]["direction"] == "NO TRADE"
        assert body["decision"]["plan_id"] is None
        assert any("fake-plan-999" in msg for msg in body["decision"]["unresolved_issues"])

    # 2. Expired signal during wait for ChatGPT must fail closed to NO TRADE
    app2 = create_app(
        Settings(db=tmp_path / "expired.db"),
        transport=httpx.MockTransport(_make_upstream(clock_ms=mkt["as_of"] + 5_000_000)),
        binance_interval=0,
    )
    with TestClient(app2) as client:
        monkeypatch.setattr(app2.state.market, "snapshot", fake_snapshot)
        prep = client.post("/api/chatgpt-web/signal/prepare", json={"symbol": "BTCUSDT"}).json()
        chosen_id, chosen_plan = next(iter(prep["eligible_plans"].items()))
        res = client.post("/api/chatgpt-web/signal/apply", json={
            "bridge_id": prep["bridge_id"],
            "raw_response": json.dumps(_council_payload(plan_id=chosen_id, direction=chosen_plan["direction"], verdict="ACCEPT")),
        })
        assert res.status_code == 200
        assert res.json()["decision"]["direction"] == "NO TRADE"


def test_chatgpt_web_qa_prepare_save_history_and_delete(tmp_path, monkeypatch):
    mkt = _sample_market()

    async def fake_snapshot(symbol, **kwargs):
        snap = deepcopy(mkt)
        snap["symbol"] = symbol
        return snap

    app = create_app(
        Settings(db=tmp_path / "qa.db"),
        transport=httpx.MockTransport(_make_upstream(clock_ms=mkt["as_of"] + 40)),
        binance_interval=0,
    )
    with TestClient(app) as client:
        monkeypatch.setattr(app.state.market, "snapshot", fake_snapshot)
        status_res = client.get("/api/chatgpt-web/status")
        assert status_res.status_code == 200
        assert status_res.json()["url"] == CHATGPT_WEB_URL

        conn = client.get("/api/system/connectivity").json()
        assert "chatgpt_web" in conn

        qa_prep = client.post("/api/chatgpt-web/qa/prepare", json={
            "symbol": "ETHUSDT",
            "question": "Đánh giá rủi ro vào lệnh ETHUSDT lúc này?",
            "include_market": True,
            "include_trader": True,
            "include_risk": True,
        })
        assert qa_prep.status_code == 200
        prep_body = qa_prep.json()
        assert prep_body["symbol"] == "ETHUSDT"
        assert "ETHUSDT" in prep_body["prompt"]
        assert "risk_guard" in prep_body["prompt"]
        assert "trader" in prep_body["prompt"]

        saved = client.post("/api/chatgpt-web/qa/save", json={
            "symbol": "ETHUSDT",
            "question": prep_body["question"],
            "prompt": prep_body["prompt"],
            "answer": "Xu hướng tăng ngắn hạn nhưng cần đợi xác nhận nến 15m.",
        })
        assert saved.status_code == 200
        rec_id = saved.json()["id"]

        hist = client.get("/api/chatgpt-web/qa/history").json()
        assert len(hist) == 1
        assert hist[0]["id"] == rec_id
        assert hist[0]["symbol"] == "ETHUSDT"

        deleted = client.delete(f"/api/chatgpt-web/qa/{rec_id}")
        assert deleted.status_code == 204
        assert client.delete(f"/api/chatgpt-web/qa/{rec_id}").status_code == 404
        assert client.get("/api/chatgpt-web/qa/history").json() == []


def test_detect_human_gate_and_chromium_selection():
    assert detect_human_gate("https://chatgpt.com/auth/login", "Log in or sign up") is not None
    assert detect_human_gate("https://chatgpt.com/", "Checking your browser", ["https://challenges.cloudflare.com/turnstile"]) is not None
    assert detect_human_gate("https://chatgpt.com/", "Please verify you are human to continue") is not None
    assert detect_human_gate("https://chatgpt.com/", "What are you working on? Ask ChatGPT") is None

    browsers = [
        {"id": "firefox", "name": "Firefox", "binary": "/usr/bin/firefox", "args_prefix": ["--private-window"]},
        {"id": "chrome", "name": "Chrome", "binary": "/usr/bin/chrome", "args_prefix": ["--incognito"]},
    ]
    assert select_chromium_browser("auto", browsers=browsers)["id"] == "chrome"
    with pytest.raises(ValueError):
        select_chromium_browser("firefox", browsers=browsers)


def test_chatgpt_auto_runner_pause_resume_manual_fix_qa_and_cancel(tmp_path, monkeypatch):
    import asyncio
    import time

    mkt = _sample_market()

    async def fake_snapshot(symbol, **kwargs):
        snap = deepcopy(mkt)
        snap["symbol"] = symbol
        return snap

    app = create_app(
        Settings(db=tmp_path / "auto.db"),
        transport=httpx.MockTransport(_make_upstream(clock_ms=mkt["as_of"] + 40)),
        binance_interval=0,
    )

    def _poll_until(client, job_id, predicate, timeout_s=3.0):
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            body = client.get(f"/api/chatgpt-web/auto/{job_id}").json()
            if predicate(body):
                return body
            time.sleep(0.02)
        raise AssertionError("Timed out polling auto job")

    with TestClient(app) as client:
        monkeypatch.setattr(app.state.market, "snapshot", fake_snapshot)

        # 1. Signal flow with human verification gate -> 409 lock -> resume -> completed
        async def driver_pause_then_ok(*, prompt, browser_id, timeout_seconds, on_status, wait_for_human_resume):
            on_status("launching", "Đang mở cửa sổ")
            await wait_for_human_resume("Cần xác minh con người")
            on_status("waiting_reply", "Đang đọc phản hồi")
            return json.dumps(_council_payload("long-pullback", "LONG", "ACCEPT"), ensure_ascii=False)

        app.state.chatgpt_auto = ChatGPTAutoRunner(driver_fn=driver_pause_then_ok)
        started = client.post("/api/chatgpt-web/auto/signal", json={"symbol": "BTCUSDT", "browser": "auto"})
        assert started.status_code == 202
        job_id = started.json()["id"]

        waiting = _poll_until(client, job_id, lambda j: j["status"] == "awaiting_human")
        assert "xác minh" in (waiting["gate_reason"] or "").lower()

        # Single-flight lock rejects concurrent auto run
        busy = client.post("/api/chatgpt-web/auto/signal", json={"symbol": "BTCUSDT"})
        assert busy.status_code == 409

        assert client.post(f"/api/chatgpt-web/auto/{job_id}/resume").status_code == 200
        done = _poll_until(client, job_id, lambda j: j["status"] == "completed")
        assert done["result"]["decision"]["direction"] == "LONG"
        assert done["result"]["decision"]["plan_id"] == "long-pullback"

        # 2. Signal flow returning invalid JSON -> needs_manual_fix keeping bridge_id usable
        async def driver_bad_json(*, prompt, browser_id, timeout_seconds, on_status, wait_for_human_resume):
            return "Đây là phân tích dạng text tự do chưa phải JSON."

        app.state.chatgpt_auto = ChatGPTAutoRunner(driver_fn=driver_bad_json)
        started_bad = client.post("/api/chatgpt-web/auto/signal", json={"symbol": "BTCUSDT"}).json()
        bad_job = _poll_until(client, started_bad["id"], lambda j: j["status"] == "needs_manual_fix")
        bridge_id = bad_job["prep"]["bridge_id"]
        fixed = client.post("/api/chatgpt-web/signal/apply", json={
            "bridge_id": bridge_id,
            "raw_response": json.dumps(_council_payload("long-pullback", "LONG", "ACCEPT")),
        })
        assert fixed.status_code == 200
        assert fixed.json()["decision"]["direction"] == "LONG"

        # 3. Q&A auto flow saves automatically into qa/history
        async def driver_qa_ok(*, prompt, browser_id, timeout_seconds, on_status, wait_for_human_resume):
            assert "BTCUSDT" in prompt
            return "Khuyến nghị giữ kỷ luật SL theo cấu trúc 15m."

        app.state.chatgpt_auto = ChatGPTAutoRunner(driver_fn=driver_qa_ok)
        started_qa = client.post("/api/chatgpt-web/auto/qa", json={
            "symbol": "BTCUSDT",
            "question": "Đánh giá nhanh rủi ro?",
            "include_market": True,
            "include_trader": True,
            "include_risk": True,
        })
        assert started_qa.status_code == 202
        qa_done = _poll_until(client, started_qa.json()["id"], lambda j: j["status"] == "completed")
        assert "kỷ luật" in qa_done["raw_response"]
        hist = client.get("/api/chatgpt-web/qa/history").json()
        assert len(hist) == 1

        # 4. Cancel while awaiting_human releases lock
        async def driver_hang(*, prompt, browser_id, timeout_seconds, on_status, wait_for_human_resume):
            await wait_for_human_resume("Đang chờ xác minh")
            await asyncio.sleep(10)
            return ""

        app.state.chatgpt_auto = ChatGPTAutoRunner(driver_fn=driver_hang)
        started_cancel = client.post("/api/chatgpt-web/auto/qa", json={
            "symbol": "BTCUSDT",
            "question": "Test cancel?",
            "include_market": False,
            "include_trader": False,
            "include_risk": False,
        }).json()
        _poll_until(client, started_cancel["id"], lambda j: j["status"] == "awaiting_human")
        cancelled = client.post(f"/api/chatgpt-web/auto/{started_cancel['id']}/cancel")
        assert cancelled.status_code == 200
        assert cancelled.json()["status"] == "cancelled"


def test_pipeline_and_api_analysis_with_chatgpt_web_provider(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from lca.agents import AgentCouncil, LLMClient
    from lca.pipeline import Pipeline
    from lca.store import Store

    mkt = _sample_market()

    async def fake_snapshot(symbol, **kwargs):
        snap = deepcopy(mkt)
        snap["symbol"] = symbol
        return snap

    # 1. Settings & LLMClient health check
    cfg = Settings(db=tmp_path / "pipe_cw.db", ai_provider="chatgpt_web", chatgpt_web_browser="chrome")
    assert cfg.active_ai_model() == "chatgpt-web:incognito"

    app = create_app(
        cfg,
        transport=httpx.MockTransport(_make_upstream(clock_ms=mkt["as_of"] + 40)),
        binance_interval=0,
    )
    calls = []

    async def fake_caller(prompt, settings_obj):
        calls.append((prompt, settings_obj.ai_provider, settings_obj.chatgpt_web_browser))
        if '"eligible_plans": {}' in prompt:
            return json.dumps(_council_payload(plan_id=None, direction="NO TRADE", verdict="ACCEPT"), ensure_ascii=False)
        return json.dumps(_council_payload("long-pullback", "LONG", "ACCEPT"), ensure_ascii=False)

    with TestClient(app) as client:
        monkeypatch.setattr(app.state.market, "snapshot", fake_snapshot)
        app.state.llm.chatgpt_web_caller = fake_caller

        put_res = client.put("/api/settings", json={"ai_provider": "chatgpt_web", "chatgpt_web_browser": "chrome"})
        assert put_res.status_code == 200
        assert put_res.json()["ai_provider"] == "chatgpt_web"
        assert put_res.json()["active_ai_model"] == "chatgpt-web:incognito"

        # Eligible plan present -> ChatGPT Web chooses plan and locks Python prices
        res = client.post("/api/analysis", json={"symbol": "BTCUSDT"})
        assert res.status_code == 200
        body = res.json()
        assert body["decision_mode"] == "ai_agent"
        assert body["model"] == "chatgpt-web:incognito"
        assert body["decision"]["direction"] == "LONG"
        assert body["decision"]["plan_id"] == "long-pullback"
        turns = client.get(f"/api/agent/turns?session={body['agent_session']}").json()
        assert len(turns) == 2 and {t["provider"] for t in turns} == {"chatgpt_web"}

        # Manual analysis with empty eligible_plans (retest style mismatch) still runs ChatGPT Web and returns NO TRADE
        client.put("/api/settings", json={"trading_style": "retest"})
        res_empty = client.post("/api/analysis", json={"symbol": "BTCUSDT"})
        assert res_empty.status_code == 200
        empty_body = res_empty.json()
        assert empty_body["decision_mode"] == "ai_agent"
        assert empty_body["decision"]["direction"] == "NO TRADE"
        assert len(empty_body["attempts"]) == 1

    # 2. Periodic scan skips ChatGPT Web when eligible_plans is empty, and handles fallback/fail-closed on error
    import asyncio

    store2 = Store(tmp_path / "pipe_cw2.db")
    periodic_calls = []

    async def periodic_caller(prompt, _s):
        periodic_calls.append(prompt)
        raise RuntimeError("ChatGPT Web yêu cầu xác minh thủ công")

    council2 = AgentCouncil(LLMClient(store=store2, chatgpt_web_caller=periodic_caller))

    async def clock_ok():
        return mkt["as_of"] + 40

    pipe2 = Pipeline(SimpleNamespace(snapshot=fake_snapshot, client=SimpleNamespace(clock=clock_ok)), store2, agent_council=council2)
    res_periodic_empty = asyncio.run(
        pipe2.analyze("BTCUSDT", Settings(ai_provider="chatgpt_web", trading_style="retest"), periodic=True)
    )
    assert res_periodic_empty["decision"]["direction"] == "NO TRADE"
    assert periodic_calls == []

    res_fallback = asyncio.run(
        pipe2.analyze("BTCUSDT", Settings(ai_provider="chatgpt_web", ai_fallback_to_deterministic=True))
    )
    assert res_fallback["decision_mode"] == "deterministic_fallback"
    assert res_fallback["decision"]["direction"] == "LONG"

    res_strict = asyncio.run(
        pipe2.analyze("BTCUSDT", Settings(ai_provider="chatgpt_web", ai_fallback_to_deterministic=False))
    )
    assert res_strict["decision_mode"] == "ai_agent"
    assert res_strict["decision"]["direction"] == "NO TRADE"


def test_periodic_scope_and_automation_run_now(tmp_path, monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from lca.agents import AgentCouncil, LLMClient
    from lca.monitor import run_cycle
    from lca.pipeline import Pipeline
    from lca.store import Store

    mkt = _sample_market()
    # Force market regime to RANGE-like / non-trending or trading_style=retest so proposals exist or don't
    async def fake_snapshot(symbol, **kwargs):
        snap = deepcopy(mkt)
        snap["symbol"] = symbol
        return snap

    async def fake_universe():
        return {"BTCUSDT"}

    async def clock_ok():
        return mkt["as_of"] + 40

    store = Store(tmp_path / "periodic_scope.db")
    calls = []

    async def ok_caller(prompt, _s):
        calls.append(prompt)
        return json.dumps(_council_payload(plan_id=None, direction="NO TRADE", verdict="ACCEPT"), ensure_ascii=False)

    council = AgentCouncil(LLMClient(store=store, chatgpt_web_caller=ok_caller))
    market = SimpleNamespace(snapshot=fake_snapshot, universe=fake_universe, client=SimpleNamespace(clock=clock_ok))
    pipe = Pipeline(market, store, agent_council=council)

    # 1. With trading_style="retest", proposals is empty -> "eligible" and "candidates" skip AI, "all" calls AI (still locked NO TRADE)
    asyncio.run(pipe.analyze("BTCUSDT", Settings(ai_provider="chatgpt_web", ai_periodic_scope="eligible", trading_style="retest"), periodic=True))
    asyncio.run(pipe.analyze("BTCUSDT", Settings(ai_provider="chatgpt_web", ai_periodic_scope="candidates", trading_style="retest"), periodic=True))
    assert len(calls) == 0

    res_all = asyncio.run(
        pipe.analyze("BTCUSDT", Settings(ai_provider="chatgpt_web", ai_periodic_scope="all", trading_style="retest"), periodic=True)
    )
    assert len(calls) == 1
    assert res_all["decision_mode"] == "ai_agent"
    assert res_all["decision"]["direction"] == "NO TRADE"

    # 2. monitor.run_cycle records decision_mode & model, and /api/automation + /api/automation/run-now work
    store.save_settings({"watchlist_symbols": "BTCUSDT", "ai_provider": "chatgpt_web", "ai_periodic_scope": "all"})
    progress = {}
    asyncio.run(run_cycle(("BTCUSDT",), store, market, pipe, None, Settings(db=tmp_path / "periodic_scope.db"), progress=progress))
    assert progress["results"][0]["decision_mode"] == "ai_agent"
    assert progress["results"][0]["model"] == "chatgpt-web:incognito"

    app = create_app(
        Settings(db=tmp_path / "periodic_api.db", ai_provider="chatgpt_web", ai_periodic_scope="candidates"),
        transport=httpx.MockTransport(_make_upstream(clock_ms=mkt["as_of"] + 40)),
        binance_interval=0,
    )
    with TestClient(app) as client:
        auto_res = client.get("/api/automation")
        assert auto_res.status_code == 200
        auto_json = auto_res.json()
        assert auto_json["ai_provider"] == "chatgpt_web"
        assert auto_json["active_ai_model"] == "chatgpt-web:incognito"
        assert auto_json["ai_periodic_scope"] == "candidates"

        trig = client.post("/api/automation/run-now")
        assert trig.status_code == 202
        assert trig.json()["triggered"] is True


def test_dismiss_cookie_banner_prefers_reject_and_handles_missing():
    import asyncio
    from lca.chatgpt_auto import _dismiss_cookie_banner

    class FakeBtn:
        def __init__(self, visible=False, enabled=True, on_click=None):
            self._visible = visible
            self._enabled = enabled
            self._on_click = on_click

        async def count(self):
            return 1 if self._visible else 0

        async def is_visible(self):
            return self._visible

        async def is_enabled(self):
            return self._enabled

        async def click(self, timeout=2000):
            if self._on_click:
                self._on_click()

    class FakeLocator:
        def __init__(self, btn):
            self.first = btn

    class FakePage:
        def __init__(self, buttons):
            self.buttons = buttons

        def locator(self, sel):
            return FakeLocator(self.buttons.get(sel, FakeBtn(visible=False)))

    clicked = []
    page_with_cookie = FakePage({
        'button:has-text("Reject non-essential")': FakeBtn(visible=True, on_click=lambda: clicked.append("reject")),
        'button:has-text("Accept all")': FakeBtn(visible=True, on_click=lambda: clicked.append("accept")),
    })
    assert asyncio.run(_dismiss_cookie_banner(page_with_cookie)) is True
    assert clicked == ["reject"]

    empty_page = FakePage({})
    assert asyncio.run(_dismiss_cookie_banner(empty_page)) is False


def test_review_hardening_gate_url_firefox_auto_cancel_and_lock_release(tmp_path, monkeypatch):
    import asyncio
    from lca.chatgpt_auto import ChatGPTAutoRunner
    from lca.chatgpt_web import browser_status_summary

    # 1. URL substring spoofing must not trigger Cloudflare host match
    assert detect_human_gate("https://chatgpt.com/?ref=challenges.cloudflare.com", "Ask anything") is None
    assert detect_human_gate("https://challenges.cloudflare.com/turnstile", "") is not None

    # 2. Firefox-only environment must not report auto_supported=True
    firefox_only = [{"id": "firefox", "name": "Firefox", "binary": "/usr/bin/firefox", "args_prefix": ["--private-window"]}]
    summary = browser_status_summary(browsers=firefox_only, browser_id="auto")
    assert summary["status"] == "ok"
    assert summary["auto_supported"] is False
    assert summary["chromium_browsers"] == []

    # 3. CancelledError during prepare_signal must release runner lock
    class CancellingBridge:
        async def prepare_signal(self, *args, **kwargs):
            raise asyncio.CancelledError()

    runner = ChatGPTAutoRunner(driver_fn=lambda **kw: asyncio.sleep(0))

    async def _run_cancel_prepare():
        with pytest.raises(asyncio.CancelledError):
            await runner.start_signal_job(
                symbol="BTCUSDT",
                browser_id="auto",
                notify=False,
                settings=Settings(db=tmp_path / "cancel_prep.db"),
                market=None,
                store=None,
                bridge=CancellingBridge(),
            )
        assert not runner._lock.locked()

    asyncio.run(_run_cancel_prepare())

    # 4. Human gate timeout releases browser lock and fails job cleanly
    async def _gate_driver(**kwargs):
        await kwargs["wait_for_human_resume"]("Cần xác minh")
        return "unreachable"

    runner_timeout = ChatGPTAutoRunner(driver_fn=_gate_driver, human_gate_timeout_seconds=0.05)

    async def _run_gate_timeout():
        job = await runner_timeout.start_qa_job(
            symbol="BTCUSDT",
            question="Test?",
            prompt="Prompt",
            prep={"symbol": "BTCUSDT", "question": "Test?", "prompt": "Prompt", "char_count": 6, "context_summary": "test"},
            browser_id="auto",
            store=None,
        )
        await asyncio.sleep(0.15)
        snap = runner_timeout.get_job(job["id"])
        assert snap["status"] == "failed"
        assert "Quá hạn chờ xác minh" in snap["message"]
        assert not runner_timeout._lock.locked()

    asyncio.run(_run_gate_timeout())

    # 5. Cancelling an already-completed job must preserve completed status
    from lca.store import Store

    store = Store(tmp_path / "completed_cancel.db")

    async def _fast_qa_driver(**kwargs):
        return "Done answer"

    runner_done = ChatGPTAutoRunner(driver_fn=_fast_qa_driver)

    async def _run_cancel_completed():
        job = await runner_done.start_qa_job(
            symbol="BTCUSDT",
            question="Test?",
            prompt="Prompt",
            prep={"symbol": "BTCUSDT", "question": "Test?", "prompt": "Prompt", "char_count": 6, "context_summary": "test"},
            browser_id="auto",
            store=store,
        )
        await asyncio.sleep(0.05)
        done_snap = runner_done.get_job(job["id"])
        assert done_snap["status"] == "completed"
        after_cancel = await runner_done.cancel_job(job["id"])
        assert after_cancel["status"] == "completed"

    asyncio.run(_run_cancel_completed())

    # 6. Deleting an agent_qa record must also delete its qa-<id> agent_turns rows
    hist = store.history("agent_qa", 5)
    assert len(hist) == 1
    qa_id = hist[0]["id"]
    assert len(store.session_turns(f"qa-{qa_id}")) == 1
    assert store.delete_record(qa_id, kind="agent_qa") is True
    assert store.session_turns(f"qa-{qa_id}") == []

    # 7. Driver AgentError (e.g., Chromium launch failure) must end as failed, not needs_manual_fix
    from lca.agents import AgentError

    async def _broken_driver(**kwargs):
        raise AgentError("Chromium launch failed")

    class MinimalBridge:
        async def prepare_signal(self, symbol, *args, **kwargs):
            return {"bridge_id": "b1", "symbol": symbol, "prompt": "p", "char_count": 1}

    runner_fail = ChatGPTAutoRunner(driver_fn=_broken_driver)

    async def _run_driver_agent_error():
        job = await runner_fail.start_signal_job(
            symbol="BTCUSDT",
            browser_id="auto",
            notify=False,
            settings=Settings(db=tmp_path / "drv_err.db"),
            market=None,
            store=store,
            bridge=MinimalBridge(),
        )
        await asyncio.sleep(0.05)
        snap = runner_fail.get_job(job["id"])
        assert snap["status"] == "failed"
        assert "Chromium launch failed" in (snap.get("error") or "")

    asyncio.run(_run_driver_agent_error())

    # 8. browser_status_summary exposes auto_any_supported independently of configured browser
    edge_only = [{"id": "edge", "name": "Microsoft Edge", "binary": "/usr/bin/edge", "args_prefix": ["--inprivate"]}]
    monkeypatch.setattr("lca.chatgpt_web.playwright_available", lambda: True)
    st_edge = browser_status_summary(browsers=edge_only, browser_id="chrome")
    assert st_edge["auto_supported"] is False
    assert st_edge["auto_any_supported"] is True
