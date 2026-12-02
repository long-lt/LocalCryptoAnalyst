import time

from lca.regime import detect_regime, filter_plans_by_regime
from lca.risk import STREAK_COOLDOWN_MS, evaluate_circuit_breaker, evaluate_trade_intent


def _make_candles(count, start_price=100.0, step=0.5, noise=0.2):
    candles = []
    price = start_price
    for i in range(count):
        open_p = price
        close_p = price + step + ((i % 3 - 1) * noise)
        high_p = max(open_p, close_p) + abs(noise)
        low_p = min(open_p, close_p) - abs(noise)
        candles.append({
            "start": i * 3_600_000,
            "end": (i + 1) * 3_600_000 - 1,
            "open": open_p,
            "high": high_p,
            "low": low_p,
            "close": close_p,
            "volume": 1000.0,
            "taker_buy": 520.0,
        })
        price = close_p
    return candles


def _make_snapshot(trend="BULLISH", bias="BULLISH", atr_pct=0.008, funding=0.0001, step=0.5):
    candles = _make_candles(140, start_price=100.0, step=step, noise=0.15)
    close = candles[-1]["close"]
    frame = {
        "last_closed_at": 140 * 3_600_000,
        "indicators": {"close": close, "trend": trend, "atr14": close * atr_pct, "support": close * 0.98, "resistance": close * 1.02},
        "structure": {"bias": bias, "swing_highs": [], "swing_lows": []},
        "candles": candles,
    }
    return {
        "symbol": "BTCUSDT",
        "as_of": 140 * 3_600_000,
        "timeframes": {"1d": frame, "4h": frame, "1h": frame, "15m": frame},
        "futures": {"funding": {"rate": funding}, "order_book": {"imbalance": 0.05}},
    }


def test_regime_engine_classifies_trending_highvol_and_dislocated():
    up_snap = _make_snapshot(trend="BULLISH", bias="BULLISH", atr_pct=0.006, step=0.6)
    up = detect_regime(up_snap)
    assert up["regime"] == "TRENDING_UP"
    assert up["tradable"] is True
    assert up["risk_multiplier"] == 1.0

    high_vol_snap = _make_snapshot(trend="MIXED", bias="NEUTRAL", atr_pct=0.020, step=0.05)
    hv = detect_regime(high_vol_snap)
    assert hv["regime"] == "HIGH_VOLATILITY"
    assert hv["tradable"] is True
    assert hv["risk_multiplier"] == 0.5

    dislocated_snap = _make_snapshot(trend="MIXED", bias="NEUTRAL", atr_pct=0.045, funding=0.003, step=0.05)
    dis = detect_regime(dislocated_snap)
    assert dis["regime"] == "DISLOCATED"
    assert dis["tradable"] is False
    assert dis["risk_multiplier"] == 0.0


def test_adaptive_selector_filters_counter_trend_and_dislocated():
    raw_plans = {
        "long-breakout": {"direction": "LONG", "trigger_kind": "breakout", "risk_reward": 2.1, "entry": 102, "stop": 100, "target": 106.2},
        "short-breakout": {"direction": "SHORT", "trigger_kind": "breakout", "risk_reward": 2.1, "entry": 98, "stop": 100, "target": 93.8},
    }
    up_snap = _make_snapshot(trend="BULLISH", bias="BULLISH", atr_pct=0.006, step=0.6)
    up_regime = detect_regime(up_snap)
    eligible, notes = filter_plans_by_regime(raw_plans, up_regime, up_snap, 1.5)
    assert list(eligible) == ["long-breakout"]
    assert any("short-breakout" in note for note in notes)

    dis_snap = _make_snapshot(trend="MIXED", bias="NEUTRAL", atr_pct=0.045, step=0.05)
    dis_regime = detect_regime(dis_snap)
    eligible_dis, _ = filter_plans_by_regime(raw_plans, dis_regime, dis_snap, 1.5)
    assert eligible_dis == {}


def test_circuit_breaker_blocks_daily_loss_and_losing_streak():
    now = 1_700_000_000_000
    account = {"cash": 960.0, "risk_profile": "balanced", "max_risk_pct": 1.5, "max_leverage": 3.0}
    # Daily loss >= 3.0% on balanced profile
    closed_daily = [{"realized_pnl": -35.0, "closed_at": now - 60_000}]
    cb_daily = evaluate_circuit_breaker(account, [], closed_daily, now_ms=now)
    assert cb_daily["allowed"] is False
    assert cb_daily["state"] == "PAUSED"
    assert any("ngưỡng lỗ ngày" in r for r in cb_daily["reasons"])

    # 3 consecutive losses within cooldown window
    closed_streak = [
        {"realized_pnl": -5.0, "closed_at": now - 120_000},
        {"realized_pnl": -5.0, "closed_at": now - 240_000},
        {"realized_pnl": -5.0, "closed_at": now - 360_000},
    ]
    cb_streak = evaluate_circuit_breaker(account, [], closed_streak, now_ms=now)
    assert cb_streak["allowed"] is False
    assert cb_streak["losing_streak"] == 3
    assert any("Chuỗi thua 3 lệnh" in r for r in cb_streak["reasons"])

    # Cooldown expired after > 60 minutes
    cb_after = evaluate_circuit_breaker(account, [], closed_streak, now_ms=now + STREAK_COOLDOWN_MS + 1000)
    assert cb_after["allowed"] is True


def test_risk_engine_halves_budget_in_high_volatility_and_vetoes_dislocated():
    account = {"cash": 1000.0, "fee_bps": 5.0, "risk_profile": "balanced", "max_risk_pct": 1.5, "max_leverage": 3.0}
    decision = {"direction": "LONG", "entry": 60000.0, "stop": 59400.0, "target": 61500.0, "risk_reward": 2.5, "confidence": "MEDIUM"}

    normal_check = evaluate_trade_intent({"regime": {"regime": "TRENDING_UP", "risk_multiplier": 1.0}}, decision, account)
    assert normal_check["approved"] is True
    assert normal_check["risk_pct"] == 1.5

    hv_check = evaluate_trade_intent({"regime": {"regime": "HIGH_VOLATILITY", "risk_multiplier": 0.5}}, decision, account)
    assert hv_check["approved"] is True
    assert hv_check["risk_pct"] == 0.75
    assert hv_check["leverage"] <= 2.0

    dis_check = evaluate_trade_intent({"regime": {"regime": "DISLOCATED", "risk_multiplier": 0.0}}, decision, account)
    assert dis_check["approved"] is False
    assert any("DISLOCATED" in r for r in dis_check["reasons"])


def test_range_blocks_pullback_and_high_volatility_blocks_counter_trend_pullback():
    raw_plans = {
        "long-pullback": {"direction": "LONG", "trigger_kind": "pullback", "risk_reward": 2.0, "entry": 100, "stop": 98, "target": 104},
        "short-pullback": {"direction": "SHORT", "trigger_kind": "pullback", "risk_reward": 2.0, "entry": 100, "stop": 102, "target": 96},
    }
    range_snap = _make_snapshot(trend="MIXED", bias="NEUTRAL", atr_pct=0.005, step=0.0)
    range_regime = {"regime": "RANGE", "tradable": True, "risk_multiplier": 0.85, "metrics": {"adx_1h": 14.0, "hurst_1h": 0.45}}
    eligible_range, notes_range = filter_plans_by_regime(raw_plans, range_regime, range_snap, 1.5)
    assert eligible_range == {}
    assert len(notes_range) == 2

    hv_snap = _make_snapshot(trend="BULLISH", bias="BULLISH", atr_pct=0.020, step=0.1)
    hv_regime = {"regime": "HIGH_VOLATILITY", "tradable": True, "risk_multiplier": 0.5, "metrics": {}}
    eligible_hv, _ = filter_plans_by_regime(raw_plans, hv_regime, hv_snap, 1.5)
    assert list(eligible_hv) == ["long-pullback"]


def _zigzag_candles(up=True):
    from lca.indicators import Candle

    # Build clear HH/HL (or LH/LL) pivot sequence so structure() produces real UPTREND/DOWNTREND bias.
    pattern = [100, 102, 106, 103, 101, 104, 110, 107, 105, 108, 114, 111, 109, 112, 116]
    if not up:
        pattern = [220 - p for p in pattern]
    candles = []
    for i, c in enumerate(pattern):
        candles.append(Candle(
            start=i * 3_600_000,
            end=(i + 1) * 3_600_000 - 1,
            open=float(c),
            high=float(c + 0.5),
            low=float(c - 0.5),
            close=float(c),
            volume=1000.0,
            taker_buy=500.0,
        ))
    return candles


def test_regime_uses_real_structure_output_bias_and_reversal_exception():
    from lca.structure import BIAS_DOWNTREND, BIAS_UPTREND, structure

    up_struct = structure(_zigzag_candles(up=True))
    down_struct = structure(_zigzag_candles(up=False))
    assert up_struct["bias"] == BIAS_UPTREND
    assert down_struct["bias"] == BIAS_DOWNTREND

    # Real UPTREND bias on 4h & 1h must contribute +2 to bull_score (3+3+2+1 + 2 = 11)
    snap = _make_snapshot(trend="BULLISH", bias="RANGE", atr_pct=0.006, step=0.6)
    snap["timeframes"]["4h"] = {**snap["timeframes"]["4h"], "structure": up_struct}
    snap["timeframes"]["1h"] = {**snap["timeframes"]["1h"], "structure": up_struct}
    reg = detect_regime(snap)
    assert reg["regime"] == "TRENDING_UP"
    assert reg["metrics"]["bull_score"] == 11

    # Counter-trend SHORT in TRENDING_UP must be allowed when 1h+4h show real BEARISH/DOWNTREND reversal
    rev_snap = _make_snapshot(trend="BULLISH", bias="RANGE", atr_pct=0.006, step=0.6)
    rev_snap["timeframes"]["1h"] = {
        **rev_snap["timeframes"]["1h"],
        "indicators": {**rev_snap["timeframes"]["1h"]["indicators"], "trend": "BEARISH"},
        "structure": down_struct,
    }
    rev_snap["timeframes"]["4h"] = {
        **rev_snap["timeframes"]["4h"],
        "structure": down_struct,
    }
    raw_plans = {
        "short-breakout": {"direction": "SHORT", "trigger_kind": "breakout", "risk_reward": 2.2, "entry": 98, "stop": 100, "target": 93.6},
    }
    eligible, _ = filter_plans_by_regime(raw_plans, {"regime": "TRENDING_UP", "tradable": True, "risk_multiplier": 1.0}, rev_snap, 1.5)
    assert list(eligible) == ["short-breakout"]


def test_risk_engine_fails_closed_when_regime_missing_and_sizes_from_equity():
    account = {"cash": 700.0, "fee_bps": 5.0, "risk_profile": "balanced", "max_risk_pct": 1.5, "max_leverage": 3.0}
    decision = {"direction": "LONG", "entry": 100.0, "stop": 98.0, "target": 105.0, "risk_reward": 2.5, "confidence": "MEDIUM"}

    # Missing regime must fail-closed
    missing_regime = evaluate_trade_intent({}, decision, account)
    assert missing_regime["approved"] is False
    assert any("UNKNOWN" in r for r in missing_regime["reasons"])

    # With an open position (margin=300, price_pnl=0 -> equity=1000, cash=700),
    # 1.5% risk should size against equity (15.0 USDT) rather than shrinking to cash (10.5 USDT).
    open_pos = [{
        "symbol": "ETHUSDT", "entry": 2000.0, "stop": 1980.0, "quantity": 0.5,
        "margin": 300.0, "unrealized_pnl": 0.0, "price_pnl": 0.0, "risk_amount": 10.0,
    }]
    payload = {
        "regime": {"regime": "TRENDING_UP", "risk_multiplier": 1.0},
        "snapshot": {"timeframes": {"15m": {"indicators": {"close": 100.0, "atr14": 0.8}}}},
    }
    verdict = evaluate_trade_intent(payload, decision, account, open_positions=open_pos)
    assert verdict["approved"] is True
    assert verdict["risk_pct"] == 1.5
    assert verdict["risk_amount"] == 15.0
