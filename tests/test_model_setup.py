import json

import httpx
from fastapi.testclient import TestClient

from lca.api import create_app
from lca.config import Settings
from lca.model_setup import GIB, classify, estimate_need, kv_cache_bytes, recommendations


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

