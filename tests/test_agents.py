import asyncio
from copy import deepcopy
import json
from types import SimpleNamespace

from fastapi.testclient import TestClient
import httpx
import pytest

from lca.agents import (
    ANALYST_SYSTEM_PROMPT,
    AgentCouncil,
    AgentError,
    AnalystThesis,
    CriticReview,
    LLMClient,
    extract_json_object,
    validate_schema_output,
)
from lca.api import create_app
from lca.config import Settings
from lca.decision import signal_quality
from lca.notifications import analysis_fingerprint
from lca.pipeline import Pipeline
from lca.store import Store


def _candles(count=140, *, start=100.0, step=0.35, swing=0.25, interval_ms=3_600_000):
    rows = []
    price = start
    for i in range(count):
        delta = step + (((i % 5) - 2) * swing * 0.25)
        o = price
        c = max(1.0, price + delta)
        h = max(o, c) + abs(swing)
        l = max(0.5, min(o, c) - abs(swing))
        rows.append({
            "start": i * interval_ms,
            "end": (i + 1) * interval_ms - 1,
            "open": o,
            "high": h,
            "low": l,
            "close": c,
            "volume": 1200.0 + (i % 7) * 50.0,
            "taker_buy": 660.0 + (i % 5) * 20.0,
        })
        price = c
    return rows


def _sample_market():
    c1h = _candles(140, start=100.0, step=0.35, swing=0.3, interval_ms=3_600_000)
    c15 = _candles(140, start=140.0, step=0.1, swing=0.2, interval_ms=900_000)
    close = c15[-1]["close"]
    as_of = 140 * 900_000
    f15 = {
        "last_closed_at": as_of,
        "indicators": {
            "close": close, "ema20": close - 0.5, "ema50": close - 1.2, "ema200": close - 3.0,
            "trend": "BULLISH", "rsi14": 52.0, "macd_histogram": 0.15, "atr14": 0.4,
            "volume_ratio": 1.35, "support": close - 1.6, "resistance": close + 1.8,
        },
        "structure": {
            "bias": "UPTREND",
            "swing_highs": [{"price": close + 2.5, "time": as_of - 900_000}],
            "swing_lows": [{"price": close - 2.0, "time": as_of - 1_800_000}],
            "events": [],
        },
        "candles": c15,
    }
    f1h = {
        "last_closed_at": as_of,
        "indicators": {
            "close": close, "ema20": close - 1.0, "ema50": close - 2.5, "ema200": close - 6.0,
            "trend": "BULLISH", "rsi14": 57.0, "macd_histogram": 0.2, "atr14": 0.9,
            "volume_ratio": 1.2, "support": close - 3.0, "resistance": close + 5.0,
        },
        "structure": {
            "bias": "UPTREND",
            "swing_highs": [{"price": close + 5.0, "time": as_of - 3_600_000}],
            "swing_lows": [{"price": close - 3.0, "time": as_of - 7_200_000}],
            "events": [],
        },
        "candles": c1h,
    }
    f4h = deepcopy(f1h)
    f4h["indicators"]["resistance"] = close + 9.0
    f1d = deepcopy(f1h)
    f1d["indicators"]["resistance"] = close + 15.0
    return {
        "symbol": "BTCUSDT",
        "as_of": as_of,
        "timeframes": {"1d": f1d, "4h": f4h, "1h": f1h, "15m": f15},
        "futures": {"issues": {}},
    }


def _analyst_json(plan_id="long-pullback", direction="LONG", confidence="HIGH"):
    return json.dumps({
        "direction": direction,
        "plan_id": plan_id,
        "thesis": "Xu hướng 4H và 1H đồng thuận tăng, cấu trúc giá giữ trên hỗ trợ.",
        "supporting_evidence": ["4h.indicators", "1h.indicators", "regime"],
        "counter_thesis": "Giá có thể rung lắc nhẹ quanh kháng cự ngắn hạn 15m.",
        "activation": "Nến 15m đóng giữ vùng pullback hợp lệ.",
        "invalidation": "Giá chạm mức dừng lỗ đã khóa.",
        "confidence": confidence,
    }, ensure_ascii=False)


def _critic_json(verdict="ACCEPT", blocking=None, corrections=None):
    return json.dumps({
        "verdict": verdict,
        "blocking_issues": blocking or [],
        "non_blocking_issues": [],
        "counter_thesis": "Theo dõi biến động quanh mốc kháng cự gần nhất.",
        "corrections": corrections or [],
    }, ensure_ascii=False)


def test_extract_and_validate_json_output():
    raw = "<think>suy nghĩ nội bộ</think>\n```json\n" + _analyst_json() + "\n```"
    snippet = extract_json_object(raw)
    parsed = validate_schema_output(snippet, AnalystThesis)
    assert parsed.direction == "LONG"
    assert parsed.plan_id == "long-pullback"

    with pytest.raises(AgentError):
        validate_schema_output('{"direction": "LONG"}', AnalystThesis)


def test_llm_client_providers_and_retry(tmp_path):
    store = Store(tmp_path / "llm.sqlite3")
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((str(request.url), dict(request.headers), json.loads(request.content.decode())))
        url = str(request.url)
        if url.endswith("/api/chat"):
            req_body = json.loads(request.content.decode())
            if "format" in req_body and len(calls) == 1:
                return httpx.Response(501, json={"error": "structured output is unavailable"})
            if len(calls) == 2:
                return httpx.Response(200, json={"message": {"content": '{"direction": "LONG"}'}} )
            return httpx.Response(200, json={"message": {"content": _analyst_json()}})
        if url.endswith("/chat/completions"):
            return httpx.Response(200, json={"choices": [{"message": {"content": _critic_json()}}]})
        if ":generateContent" in url:
            assert "gemini-secret-xyz" not in url
            assert request.headers.get("x-goog-api-key") == "gemini-secret-xyz"
            return httpx.Response(200, json={
                "candidates": [{"content": {"parts": [{"text": _critic_json()}]}}]
            })
        return httpx.Response(404)

    async def run_all():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            client = LLMClient(http, store)
            ollama_cfg = Settings(ai_provider="ollama", ollama_model="qwen3.5:4b", ollama_think=False)
            res_ollama = await client.complete_json(
                ollama_cfg,
                role="analyst",
                system_prompt=ANALYST_SYSTEM_PROMPT,
                user_payload={"symbol": "BTCUSDT"},
                schema=AnalystThesis,
                session="sess-1",
                symbol="BTCUSDT",
            )
            assert res_ollama["plan_id"] == "long-pullback"
            assert calls[0][2]["think"] is False

            openai_cfg = Settings(ai_provider="openai", openai_api_key="sk-test-123", openai_model="gpt-4o-mini")
            res_openai = await client.complete_json(
                openai_cfg,
                role="critic",
                system_prompt="Critic",
                user_payload={"symbol": "BTCUSDT"},
                schema=CriticReview,
                session="sess-2",
                symbol="BTCUSDT",
            )
            assert res_openai["verdict"] == "ACCEPT"
            openai_calls = [c for c in calls if c[0].endswith("/chat/completions")]
            assert openai_calls[0][1]["authorization"] == "Bearer sk-test-123"

            gemini_cfg = Settings(ai_provider="gemini", gemini_api_key="gemini-secret-xyz", gemini_model="gemini-2.5-flash")
            res_gemini = await client.complete_json(
                gemini_cfg,
                role="critic",
                system_prompt="Critic",
                user_payload={"symbol": "BTCUSDT"},
                schema=CriticReview,
                session="sess-3",
                symbol="BTCUSDT",
            )
            assert res_gemini["verdict"] == "ACCEPT"

    asyncio.run(run_all())
    assert len(store.session_turns("sess-1")) == 1
    transcript = store.agent_transcript(store.session_turns("sess-1")[0]["id"])
    assert transcript["error"] is None
    assert "sk-test-123" not in json.dumps(transcript)


def test_llm_client_health_checks():
    mode = {"payload": {"models": [{"name": "qwen3.5:4b"}]}}

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith("/api/tags"):
            return httpx.Response(200, json=mode["payload"])
        return httpx.Response(500)

    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            client = LLMClient(http)
            assert (await client.health(Settings(ai_provider="off")))["status"] == "disabled"
            assert (await client.health(Settings(ai_provider="ollama", ollama_model="qwen3.5:4b")))["status"] == "ok"
            assert (await client.health(Settings(ai_provider="ollama", ollama_model="missing:7b")))["status"] == "model_missing"
            mode["payload"] = {"models": []}
            assert (await client.health(Settings(ai_provider="ollama", ollama_model="qwen3.5:4b")))["status"] == "model_missing"
            mode["payload"] = []
            assert (await client.health(Settings(ai_provider="ollama", ollama_model="qwen3.5:4b")))["status"] == "unavailable"
            assert (await client.health(Settings(ai_provider="openai", openai_api_key="")))["status"] == "missing_key"
            assert (await client.health(Settings(ai_provider="openai", openai_api_key="sk-test")))["status"] == "configured"
            assert (await client.health(Settings(ai_provider="gemini", gemini_api_key="g-key")))["status"] == "configured"

    asyncio.run(check())


def test_llm_client_malformed_envelopes_raise_agent_error():
    def bad_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/api/chat"):
            return httpx.Response(200, json={"message": "not-a-dict"})
        if url.endswith("/chat/completions"):
            return httpx.Response(200, json={"choices": [None]})
        if ":generateContent" in url:
            return httpx.Response(200, json={"candidates": [{"content": {"parts": "bad"}}]})
        return httpx.Response(200, json=[])

    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(bad_handler)) as http:
            client = LLMClient(http)
            for cfg in (
                Settings(ai_provider="ollama"),
                Settings(ai_provider="openai", openai_api_key="sk-test"),
                Settings(ai_provider="gemini", gemini_api_key="g-key"),
            ):
                with pytest.raises(AgentError):
                    await client.complete_json(
                        cfg, role="critic", system_prompt="sys", user_payload={},
                        schema=CriticReview, session="s", symbol="BTCUSDT",
                    )

    asyncio.run(check())


def test_telegram_fingerprint_distinguishes_ai_fallback():
    base = {
        "symbol": "BTCUSDT",
        "regime": {"regime": "TRENDING_UP"},
        "decision_mode": "ai_agent",
        "decision": {
            "direction": "LONG", "plan_id": "long-pullback",
            "entry": 100.0, "stop": 95.0, "tp1": 105.0, "tp2": 110.0,
        },
    }
    fb1 = {**base, "decision_mode": "deterministic_fallback", "ai_fallback_reason": "timeout 1"}
    fb2 = {**base, "decision_mode": "deterministic_fallback", "ai_fallback_reason": "timeout 2"}
    assert analysis_fingerprint(base) != analysis_fingerprint(fb1)
    assert analysis_fingerprint(fb1) == analysis_fingerprint(fb2)


def _run_pipeline_with_ai(tmp_path, handler, *, ai_settings: Settings, stale: bool = False):
    mkt = _sample_market()

    async def snapshot(*args, **kwargs):
        return mkt

    async def clock():
        return mkt["as_of"] + (2_000_000 if stale else 40)

    store = Store(tmp_path / "pipe.sqlite3")

    async def execute():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            council = AgentCouncil(LLMClient(http, store))
            pipeline = Pipeline(SimpleNamespace(snapshot=snapshot, client=SimpleNamespace(clock=clock)), store, agent_council=council)
            return await pipeline.analyze("BTCUSDT", ai_settings)

    return store, asyncio.run(execute())


def test_pipeline_ai_council_accepts_and_locks_proposal_prices(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode())
        system_txt = payload["messages"][0]["content"]
        if "Chuyên gia phân tích" in system_txt:
            return httpx.Response(200, json={"message": {"content": _analyst_json("long-pullback", "LONG", "HIGH")}})
        return httpx.Response(200, json={"message": {"content": _critic_json("ACCEPT")}})

    cfg = Settings(ai_provider="ollama", ollama_model="qwen3.5:4b")
    store, result = _run_pipeline_with_ai(tmp_path, handler, ai_settings=cfg)

    assert result["decision_mode"] == "ai_agent"
    assert result["decision"]["direction"] == "LONG"
    assert result["decision"]["plan_id"] == "long-pullback"
    locked = result["plans"]["long-pullback"]
    assert result["decision"]["entry"] == locked["entry"]
    assert result["decision"]["stop"] == locked["stop"]
    assert result["decision"]["target"] == locked["target"]
    assert len(result["attempts"]) == 1
    assert signal_quality(result)["review_status"] == "ACCEPT (AI Reviewer)"
    assert len(store.session_turns(result["agent_session"])) == 2


def test_pipeline_ai_council_revise_then_accept(tmp_path):
    step = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        step["n"] += 1
        if step["n"] == 1:
            return httpx.Response(200, json={"message": {"content": _analyst_json("long-pullback", "LONG", "HIGH")}})
        if step["n"] == 2:
            return httpx.Response(200, json={"message": {"content": _critic_json("REVISE", ["Giảm độ tin cậy xuống MEDIUM"], ["Hạ confidence"])}})
        if step["n"] == 3:
            return httpx.Response(200, json={"message": {"content": _analyst_json("long-pullback", "LONG", "MEDIUM")}})
        return httpx.Response(200, json={"message": {"content": _critic_json("ACCEPT")}})

    cfg = Settings(ai_provider="ollama", ai_max_revisions=1)
    _, result = _run_pipeline_with_ai(tmp_path, handler, ai_settings=cfg)
    assert len(result["attempts"]) == 2
    assert result["decision"]["direction"] == "LONG"
    assert result["decision"]["confidence"] == "MEDIUM"


def test_pipeline_ai_council_blocks_hallucinated_plan_and_reject(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode())
        system_txt = payload["messages"][0]["content"]
        if "Chuyên gia phân tích" in system_txt:
            return httpx.Response(200, json={"message": {"content": _analyst_json("fake-plan-999", "LONG")}})
        # Even if Critic mistakenly says ACCEPT, Python hard gate must block it.
        return httpx.Response(200, json={"message": {"content": _critic_json("ACCEPT")}})

    cfg = Settings(ai_provider="ollama", ai_max_revisions=0)
    _, result = _run_pipeline_with_ai(tmp_path, handler, ai_settings=cfg)
    assert result["decision"]["direction"] == "NO TRADE"
    assert result["decision"]["plan_id"] is None
    assert any("fake-plan-999" in msg for msg in result["decision"]["unresolved_issues"])


def test_pipeline_ai_fallback_and_fail_closed(tmp_path):
    def broken_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="Ollama down")

    fallback_cfg = Settings(ai_provider="ollama", ai_fallback_to_deterministic=True)
    store_fb, res_fb = _run_pipeline_with_ai(tmp_path / "fb", broken_handler, ai_settings=fallback_cfg)
    assert res_fb["decision_mode"] == "deterministic_fallback"
    assert res_fb["decision"]["direction"] == "LONG"
    assert res_fb.get("ai_fallback_reason")
    assert signal_quality(res_fb)["review_status"] == "FALLBACK (DETERMINISTIC)"
    assert any(row["stage"] == "AI" and row["level"] == "WARN" for row in store_fb.list_logs()["logs"])

    strict_cfg = Settings(ai_provider="ollama", ai_fallback_to_deterministic=False)
    _, res_strict = _run_pipeline_with_ai(tmp_path / "strict", broken_handler, ai_settings=strict_cfg)
    assert res_strict["decision_mode"] == "ai_agent"
    assert res_strict["decision"]["direction"] == "NO TRADE"


def test_pipeline_ai_respects_signal_expiry(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode())
        system_txt = payload["messages"][0]["content"]
        if "Chuyên gia phân tích" in system_txt:
            return httpx.Response(200, json={"message": {"content": _analyst_json("long-pullback", "LONG")}})
        return httpx.Response(200, json={"message": {"content": _critic_json("ACCEPT")}})

    cfg = Settings(ai_provider="ollama")
    _, result = _run_pipeline_with_ai(tmp_path, handler, ai_settings=cfg, stale=True)
    assert result["decision"]["direction"] == "NO TRADE"
    assert len(result["attempts"]) == 1


def test_api_ai_settings_connectivity_and_turns(tmp_path):
    def upstream(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/fapi/v1/time"):
            return httpx.Response(200, json={"serverTime": 1_700_000_000_000})
        if url.endswith("/api/tags"):
            return httpx.Response(200, json={"models": [{"name": "qwen3.5:4b"}]})
        return httpx.Response(200, json={})

    settings = Settings(
        db=tmp_path / "api_ai.sqlite3",
        ai_provider="ollama",
        ollama_model="qwen3.5:4b",
        openai_api_key="sk-secret-do-not-leak",
        gemini_api_key="AIzaSecretDoNotLeak",
    )
    store = Store(settings.db)
    store.save_agent_turn(
        "sess-api", "BTCUSDT", "pipeline", "qwen3.5:4b", "ollama", "analyst", 1_700_000_000_000, 120,
        {"instructions": "sys", "input": {}, "output": {"ok": True}, "error": None},
    )

    with TestClient(create_app(settings, transport=httpx.MockTransport(upstream), binance_interval=0)) as client:
        res_get = client.get("/api/settings")
        assert res_get.status_code == 200
        assert "sk-secret-do-not-leak" not in res_get.text
        assert "AIzaSecretDoNotLeak" not in res_get.text
        assert res_get.json()["openai_api_key_configured"] is True
        assert res_get.json()["gemini_api_key_configured"] is True

        assert client.put("/api/settings", json={"openai_base_url": "http://remote.example.com/v1"}).status_code == 422
        assert client.put("/api/settings", json={"ollama_url": "http://user:pass@127.0.0.1:11434"}).status_code == 422

        updated = client.put("/api/settings", json={"ai_provider": "ollama", "ai_max_revisions": 2})
        assert updated.status_code == 200
        assert updated.json()["ai_max_revisions"] == 2

        conn = client.get("/api/system/connectivity").json()
        assert conn["ai"]["provider"] == "ollama"
        assert conn["ai"]["status"] == "ok"

        turns = client.get("/api/agent/turns?session=sess-api").json()
        assert len(turns) == 1
        assert turns[0]["role"] == "analyst"
