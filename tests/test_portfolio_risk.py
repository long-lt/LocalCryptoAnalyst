import math
import httpx
import pytest
from fastapi.testclient import TestClient

from lca.api import create_app
from lca.archive import CandleArchive
from lca.binance import INTERVALS
from lca.config import Settings
from lca.portfolio_risk import (
    btc_baseline_return,
    compute_correlation_matrix,
    compute_quant_metrics,
    compute_turbulence_index,
    evaluate_portfolio_risk,
    same_direction_correlation_penalty,
)
from lca.risk import evaluate_trade_intent
from lca.sleeves import default_sleeves
from lca.store import Store


def _make_returns(n: int = 40, base_step: float = 0.002):
    syms = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
    out = {s: [] for s in syms}
    for i in range(n):
        ts = (i + 1) * INTERVALS["1h"]
        # Varying co-movement so covariance matrix is non-degenerate
        wave = math.sin(i * 0.45) * base_step
        out["BTCUSDT"].append((ts, wave + 0.0005))
        out["ETHUSDT"].append((ts, wave * 1.15 - 0.0003 * ((i % 3) - 1)))
        out["SOLUSDT"].append((ts, wave * 1.40 + 0.0004 * ((i % 5) - 2)))
    return out


def test_turbulence_index_normal_vs_extreme_shock_and_insufficient():
    assert compute_turbulence_index({})["status"] == "insufficient_data"

    normal_rets = _make_returns(45)
    res_norm = compute_turbulence_index(normal_rets)
    assert res_norm["status"] == "ok"
    assert res_norm["state"] == "NORMAL"
    assert res_norm["risk_multiplier"] == 1.0
    assert res_norm["block_speculative"] is False

    # Inject sudden cross-asset flash crash on the latest bar
    shocked = {k: list(v) for k, v in normal_rets.items()}
    last_ts = shocked["BTCUSDT"][-1][0] + INTERVALS["1h"]
    shocked["BTCUSDT"].append((last_ts, -0.095))
    shocked["ETHUSDT"].append((last_ts, -0.125))
    shocked["SOLUSDT"].append((last_ts, -0.165))
    res_shock = compute_turbulence_index(shocked)
    assert res_shock["status"] == "ok"
    assert res_shock["state"] == "EXTREME"
    assert res_shock["percentile"] >= 95.0
    assert res_shock["risk_multiplier"] == 0.5
    assert res_shock["block_speculative"] is True


def test_correlation_matrix_and_same_direction_penalty():
    rets = {
        "BTCUSDT": [((i + 1) * 3_600_000, 0.01 * math.sin(i * 0.5)) for i in range(36)],
        "ETHUSDT": [((i + 1) * 3_600_000, 0.012 * math.sin(i * 0.5) + 0.0002 * ((i % 2) - 0.5)) for i in range(36)],
        "DOGEUSDT": [((i + 1) * 3_600_000, -0.01 * math.sin(i * 0.5)) for i in range(36)],
    }
    corr = compute_correlation_matrix(rets, min_points=24)
    assert corr["BTCUSDT"]["ETHUSDT"] >= 0.85
    assert corr["BTCUSDT"]["DOGEUSDT"] <= -0.85

    # Same direction with highly correlated open BTCUSDT LONG triggers 0.5x penalty
    open_pos = [{"symbol": "BTCUSDT", "direction": "LONG"}]
    pen_long = same_direction_correlation_penalty("ETHUSDT", "LONG", open_pos, corr)
    assert pen_long["risk_multiplier"] == 0.5
    assert pen_long["paired_with"] == "BTCUSDT"

    # Opposite direction does NOT get penalized for same-side crowding
    pen_short = same_direction_correlation_penalty("ETHUSDT", "SHORT", open_pos, corr)
    assert pen_short["risk_multiplier"] == 1.0


def test_risk_engine_applies_portfolio_risk_block_and_sizing():
    sleeves = default_sleeves()
    account = {"cash": 1000.0, "risk_profile": "balanced", "max_risk_pct": 2.5, "max_leverage": 5.0, "fee_bps": 5.0}
    payload = {"regime": {"regime": "TRENDING_UP", "risk_multiplier": 1.0}}
    decision = {"entry": 100.0, "stop": 98.0, "target": 106.0, "risk_reward": 3.0}

    extreme_pr = {
        "risk_multiplier": 0.5,
        "block_speculative": True,
        "turbulence": {"state": "EXTREME", "value": 8.2, "percentile": 98.0},
    }
    # Speculative sleeve blocked during EXTREME turbulence
    meme_verdict = evaluate_trade_intent(
        payload, decision, account, open_positions=[],
        sleeve=sleeves["alt_meme"],
        sleeve_state={"allowed": True, "allocated_capital": 150.0, "available_capital": 150.0},
        portfolio_risk=extreme_pr,
    )
    assert meme_verdict["approved"] is False
    assert any("Turbulence EXTREME" in r for r in meme_verdict["reasons"])

    # Core sleeve allowed but risk_pct scaled down and leverage capped <= 2x
    base_lt = evaluate_trade_intent(
        payload, decision, account, open_positions=[],
        sleeve=sleeves["long_term"],
        sleeve_state={"allowed": True, "allocated_capital": 400.0, "available_capital": 400.0},
    )
    scaled_lt = evaluate_trade_intent(
        payload, decision, account, open_positions=[],
        sleeve=sleeves["long_term"],
        sleeve_state={"allowed": True, "allocated_capital": 400.0, "available_capital": 400.0},
        portfolio_risk=extreme_pr,
    )
    assert scaled_lt["approved"] is True
    assert scaled_lt["risk_pct"] < base_lt["risk_pct"]
    assert scaled_lt["leverage"] <= 2.0


def test_compute_quant_metrics_and_btc_baseline(tmp_path):
    empty = compute_quant_metrics(1000.0, 1000.0, [])
    assert empty["total_trades"] == 0
    assert empty["sharpe_ratio"] is None
    assert empty["max_drawdown_pct"] == 0.0

    closed = [
        {"id": "1", "symbol": "BTCUSDT", "realized_pnl": 50.0, "closed_at": 1_000},
        {"id": "2", "symbol": "ETHUSDT", "realized_pnl": -30.0, "closed_at": 2_000},
        {"id": "3", "symbol": "SOLUSDT", "realized_pnl": 60.0, "closed_at": 3_000},
    ]
    qm = compute_quant_metrics(1000.0, 1080.0, closed, btc_baseline_return_pct=5.0)
    assert qm["total_trades"] == 3
    assert qm["wins"] == 2
    assert qm["losses"] == 1
    assert qm["profit_factor"] == round(110.0 / 30.0, 2)
    assert qm["total_return_pct"] == 8.0
    assert qm["alpha_vs_btc_pct"] == 3.0
    # Peak after trade #1 is 1050, drops by 30 to 1020 -> 2.86%
    assert qm["max_drawdown_usdt"] == 30.0
    assert qm["max_drawdown_pct"] == round(30.0 / 1050.0 * 100.0, 2)
    assert qm["sharpe_ratio"] is not None and qm["sharpe_ratio"] > 0
    assert qm["sortino_ratio"] is not None and qm["sortino_ratio"] > 0
    assert qm["calmar_ratio"] == round(8.0 / qm["max_drawdown_pct"], 2)

    # Seed archive candles for BTC baseline & evaluate_portfolio_risk integration
    store = Store(tmp_path / "q.db")
    arch = CandleArchive(store, network="mainnet")
    step = INTERVALS["1h"]
    start = 1_700_000_000_000 // step * step
    as_of = start + 36 * step
    btc_rows = []
    eth_rows = []
    sol_rows = []
    for i in range(36):
        o_ts = start + i * step
        c_ts = o_ts + step - 1
        btc_p = 100.0 + i * 0.5 + math.sin(i * 0.4)
        eth_p = 50.0 + i * 0.25 + 0.6 * math.sin(i * 0.4)
        sol_p = 20.0 + i * 0.1 + 0.3 * math.sin(i * 0.4)
        btc_rows.append([o_ts, str(btc_p), str(btc_p + 1), str(btc_p - 1), str(btc_p), "10", c_ts, "0", 0, "5"])
        eth_rows.append([o_ts, str(eth_p), str(eth_p + 1), str(eth_p - 1), str(eth_p), "10", c_ts, "0", 0, "5"])
        sol_rows.append([o_ts, str(sol_p), str(sol_p + 1), str(sol_p - 1), str(sol_p), "10", c_ts, "0", 0, "5"])
    arch.save("BTCUSDT", "1h", btc_rows, as_of)
    arch.save("ETHUSDT", "1h", eth_rows, as_of)
    arch.save("SOLUSDT", "1h", sol_rows, as_of)

    btc_ret = btc_baseline_return(arch, start_ms=start, now_ms=as_of)
    assert btc_ret is not None and btc_ret > 0
    # Missing start-period coverage returns None rather than silently narrowing the window
    too_early = start - 5 * step
    assert btc_baseline_return(arch, start_ms=too_early, now_ms=as_of) is None
    pr = evaluate_portfolio_risk(arch, ("BTCUSDT", "ETHUSDT", "SOLUSDT"), now_ms=as_of)
    assert pr["turbulence"]["status"] == "ok"


def test_turbulence_drops_stale_asset_and_skips_gapped_candles(tmp_path):
    from lca.portfolio_risk import load_archive_returns

    store = Store(tmp_path / "gap.db")
    arch = CandleArchive(store, network="mainnet")
    step = INTERVALS["1h"]
    start = 1_700_000_000_000 // step * step
    as_of = start + 40 * step
    # Skip index 10 for BTCUSDT -> gap return must NOT be emitted
    rows = []
    for i in range(36):
        if i == 10:
            continue
        o_ts = start + i * step
        c_ts = o_ts + step - 1
        p = 100.0 + i
        rows.append([o_ts, str(p), str(p + 1), str(p - 1), str(p), "10", c_ts, "0", 0, "5"])
    # Save two disjoint blocks (skipping index 10) to simulate a real archive gap
    arch.save("BTCUSDT", "1h", rows[:10], as_of)
    arch.save("BTCUSDT", "1h", rows[10:], as_of)
    rets = load_archive_returns(arch, ("BTCUSDT",), interval="1h", limit=96, now_ms=as_of)["BTCUSDT"]
    # 35 candles with 1 gap => 33 consecutive pairs (index 9->11 skipped)
    assert len(rets) == 33

    # Stale timestamp check: if expected_latest_ts is newer than all candles, turbulence is insufficient_data
    base_rets = _make_returns(35)
    latest_ts = base_rets["BTCUSDT"][-1][0]
    stale_res = compute_turbulence_index(base_rets, expected_latest_ts=latest_ts + step)
    assert stale_res["status"] == "insufficient_data"

    # Unrounded Pearson 0.8498 stays in 0.75x tier (not rounded up to 0.85)
    pen = same_direction_correlation_penalty("ETHUSDT", "LONG", [{"symbol": "BTCUSDT", "direction": "LONG"}], {"ETHUSDT": {"BTCUSDT": 0.8498}})
    assert pen["risk_multiplier"] == 0.75

    # Portfolio multiplier reduces 0.25% budget rather than flooring back to 0.25%
    account = {"cash": 1000.0, "risk_profile": "balanced", "max_risk_pct": 0.25, "max_leverage": 2.0, "fee_bps": 5.0}
    reduced = evaluate_trade_intent(
        {"regime": {"regime": "TRENDING_UP", "risk_multiplier": 1.0}},
        {"entry": 100.0, "stop": 98.0, "target": 106.0, "risk_reward": 3.0},
        account,
        open_positions=[],
        portfolio_risk={"risk_multiplier": 0.5, "block_speculative": False, "turbulence": {"state": "ELEVATED"}},
    )
    assert reduced["approved"] is True
    assert reduced["risk_pct"] == 0.12


def test_portfolio_risk_api_endpoint_and_trader_state(tmp_path):
    db_path = tmp_path / "pr_api.db"
    transport = httpx.MockTransport(lambda _: httpx.Response(503))
    with TestClient(create_app(Settings(db=db_path), transport=transport)) as client:
        res = client.get("/api/risk/portfolio")
        assert res.status_code == 200
        body = res.json()
        assert "turbulence" in body
        assert "quant_metrics" in body
        assert "sleeve_metrics" in body
        assert set(body["sleeve_metrics"]) == {"long_term", "trend", "alt_meme", "high_risk"}

        trader_res = client.get("/api/trader")
        assert trader_res.status_code == 200
        trader_body = trader_res.json()
        assert "quant_metrics" in trader_body
        assert "portfolio_risk" in trader_body
