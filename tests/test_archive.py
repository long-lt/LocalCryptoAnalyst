import asyncio

from lca.archive import CandleArchive
from lca.store import Store


def test_repair_only_missing_closed_candles(tmp_path):
    archive = CandleArchive(Store(tmp_path / "data.db"))
    step = 900_000

    def row(i):
        return [i*step, 10, 11, 9, 10, 2, (i+1)*step-1, 0, 0, 1]

    archive.save("BTCUSDT", "15m", [row(2)], 5*step)
    archive.save("BTCUSDT", "15m", [row(4), row(5)], 5*step)
    calls = []

    class Client:
        async def clock(self):
            return 5*step

        async def candles(self, symbol, interval, startTime, endTime, limit):
            calls.append((startTime, limit))
            return [row(startTime//step+i) for i in range(limit)]

    for _ in range(2):
        result = asyncio.run(archive.repair(Client(), "btc", "15m", 0, 4*step))
        assert result["missing"] == 0
    assert calls == [(0, 2), (3*step, 1)]
    assert archive.read("BTCUSDT", "15m", 0, 5*step) == [row(i) for i in range(5)]


def test_historical_futures_sync_then_replay(tmp_path):
    import sqlite3
    from lca.futures_archive import FuturesArchive, HistoricalFutures, STEP
    from lca.indicators import Candle

    store = Store(tmp_path / "history.db")
    archive = FuturesArchive(store)
    end = 4*STEP-1

    class Client:
        async def clock(self):
            return end+1

        async def get(self, route, **params):
            if route.endswith("fundingRate"):
                return [{"fundingTime": STEP, "fundingRate": 0.001, "markPrice": 100}]
            if route.endswith("openInterestHist"):
                return [{"timestamp": i*STEP, "sumOpenInterest": 10*i, "sumOpenInterestValue": 999}
                        for i in (1, 2, 3)]
            return [[i*STEP, 0, 0, 0, 101, 0, (i+1)*STEP-1] for i in range(4)]

    for _ in range(2):
        for source in ("oi", "mark", "funding"):
            asyncio.run(archive.sync(Client(), "btc", source, 0, end))
    points = {"oi": {}, "mark": {}, "funding": {}}
    with sqlite3.connect(store.path) as db:
        for source, at, value in db.execute("SELECT source, at, value FROM futures_history_v2 WHERE network='mainnet'"):
            points[source][at] = value
    context = HistoricalFutures(points)
    candles = [Candle(i*STEP, (i+1)*STEP-1, 100, 100, 100, 100, 1, 1) for i in range(3)]
    first = context.snapshot(STEP-1, candles[:1])
    assert first["data_quality"] == {"funding": "missing", "oi": "missing", "mark": "fresh"}
    snap = context.snapshot(3*STEP-1, candles)
    assert snap["oi_context"]["oi_change"] == 1
    assert snap["open_interest"]["quantity"] == 20
    assert snap["funding"]["rate"] == 0.001
    assert round(snap["mark_basis_bps"]) == 100
    assert set(context.snapshot(100*STEP, candles)["data_quality"].values()) == {"stale"}


def test_replay_reads_sqlite_with_causal_futures(tmp_path):
    from lca.binance import INTERVALS
    from lca.futures_archive import FuturesArchive
    from research.tsfm_bench.decision_replay import _HistoricalSeries

    store = Store(tmp_path / "data.db")
    archive = CandleArchive(store)
    as_of = 350 * INTERVALS["1d"]
    for tf, step in INTERVALS.items():
        rows = [[t, 100, 105, 95, 100, 20, t+step-1, 0, 0, 10]
                for t in range(as_of-350*step, as_of, step)]
        archive.save("BTCUSDT", tf, rows, as_of)
    FuturesArchive(store).save("BTCUSDT", [
        ("funding", as_of-100, 0.001), ("funding", as_of, 0.02),
        ("mark", as_of-1, 101), ("oi", as_of, 250)])
    series = _HistoricalSeries(tmp_path, "BTCUSDT", store.path)
    snap = series.snapshot_at(as_of)
    assert snap["futures"]["funding"]["rate"] == 0.001
    assert snap["futures"]["data_quality"] == {"mark": "fresh", "oi": "missing", "funding": "fresh"}
    assert series.coverage == {"snapshots": 1, "funding": 1, "mark": 1, "oi": 0}


def test_testnet_oi_archive_uses_public_mainnet_only(tmp_path):
    import httpx
    from lca.binance import Binance, MAINNET_URL, OI_HISTORY_ROUTE, TESTNET_URL
    from lca.futures_archive import FuturesArchive, STEP

    requests = []

    def respond(request):
        requests.append(request)
        if request.url.path == OI_HISTORY_ROUTE:
            return httpx.Response(200, json=[{"symbol": "BNBUSDT", "timestamp": STEP,
                                              "sumOpenInterest": "123"}])
        if request.url.path.endswith("/balance"):
            return httpx.Response(200, json=[])
        return httpx.Response(200, json={"serverTime": 2 * STEP})

    store = Store(tmp_path / "archive.db")
    archive = FuturesArchive(store, network="testnet")

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            client = Binance(http, base_url=TESTNET_URL, min_interval=0, api_key="demo", api_secret="test")
            await archive.sync(client, "BNBUSDT", "oi", STEP, 2 * STEP)
            await client.get("/fapi/v1/openInterest", symbol="BNBUSDT")
            await client.signed("GET", "/fapi/v2/balance")

    asyncio.run(exercise())
    history, = [r for r in requests if r.url.path == OI_HISTORY_ROUTE]
    assert str(history.url).startswith(MAINNET_URL + OI_HISTORY_ROUTE + "?")
    assert "x-mbx-apikey" not in history.headers and "signature" not in history.url.params
    current, = [r for r in requests if r.url.path == "/fapi/v1/openInterest"]
    assert str(current.url).startswith(MAINNET_URL + "/")
    assert "x-mbx-apikey" not in current.headers and "signature" not in current.url.params
    assert all(str(r.url).startswith(TESTNET_URL + "/") for r in requests if r not in (history, current))
    with store.connection() as db:
        assert db.execute("SELECT network, symbol, source, value FROM futures_history_v2").fetchone()[:] == (
            "mainnet", "BNBUSDT", "oi", 123)
