import asyncio
from datetime import datetime, timezone

import pytest

from lca.backtest import (
    BacktestSpec,
    Backtester,
    _simulate_plan,
    build_snapshot_at,
    metrics,
    range_ms,
    simulate_window,
)
from lca.binance import DataError, INTERVALS
from lca.indicators import Candle

STEP_15M = INTERVALS["15m"]
STEP_1H = INTERVALS["1h"]
STEP_4H = INTERVALS["4h"]
STEP_1D = INTERVALS["1d"]


def _make_trend_candles(step: int, count: int, start_ms: int = 0) -> list[Candle]:
    candles = []
    price = 100.0
    for i in range(count):
        s = start_ms + i * step
        o = price
        c = price + (0.04 if i % 4 != 3 else -0.02)
        h = max(o, c) + 0.15
        l = min(o, c) - 0.15
        candles.append(Candle(s, s + step - 1, o, h, l, c, 500.0, 280.0))
        price = c
    return candles


def _spec(**changes) -> BacktestSpec:
    return BacktestSpec(
        symbol="BTCUSDT",
        interval="4h",
        start=datetime(2026, 1, 1, tzinfo=timezone.utc),
        end=datetime(2026, 2, 1, tzinfo=timezone.utc),
        **changes,
    )


def test_range_must_match_utc_candle_open():
    broken = _spec().model_copy(update={"start": datetime(2026, 1, 1)})
    with pytest.raises(DataError, match="múi giờ"):
        range_ms(broken)


def test_build_snapshot_at_is_strictly_causal():
    candles_by_tf = {
        "15m": _make_trend_candles(STEP_15M, 400),
        "1h": _make_trend_candles(STEP_1H, 300),
        "4h": _make_trend_candles(STEP_4H, 260),
        "1d": _make_trend_candles(STEP_1D, 220),
    }
    close_times = {tf: [c.end for c in cs] for tf, cs in candles_by_tf.items()}
    eval_ts = 210 * STEP_1D
    snap_base = build_snapshot_at("BTCUSDT", candles_by_tf, close_times, eval_ts)
    assert snap_base is not None

    # Mutating candles AFTER eval_ts must NOT alter snapshot_at(eval_ts)
    mutated = {tf: list(cs) for tf, cs in candles_by_tf.items()}
    for tf in mutated:
        mutated[tf] = [
            Candle(c.start, c.end, 9999.0, 9999.0, 9999.0, 9999.0, 1.0, 1.0) if c.end >= eval_ts else c
            for c in mutated[tf]
        ]
    close_mut = {tf: [c.end for c in cs] for tf, cs in mutated.items()}
    snap_after = build_snapshot_at("BTCUSDT", mutated, close_mut, eval_ts)
    assert snap_after["timeframes"]["15m"]["indicators"] == snap_base["timeframes"]["15m"]["indicators"]
    assert snap_after["timeframes"]["4h"]["indicators"] == snap_base["timeframes"]["4h"]["indicators"]


def test_simulate_plan_tp1_breakeven_and_conservative_sl_first():
    ready_at = 1_800_000
    # Bar 0 confirms LONG breakout (close 102 > 101)
    # Bar 1 hits TP1 (104), does NOT hit SL (98) -> closes 50% at 104, moves SL to fill (102)
    # Bar 2 hits SL at 102 -> remaining 50% exits breakeven -> total profit > 0
    bars = [
        Candle(ready_at - STEP_15M, ready_at - 1, 100.0, 102.5, 99.5, 102.0, 100.0, 60.0),
        Candle(ready_at, ready_at + STEP_15M - 1, 102.0, 104.5, 101.0, 103.5, 100.0, 60.0),
        Candle(ready_at + STEP_15M, ready_at + 2 * STEP_15M - 1, 103.0, 103.5, 101.5, 102.0, 100.0, 60.0),
    ]
    closes = [b.end for b in bars]
    plan = {
        "direction": "LONG",
        "trigger_kind": "breakout",
        "entry": 101.0,
        "stop": 98.0,
        "tp1": 104.0,
        "target": 108.0,
        "confirmation_at": ready_at,
        "expires_at": ready_at + STEP_15M,
        "risk_multiplier": 1.0,
    }
    res = _simulate_plan(
        bars, closes, plan, "TRENDING_UP", [],
        spec=_spec(fee_bps=0.0, slippage_bps=0.0, enable_tp1_be=True),
    )
    assert res is not None
    assert res["tp1_hit"] is True
    assert res["reason"] == "breakeven"
    assert res["net_return"] > 0

    # Same bar hits BOTH SL and TP -> conservative SL triggers first
    ambiguous = [
        bars[0],
        Candle(ready_at, ready_at + STEP_15M - 1, 102.0, 110.0, 97.0, 109.0, 100.0, 60.0),
    ]
    res_sl = _simulate_plan(
        ambiguous, [b.end for b in ambiguous], plan, "TRENDING_UP", [],
        spec=_spec(fee_bps=0.0, slippage_bps=0.0, enable_tp1_be=True),
    )
    assert res_sl["reason"] == "stop_loss"
    assert res_sl["net_return"] < 0


def test_backtester_evaluate_splits_in_sample_oos_and_double_friction():
    candles_by_tf = {
        "15m": _make_trend_candles(STEP_15M, 2600),
        "1h": _make_trend_candles(STEP_1H, 700),
        "4h": _make_trend_candles(STEP_4H, 300),
        "1d": _make_trend_candles(STEP_1D, 230),
    }
    close_times = {tf: [c.end for c in cs] for tf, cs in candles_by_tf.items()}
    eval_times = [c.end + 1 for c in candles_by_tf["4h"][205:-6]]
    split_idx = int(len(eval_times) * 0.7)
    report = Backtester.evaluate(candles_by_tf, close_times, eval_times, [], _spec(), split_idx)
    assert set(report) == {"in_sample", "out_of_sample", "robustness"}
    assert "double_friction" in report["robustness"]
    assert report["in_sample"]["equity_curve"]
    assert report["out_of_sample"]["equity_curve"]


def test_backtest_funding_pagination_parses_events():
    class Client:
        async def get(self, route, **params):
            assert route == "/fapi/v1/fundingRate"
            return [
                {"fundingTime": 8 * STEP_1H, "fundingRate": "0.0001"},
                {"fundingTime": 16 * STEP_1H, "fundingRate": "-0.0002"},
            ]

    handler = Backtester(Client(), None)
    events = asyncio.run(handler.funding("BTCUSDT", 0, 20 * STEP_1H))
    assert events == [
        {"time": 8 * STEP_1H, "rate": 0.0001},
        {"time": 16 * STEP_1H, "rate": -0.0002},
    ]


def test_metrics_clamps_drawdown_on_negative_equity():
    curve = [{"at": 0, "equity": 1000.0}, {"at": 1, "equity": 1200.0}, {"at": 2, "equity": -300.0}]
    m = metrics([], curve, STEP_4H, 1000.0)
    assert m["max_drawdown"] == 1.0
