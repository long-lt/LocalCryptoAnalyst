import asyncio
from datetime import datetime, timezone
from math import sin

import pytest

from lca.backtest import Backtester, BacktestSpec, range_ms, signals, simulate
from lca.binance import DataError, INTERVALS
from lca.indicators import Candle

STEP = INTERVALS["1h"]


def create_candles(n):
    candles = []
    for i in range(n):
        close = 100 + 10 * sin(i / 12)
        candles.append(Candle(i * STEP, (i + 1) * STEP - 1, close,
                              close + 1, close - 1, close, 200, 100))
    return candles


def spec(**changes):
    return BacktestSpec(start=datetime(2024, 1, 1, tzinfo=timezone.utc),
                        end=datetime(2024, 2, 1, tzinfo=timezone.utc), **changes)


def test_signals_do_not_change_with_future_candles():
    candles = create_candles(800)
    full = signals(candles)
    prefix = signals(candles[:550])
    assert prefix and prefix == {i: value for i, value in full.items() if i < 550}


def test_simulation_charges_friction_and_executes_after_signal():
    candles = create_candles(800)
    result = simulate(candles, spec(), [], 100, 800)
    costly = simulate(candles, spec(), [], 100, 800, friction=2)
    trades = result["trades"]
    assert trades and result["metrics"]["sides"]["SHORT"]["count"]
    assert all(t["signal_at"] == t["entry_at"] <= t["exit_at"] and t["fees"] > 0 for t in trades)
    assert costly["metrics"]["fees"] > result["metrics"]["fees"]
    assert result["metrics"]["total_return"] == pytest.approx(sum(t["net"] for t in trades) / 10_000)
    assert len(result["equity_curve"]) == 701


def test_range_must_match_utc_candle_open():
    broken = spec().model_copy(update={"start": datetime(2024, 1, 1)})
    with pytest.raises(DataError, match="múi giờ"):
        range_ms(broken)


def test_funding_jitter_preserves_source_and_alignment():
    class Client:
        async def get(self, route, **params):
            return [{"fundingTime": 8 * STEP + 7, "fundingRate": "0.0001", "markPrice": "100"},
                    {"fundingTime": 16 * STEP + 1, "fundingRate": "0.0002", "markPrice": "101"}]

    handler = Backtester(Client(), None)
    funding = asyncio.run(handler.funding("BTCUSDT", 0, 20 * STEP, STEP))
    assert funding[0]["time"] == 8 * STEP
    assert funding[0]["source_time"] == 8 * STEP + 7
    with pytest.raises(DataError, match="trong kỳ nến"):
        asyncio.run(handler.funding("BTCUSDT", 0, 20 * STEP, 5 * STEP))


@pytest.mark.parametrize("sign", [1, -1])
@pytest.mark.parametrize("stop_after_first", [False, True])
def test_staged_exits_settle_only_remaining_quantity(monkeypatch, sign, stop_after_first):
    monkeypatch.setattr("lca.backtest.signals", lambda _: {0: (sign, 1)})
    def bar(i, adverse, favorable):
        prices = [100, 100 + sign * adverse, 100 + sign * favorable]
        return Candle(i * STEP, (i + 1) * STEP - 1, 100, max(prices), min(prices), 100, 20, 10)
    candles = [bar(0, 0, 0), bar(1, 0, 1), bar(2, -1 if stop_after_first else 0, 3)]
    funding = [{"time": 2 * STEP, "rate": 0.001, "mark": 100}]
    result = simulate(candles, spec(exit_mode="staged", atr_multiple=1, slippage_bps=0), funding, 0, 3)
    trade, = result["trades"]
    qty = trade["quantity"]
    fills = trade["fills"]
    expected = [0.33, 0.67] if stop_after_first else [0.33, 0.33, 0.34]
    assert [f["quantity"] / qty for f in fills] == pytest.approx(expected)
    assert trade["reason"] == ("stop" if stop_after_first else "target")
    assert trade["remaining"] == 0
    assert trade["funding"] == pytest.approx(-sign * qty * 0.67 * 0.1)
    assert trade["fees"] == pytest.approx(0.0005 * (100 * qty + sum(f["price"] * f["quantity"] for f in fills)))
    assert result["equity_curve"][-1]["equity"] == pytest.approx(10000 + trade["net"])


def test_one_target_control_matches_original_mode():
    candles = create_candles(800)
    report = Backtester.evaluate(candles, spec(exit_mode="staged"), [], 100, 550)
    control = simulate(candles, spec(), [], 550, 800)
    assert report["single_target_comparison"]["out_of_sample"] == control["metrics"]


@pytest.mark.parametrize("sign", [1, -1])
def test_leverage_liquidation_triggers_before_wider_stop(monkeypatch, sign):
    # ATR=5, atr_multiple=2 -> stop distance = 10 (10% away).
    # At 15x leverage with 0.5% MMR, liquidation is ~6.17% away -> closer than stop.
    monkeypatch.setattr("lca.backtest.signals", lambda _: {0: (sign, 5.0)})
    def bar(i, adverse, favorable):
        prices = [100.0, 100.0 + sign * adverse, 100.0 + sign * favorable]
        return Candle(i * STEP, (i + 1) * STEP - 1, 100.0, max(prices), min(prices), 100.0, 20.0, 10.0)
    candles = [bar(0, 0, 0), bar(1, -12, 1)]
    result = simulate(candles, spec(leverage=15.0, maintenance_margin_rate=0.005, slippage_bps=0), [], 0, 2)
    trade, = result["trades"]
    expected_liq = 100.0 * (1 - sign * (1 / 15.0 - 0.005))
    assert trade["reason"] == "liquidation"
    assert trade["liquidation_price"] == pytest.approx(expected_liq)
    assert trade["exit"] == pytest.approx(expected_liq)
    assert result["metrics"]["liquidations"] == 1


@pytest.mark.parametrize("sign", [1, -1])
def test_tighter_stop_triggers_before_liquidation(monkeypatch, sign):
    # ATR=1, atr_multiple=2 -> stop distance = 2 (2% away).
    # At 5x leverage with 0.5% MMR, liquidation is 19.5% away -> stop triggers first.
    monkeypatch.setattr("lca.backtest.signals", lambda _: {0: (sign, 1.0)})
    def bar(i, adverse, favorable):
        prices = [100.0, 100.0 + sign * adverse, 100.0 + sign * favorable]
        return Candle(i * STEP, (i + 1) * STEP - 1, 100.0, max(prices), min(prices), 100.0, 20.0, 10.0)
    candles = [bar(0, 0, 0), bar(1, -25, 1)]
    result = simulate(candles, spec(leverage=5.0, maintenance_margin_rate=0.005, slippage_bps=0), [], 0, 2)
    trade, = result["trades"]
    assert trade["reason"] == "stop"
    assert result["metrics"]["liquidations"] == 0
