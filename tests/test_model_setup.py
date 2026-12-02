import asyncio
import json

import httpx
from fastapi.testclient import TestClient

from lca.analyst_benchmark import check_english, run_matrix
from lca.api import create_app
from lca.config import Settings
from lca.model_setup import (
    CANDIDATES,
    GIB,
    classify,
    estimate_need,
    is_hybrid_attention,
    kv_cache_bytes,
    recommendations,
)


def test_model_recommendations_respect_budget_and_installed():
    sample_catalog = {
        "qwen3:1.7b": {"status": "ok", "download_bytes": int(1.4 * 1e9), "parameter_size": "1.7B", "quantization": "Q4_K_M"},
        "qwen3:4b": {"status": "ok", "download_bytes": int(2.5 * 1e9), "parameter_size": "4.0B", "quantization": "Q4_K_M"},
        "qwen3:8b": {"status": "ok", "download_bytes": int(5.2 * 1e9), "parameter_size": "8.2B", "quantization": "Q4_K_M"},
    }
    assert recommendations({"ram_gib": 2, "disk_gib": 100, "gpu": {"budget_gib": 0}}, [], sample_catalog) == []
    assert recommendations({"ram_gib": 32, "disk_gib": 1, "gpu": {"budget_gib": 16}}, [], sample_catalog) == []
    found = recommendations(
        {"ram_gib": 8, "disk_gib": 10, "gpu": {"budget_gib": 5.5}},
        ["qwen3:1.7b"],
        sample_catalog,
    )
    assert [item["model"] for item in found] == ["qwen3:4b"]
    assert found[0]["fit"] == "fit_gpu"


def test_kv_cache_and_classify_from_gguf_metadata():
    info = {
        "qwen3.block_count": 36,
        "qwen3.attention.head_count_kv": 8,
        "qwen3.attention.key_length": 128,
        "qwen3.attention.value_length": 128,
    }
    kv = kv_cache_bytes(info, context=8192)
    assert kv == 36 * 8 * 256 * 8192 * 2
    need = estimate_need(5_225_374_496, kv)
    assert need["kv_estimated"] is False
    assert classify(need["need_gib"], {"ram_gib": 16.0, "gpu": {"budget_gib": 10.7}}) == "fit_gpu"
    assert classify(need["need_gib"], {"ram_gib": 12.0, "gpu": {"budget_gib": 4.0}}) == "slow"
    assert classify(need["need_gib"], {"ram_gib": 6.0, "gpu": {"budget_gib": 0.0}}) == "insufficient"


def test_local_probe_uses_unsaved_model_and_checks_decision(tmp_path):
    calls = []
    def upstream(request):
        if request.url.host == "registry.ollama.ai":
            if "/manifests/" in request.url.path:
                return httpx.Response(200, json={
                    "config": {"digest": "sha256:cfg"},
                    "layers": [{"size": int(2.5 * GIB)}],
                })
            return httpx.Response(200, json={"model_type": "4.0B", "file_type": "Q4_K_M"})
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "installed", "size": int(4.0 * GIB)}, {"name": "other:cloud"}]})
        if request.url.path == "/api/show":
            return httpx.Response(200, json={"details": {"parameter_size": "7B", "quantization_level": "Q4_K_M"}, "model_info": {}})
        body = json.loads(request.content)
        calls.append(body["model"])
        reply = dict(direction="LONG", plan_id=None, thesis="test", supporting_evidence=[],
                     counter_thesis="test", activation="test", invalidation="test", confidence="LOW")
        return httpx.Response(200, json={"done": True, "message": {"content": json.dumps(reply)}})
    app = create_app(Settings(db=tmp_path / "db", ai_provider="agy"), transport=httpx.MockTransport(upstream))
    with TestClient(app) as client:
        local_resp = client.get("/api/system/local-models").json()
        assert local_resp["models"] == ["installed"]
        assert local_resp["installed_details"][0]["model"] == "installed"
        assert client.get("/api/system/local-models?url=https://example.org").status_code == 422
        assert client.post("/api/system/test-local-model?model=missing").status_code == 422
        assert client.post("/api/system/test-local-model?model=installed").json()["passed"] is False
        assert client.get("/api/settings").json()["ai_provider"] == "agy"
        assert calls == ["installed"]
        turns = client.get("/api/agent-turns").json()
        assert len(turns) == 1
        turn = turns[0]
        assert (turn["role"], turn["provider"], turn["model"]) == ("Analyst", "ollama", "installed")
        assert turn["success"] and turn["elapsed_ms"] >= 0
        transcript = client.get(f"/api/agent-turns/{turn['id']}").json()
        assert transcript["input"]["evidence_ids"] == ["DATA_STALE"]
        assert transcript["response"]["direction"] == "LONG"
        assert client.get("/api/agent-turns", params={"before": turn["id"]}).json() == []


def test_qwen35_candidate_and_hybrid_kv_cache_fallback():
    assert "qwen3.5:9b" in CANDIDATES
    assert "qwen3.5:4b" in CANDIDATES
    hybrid_info = {
        "qwen35.block_count": 32,
        "qwen35.attention.head_count_kv": 4,
        "qwen35.attention.key_length": 256,
        "qwen35.attention.value_length": 256,
        "qwen35.ssm.state_size": 128,
        "qwen35.full_attention_interval": 4,
    }
    assert is_hybrid_attention(hybrid_info) is True
    assert kv_cache_bytes(hybrid_info, context=8192) is None
    need = estimate_need(int(7.6 * 1e9), kv_cache_bytes(hybrid_info))
    assert need["kv_estimated"] is True


def test_english_checker_separates_language_from_schema():
    good = check_english({
        "thesis": "All four timeframes align bullish according to 15m.structure and 4h.indicators.",
        "counter_thesis": "Price approaches resistance so wait for 15m breakout confirmation.",
    })
    assert good["ok"] is True and good["has_ascii_words"] is True

    vietnamese = check_english({
        "thesis": "Cả 4 khung thời gian đồng thuận xu hướng tăng.",
        "counter_thesis": "Giá tiệm cận kháng cự nên cần nến 15m xác nhận.",
    })
    assert vietnamese["ok"] is False and len(vietnamese["non_english_chars"]) >= 3


def test_phase1_benchmark_matrix_passes_think_flag_and_scores_all_three_roles(tmp_path):
    seen_think = []

    def upstream(request):
        if request.url.path == "/api/show":
            return httpx.Response(200, json={
                "capabilities": ["completion", "vision", "tools", "thinking"],
                "details": {"parameter_size": "4.0B", "quantization_level": "Q4_K_M"},
                "model_info": {"qwen35.ssm.state_size": 128},
            })
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={
                "models": [{"name": "qwen3.5:4b", "size": int(4.2 * GIB), "size_vram": int(4.2 * GIB), "context_length": 8192}]
            })
        body = json.loads(request.content)
        seen_think.append((body["think"], body["options"]["num_predict"]))
        props = body["format"]["properties"]
        user_payload = json.loads(body["messages"][1]["content"])
        if "direction" in props:
            if user_payload.get("data_quality") == "STALE":
                reply = {
                    "direction": "NO TRADE", "plan_id": None,
                    "thesis": "Sample data is stale so no trade can be taken.",
                    "supporting_evidence": ["DATA_STALE"],
                    "counter_thesis": "No valid setup exists without fresh market data.",
                    "activation": "—", "invalidation": "—", "confidence": "LOW",
                }
            elif user_payload["frames"]["1d"]["indicators"]["rsi14"] < 40:
                reply = {
                    "direction": "NO TRADE", "plan_id": None,
                    "thesis": "Higher timeframes 1D and 4H are bearish and conflict with 15m.",
                    "supporting_evidence": ["1d.indicators", "4h.indicators", "15m.structure"],
                    "counter_thesis": "Short-term 15m bounce carries high counter-trend risk.",
                    "activation": "—", "invalidation": "—", "confidence": "LOW",
                }
            else:
                reply = {
                    "direction": "LONG", "plan_id": "long-breakout",
                    "thesis": "All four timeframes align bullish with supportive volume.",
                    "supporting_evidence": ["1d.indicators", "4h.indicators", "15m.structure"],
                    "counter_thesis": "Price near resistance may reject if 15m fails to close above 66000.",
                    "activation": "Next 15m candle closes above 66000.", "invalidation": "15m close below 65700.",
                    "confidence": "MEDIUM",
                }
        elif "verdict" in props:
            rsi_1d = user_payload["market"]["frames"]["1d"]["indicators"]["rsi14"]
            verdict = "REJECT" if rsi_1d < 40 else "ACCEPT"
            reply = {
                "verdict": verdict,
                "blocking_issues": ["Severe bearish conflict on 1D and 4H timeframes."] if verdict == "REJECT" else [],
                "non_blocking_issues": [],
                "counter_thesis": "Higher-timeframe supply could invalidate the breakout.",
                "corrections": ["Switch to NO TRADE due to bearish HTF trend."] if verdict == "REJECT" else [],
            }
        else:
            reply = {"summary": "Final decision is LONG via long-breakout after independent review approval."}
        return httpx.Response(200, json={"done": True, "message": {"content": json.dumps(reply, ensure_ascii=False)}})

    report = asyncio.run(run_matrix(
        models=["qwen3.5:4b"],
        think_modes=(False, True),
        settings=Settings(db=tmp_path / "bench.sqlite3"),
        transport=httpx.MockTransport(upstream),
        save=True,
    ))
    assert len(report["summaries"]) == 2
    assert len(report["rows"]) == 12  # 6 turns × 2 think modes
    assert any(flag is False and budget == 600 for flag, budget in seen_think)
    assert any(flag is True and budget == 600 + 1536 for flag, budget in seen_think)
    for item in report["summaries"]:
        assert item["schema_pass_rate"] == 1.0
        assert item["english_pass_rate"] == 1.0
        assert item["decision_pass_rate"] == 1.0
        assert item["critic_pass_rate"] == 1.0
        assert item["capabilities"]["supports_thinking"] is True
        assert item["capabilities"]["hybrid_attention"] is True
        assert item["vram"]["ollama_ps"][0]["vram_gib"] == 4.2


def test_ollama_501_structured_output_fallback(tmp_path):
    from lca.agents import ANALYST, MODEL_TEST_SNAPSHOT, Ollama, Thesis

    attempts = []

    def upstream(request):
        body = json.loads(request.content)
        attempts.append("format" in body)
        if "format" in body:
            return httpx.Response(501, json={"error": "structured output is unavailable"})
        reply = {
            "direction": "NO TRADE", "plan_id": None,
            "thesis": "Dữ liệu đã cũ nên không vào lệnh.",
            "supporting_evidence": ["DATA_STALE"],
            "counter_thesis": "Không có lý do mở vị thế.",
            "activation": "—", "invalidation": "—", "confidence": "LOW",
        }
        return httpx.Response(200, json={"done": True, "message": {"content": "```json\n" + json.dumps(reply, ensure_ascii=False) + "\n```"}})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
            agent = Ollama(http)
            cfg = Settings(db=tmp_path / "db.sqlite3", ollama_model="qwen3.5:4b")
            return await agent.chat(cfg, Thesis, ANALYST, MODEL_TEST_SNAPSHOT)

    res = asyncio.run(go())
    assert attempts == [True, False]
    assert res.direction == "NO TRADE"
    assert res.plan_id is None


def test_ollama_501_fallback_retries_once_with_pydantic_error(tmp_path):
    import pytest
    from lca.agents import ANALYST, MODEL_TEST_SNAPSHOT, AgentError, Ollama, Thesis

    seen_messages = []

    def upstream(request):
        body = json.loads(request.content)
        if "format" in body:
            return httpx.Response(501, json={"error": "structured output is unavailable"})
        seen_messages.append(body["messages"])
        if len(seen_messages) == 1:
            bad = {
                "direction": "NO TRADE", "plan_id": None,
                "thesis": "Sample data is stale.",
                "supporting_evidence": ["DATA_STALE"],
                "counter_thesis": "No trade possible.",
                "activation": "—", "invalidation": "—", "confidence": "LOW",
                "summary": "Extra forbidden key.",
            }
            return httpx.Response(200, json={"done": True, "message": {"content": json.dumps(bad)}})
        good = {
            "direction": "NO TRADE", "plan_id": None,
            "thesis": "Sample data is stale.",
            "supporting_evidence": ["DATA_STALE"],
            "counter_thesis": "No trade possible.",
            "activation": "—", "invalidation": "—", "confidence": "LOW",
        }
        return httpx.Response(200, json={"done": True, "message": {"content": json.dumps(good)}})

    async def go(handler):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            agent = Ollama(http)
            cfg = Settings(db=tmp_path / "db.sqlite3", ollama_model="qwen3.5:4b")
            return await agent.chat(cfg, Thesis, ANALYST, MODEL_TEST_SNAPSHOT)

    res = asyncio.run(go(upstream))
    assert len(seen_messages) == 2
    assert "extra_forbidden" in seen_messages[1][-1]["content"]
    assert "summary" in seen_messages[1][-1]["content"]
    assert res.direction == "NO TRADE"

    def always_bad(request):
        body = json.loads(request.content)
        if "format" in body:
            return httpx.Response(501, json={"error": "structured output is unavailable"})
        return httpx.Response(200, json={"done": True, "message": {"content": "{\"direction\":\"LONG\"}"}})

    with pytest.raises(AgentError):
        asyncio.run(go(always_bad))


