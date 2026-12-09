"""Tests for the integrated Desktop ChatGPT tab bridge, per-symbol threads, and AI Agent pipeline."""
from __future__ import annotations

import asyncio
from copy import deepcopy
import json
import time
from types import SimpleNamespace

from fastapi.testclient import TestClient
import httpx
import pytest

from lca.agents import AgentCouncil, AgentError, LLMClient
from lca.api import create_app
from lca.chatgpt_auto import ChatGPTAutoRunner, detect_human_gate, is_chatgpt_origin
from lca.chatgpt_web import (
    CHATGPT_WEB_MODEL_LABEL,
    CHATGPT_WEB_URL,
    ChatGPTWebBridge,
    validate_chatgpt_url,
)
from lca.cockpit_desktop import (
    SymbolThreadStore,
    _DesktopBridge,
    _start_local_rpc_server,
    ask_desktop_chatgpt,
    bridge_descriptor_path,
    detect_session_limit,
    extract_chatgpt_project_url,
    fetch_desktop_chatgpt_status,
    is_chatgpt_conversation_url,
    is_chatgpt_project_url,
)
from lca.config import Settings
from lca.pipeline import Pipeline
from lca.store import Store
from test_agents import _sample_market


def _make_upstream(clock_ms: int, notices: list | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/fapi/v1/time"):
            return httpx.Response(200, json={"serverTime": clock_ms})
        if path.endswith("/fapi/v1/exchangeInfo"):
            return httpx.Response(
                200,
                json={
                    "symbols": [
                        {
                            "symbol": "BTCUSDT",
                            "status": "TRADING",
                            "contractType": "PERPETUAL",
                            "quoteAsset": "USDT",
                            "filters": [
                                {"filterType": "PRICE_FILTER", "tickSize": "0.10"},
                                {"filterType": "LOT_SIZE", "stepSize": "0.001", "minQty": "0.001"},
                                {"filterType": "MIN_NOTIONAL", "notional": "5"},
                            ],
                        }
                    ]
                },
            )
        if path.endswith("/fapi/v1/ticker/price"):
            return httpx.Response(200, json={"symbol": "BTCUSDT", "price": "102.0"})
        if path.endswith("/fapi/v1/premiumIndex"):
            return httpx.Response(200, json={"symbol": "BTCUSDT", "markPrice": "102.0", "indexPrice": "102.0", "lastFundingRate": "0.0001"})
        if "sendMessage" in path:
            if notices is not None:
                notices.append(json.loads(request.content))
            return httpx.Response(200, json={"ok": True})
        if "getUpdates" in path:
            return httpx.Response(200, json={"ok": True, "result": []})
        return httpx.Response(200, json={})

    return handler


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


def test_url_origin_and_human_gate_guards():
    assert validate_chatgpt_url("https://chatgpt.com/") == "https://chatgpt.com/"
    with pytest.raises(ValueError):
        validate_chatgpt_url("http://chatgpt.com/")
    with pytest.raises(ValueError):
        validate_chatgpt_url("https://evil.example/chatgpt.com")

    assert is_chatgpt_origin("https://chatgpt.com/") is True
    assert is_chatgpt_origin("https://chat.openai.com/c/abc") is True
    assert is_chatgpt_origin("http://chatgpt.com/") is False
    assert is_chatgpt_origin("https://evil.example/chatgpt.com") is False

    assert is_chatgpt_conversation_url("https://chatgpt.com/c/12345678-abcd") is True
    assert is_chatgpt_conversation_url("https://chatgpt.com/") is False
    assert is_chatgpt_conversation_url("https://evil.test/c/12345678-abcd") is False

    # Substring spoofing must not trigger Cloudflare host match
    assert detect_human_gate("https://chatgpt.com/?ref=challenges.cloudflare.com", "Ask anything") is None
    assert detect_human_gate("https://challenges.cloudflare.com/turnstile", "") is not None
    assert detect_human_gate("https://chatgpt.com/auth/login", "Log in or sign up") is not None
    assert detect_human_gate("https://chatgpt.com/", "Please verify you are human to continue") is not None


def test_signal_bridge_locks_python_prices_and_handles_telegram_failure(tmp_path):
    mkt = _sample_market()
    store = Store(tmp_path / "bridge.db")
    settings = Settings(db=tmp_path / "bridge.db", telegram_token="1:t", telegram_chat_id="99")

    class FakeMarket:
        class client:
            @staticmethod
            async def clock():
                return mkt["as_of"] + 50

        async def snapshot(self, symbol, **kwargs):
            snap = deepcopy(mkt)
            snap["symbol"] = symbol
            return snap

    class FailingTelegram:
        async def analysis(self, *args, **kwargs):
            raise RuntimeError("sqlite busy")

    async def _run():
        bridge = ChatGPTWebBridge()
        prep = await bridge.prepare_signal("BTCUSDT", settings, FakeMarket(), store)
        chosen_id, chosen_plan = next(iter(prep["eligible_plans"].items()))

        # Valid reply with failing Telegram still returns committed analysis & marks notification failed
        res = await bridge.apply_signal(
            prep["bridge_id"],
            f"```json\n{json.dumps(_council_payload(chosen_id, chosen_plan['direction'], 'ACCEPT'))}\n```",
            market=FakeMarket(),
            store=store,
            telegram=FailingTelegram(),
            settings=settings,
            notify=True,
        )
        assert res["decision"]["direction"] == chosen_plan["direction"]
        assert res["decision"]["entry"] == chosen_plan["entry"]
        assert res["decision"]["stop"] == chosen_plan["stop"]
        assert res["decision"]["target"] == chosen_plan["target"]
        assert res["notification"] == "failed"
        assert "notification_error" in res

        # Re-applying consumed bridge_id fails with KeyError
        with pytest.raises(KeyError):
            await bridge.apply_signal(prep["bridge_id"], "{}", market=FakeMarket(), store=store)

        # Hallucinated plan_id fails closed to NO TRADE
        prep2 = await bridge.prepare_signal("BTCUSDT", settings, FakeMarket(), store)
        res2 = await bridge.apply_signal(
            prep2["bridge_id"],
            json.dumps(_council_payload("fake-plan-999", "LONG", "ACCEPT")),
            market=FakeMarket(),
            store=store,
        )
        assert res2["decision"]["direction"] == "NO TRADE"
        assert res2["decision"]["plan_id"] is None

    asyncio.run(_run())


def test_auto_runner_signal_qa_manual_fix_cancel_and_delete(tmp_path, monkeypatch):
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
        raise AssertionError(f"Timed out waiting for job {job_id}")

    with TestClient(app) as client:
        monkeypatch.setattr(app.state.market, "snapshot", fake_snapshot)

        # 1. Invalid JSON triggers needs_manual_fix, then /signal/apply fixes it
        async def bad_json_driver(**kwargs):
            return "not valid json"

        app.state.chatgpt_auto._driver_fn = bad_json_driver
        job_bad = client.post("/api/chatgpt-web/auto/signal", json={"symbol": "BTCUSDT", "notify": False}).json()
        done_bad = _poll_until(client, job_bad["id"], lambda j: j["status"] == "needs_manual_fix")
        chosen_id, chosen_plan = next(iter(done_bad["prep"]["eligible_plans"].items()))
        fixed = client.post("/api/chatgpt-web/signal/apply", json={
            "bridge_id": done_bad["prep"]["bridge_id"],
            "raw_response": json.dumps(_council_payload(chosen_id, chosen_plan["direction"], "ACCEPT")),
        })
        assert fixed.status_code == 200
        assert fixed.json()["decision"]["direction"] == chosen_plan["direction"]

        # 2. Driver AgentError ends as failed (not needs_manual_fix)
        async def broken_driver(**kwargs):
            raise AgentError("Tab ChatGPT chưa đăng nhập")

        app.state.chatgpt_auto._driver_fn = broken_driver
        job_err = client.post("/api/chatgpt-web/auto/signal", json={"symbol": "BTCUSDT"}).json()
        done_err = _poll_until(client, job_err["id"], lambda j: j["status"] == "failed")
        assert "Tab ChatGPT" in done_err["error"]

        # 3. Auto Q&A saves atomically, cancel after completed preserves completed, delete removes transcript
        async def qa_driver(**kwargs):
            return "Xu hướng tăng ngắn hạn, ưu tiên chờ hồi về vùng hỗ trợ."

        app.state.chatgpt_auto._driver_fn = qa_driver
        job_qa = client.post("/api/chatgpt-web/auto/qa", json={
            "symbol": "ETHUSDT",
            "question": "Đánh giá rủi ro ETHUSDT?",
            "include_market": True,
            "include_trader": True,
            "include_risk": True,
        }).json()
        done_qa = _poll_until(client, job_qa["id"], lambda j: j["status"] == "completed")
        qa_id = done_qa["result"]["id"]

        after_cancel = client.post(f"/api/chatgpt-web/auto/{job_qa['id']}/cancel").json()
        assert after_cancel["status"] == "completed"

        assert len(app.state.store.session_turns(f"qa-{qa_id}")) == 1
        assert client.delete(f"/api/chatgpt-web/qa/{qa_id}").status_code == 204
        assert app.state.store.session_turns(f"qa-{qa_id}") == []

        # 4. CancelledError during prepare_signal must release lock
        class CancellingBridge:
            async def prepare_signal(self, *args, **kwargs):
                raise asyncio.CancelledError()

        runner = ChatGPTAutoRunner(driver_fn=qa_driver)

        async def _cancel_prepare():
            with pytest.raises(asyncio.CancelledError):
                await runner.start_signal_job(
                    symbol="BTCUSDT",
                    notify=False,
                    settings=Settings(db=tmp_path / "cp.db"),
                    market=None,
                    store=None,
                    bridge=CancellingBridge(),
                )
            assert not runner._lock.locked()

        asyncio.run(_cancel_prepare())


def test_desktop_tab_bridge_per_symbol_threads_and_rpc(tmp_path):
    assert is_chatgpt_project_url("https://chatgpt.com/g/g-p-12345678-btcusdt/project") is True
    assert is_chatgpt_project_url("https://chatgpt.com/c/12345678-abcd") is False
    assert (
        extract_chatgpt_project_url("https://chatgpt.com/g/g-p-12345678-btcusdt/c/99887766-aaaa")
        == "https://chatgpt.com/g/g-p-12345678-btcusdt/project"
    )
    assert is_chatgpt_conversation_url("https://chatgpt.com/g/g-p-12345678-btcusdt/c/99887766-aaaa") is True
    assert is_chatgpt_conversation_url("https://chatgpt.com/c/local-chatgpt%3A6c1ff394-0ef2-4f8a-b4f8-926746935b0d") is False
    assert detect_session_limit("You've reached the maximum length for this conversation.") is not None
    assert detect_session_limit("Normal ChatGPT reply") is None

    db_file = tmp_path / "rpc.db"
    threads = SymbolThreadStore(db_file)
    threads.set_project("BTCUSDT", "https://chatgpt.com/g/g-p-12345678-btcusdt/project", project_name="LCA - BTCUSDT")
    assert threads.record("BTCUSDT", "https://chatgpt.com/g/g-p-12345678-btcusdt/c/btc-sess-0001") is True
    assert threads.record("ETHUSDT", "https://chatgpt.com/c/eth-thread-0002") is True
    assert threads.get("BTCUSDT") == "https://chatgpt.com/g/g-p-12345678-btcusdt/c/btc-sess-0001"
    assert threads.get("ETHUSDT") == "https://chatgpt.com/c/eth-thread-0002"
    assert threads.clear("BTCUSDT", keep_project=True) == 1
    assert threads.get("BTCUSDT") is None
    assert threads.get_entry("BTCUSDT")["project_url"] == "https://chatgpt.com/g/g-p-12345678-btcusdt/project"

    class FakeChatGPTWindow:
        def __init__(self):
            self.url = "https://chatgpt.com/"
            self.loaded_urls = []
            self.sent = False
            self.simulate_limit_once = False

        def get_current_url(self):
            return self.url

        def load_url(self, url):
            self.url = url
            self.loaded_urls.append(url)
            self.sent = False

        def evaluate_js(self, script):
            if "clickedSidebar" in script:
                return {"found": False, "hasAddButton": True, "clickedSidebar": False, "currentHref": self.url}
            if "add_project_button_not_found" in script:
                return {"ok": True}
            if "create_project_button_not_found" in script:
                return {"ok": True, "clicked": True}
            if "chatgpt-project-name" in script:
                if "AVAXUSDT" in script:
                    self.url = "https://chatgpt.com/g/g-p-aaaa1111-avaxusdt/project"
                elif "SOLUSDT" in script:
                    self.url = "https://chatgpt.com/g/g-p-22223333-solusdt/project"
                return {"ok": True, "value": "LCA - TEST"}
            if "autoSend" in script:
                self.sent = True
                if "/g/g-p-12345678-btcusdt/project" in self.url:
                    self.url = "https://chatgpt.com/g/g-p-12345678-btcusdt/c/btc-sess-0002"
                elif "/g/g-p-22223333-solusdt/project" in self.url:
                    self.url = "https://chatgpt.com/g/g-p-22223333-solusdt/c/sol-thread-9999"
                elif self.url == "https://chatgpt.com/":
                    self.url = "https://chatgpt.com/c/sol-thread-9999"
                return {"ok": True, "sent": True}
            if "needsLogin" in script:
                return {"href": self.url, "hasComposer": True, "needsLogin": False, "bodyText": ""}
            if self.simulate_limit_once:
                self.simulate_limit_once = False
                return {
                    "href": self.url,
                    "count": 1,
                    "lastText": "",
                    "generating": False,
                    "hasComposer": True,
                    "bodyText": "You've reached the maximum length for this conversation. Please start a new chat.",
                }
            if self.sent:
                return {
                    "href": self.url,
                    "count": 1,
                    "lastText": '{"analyst": {"direction": "NO TRADE"}, "reviewer": {"verdict": "ACCEPT"}}',
                    "generating": False,
                    "hasComposer": True,
                    "bodyText": "",
                }
            return {"href": self.url, "count": 0, "lastText": "", "generating": False, "hasComposer": True, "bodyText": ""}

    bridge = _DesktopBridge(threads)
    fake_win = FakeChatGPTWindow()
    bridge.chatgpt_window = fake_win
    desc = bridge_descriptor_path(db_file)
    httpd, _ = _start_local_rpc_server(bridge, desc)
    try:
        st = asyncio.run(fetch_desktop_chatgpt_status(db_file))
        assert st["logged_in"] is True

        # 1. SOLUSDT auto-creates its own Project + session and persists in SQLite
        res = asyncio.run(ask_desktop_chatgpt(symbol="SOLUSDT", prompt="Analyze SOL", timeout_seconds=10.0, db_path=db_file))
        assert res["ok"] is True
        assert res["project_created"] is True
        assert res["project_url"] == "https://chatgpt.com/g/g-p-22223333-solusdt/project"
        assert res["conversation_url"] == "https://chatgpt.com/g/g-p-22223333-solusdt/c/sol-thread-9999"
        assert threads.get("SOLUSDT") == "https://chatgpt.com/g/g-p-22223333-solusdt/c/sol-thread-9999"

        # 2. BTCUSDT hits conversation length limit on old session -> auto-rotates into a new session inside its Project!
        threads.record("BTCUSDT", "https://chatgpt.com/g/g-p-12345678-btcusdt/c/btc-sess-0001")
        fake_win.simulate_limit_once = True
        res_btc = asyncio.run(ask_desktop_chatgpt(symbol="BTCUSDT", prompt="Analyze BTC", timeout_seconds=10.0, db_path=db_file))
        assert res_btc["ok"] is True
        assert res_btc["session_rotated"] is True
        assert res_btc["project_url"] == "https://chatgpt.com/g/g-p-12345678-btcusdt/project"
        assert res_btc["conversation_url"] == "https://chatgpt.com/g/g-p-12345678-btcusdt/c/btc-sess-0002"
        btc_entry = threads.get_entry("BTCUSDT")
        assert btc_entry["rotated_count"] == 1
        assert btc_entry["session_index"] == 2

        # 3. API status, project assignment & session reset endpoints
        app = create_app(
            Settings(db=db_file),
            transport=httpx.MockTransport(lambda _: httpx.Response(503)),
            binance_interval=0,
        )
        with TestClient(app) as client:
            st_api = client.get("/api/chatgpt-web/status").json()
            assert st_api["desktop_tab"]["logged_in"] is True
            assert "SOLUSDT" in st_api["threads"]
            assert st_api["threads"]["BTCUSDT"]["rotated_count"] == 1

            put_proj = client.put(
                "/api/chatgpt-web/threads/SOLUSDT/project",
                json={"project_url": "https://chatgpt.com/g/g-p-99999999-solusdt/project"},
            )
            assert put_proj.status_code == 200
            assert put_proj.json()["entry"]["project_url"] == "https://chatgpt.com/g/g-p-99999999-solusdt/project"

            auto_proj = client.post("/api/chatgpt-web/threads/AVAXUSDT/project/auto")
            assert auto_proj.status_code == 200
            assert auto_proj.json()["result"]["created"] is True
            assert auto_proj.json()["entry"]["project_url"] == "https://chatgpt.com/g/g-p-aaaa1111-avaxusdt/project"

            clr = client.delete("/api/chatgpt-web/threads/SOLUSDT?keep_project=false")
            assert clr.status_code == 200
            assert "SOLUSDT" not in clr.json()["threads"]
    finally:
        httpd.shutdown()
        httpd.server_close()
        desc.unlink(missing_ok=True)


def test_pipeline_and_periodic_scope_with_chatgpt_web_provider(tmp_path, monkeypatch):
    mkt = _sample_market()

    async def fake_snapshot(symbol, **kwargs):
        snap = deepcopy(mkt)
        snap["symbol"] = symbol
        return snap

    cfg = Settings(db=tmp_path / "pipe_cw.db", ai_provider="chatgpt_web")
    assert cfg.active_ai_model() == CHATGPT_WEB_MODEL_LABEL

    app = create_app(
        cfg,
        transport=httpx.MockTransport(_make_upstream(clock_ms=mkt["as_of"] + 40)),
        binance_interval=0,
    )
    calls = []

    async def fake_caller(prompt, settings_obj):
        calls.append((prompt, settings_obj.ai_provider))
        if '"eligible_plans": {}' in prompt:
            return json.dumps(_council_payload(plan_id=None, direction="NO TRADE", verdict="ACCEPT"), ensure_ascii=False)
        return json.dumps(_council_payload("long-pullback", "LONG", "ACCEPT"), ensure_ascii=False)

    with TestClient(app) as client:
        monkeypatch.setattr(app.state.market, "snapshot", fake_snapshot)
        app.state.llm.chatgpt_web_caller = fake_caller

        put_res = client.put("/api/settings", json={"ai_provider": "chatgpt_web", "ai_periodic_scope": "candidates"})
        assert put_res.status_code == 200
        assert put_res.json()["active_ai_model"] == CHATGPT_WEB_MODEL_LABEL
        assert put_res.json()["ai_periodic_scope"] == "candidates"

        res = client.post("/api/analysis", json={"symbol": "BTCUSDT"})
        assert res.status_code == 200
        body = res.json()
        assert body["decision_mode"] == "ai_agent"
        assert body["model"] == CHATGPT_WEB_MODEL_LABEL
        assert body["decision"]["direction"] == "LONG"
        assert len(calls) == 1

        trig = client.post("/api/automation/run-now")
        assert trig.status_code == 202
        assert trig.json()["triggered"] is True

    # Periodic scope "eligible" skips AI when no eligible plan, while "all" calls AI
    store = Store(tmp_path / "scope.db")
    blocked_mkt = deepcopy(mkt)
    blocked_mkt["timeframes"]["4h"]["indicators"]["adx14"] = 10.0
    blocked_mkt["timeframes"]["4h"]["indicators"]["hurst"] = 0.45

    async def blocked_snap(symbol, **kwargs):
        s = deepcopy(blocked_mkt)
        s["symbol"] = symbol
        return s

    scope_calls = []

    async def ok_caller(prompt, _s):
        scope_calls.append(prompt)
        return json.dumps(_council_payload(None, "NO TRADE", "ACCEPT"), ensure_ascii=False)

    fake_market = SimpleNamespace(
        snapshot=blocked_snap,
        client=SimpleNamespace(clock=lambda: asyncio.sleep(0, result=blocked_mkt["as_of"] + 50)),
    )
    llm = LLMClient(store=store, chatgpt_web_caller=ok_caller)
    pipe = Pipeline(fake_market, store, agent_council=AgentCouncil(llm))

    s_elig = Settings(db=tmp_path / "scope.db", ai_provider="chatgpt_web", ai_periodic_scope="eligible", trading_style="retest")
    asyncio.run(pipe.analyze("BTCUSDT", s_elig, periodic=True))
    assert len(scope_calls) == 0

    s_all = Settings(db=tmp_path / "scope.db", ai_provider="chatgpt_web", ai_periodic_scope="all", trading_style="retest")
    asyncio.run(pipe.analyze("BTCUSDT", s_all, periodic=True))
    assert len(scope_calls) == 1


def test_desktop_bridge_waits_for_url_switch_and_history_dom(tmp_path):
    """Switching from BTCUSDT to ETHUSDT must wait until URL and existing history DOM finish loading."""
    db_file = tmp_path / "switch.db"
    threads = SymbolThreadStore(db_file)
    threads.set_project("BTCUSDT", "https://chatgpt.com/g/g-p-11111111-btcusdt/project", project_name="LCA - BTCUSDT")
    threads.record("BTCUSDT", "https://chatgpt.com/g/g-p-11111111-btcusdt/c/btc-conv-1111")
    threads.set_project("ETHUSDT", "https://chatgpt.com/g/g-p-22222222-ethusdt/project", project_name="LCA - ETHUSDT")
    threads.record("ETHUSDT", "https://chatgpt.com/g/g-p-22222222-ethusdt/c/eth-conv-2222")

    class DelayedSwitchWindow:
        def __init__(self):
            self.url = "https://chatgpt.com/g/g-p-11111111-btcusdt/c/btc-conv-1111"
            self.pending_url = None
            self.nav_polls = 0
            self.eth_dom_polls = 0
            self.sent_prompts = []

        def get_current_url(self):
            return self.url

        def load_url(self, url):
            self.pending_url = url
            self.nav_polls = 0
            self.eth_dom_polls = 0

        def evaluate_js(self, script):
            if "autoSend" in script:
                self.sent_prompts.append((self.url, self.eth_dom_polls))
                return {"ok": True, "sent": True}
            # Simulate WKWebView reporting the old BTCUSDT page for the first 2 polls after load_url
            if self.pending_url and self.nav_polls < 2:
                self.nav_polls += 1
                return {
                    "href": "https://chatgpt.com/g/g-p-11111111-btcusdt/c/btc-conv-1111",
                    "count": 2,
                    "lastText": "BTCUSDT old answer",
                    "generating": False,
                    "hasComposer": True,
                    "bodyText": "",
                }
            if self.pending_url:
                self.url = self.pending_url
                self.pending_url = None
            # Simulate ETHUSDT conversation page loading history asynchronously (first poll count=0, second poll count=2)
            self.eth_dom_polls += 1
            if self.eth_dom_polls == 1 and not self.sent_prompts:
                return {
                    "href": self.url,
                    "count": 0,
                    "lastText": "",
                    "generating": False,
                    "hasComposer": True,
                    "bodyText": "",
                }
            if not self.sent_prompts:
                return {
                    "href": self.url,
                    "count": 2,
                    "lastText": "ETHUSDT previous turn",
                    "generating": False,
                    "hasComposer": True,
                    "bodyText": "",
                }
            return {
                "href": self.url,
                "count": 3,
                "lastText": '{"analyst": {"direction": "NO TRADE", "thesis": "ETHUSDT fresh reply"}, "reviewer": {"verdict": "ACCEPT"}}',
                "generating": False,
                "hasComposer": True,
                "bodyText": "",
            }

    bridge = _DesktopBridge(threads)
    win = DelayedSwitchWindow()
    bridge.chatgpt_window = win

    res = bridge.ask_symbol(symbol="ETHUSDT", prompt="Analyze ETHUSDT", timeout_seconds=15.0)
    assert res["ok"] is True
    assert "ETHUSDT fresh reply" in res["reply"]
    assert win.sent_prompts == [("https://chatgpt.com/g/g-p-22222222-ethusdt/c/eth-conv-2222", 2)]
