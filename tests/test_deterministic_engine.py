import asyncio
from copy import deepcopy
from types import SimpleNamespace

from fastapi.testclient import TestClient
import httpx

from lca.api import create_app
from lca.config import Settings
from lca.decision import decide_deterministic, evaluate_futures_filters, select_deterministic_plan
from lca.notifications import Telegram
from lca.pipeline import Pipeline
from lca.store import Store


def _candles(count=140, *, start=100.0, step=0.4, swing=0.2, interval_ms=3_600_000):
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


def _trending_snapshot(*, trend_4h="BULLISH", rsi15=52.0, funding=0.0001, oi_change=0.015, mark_mult=1.0004):
    c1h = _candles(140, start=100.0, step=0.35, swing=0.3, interval_ms=3_600_000)
    c15 = _candles(140, start=140.0, step=0.1, swing=0.2, interval_ms=900_000)
    close = c15[-1]["close"]
    as_of = 140 * 900_000
    f15 = {
        "last_closed_at": as_of,
        "indicators": {
            "close": close, "ema20": close - 0.5, "ema50": close - 1.2, "ema200": close - 3.0,
            "trend": "BULLISH", "rsi14": rsi15, "macd_histogram": 0.15, "atr14": 0.4,
            "volume_ratio": 1.35, "support": close - 1.6, "resistance": close + 1.8,
        },
        "structure": {"bias": "UPTREND", "swing_highs": [{"price": close + 2.5, "time": as_of - 900_000}], "swing_lows": [{"price": close - 2.0, "time": as_of - 1_800_000}], "events": []},
        "candles": c15,
    }
    f1h = {
        "last_closed_at": as_of,
        "indicators": {
            "close": close, "ema20": close - 1.0, "ema50": close - 2.5, "ema200": close - 6.0,
            "trend": "BULLISH", "rsi14": 57.0, "macd_histogram": 0.2, "atr14": 0.9,
            "volume_ratio": 1.2, "support": close - 3.0, "resistance": close + 5.0,
        },
        "structure": {"bias": "UPTREND", "swing_highs": [{"price": close + 5.0, "time": as_of - 3_600_000}], "swing_lows": [{"price": close - 3.0, "time": as_of - 7_200_000}], "events": []},
        "candles": c1h,
    }
    f4h = deepcopy(f1h)
    f4h["indicators"]["trend"] = trend_4h
    f4h["indicators"]["resistance"] = close + 9.0
    f1d = deepcopy(f1h)
    f1d["indicators"]["resistance"] = close + 15.0
    return {
        "symbol": "BTCUSDT",
        "as_of": as_of,
        "timeframes": {"1d": f1d, "4h": f4h, "1h": f1h, "15m": f15},
        "futures": {
            "funding": {"rate": funding, "mark_price": close * mark_mult},
            "oi_context": {"oi_change": oi_change},
            "taker": {"buy_share": 0.58},
            "order_book": {"imbalance": 0.14},
            "issues": {},
        },
    }


def test_deterministic_strict_and_futures_filters():
    snap = _trending_snapshot(trend_4h="BULLISH")
    trending_reg = {"regime": "TRENDING_UP", "tradable": True, "risk_multiplier": 1.0, "reasons": ["ok"]}
    range_reg = {"regime": "RANGE", "tradable": True, "risk_multiplier": 0.85, "reasons": ["range"]}
    proposals = {
        "long-breakout": {"direction": "LONG", "trigger_kind": "breakout", "entry": 155.0, "stop": 153.0, "target": 160.0, "risk_reward": 2.5},
        "long-pullback": {"direction": "LONG", "trigger_kind": "pullback", "entry": 154.0, "stop": 152.0, "target": 159.0, "risk_reward": 2.5},
    }

    dec_range = decide_deterministic(proposals, range_reg, snap, strict_mode=True)
    assert dec_range["direction"] == "NO TRADE"
    assert any("RANGE" in r for r in dec_range["unresolved_issues"])

    pid, plan, notes, blocks = select_deterministic_plan(proposals, trending_reg, snap, strict_mode=True)
    assert pid == "long-pullback" and not blocks
    assert any("breakout" in n for n in notes)

    bad_4h_snap = _trending_snapshot(trend_4h="BEARISH")
    dec_4h = decide_deterministic({"long-pullback": proposals["long-pullback"]}, trending_reg, bad_4h_snap, strict_mode=True)
    assert dec_4h["direction"] == "NO TRADE"

    neg_oi_snap = _trending_snapshot(oi_change=-0.01, mark_mult=0.999)
    ok_fut, fut_blocks, _ = evaluate_futures_filters(proposals["long-pullback"], neg_oi_snap, strict_oi_mark=True)
    assert ok_fut is False and len(fut_blocks) == 2

    dec_fut = decide_deterministic(
        proposals, trending_reg, neg_oi_snap, strict_mode=True, futures_oi_mark_filter=True
    )
    assert dec_fut["direction"] == "NO TRADE"


def test_pipeline_deterministic_traces_and_style_filter(tmp_path):
    snap = _trending_snapshot()

    async def snapshot(*args, **kwargs):
        return snap

    async def clock():
        return snap["as_of"] + 5_000

    store = Store(tmp_path / "det.sqlite3")
    pipeline = Pipeline(SimpleNamespace(snapshot=snapshot, client=SimpleNamespace(clock=clock)), store)
    settings = Settings(db=tmp_path / "det.sqlite3")

    progress = []
    res = asyncio.run(pipeline.analyze("BTCUSDT", settings, on_step=progress.append))
    for method in ("trend", "momentum", "structure", "regime", "futures", "plans", "decision"):
        states = [step["status"] for trace in progress for step in trace if step["id"] == "method:" + method]
        assert states[0] == "running" and states[-1] == "done"
    assert res["decision_mode"] == "deterministic"
    assert res["decision"]["direction"] == "LONG"
    assert res["decision"]["plan_id"] == "long-pullback"
    assert res["summary"]

    retest_only = asyncio.run(pipeline.analyze("BTCUSDT", settings.model_copy(update={"trading_style": "retest"})))
    assert all(plan["trigger_kind"] == "retest" for plan in retest_only["plans"].values())
    assert retest_only["decision"]["direction"] == "NO TRADE"


def test_telegram_formats_deterministic_signal(tmp_path):
    store = Store(tmp_path / "tg.sqlite3")
    tg = Telegram(None, store)
    msg = tg.format_analysis({
        "symbol": "BTCUSDT",
        "decision_mode": "deterministic",
        "regime": {"regime": "TRENDING_UP"},
        "snapshot": {"timeframes": {"15m": {"indicators": {"close": 65000.0}}}},
        "attempts": [],
        "decision": {
            "direction": "LONG",
            "entry": 65000.0,
            "stop": 64400.0,
            "target": 66500.0,
            "risk_reward": 2.5,
            "confidence": "MEDIUM",
            "stop_logic": "1.5×ATR14(1H)",
            "target_logic": "4h.resistance",
            "entry_condition": "Next 15m close >= 64790",
            "invalidation": "Live <= 64400",
            "expires_at": 1_800_000_000_000,
            "risk": {"fraction_of_entry": 0.0092},
            "decision_source": "deterministic",
        },
    })
    assert "BTCUSDT | LONG" in msg
    assert "PENDING" in msg
    assert "TRENDING UP" in msg
    assert "✅ PASSED" in msg
    assert "2.50R" in msg


def test_api_deterministic_settings_regime_and_analysis(tmp_path):
    now_ms = 400 * 86_400_000 + 10_000
    klines_by_tf = {}
    for tf, step_ms in (("15m", 900_000), ("1h", 3_600_000), ("4h", 14_400_000), ("1d", 86_400_000)):
        last_open = (now_ms // step_ms) * step_ms - step_ms
        start_open = last_open - 349 * step_ms
        rows = []
        for i in range(350):
            op = start_open + i * step_ms
            o = 100.0 + i * 0.2
            c = o + 0.2
            h = c + 1.0
            l = o - 1.0
            rows.append([op, str(o), str(h), str(l), str(c), "1000", op + step_ms - 1, "0", 1, "550", "0", "0"])
        klines_by_tf[tf] = rows

    def upstream(request):
        path = request.url.path
        if path == "/fapi/v1/time":
            return httpx.Response(200, json={"serverTime": now_ms})
        if path == "/fapi/v1/exchangeInfo":
            return httpx.Response(200, json={"symbols": [{"symbol": "BTCUSDT", "status": "TRADING", "contractType": "PERPETUAL", "quoteAsset": "USDT"}]})
        if path == "/fapi/v1/klines":
            tf = request.url.params["interval"]
            return httpx.Response(200, json=klines_by_tf[tf])
        if path == "/fapi/v1/premiumIndex":
            return httpx.Response(200, json={"lastFundingRate": "0.0001", "markPrice": "148.0", "time": now_ms - 1000, "nextFundingTime": now_ms + 3600_000})
        if path == "/fapi/v1/fundingRate":
            return httpx.Response(200, json=[{"fundingRate": "0.0001", "fundingTime": now_ms - 3600_000}])
        if path == "/fapi/v1/openInterest":
            return httpx.Response(200, json={"openInterest": "1000", "time": now_ms - 1000})
        if path == "/futures/data/openInterestHist":
            return httpx.Response(200, json=[
                {"sumOpenInterest": "990", "timestamp": now_ms - 900_000},
                {"sumOpenInterest": "1005", "timestamp": now_ms},
            ])
        if path == "/fapi/v1/depth":
            return httpx.Response(200, json={"T": now_ms - 1000, "bids": [["147.9", "10"]], "asks": [["148.1", "9"]]})
        raise AssertionError(f"Unexpected upstream path: {path}")

    settings = Settings(db=tmp_path / "det_api.db")
    with TestClient(create_app(settings, transport=httpx.MockTransport(upstream), binance_interval=0)) as client:
        saved = client.put("/api/settings", json={
            "watchlist_symbols": "BTCUSDT,SOLUSDT",
            "deterministic_strict": True,
            "futures_oi_mark_filter": True,
            "paper_slippage_bps": 3.0,
        })
        assert saved.status_code == 200
        assert saved.json()["futures_oi_mark_filter"] is True
        assert saved.json()["watchlist"] == ["BTCUSDT", "SOLUSDT"]
        assert client.app.state.live.symbols == ("BTCUSDT", "SOLUSDT")

        conn = client.get("/api/system/connectivity").json()
        assert conn["execution_mode"] == "testnet"
        assert conn["binance"]["status"] == "ok"

        reg = client.get("/api/market/regime/BTCUSDT")
        assert reg.status_code == 200
        assert reg.json()["regime"]["regime"]

        run = client.post("/api/analysis", json={"symbol": "BTCUSDT"})
        assert run.status_code == 200
        body = run.json()
        assert body["decision_mode"] == "deterministic"
        assert body["model"] == "Deterministic Core"
        assert body["attempts"] == []
