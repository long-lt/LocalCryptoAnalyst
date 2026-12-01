import httpx
import pytest
from fastapi.testclient import TestClient

from lca.api import create_app
from lca.binance import INTERVALS
from lca.config import Settings
from test_market import row


def test_perpetual_scan_filters_universe_and_requires_all_frames(tmp_path):
    volumes = {"SOLUSDT": 80, "XRPUSDT": 100, "BTCUSDC": 200, "ETHUSDT": 150, "DOGEUSDT": 20}
    queried = set()

    def upstream(request):
        path = request.url.path
        if path.endswith("exchangeInfo"):
            body = {"symbols": [
                {"symbol": s, "quoteAsset": "USDC" if s.endswith("USDC") else "USDT",
                 "contractType": "PERPETUAL", "status": "BREAK" if s == "ETHUSDT" else "TRADING"}
                for s in volumes]}
        elif path.endswith("ticker/24hr"):
            body = [{"symbol": s, "quoteVolume": v} for s, v in volumes.items()]
        elif path.endswith("/time"):
            body = {"serverTime": 1800000000000}
        else:
            assert path.endswith("/klines")
            symbol, tf = (request.url.params[k] for k in ("symbol", "interval"))
            queried.add(symbol)
            step = INTERVALS[tf]
            last = int(request.url.params["endTime"]) // step
            first = last - 219
            body = [row(i, step, 100 + (i - first) / 10) for i in range(first, last + 1)]
            if symbol == "XRPUSDT" and tf == "1h":
                body.pop()
        return httpx.Response(200, json=body)

    config = Settings(db=tmp_path / "scanner.db", scan_min_quote_volume=10)
    with TestClient(create_app(config, transport=httpx.MockTransport(upstream), binance_interval=0)) as client:
        result = client.post("/api/scanner", json={"scope": "perpetual", "contract_limit": 2}).raise_for_status().json()
        assert result["eligible"] == 3 and queried == {"XRPUSDT", "SOLUSDT"}
        assert [x["symbol"] for x in result["ranking"]] == ["SOLUSDT"]
        item = result["ranking"][0]
        assert item["bias"] == "LONG BIAS" and 25 <= item["score"] <= 100
        assert result["excluded"][0]["symbol"] == "XRPUSDT"
        history = client.get("/api/history/" + result["id"]).raise_for_status().json()
        assert history["payload"]["ranking"][0]["breakdown"] == item["breakdown"]
        assert sum(x["weighted_points"] for x in item["breakdown"].values()) == pytest.approx(item["signed_score"])
        for tf, frame in item["breakdown"].items():
            assert sum(frame["components"].values()) == item["timeframe_scores"][tf]
            assert frame["indicators"]["close"] > 0
        assert client.post("/api/jobs/scanner", json={"scope": "perpetual", "notify": True}).status_code == 422


def test_calibration_uses_only_sufficient_bins_for_validation(tmp_path):
    samples = [{"score": 100, "outcome": 1}, {"score": 99, "outcome": 0}, {"score": 0, "outcome": 1}]
    with TestClient(create_app(Settings(db=tmp_path / "cal.db"), transport=httpx.MockTransport(lambda _: httpx.Response(503)))) as client:
        data = client.post("/api/calibration/fit", json={"samples": samples, "validation_samples": samples,
                           "bin_width": 33, "min_samples": 2}).raise_for_status().json()
        assert data["bins"][-1] == {"lower": 99, "upper": 100, "upper_inclusive": True, "count": 2,
                                    "win_rate": 0.5, "calibrated": True}
        assert data["metrics"] == {"n": 2, "total_validation": 3, "brier_score": 0.25}
        assert client.post("/api/calibration/fit", json={"samples": samples}).status_code == 422


@pytest.mark.parametrize("sample", [{"score": -1, "outcome": 0}, {"score": 101, "outcome": 1},
                                     {"score": 50, "outcome": 0.5}])
def test_invalid_calibration_observation(tmp_path, sample):
    with TestClient(create_app(Settings(db=tmp_path / "cal.db"), transport=httpx.MockTransport(lambda _: httpx.Response(503)))) as client:
        response = client.post("/api/calibration/fit", json={"samples": [sample], "min_samples": 1})
        assert response.status_code == 422
