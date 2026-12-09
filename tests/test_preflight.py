import time

import httpx
from fastapi.testclient import TestClient

from lca.api import create_app
from lca.config import Settings
from lca.remote_tunnel import create_remote_app


def _demo_upstream(request: httpx.Request):
    path = request.url.path
    if path == "/fapi/v1/time":
        return httpx.Response(200, json={"serverTime": 1_700_000_000_000})
    if path == "/fapi/v2/balance":
        return httpx.Response(200, json=[
            {"asset": "USDT", "balance": "5000.0", "availableBalance": "5000.0"},
        ])
    if path == "/fapi/v1/positionSide/dual":
        return httpx.Response(200, json={"dualSidePosition": False})
    return httpx.Response(404)


def test_preflight_check_and_one_click_install_runtime_env(tmp_path):
    env_file = tmp_path / ".env"
    cfg = Settings(
        db=tmp_path / "data" / "app.db",
        execution_mode="testnet",
        allow_testnet_entries=True,
        binance_testnet_api_key="demoKeyABCDEF1234",
        binance_testnet_api_secret="demoSecretXYZ999",
    )
    app = create_app(cfg, transport=httpx.MockTransport(_demo_upstream), binance_interval=0, env_path=env_file)

    with TestClient(app) as client:
        # 1. Check detects missing .env and valid Binance Demo account
        res = client.get("/api/preflight/check")
        assert res.status_code == 200
        body = res.json()
        by_id = {it["id"]: it for it in body["items"]}
        assert by_id["runtime_env"]["status"] == "missing"
        assert by_id["runtime_env"]["installable"] is True
        assert by_id["runtime_env"]["default_selected"] is True
        assert by_id["binance_network"]["status"] == "ok"
        assert by_id["binance_demo_credentials"]["status"] == "ok"
        assert "demoSecretXYZ999" not in res.text

        # 2. Invalid install item is rejected with 422
        assert client.post("/api/preflight/install", json={"items": ["not_real"]}).status_code == 422

        # 3. One-click install creates .env and recheck marks runtime_env as ok
        started = client.post("/api/preflight/install", json={"items": ["runtime_env"]})
        assert started.status_code == 202
        job_id = started.json()["id"]

        polled = None
        for _ in range(40):
            polled = client.get(f"/api/preflight/install/{job_id}").json()
            if polled["status"] != "running":
                break
            time.sleep(0.05)

        assert polled is not None and polled["status"] == "completed"
        assert env_file.exists()
        assert "EXECUTION_MODE=testnet" in env_file.read_text(encoding="utf-8")
        recheck_items = {it["id"]: it for it in polled["recheck"]["items"]}
        assert recheck_items["runtime_env"]["status"] == "ok"
        assert recheck_items["runtime_env"]["installable"] is False


def test_preflight_install_is_blocked_on_remote_readonly_port(tmp_path):
    cfg = Settings(db=tmp_path / "app.db", execution_mode="testnet")
    primary = create_app(cfg, transport=httpx.MockTransport(_demo_upstream), binance_interval=0, env_path=tmp_path / ".env")
    remote = create_remote_app(primary)

    with TestClient(primary):
        with TestClient(remote, base_url="https://demo.trycloudflare.com") as client:
            assert client.get("/api/preflight/check").status_code == 200
            assert client.post("/api/preflight/install", json={"items": ["runtime_env"]}).status_code == 403
