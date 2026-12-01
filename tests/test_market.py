import pytest

from lca.binance import DataError, INTERVALS
from lca.indicators import Candle, indicators, normalize
from lca.structure import structure

STEP = INTERVALS["15m"]


def row(i, step=STEP, price=100):
    start = i * step
    return [start, str(price), str(price + 2), str(price - 2), str(price + 1),
            "20", start + step - 1, "2000", 1, "12", "1200", "0"]


def test_series_excludes_forming_and_validates():
    raw = [row(i) for i in range(201)]
    candles, forming = normalize(raw, "15m", 200 * STEP + 20, 200)
    assert len(candles) == 200 and forming.start == 200 * STEP
    f = indicators(candles)
    assert f["rsi14"] == 50
    assert f["ema20"] == f["ema50"] == f["ema200"] == 101
    assert f["atr14"] == 4 and f["macd"] == 0 and f["volume_ratio"] == 1
    with pytest.raises(DataError, match="trùng"):
        normalize(raw + [row(0)], "15m", 200 * STEP + 20)
    with pytest.raises(DataError, match="hổng"):
        normalize(raw[:5] + raw[6:], "15m", 200 * STEP + 20)
    with pytest.raises(DataError, match="đã cũ"):
        normalize(raw[:198], "15m", 200 * STEP + 20)
    with pytest.raises(DataError, match="không hợp lệ"):
        normalize(raw + [row(201)], "15m", 200 * STEP + 20)
    raw[199][2] = "nan"
    with pytest.raises(DataError, match="không hợp lệ"):
        normalize(raw, "15m", 200 * STEP + 20)


def test_pivot_confirmed_causally_then_sweep_and_break():
    highs = [105, 107, 115, 110, 108, 116, 117]
    closes = [102, 103, 104, 105, 106, 114, 116]
    candles = [Candle(i * STEP, (i + 1) * STEP - 1, c, h, c - 3, c, 20, 12)
               for i, (h, c) in enumerate(zip(highs, closes))]
    assert not structure(candles[:4])["swing_highs"]
    assert structure(candles[:4])["provisional"][0]["price"] == 115
    assert structure(candles[:5])["swing_highs"][0]["confirmed_at"] == 5 * STEP
    assert [(event["kind"], event["time"]) for event in structure(candles)["events"]] == [
        ("SWEEP", 6 * STEP), ("BOS", 7 * STEP),
    ]


def test_repeat_sweep_remains_distinct_from_later_break():
    highs = [105, 107, 115, 110, 108, 116, 117, 118]
    closes = [102, 103, 104, 105, 106, 114, 113, 116]
    candles = [Candle(i * STEP, (i + 1) * STEP - 1, c, h, c - 3, c, 20, 12)
               for i, (h, c) in enumerate(zip(highs, closes))]
    events = structure(candles)["events"]
    assert [(e["kind"], e.get("sweep_number")) for e in events] == [("SWEEP", 1), ("SWEEP", 2), ("BOS", None)]
