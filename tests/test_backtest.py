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
