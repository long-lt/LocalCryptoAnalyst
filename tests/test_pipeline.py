import asyncio
from copy import deepcopy
from types import SimpleNamespace

import pytest

from lca.binance import DataError
from lca.config import Settings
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


def sample():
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
        "structure": {"bias": "UPTREND", "swing_highs": [{"price": close + 2.5, "time": as_of - 900_000}],
                      "swing_lows": [{"price": close - 2.0, "time": as_of - 1_800_000}], "events": []},
        "candles": c15,
    }
    f1h = {
        "last_closed_at": as_of,
        "indicators": {
            "close": close, "ema20": close - 1.0, "ema50": close - 2.5, "ema200": close - 6.0,
            "trend": "BULLISH", "rsi14": 57.0, "macd_histogram": 0.2, "atr14": 0.9,
            "volume_ratio": 1.2, "support": close - 3.0, "resistance": close + 5.0,
        },
        "structure": {"bias": "UPTREND", "swing_highs": [{"price": close + 5.0, "time": as_of - 3_600_000}],
                      "swing_lows": [{"price": close - 3.0, "time": as_of - 7_200_000}], "events": []},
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


@pytest.mark.parametrize(("stale", "failed", "style", "direction"), [
    (False, False, "intraday", "LONG"),
    (True, False, "intraday", "NO TRADE"),
    (False, False, "retest", "NO TRADE"),
    (False, True, "intraday", "NO TRADE"),
])
def test_pipeline_records_trace_and_fails_safe(tmp_path, stale, failed, style, direction):
    mkt = sample()

    async def snapshot(*args, **kwargs):
        if failed:
            raise DataError("Dữ liệu 4h đã cũ")
        return mkt

    async def clock():
        return mkt["as_of"] + (2_000_000 if stale else 40)

    store = Store(tmp_path / "test.sqlite3")
    pipeline = Pipeline(SimpleNamespace(snapshot=snapshot, client=SimpleNamespace(clock=clock)), store)
    result = asyncio.run(pipeline.analyze("btcusdt", Settings(trading_style=style)))
    assert result["decision"]["direction"] == direction
    assert result["decision_mode"] == "deterministic"
    assert store.get(result["id"])["payload"]["decision"] == result["decision"]
    if direction == "LONG":
        assert result["decision"]["plan_id"] == "long-pullback"
        assert result["decision"]["risk_reward"] >= 1.5
