from dataclasses import dataclass

from lca.agents import build_evidence_packet, valid_evidence_ids
from lca.decision import signal_quality
from lca.technicals import (
    analyze_frame_technicals,
    candlestick_patterns,
    confluence_for_plan,
    fibonacci_levels,
    format_technicals_summary,
    volume_delta_analysis,
)


@dataclass
class _Candle:
    start: int
    end: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    taker_buy: float


def test_fibonacci_levels_up_down_golden_pocket_and_invalid():
    up_struct = {
        "swing_lows": [{"price": 100.0, "time": 1000}],
        "swing_highs": [{"price": 200.0, "time": 2000}],
    }
    fibo_up = fibonacci_levels(up_struct, close=142.0)
    assert fibo_up is not None
    assert fibo_up["impulse"] == "UP"
    assert fibo_up["levels"]["0.5"] == 150.0
    assert fibo_up["levels"]["0.618"] == 138.2
    assert fibo_up["nearest_level"] == "0.618"
    assert fibo_up["in_golden_pocket"] is True

    down_struct = {
        "swing_highs": [{"price": 200.0, "time": 1000}],
        "swing_lows": [{"price": 100.0, "time": 2000}],
    }
    fibo_down = fibonacci_levels(down_struct, close=161.5)
    assert fibo_down is not None
    assert fibo_down["impulse"] == "DOWN"
    assert fibo_down["levels"]["0.618"] == 161.8
    assert fibo_down["in_golden_pocket"] is True

    assert fibonacci_levels({"swing_highs": [{"price": 100.0}], "swing_lows": [{"price": 150.0}]}, 120.0) is None
    assert fibonacci_levels(up_struct, close=0.0) is None
    # Same-timestamp outside bar cannot disambiguate impulse direction
    same_ts = {
        "swing_highs": [{"price": 200.0, "time": 1000}],
        "swing_lows": [{"price": 100.0, "time": 1000}],
    }
    assert fibonacci_levels(same_ts, close=150.0) is None


def test_candlestick_patterns_detection_and_atr_filter():
    # Bullish engulfing
    c1 = _Candle(0, 1, 105.0, 106.0, 99.0, 100.0, 50.0, 20.0)
    c2 = _Candle(2, 3, 99.0, 108.0, 98.5, 107.0, 80.0, 60.0)
    res_engulf = candlestick_patterns([c1, c2], atr14=4.0)
    assert "BULLISH_ENGULFING" in res_engulf["patterns"]
    assert res_engulf["bias"] == "BULLISH"

    # Filtered out if ATR is huge so body < 0.25 * atr14
    res_filtered = candlestick_patterns([c1, c2], atr14=100.0)
    assert "BULLISH_ENGULFING" not in res_filtered["patterns"]

    # Bearish pinbar (long upper wick)
    p1 = _Candle(0, 1, 100.0, 102.0, 99.0, 101.0, 20.0, 10.0)
    p2 = _Candle(2, 3, 101.0, 120.0, 99.5, 100.0, 40.0, 10.0)
    res_pin = candlestick_patterns([p1, p2], atr14=5.0)
    assert "BEARISH_PINBAR" in res_pin["patterns"]
    assert res_pin["bias"] == "BEARISH"

    # Inside bar
    i1 = _Candle(0, 1, 100.0, 120.0, 90.0, 110.0, 50.0, 25.0)
    i2 = _Candle(2, 3, 102.0, 115.0, 95.0, 105.0, 30.0, 15.0)
    res_in = candlestick_patterns([i1, i2])
    assert "INSIDE_BAR" in res_in["patterns"]
    assert res_in["bias"] == "NEUTRAL"


def test_volume_delta_analysis_cvd_and_divergences():
    # Bullish CVD
    bull_candles = [_Candle(i, i + 1, 100, 102, 99, 101, 100.0, 75.0) for i in range(10)]
    vd_bull = volume_delta_analysis(bull_candles, window=20)
    assert vd_bull is not None
    assert vd_bull["bias"] == "BULLISH"
    assert vd_bull["cvd_ratio_pct"] == 50.0
    assert vd_bull["buy_share_last_pct"] == 75.0

    # Bearish divergence: price climbs in second half while taker flow turns net negative
    div_candles = [
        _Candle(0, 1, 100, 101, 99, 100.0, 100.0, 70.0),
        _Candle(1, 2, 100, 101, 99, 100.0, 100.0, 70.0),
        _Candle(2, 3, 100, 101, 99, 100.0, 100.0, 70.0),
        _Candle(3, 4, 100, 101, 99, 100.0, 100.0, 70.0),
        _Candle(4, 5, 100, 101, 99, 100.0, 100.0, 70.0),
        _Candle(5, 6, 100, 103, 100, 101.0, 100.0, 25.0),
        _Candle(6, 7, 101, 103, 100, 102.0, 100.0, 25.0),
        _Candle(7, 8, 102, 104, 101, 103.0, 100.0, 25.0),
        _Candle(8, 9, 103, 105, 102, 104.0, 100.0, 25.0),
        _Candle(9, 10, 104, 106, 103, 105.0, 100.0, 25.0),
    ]
    vd_div = volume_delta_analysis(div_candles, window=20)
    assert vd_div is not None
    assert vd_div["divergence"] == "BEARISH_DIV"

    # Cumulative CVD bearish divergence even when first half was also net negative (-500 -> -750)
    neg_div_candles = [
        *[_Candle(i, i + 1, 100, 101, 99, 100.0, 100.0, 0.0) for i in range(5)],
        *[_Candle(i + 5, i + 6, 101 + i, 106, 100, 101.0 + i, 100.0, 25.0) for i in range(5)],
    ]
    vd_neg_div = volume_delta_analysis(neg_div_candles, window=20)
    assert vd_neg_div is not None
    assert vd_neg_div["divergence"] == "BEARISH_DIV"

    # Zero-volume edge case returns None
    zero_vol = [_Candle(i, i + 1, 100, 101, 99, 100, 0.0, 0.0) for i in range(6)]
    assert volume_delta_analysis(zero_vol) is None


def test_confluence_signal_quality_and_agent_evidence_packet():
    struct_1h = {
        "bias": "UPTREND",
        "swing_lows": [{"price": 100.0, "time": 1000}],
        "swing_highs": [{"price": 200.0, "time": 2000}],
        "events": [],
    }
    candles_15m = [_Candle(i, i + 1, 138, 140, 137, 139, 100.0, 75.0) for i in range(8)]
    candles_15m.extend([
        _Candle(8, 9, 140.0, 141.0, 137.0, 138.0, 100.0, 70.0),
        _Candle(9, 10, 137.8, 143.0, 137.5, 142.0, 120.0, 95.0),
    ])
    tech_1h = analyze_frame_technicals(candles_15m, struct_1h, {"close": 139.0, "atr14": 3.0})
    tech_15m = analyze_frame_technicals(candles_15m, struct_1h, {"close": 139.0, "atr14": 3.0})
    assert "Golden Pocket" in format_technicals_summary({"1h": {"technicals": tech_1h}, "15m": {"technicals": tech_15m}})

    snapshot = {
        "as_of": 10_000,
        "timeframes": {
            "4h": {"indicators": {"trend": "BULLISH", "close": 139.0}, "structure": {"bias": "UPTREND", "events": []}},
            "1h": {"indicators": {"trend": "BULLISH", "close": 139.0}, "structure": struct_1h, "technicals": tech_1h},
            "1d": {"indicators": {"trend": "BULLISH", "close": 139.0}, "structure": {"bias": "UPTREND", "events": []}},
            "15m": {"indicators": {"trend": "BULLISH", "close": 139.0}, "structure": struct_1h, "technicals": tech_15m},
        },
        "futures": {"funding": {"rate": 0.0001, "unusual": False}, "oi_context": {"oi_change": 0.02}, "taker": {"buy_share": 0.6}},
    }

    conf = confluence_for_plan("LONG", 138.5, snapshot)
    assert conf["score_delta"] > 0
    assert any("Golden Pocket" in s for s in conf["supporting"])

    snapshot_low_base = {
        "as_of": 10_000,
        "timeframes": {
            "4h": {"indicators": {"trend": "MIXED", "close": 139.0}, "structure": {"bias": "RANGE", "events": []}},
            "1h": {"indicators": {"trend": "BULLISH", "close": 139.0}, "structure": struct_1h, "technicals": tech_1h},
            "1d": {"indicators": {"trend": "MIXED", "close": 139.0}, "structure": {"bias": "RANGE", "events": []}},
            "15m": {"indicators": {"trend": "MIXED", "close": 139.0}, "structure": struct_1h, "technicals": tech_15m},
        },
        "futures": {},
    }
    base_sq = signal_quality({
        "decision": {"direction": "LONG", "entry": 138.5, "risk_reward": 2.5},
        "snapshot": {
            **snapshot_low_base,
            "timeframes": {
                k: {kk: vv for kk, vv in frame.items() if kk != "technicals"}
                for k, frame in snapshot_low_base["timeframes"].items()
            },
        },
        "regime": {"regime": "TRENDING_UP"},
        "decision_mode": "deterministic",
    })
    assert base_sq["score"] < 75
    sq = signal_quality({
        "decision": {"direction": "LONG", "entry": 138.5, "risk_reward": 2.5},
        "snapshot": snapshot_low_base,
        "regime": {"regime": "TRENDING_UP"},
        "decision_mode": "deterministic",
    })
    assert sq["confluence"]["score_delta"] == conf["score_delta"]
    assert sq["score"] == base_sq["score"] + conf["score_delta"]

    # High base score + positive confluence clamps cleanly at 100
    sq_clamped = signal_quality({
        "decision": {"direction": "LONG", "entry": 138.5, "risk_reward": 3.5},
        "snapshot": snapshot,
        "regime": {"regime": "TRENDING_UP"},
        "decision_mode": "deterministic",
    })
    assert sq_clamped["score"] == 100

    ev_ids = valid_evidence_ids(snapshot, {})
    assert "1h.technicals" in ev_ids
    assert "15m.technicals" in ev_ids
    packet = build_evidence_packet("BTCUSDT", snapshot, {"regime": "TRENDING_UP"}, {})
    assert packet["timeframes"]["1h"]["technicals"] == tech_1h
