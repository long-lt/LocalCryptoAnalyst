import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from lca.api import create_app
from lca.config import Settings
from lca.remote_tunnel import RemoteViewerManager, create_remote_app


def _make_primary(tmp_path):
    cfg = Settings(db=tmp_path / "remote.db", execution_mode="testnet", allow_testnet_entries=False)
    return create_app(cfg, transport=httpx.MockTransport(lambda _: httpx.Response(503)), binance_interval=0)


def test_remote_app_allows_cloudflare_host_readonly_and_blocks_mutations(tmp_path):
    primary = _make_primary(tmp_path)
    remote = create_remote_app(primary)

    with TestClient(primary):
        with TestClient(remote, base_url="https://demo-view.trycloudflare.com") as client:
            assert client.get("/").status_code == 200
            sys_res = client.get("/api/system")
            assert sys_res.status_code == 200
            assert sys_res.json()["remote_readonly"] is True
            assert client.get("/api/trader").status_code == 200
            assert client.get("/api/binance/demo").status_code == 200

            # Sensitive backup download and all mutating verbs must be blocked with 403
            assert client.get("/api/trader/backup").status_code == 403
            assert client.post("/api/trader/kill-switch", json={"active": True}).status_code == 403
            assert client.put("/api/settings", json={"min_rr": 2.0}).status_code == 403
            assert client.put("/api/binance/demo", json={"enabled": True}).status_code == 403
            assert client.delete("/api/logs").status_code == 403

            # Same-origin WS over Cloudflare host succeeds
            with client.websocket_connect(
                "/api/trader/ws",
                headers={
                    "host": "demo-view.trycloudflare.com",
                    "origin": "https://demo-view.trycloudflare.com",
                },
            ) as ws:
                msg = ws.receive_json()
                assert msg["mode"] == "testnet"

            # Cross-origin WS is rejected
            with pytest.raises(WebSocketDisconnect) as denied:
                with client.websocket_connect(
                    "/api/trader/ws",
                    headers={
                        "host": "demo-view.trycloudflare.com",
                        "origin": "https://evil.example",
                    },
                ):
                    pytest.fail("Cross-origin websocket should be rejected")
            assert denied.value.code == 1008


def test_remote_app_enforces_optional_access_token_and_stays_readonly(tmp_path):
    primary = _make_primary(tmp_path)
    remote = create_remote_app(primary, access_token="secret-remote-2026")

    with TestClient(primary):
        with TestClient(remote, base_url="https://bot.trycloudflare.com") as client:
            assert client.get("/").status_code == 401
            assert client.get("/api/trader").status_code == 401
            with pytest.raises(WebSocketDisconnect) as denied:
                with client.websocket_connect("/api/trader/ws", headers={"origin": "https://bot.trycloudflare.com"}):
                    pytest.fail("Unauthenticated websocket should be rejected")
            assert denied.value.code == 1008

            # Wrong token fails
            bad = client.post("/remote-auth", data={"token": "wrong"}, follow_redirects=False)
            assert bad.status_code == 401

            # Valid token sets HttpOnly cookie and grants read-only access
            ok = client.post("/remote-auth", data={"token": "secret-remote-2026"}, follow_redirects=False)
            assert ok.status_code == 303
            assert "lca_remote_auth=" in ok.headers.get("set-cookie", "")
            assert client.get("/api/trader").status_code == 200
            # Even after auth, mutations stay blocked
            assert client.put("/api/settings", json={"min_rr": 2.5}).status_code == 403

        # Bearer token also works for read-only API clients
        with TestClient(remote, base_url="https://bot.trycloudflare.com") as bearer_client:
            assert bearer_client.get(
                "/api/system",
                headers={"Authorization": "Bearer secret-remote-2026"},
            ).status_code == 200


def test_remote_viewer_manager_starts_live_secondary_port(tmp_path):
    primary = _make_primary(tmp_path)
    mgr = RemoteViewerManager(
        primary,
        enabled=True,
        remote_port=18080,
        primary_port=18000,
        cloudflared_path=str(tmp_path / "nonexistent-cloudflared"),
        base_dir=tmp_path,
    )
    primary.state.remote_manager = mgr

    with TestClient(primary):
        info = mgr.start()
        try:
            assert info["enabled"] is True
            assert info["local_url"] is not None
            # Real HTTP call against the live secondary read-only port
            with httpx.Client(trust_env=False, timeout=5) as http:
                res = http.get(f"{info['local_url']}/api/system")
                assert res.status_code == 200
                body = res.json()
                assert body["remote_readonly"] is True
                assert body["remote"]["local_url"] == info["local_url"]

                blocked = http.put(f"{info['local_url']}/api/settings", json={"min_rr": 2.0})
                assert blocked.status_code == 403
        finally:
            mgr.stop()
