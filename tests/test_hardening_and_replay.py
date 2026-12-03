import pytest
from pydantic import ValidationError

from lca.agents import resolve_agy_bin
from lca.config import Settings
from lca.decision import plans
from lca.regime import detect_regime
from lca.risk import evaluate_trade_intent
from research.tsfm_bench.decision_replay import _HistoricalSeries
from research.tsfm_bench.metrics import bootstrap_mean_ci, trading_metrics


def _make_replay_series(rows_15m):
    series = object.__new__(_HistoricalSeries)
    series.symbol = "BTCUSDT"
    series.raw = {"15m": rows_15m}
    series.close_times = {"15m": [int(r[6]) for r in rows_15m]}
    series.funding = []
    return series


def test_simulate_plan_gap_through_sl_fills_at_open():
    step = 900_000
    ready_at = 1_800_000
    # Candle 0 confirms LONG breakout (close 102 > 101).
    # Candle 1 gaps down at open=95.0 (below stop=98.0) -> must exit at open=95.0, not stop=98.0.
    rows = [
        [ready_at - step, 100.0, 103.0, 99.5, 102.0, 10.0, ready_at - 1],
        [ready_at, 95.0, 99.0, 94.0, 96.0, 10.0, ready_at + step - 1],
    ]
    plan = {
        "direction": "LONG",
        "trigger_kind": "breakout",
        "entry": 101.0,
        "stop": 98.0,
        "target": 110.0,
        "confirmation_at": ready_at,
        "expires_at": ready_at + step,
        "risk_multiplier": 1.0,
    }
    res = _make_replay_series(rows).simulate_plan(plan, fee_rate=0.0, slippage=0.0)
    assert res is not None
    assert res["exit_reason"] == "stop_loss"
    assert res["gap_fill"] is True
    assert res["exit_price"] == 95.0
    # Loss is (95 - 102) / 102 vs initial risk (102 - 98) / 102 -> -7 / 4 = -1.75R
    assert res["r_multiple"] == pytest.approx(-1.75, abs=1e-3)


def test_simulate_plan_gap_through_tp_fills_at_open():
    step = 900_000
    ready_at = 1_800_000
    # Candle 0 confirms LONG breakout (close 102 > 101).
    # Candle 1 gaps up at open=112.0 (above target=110.0) -> must exit at open=112.0.
    rows = [
        [ready_at - step, 100.0, 103.0, 99.5, 102.0, 10.0, ready_at - 1],
        [ready_at, 112.0, 113.0, 111.0, 112.5, 10.0, ready_at + step - 1],
    ]
    plan = {
        "direction": "LONG",
        "trigger_kind": "breakout",
        "entry": 101.0,
        "stop": 98.0,
        "target": 110.0,
        "confirmation_at": ready_at,
        "expires_at": ready_at + step,
        "risk_multiplier": 0.5,
    }
    res = _make_replay_series(rows).simulate_plan(plan, fee_rate=0.0, slippage=0.0)
    assert res is not None
    assert res["exit_reason"] == "take_profit"
    assert res["gap_fill"] is True
    assert res["exit_price"] == 112.0
    assert res["r_multiple"] == pytest.approx(2.5, abs=1e-3)
    assert res["risk_multiplier"] == 0.5


def test_trading_metrics_r_multiple_bootstrap_ci_sized_equity_and_breakdowns():
    trades = [
        {"net_return": 0.04, "r_multiple": 2.0, "risk_multiplier": 1.0, "exit_reason": "take_profit",
         "regime": "TRENDING_UP", "trigger_kind": "pullback"},
        {"net_return": -0.02, "r_multiple": -1.0, "risk_multiplier": 0.5, "exit_reason": "stop_loss",
         "regime": "HIGH_VOLATILITY", "trigger_kind": "breakout"},
        {"net_return": 0.02, "r_multiple": 1.0, "risk_multiplier": 1.0, "exit_reason": "timeout",
         "regime": "TRENDING_UP", "trigger_kind": "pullback"},
    ]
    m = trading_metrics(trades, base_risk_pct=0.01)
    assert m["expectancy_r"] == pytest.approx(2.0 / 3.0, abs=1e-4)
    assert m["total_r"] == pytest.approx(2.0, abs=1e-3)
    lo, hi = m["expectancy_r_ci95"]
    assert lo <= m["expectancy_r"] <= hi
    assert bootstrap_mean_ci([2.0, -1.0, 1.0]) == [lo, hi]
    # Sized equity: 1.0 * (1 + 0.02) * (1 - 0.005) * (1 + 0.01) = 1.025049 -> +2.505%
    assert m["sized_net_pnl_pct"] == pytest.approx(2.505, abs=1e-2)
    assert set(m["by_regime"]) == {"HIGH_VOLATILITY", "TRENDING_UP"}
    assert set(m["by_trigger_kind"]) == {"breakout", "pullback"}
    assert m["by_regime"]["TRENDING_UP"]["trades"] == 2
    assert m["by_trigger_kind"]["pullback"]["total_r"] == pytest.approx(3.0, abs=1e-3)


def test_decision_pullback_1h_trend_is_fail_closed():
    def _snap(trend_1h):
        frame_15m = {
            "last_closed_at": 1_800_000,
            "indicators": {
                "close": 100.0,
                "ema20": 99.5,
                "rsi14": 50.0,
                "atr14": 0.5,
                "support": 98.0,
                "resistance": 102.0,
                "trend": "BULLISH",
            },
            "structure": {"swing_highs": [], "swing_lows": []},
        }
        frame_1h = {
            "last_closed_at": 1_800_000,
            "indicators": {
                "close": 100.0,
                "atr14": 1.0,
                "support": 95.0,
                "resistance": 108.0,
                "trend": trend_1h,
            },
            "structure": {"swing_highs": [], "swing_lows": []},
        }
        return {"as_of": 1_800_000, "timeframes": {"15m": frame_15m, "1h": frame_1h}}

    for bad_trend in (None, "", "MIXED", "SIDEWAYS", "UNKNOWN"):
        p = plans(_snap(bad_trend), minimum_rr=1.5)
        assert "long-pullback" not in p
        assert "short-pullback" not in p

    p_bull = plans(_snap("BULLISH"), minimum_rr=1.5)
    assert "long-pullback" in p_bull
    assert "short-pullback" not in p_bull

    p_bear = plans(_snap("BEARISH"), minimum_rr=1.5)
    assert "short-pullback" in p_bear
    assert "long-pullback" not in p_bear


def test_regime_percentile_normalizes_across_low_and_high_vol_symbols():
    def _steady_candles(count, *, start_price=100.0, bar_range=0.5, step=0.2):
        candles = []
        price = start_price
        for i in range(count):
            o = price
            c = price + step
            h = max(o, c) + bar_range / 2.0
            l = min(o, c) - bar_range / 2.0
            candles.append({
                "start": i * 3_600_000, "end": (i + 1) * 3_600_000 - 1,
                "open": o, "high": h, "low": l, "close": c,
                "volume": 1000.0, "taker_buy": 500.0,
            })
            price = c
        return candles

    # 1. Low-vol symbol (BTC-like, steady ~0.5% ATR1H) spikes to 1.2% ATR1H (below old 2.8% hard threshold)
    btc_candles = _steady_candles(140, start_price=100.0, bar_range=0.4, step=0.05)
    btc_close = btc_candles[-1]["close"]
    btc_frame = {
        "last_closed_at": 140 * 3_600_000,
        "indicators": {"close": btc_close, "trend": "MIXED", "atr14": btc_close * 0.012,
                       "support": btc_close * 0.98, "resistance": btc_close * 1.02},
        "structure": {"bias": "RANGE", "swing_highs": [], "swing_lows": []},
        "candles": btc_candles,
    }
    btc_reg = detect_regime({
        "symbol": "BTCUSDT", "as_of": 140 * 3_600_000,
        "timeframes": {"1d": btc_frame, "4h": btc_frame, "1h": btc_frame, "15m": btc_frame},
        "futures": {},
    })
    assert btc_reg["regime"] == "HIGH_VOLATILITY"
    assert btc_reg["metrics"]["atr_rel_1h"] >= 2.0

    # 2. High-vol altcoin (steady ~2.5% ATR1H) stays at its normal 2.5% -> must NOT be falsely flagged HIGH_VOLATILITY
    alt_candles = _steady_candles(140, start_price=100.0, bar_range=2.5, step=0.0)
    alt_close = alt_candles[-1]["close"]
    alt_frame = {
        "last_closed_at": 140 * 3_600_000,
        "indicators": {"close": alt_close, "trend": "MIXED", "atr14": alt_close * 0.025,
                       "support": alt_close * 0.95, "resistance": alt_close * 1.05},
        "structure": {"bias": "RANGE", "swing_highs": [], "swing_lows": []},
        "candles": alt_candles,
    }
    alt_reg = detect_regime({
        "symbol": "SOLUSDT", "as_of": 140 * 3_600_000,
        "timeframes": {"1d": alt_frame, "4h": alt_frame, "1h": alt_frame, "15m": alt_frame},
        "futures": {},
    })
    assert alt_reg["regime"] == "RANGE"
    assert alt_reg["metrics"]["atr_rel_1h"] == pytest.approx(1.0, abs=0.1)


def test_risk_sizing_decoupled_from_llm_confidence():
    account = {"cash": 1000.0, "fee_bps": 5.0, "risk_profile": "balanced", "max_risk_pct": 1.5, "max_leverage": 3.0}
    payload = {
        "regime": {"regime": "TRENDING_UP", "risk_multiplier": 1.0},
        "snapshot": {"timeframes": {"15m": {"indicators": {"close": 100.0, "atr14": 0.6}}}},
    }
    base_decision = {"direction": "LONG", "entry": 100.0, "stop": 98.0, "target": 105.0, "risk_reward": 2.5}
    low = evaluate_trade_intent(payload, {**base_decision, "confidence": "LOW"}, account)
    med = evaluate_trade_intent(payload, {**base_decision, "confidence": "MEDIUM"}, account)
    high = evaluate_trade_intent(payload, {**base_decision, "confidence": "HIGH"}, account)
    assert low["approved"] is True
    assert low["risk_pct"] == med["risk_pct"] == high["risk_pct"] == 1.5
    assert low["leverage"] == med["leverage"] == high["leverage"] == 3.0
    assert low["quantity"] == med["quantity"] == high["quantity"]


def test_agy_bin_validation_blocks_arbitrary_executables():
    assert Settings(agy_bin="agy").agy_bin == "agy"
    assert Settings(agy_bin="/opt/homebrew/bin/agy").agy_bin == "/opt/homebrew/bin/agy"
    assert Settings(agy_bin=r"C:\tools\agy.exe").agy_bin == r"C:\tools\agy.exe"

    for bad in ("/bin/sh", "python3", "/usr/bin/env", "../agy", "agy;id", "agy | cat", "/tmp/agy/", "C:\\tools\\agy\\"):
        with pytest.raises(ValidationError):
            Settings(agy_bin=bad)
        assert resolve_agy_bin(bad) is None


def test_regime_c15_fallback_and_absolute_dislocated_ceiling():
    def _steady_candles(count, *, start_price=100.0, bar_range=1.0):
        candles = []
        for i in range(count):
            o = start_price
            c = start_price
            h = start_price + bar_range / 2.0
            l = start_price - bar_range / 2.0
            candles.append({
                "start": i * 900_000, "end": (i + 1) * 900_000 - 1,
                "open": o, "high": h, "low": l, "close": c,
                "volume": 1000.0, "taker_buy": 500.0,
            })
        return candles

    # 1. c1h is empty while 1h indicators exist with 2.0% ATR1H; 15m candles have steady 0.8% ATR15m.
    # Fallback to c15 must compare atr_pct_15m against c15 median (~1.0), NOT atr_pct_1h (~2.5x).
    c15 = _steady_candles(140, start_price=100.0, bar_range=0.8)
    frame_15m = {
        "last_closed_at": 140 * 900_000,
        "indicators": {"close": 100.0, "trend": "MIXED", "atr14": 0.8, "support": 98.0, "resistance": 102.0},
        "structure": {"bias": "RANGE", "swing_highs": [], "swing_lows": []},
        "candles": c15,
    }
    frame_1h_no_candles = {
        "last_closed_at": 140 * 900_000,
        "indicators": {"close": 100.0, "trend": "MIXED", "atr14": 2.0, "support": 95.0, "resistance": 105.0},
        "structure": {"bias": "RANGE", "swing_highs": [], "swing_lows": []},
        "candles": [],
    }
    reg_fallback = detect_regime({
        "symbol": "ETHUSDT", "as_of": 140 * 900_000,
        "timeframes": {"15m": frame_15m, "1h": frame_1h_no_candles},
        "futures": {},
    })
    assert reg_fallback["regime"] == "RANGE"
    assert reg_fallback["metrics"]["atr_rel_1h"] == pytest.approx(1.0, abs=0.1)

    # 2. Sustained multi-day crash: 1h ATR stays at 6.5% across 140 bars so atr_rel_1h ~= 1.0,
    # while atr_pct_15m is 3.0% (< 4.0%). Absolute 1h ceiling (>= 6.0%) must still trigger DISLOCATED.
    crash_c1h = _steady_candles(140, start_price=100.0, bar_range=6.5)
    frame_1h_crash = {
        "last_closed_at": 140 * 3_600_000,
        "indicators": {"close": 100.0, "trend": "BEARISH", "atr14": 6.5, "support": 90.0, "resistance": 110.0},
        "structure": {"bias": "DOWNTREND", "swing_highs": [], "swing_lows": []},
        "candles": crash_c1h,
    }
    frame_15m_crash = {
        "last_closed_at": 140 * 3_600_000,
        "indicators": {"close": 100.0, "trend": "BEARISH", "atr14": 3.0, "support": 95.0, "resistance": 105.0},
        "structure": {"bias": "DOWNTREND", "swing_highs": [], "swing_lows": []},
        "candles": [],
    }
    reg_crash = detect_regime({
        "symbol": "BTCUSDT", "as_of": 140 * 3_600_000,
        "timeframes": {"15m": frame_15m_crash, "1h": frame_1h_crash},
        "futures": {},
    })
    assert reg_crash["regime"] == "DISLOCATED"
    assert reg_crash["tradable"] is False
