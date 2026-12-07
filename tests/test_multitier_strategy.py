"""Tests for Multi-Tier Capital Strategy (Phase 1: Sleeve Profiles, Phase 2: VPVR/FVG/RSI Div, Phase 3: Rotation & Profit Sweep)."""
from lca.decision import eligible_deterministic_plans, plans, signal_quality
from lca.indicators import Candle
from lca.market import compute_market_rotation
from lca.regime import filter_plans_by_regime
from lca.sleeves import compute_sleeve_metrics, default_sleeves, sleeve_profile
from lca.technicals import (
    confluence_for_plan,
    fair_value_gaps,
    format_technicals_summary,
    rsi_divergence,
    volume_profile_vpvr,
)


def _candle(i: int, o: float, h: float, l: float, c: float, v: float = 100.0, tb: float = 60.0) -> Candle:
    step = 900_000
    start = 1_700_000_000_000 + i * step
    return Candle(start=start, end=start + step - 1, open=o, high=h, low=l, close=c, volume=v, taker_buy=tb)


def test_phase1_alt_meme_ignores_fibo_and_uses_volume_spike_and_sweep():
    snapshot = {
        "timeframes": {
            "4h": {
                "indicators": {"trend": "MIXED", "close": 0.1},
                "technicals": {
                    "fibonacci": {
                        "impulse": "UP",
                        "levels": {"0.5": 0.1, "0.618": 0.095},
                        "nearest_level": "0.5",
                        "nearest_price": 0.1,
                        "in_golden_pocket": True,
                    }
                },
            },
            "1h": {
                "indicators": {"trend": "BULLISH", "close": 0.1, "volume_ratio": 2.4},
                "structure": {
                    "events": [{"kind": "SWEEP", "side": "low", "direction": "BULLISH", "price": 0.098}]
                },
                "technicals": {
                    "fibonacci": {
                        "impulse": "UP",
                        "levels": {"0.5": 0.1, "0.618": 0.095},
                        "nearest_level": "0.5",
                        "nearest_price": 0.1,
                        "in_golden_pocket": True,
                    },
                    "volume_delta": {"bias": "BULLISH", "cvd_ratio_pct": 12.0, "buy_share_last_pct": 65.0, "divergence": "NONE"},
                },
            },
            "15m": {
                "indicators": {"trend": "BULLISH", "close": 0.1, "volume_ratio": 1.1},
                "structure": {"events": []},
                "technicals": {},
            },
        }
    }

    meme_conf = confluence_for_plan("LONG", 0.1, snapshot, sleeve="alt_meme")
    top_conf = confluence_for_plan("LONG", 0.1, snapshot, sleeve="long_term")

    assert not any("Fibo" in s for s in meme_conf["supporting"])
    assert any("Volume đột biến" in s for s in meme_conf["supporting"])
    assert any("SWEEP" in s for s in meme_conf["supporting"])
    assert any("Fibo" in s for s in top_conf["supporting"])
    assert not any("Volume đột biến" in s for s in top_conf["supporting"])


def test_phase1_alt_meme_strict_filter_allows_1h_trend_without_4h_alignment():
    proposals = {
        "long-pullback": {
            "direction": "LONG",
            "trigger_kind": "pullback",
            "entry": 1.0,
            "stop": 0.95,
            "target": 1.15,
            "risk_reward": 3.0,
        }
    }
    regime_state = {"regime": "TRENDING_UP", "tradable": True}
    market = {
        "timeframes": {
            "4h": {"indicators": {"trend": "MIXED"}},
            "1h": {"indicators": {"trend": "BULLISH"}},
            "15m": {"indicators": {"close": 1.0}},
        },
        "futures": {},
    }

    el_top, _, _ = eligible_deterministic_plans(proposals, regime_state, market, strict_mode=True, sleeve="long_term")
    el_meme, _, _ = eligible_deterministic_plans(proposals, regime_state, market, strict_mode=True, sleeve="alt_meme")

    assert el_top == {}
    assert "long-pullback" in el_meme


def test_phase1_alt_meme_takes_earlier_tp1():
    snap = {
        "as_of": 1_700_000_900_000,
        "timeframes": {
            "1d": {"indicators": {"support": 80.0, "resistance": 140.0, "trend": "BULLISH"}, "structure": {"swing_highs": [], "swing_lows": []}},
            "4h": {"indicators": {"support": 90.0, "resistance": 130.0, "trend": "BULLISH"}, "structure": {"swing_highs": [], "swing_lows": []}},
            "1h": {"indicators": {"support": 95.0, "resistance": 125.0, "trend": "BULLISH", "atr14": 2.0}, "structure": {"swing_highs": [], "swing_lows": []}},
            "15m": {
                "last_closed_at": 1_700_000_900_000,
                "indicators": {"close": 100.0, "support": 96.0, "resistance": 102.5, "ema20": 99.5, "rsi14": 52.0, "atr14": 1.0, "trend": "BULLISH"},
                "structure": {"swing_highs": [], "swing_lows": []},
            },
        },
    }
    p_top = plans(snap, 2.0, "TRENDING_UP", sleeve="long_term")["long-pullback"]
    p_meme = plans(snap, 2.0, "TRENDING_UP", sleeve="alt_meme")["long-pullback"]
    assert p_meme["tp1"] < p_top["tp1"]


def test_phase2_vpvr_identifies_poc_and_value_area():
    candles = []
    # Concentrate heavy volume around price 100..102, thin volume at 90 and 115
    for i in range(40):
        if i < 5:
            candles.append(_candle(i, 90.0, 92.0, 89.0, 91.0, v=10.0))
        elif i < 35:
            candles.append(_candle(i, 100.0, 102.0, 99.5, 101.0, v=500.0))
        else:
            candles.append(_candle(i, 113.0, 115.0, 112.0, 114.0, v=10.0))

    vpvr = volume_profile_vpvr(candles, bins=20, lookback=40)
    assert vpvr is not None
    assert 99.0 <= vpvr["poc"] <= 103.0
    assert vpvr["val"] <= vpvr["poc"] <= vpvr["vah"]
    assert vpvr["position"] == "ABOVE_VAH"


def test_phase2_fair_value_gaps_detects_unfilled_and_filters_mitigated():
    candles = [
        _candle(0, 100.0, 101.0, 99.0, 100.5),
        _candle(1, 100.5, 106.0, 100.5, 105.5),
        _candle(2, 105.5, 108.0, 104.0, 107.0),  # Bullish FVG: 101.0 .. 104.0
        _candle(3, 107.0, 109.0, 105.0, 108.0),  # Does not fill 101.0
    ]
    fvg = fair_value_gaps(candles, lookback=10, atr14=1.0)
    assert len(fvg["unfilled"]) == 1
    assert fvg["unfilled"][0]["direction"] == "BULLISH"
    assert fvg["unfilled"][0]["low"] == 101.0
    assert fvg["unfilled"][0]["high"] == 104.0

    # Mitigate the gap with a drop back to 100.5
    candles.append(_candle(4, 108.0, 108.0, 100.5, 102.0))
    fvg_after = fair_value_gaps(candles, lookback=10, atr14=1.0)
    assert fvg_after["unfilled"] == []


def test_phase2_rsi_divergence_detects_bearish_divergence():
    # Build synthetic price curve with a strong rally to peak 1 (high RSI), pullback, then slightly higher peak 2 (lower RSI)
    closes = (
        [100.0 + i * 1.2 for i in range(18)]          # strong rally to 120.4 (idx 17)
        + [118.0, 115.0, 113.0, 114.0, 116.0, 118.5, 121.0, 119.5, 118.0, 117.0]
    )
    candles = [_candle(i, c - 0.3, c + 0.5, c - 0.5, c) for i, c in enumerate(closes)]
    rdiv = rsi_divergence(candles, period=14, lookback=30)
    assert rdiv["state"] == "BEARISH_DIV"


def test_phase2_confluence_uses_vpvr_fvg_and_rsi_div_by_sleeve():
    snapshot = {
        "timeframes": {
            "4h": {
                "indicators": {"trend": "BULLISH", "close": 100.5},
                "technicals": {
                    "vpvr": {"poc": 100.0, "vah": 105.0, "val": 98.0, "position": "INSIDE_VA"},
                    "fvg": {"unfilled": [{"direction": "BULLISH", "low": 99.5, "high": 101.0, "mid": 100.25}]},
                    "rsi_divergence": {"state": "BULLISH_DIV", "rsi_latest": 42.0},
                },
            },
            "1h": {"indicators": {"trend": "BULLISH", "close": 100.5}, "technicals": {}},
            "15m": {"indicators": {"trend": "BULLISH", "close": 100.5}, "technicals": {}},
        }
    }
    trend_conf = confluence_for_plan("LONG", 100.2, snapshot, sleeve="trend")
    top_conf = confluence_for_plan("LONG", 100.2, snapshot, sleeve="long_term")

    assert any("VPVR" in s for s in trend_conf["supporting"])
    assert any("FVG" in s for s in trend_conf["supporting"])
    assert any("RSI14" in s for s in trend_conf["supporting"])
    assert any("VPVR" in s for s in top_conf["supporting"])
    assert not any("FVG" in s for s in top_conf["supporting"])


def test_phase3_market_rotation_phases_and_signal_quality_adjustment():
    alt_rows = [
        {"symbol": "BTCUSDT", "last_price": 100000.0, "change_pct": 1.0, "quote_volume": 5_000_000_000.0, "funding_rate": 0.0001},
        {"symbol": "ETHUSDT", "last_price": 3500.0, "change_pct": 3.5, "quote_volume": 2_000_000_000.0, "funding_rate": 0.0001},
        {"symbol": "SOLUSDT", "last_price": 200.0, "change_pct": 4.2, "quote_volume": 1_000_000_000.0, "funding_rate": 0.0001},
        {"symbol": "LINKUSDT", "last_price": 20.0, "change_pct": 3.0, "quote_volume": 200_000_000.0, "funding_rate": 0.0001},
    ]
    rot_alt = compute_market_rotation(alt_rows)
    assert rot_alt["phase"] == "ALT_ROTATION"
    assert rot_alt["eth_vs_btc_pct"] == 2.5

    risk_off_rows = [
        {"symbol": "BTCUSDT", "last_price": 90000.0, "change_pct": -4.0, "quote_volume": 5_000_000_000.0, "funding_rate": -0.0001},
        {"symbol": "ETHUSDT", "last_price": 3000.0, "change_pct": -6.0, "quote_volume": 2_000_000_000.0, "funding_rate": -0.0002},
    ]
    rot_off = compute_market_rotation(risk_off_rows)
    assert rot_off["phase"] == "RISK_OFF"

    base_res = {
        "sleeve": "trend",
        "decision": {"direction": "LONG", "entry": 20.0, "risk_reward": 2.5, "decision_source": "deterministic"},
        "regime": {"regime": "TRENDING_UP"},
        "snapshot": {
            "timeframes": {tf: {"indicators": {"trend": "BULLISH"}} for tf in ("1d", "4h", "1h", "15m")},
            "futures": {},
        },
        "rotation": rot_alt,
    }
    sq_alt = signal_quality(base_res)
    sq_off = signal_quality({**base_res, "rotation": rot_off})
    assert sq_alt["rotation_delta"] == 4
    assert sq_off["rotation_delta"] == -5
    assert sq_alt["score"] > sq_off["score"]


def test_phase3_profit_sweep_alert_for_high_risk_and_alt_meme():
    sleeves = default_sleeves()
    # Total equity 10,000 -> alt_meme allocation 15% = 1,500 USDT. Realized +300 USDT = +20% ROI >= 15% threshold.
    closed_stats = [
        {"sleeve": "alt_meme", "symbol": "DOGEUSDT", "realized_pnl": 300.0, "closed_at": 1_700_000_000_000}
    ]
    metrics = compute_sleeve_metrics(sleeves, {"cash": 10_000.0}, open_positions=[], closed_positions=closed_stats, now_ms=1_700_000_100_000)
    sweep = metrics["items"]["alt_meme"]["profit_sweep"]
    assert sweep is not None
    assert sweep["recommended"] is True
    assert sweep["suggested_sweep_usdt"] == 150.0
    assert sweep["target_sleeve"] == "long_term"
    assert metrics["items"]["long_term"]["profit_sweep"] is None
    assert sleeve_profile("alt_meme")["use_fibonacci"] is False


def test_coderabbit_fixes_summary_rdiv_breadth_tp1_roi_and_high_vol_regime():
    # 1. format_technicals_summary picks 1H RSI divergence when 4H is NONE
    frames = {
        "4h": {"technicals": {"rsi_divergence": {"state": "NONE", "rsi_latest": 50.0}}},
        "1h": {"technicals": {"rsi_divergence": {"state": "BULLISH_DIV", "rsi_latest": 35.0}}},
        "15m": {"technicals": {}},
    }
    assert "RSI BULLISH_DIV" in format_technicals_summary(frames)

    # 2. compute_market_rotation derives avg_chg from rows when market_breadth is omitted
    rows_broad_drop = [
        {"symbol": "BTCUSDT", "last_price": 98000.0, "change_pct": -1.5, "quote_volume": 1e9, "funding_rate": 0.0},
        {"symbol": "ETHUSDT", "last_price": 3200.0, "change_pct": -4.0, "quote_volume": 1e9, "funding_rate": 0.0},
        {"symbol": "SOLUSDT", "last_price": 180.0, "change_pct": -5.0, "quote_volume": 5e8, "funding_rate": 0.0},
        {"symbol": "DOGEUSDT", "last_price": 0.1, "change_pct": -6.0, "quote_volume": 5e8, "funding_rate": 0.0},
    ]
    assert compute_market_rotation(rows_broad_drop)["phase"] == "RISK_OFF"

    # 3. compute_sleeve_metrics includes open position tp1_realized_pnl in ROI & profit_sweep
    sleeves = default_sleeves()
    closed = [{"sleeve": "alt_meme", "symbol": "DOGEUSDT", "realized_pnl": 220.0, "closed_at": 1_700_000_000_000}]
    open_pos = [{"sleeve": "alt_meme", "symbol": "WIFUSDT", "margin": 100.0, "tp1_realized_pnl": 6.0, "entry": 1.0, "stop": 0.9, "quantity": 100.0}]
    m = compute_sleeve_metrics(sleeves, {"cash": 9_900.0}, open_positions=open_pos, closed_positions=closed, now_ms=1_700_000_100_000)
    assert m["items"]["alt_meme"]["realized_roi_pct"] >= 15.0
    assert m["items"]["alt_meme"]["profit_sweep"]["recommended"] is True
    assert m["items"]["alt_meme"]["profit_sweep"]["suggested_sweep_usdt"] == 113.0

    # 4. filter_plans_by_regime honors 1H alignment for high_risk / alt_meme in HIGH_VOLATILITY
    props = {"long-pullback": {"direction": "LONG", "trigger_kind": "pullback", "risk_reward": 2.2}}
    reg = {"regime": "HIGH_VOLATILITY", "tradable": True, "risk_multiplier": 0.6}
    mkt = {
        "timeframes": {
            "4h": {"indicators": {"trend": "MIXED"}, "structure": {"bias": "RANGE"}},
            "1h": {"indicators": {"trend": "BULLISH"}, "structure": {"bias": "UPTREND"}},
        }
    }
    el_top, _ = filter_plans_by_regime(props, reg, mkt, 1.8, sleeve="long_term")
    el_hr, _ = filter_plans_by_regime(props, reg, mkt, 1.8, sleeve="high_risk")
    assert el_top == {}
    assert "long-pullback" in el_hr
