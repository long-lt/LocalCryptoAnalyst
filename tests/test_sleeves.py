import httpx
import pytest
from fastapi.testclient import TestClient

from lca.api import create_app
from lca.config import Settings
from lca.risk import evaluate_trade_intent
from lca.sleeves import (
    active_sleeve_symbols,
    compute_sleeve_metrics,
    default_sleeves,
    sleeve_for_symbol,
    validate_sleeves,
)


def test_default_sleeves_balanced_allocation_and_disjoint_symbols():
    sleeves = validate_sleeves(default_sleeves())
    assert sum(cfg["allocation_pct"] for cfg in sleeves.values()) == 100.0
    assert sleeves["long_term"]["allocation_pct"] == 40.0
    assert sleeves["trend"]["allocation_pct"] == 35.0
    assert sleeves["alt_meme"]["allocation_pct"] == 15.0
    assert sleeves["high_risk"]["allocation_pct"] == 10.0
    syms = active_sleeve_symbols(sleeves)
    assert len(syms) == 12
    assert len(set(syms)) == 12
    assert sleeve_for_symbol(sleeves, "1000PEPEUSDT")[0] == "alt_meme"
    assert sleeve_for_symbol(sleeves, "SUIUSDT")[0] == "high_risk"


def test_validate_sleeves_rejects_over_100_pct_and_duplicate_symbols():
    bad_alloc = default_sleeves()
    bad_alloc["high_risk"]["allocation_pct"] = 25.0
    with pytest.raises(ValueError, match="vượt quá 100%"):
        validate_sleeves(bad_alloc)

    dup = default_sleeves()
    dup["trend"]["symbols"].append("BTCUSDT")
    with pytest.raises(ValueError, match="bị trùng"):
        validate_sleeves(dup)

    # Disabling one sleeve allows keeping reserve cash without overlap conflict
    ok_reserve = default_sleeves()
    ok_reserve["high_risk"]["enabled"] = False
    ok_reserve["high_risk"]["symbols"] = ["BTCUSDT"]
    validated = validate_sleeves(ok_reserve)
    metrics = compute_sleeve_metrics(validated, {"cash": 1000.0})
    assert metrics["allocated_pct"] == 90.0
    assert metrics["reserve_pct"] == 10.0
    assert metrics["reserve_capital"] == 100.0


def test_sleeve_risk_isolation_and_independent_circuit_breaker():
    sleeves = default_sleeves()
    account = {"cash": 1000.0, "risk_profile": "balanced", "max_risk_pct": 1.5, "max_leverage": 3.0, "fee_bps": 5.0}
    now_ms = 1_750_000_000_000

    # High-risk sleeve ($100 budget, 5% daily loss limit) loses $6 today -> paused
    closed = [
        {"symbol": "SUIUSDT", "sleeve": "high_risk", "realized_pnl": -6.0, "closed_at": now_ms - 60_000},
    ]
    metrics = compute_sleeve_metrics(sleeves, account, open_positions=[], closed_positions=closed, now_ms=now_ms)
    assert metrics["items"]["high_risk"]["state"] == "PAUSED"
    assert metrics["items"]["high_risk"]["allowed"] is False
    assert metrics["items"]["long_term"]["state"] == "ACTIVE"
    assert metrics["items"]["long_term"]["allowed"] is True

    payload = {"regime": {"regime": "TRENDING_UP", "risk_multiplier": 1.0}}
    decision = {"entry": 100.0, "stop": 98.0, "target": 106.0, "risk_reward": 3.0}

    # Blocked in high_risk sleeve
    hr_res = evaluate_trade_intent(
        payload, decision, account, open_positions=[], now_ms=now_ms,
        sleeve=sleeves["high_risk"], sleeve_state=metrics["items"]["high_risk"],
    )
    assert hr_res["approved"] is False
    assert any("Mạo hiểm" in r for r in hr_res["reasons"])

    # Still approved in long_term sleeve, sized strictly off $400 sleeve capital (1% = $4 risk)
    lt_res = evaluate_trade_intent(
        payload, decision, account, open_positions=[], now_ms=now_ms,
        sleeve=sleeves["long_term"], sleeve_state=metrics["items"]["long_term"],
    )
    assert lt_res["approved"] is True
    assert lt_res["sleeve"] == "long_term"
    assert lt_res["risk_amount"] <= 4.01
    assert lt_res["margin"] <= 400.0

    # long_term blocks HIGH_VOLATILITY while alt_meme allows it (sized off $150 budget)
    hv_payload = {"regime": {"regime": "HIGH_VOLATILITY", "risk_multiplier": 0.5}}
    lt_hv = evaluate_trade_intent(
        hv_payload, decision, account, open_positions=[], now_ms=now_ms,
        sleeve=sleeves["long_term"], sleeve_state=metrics["items"]["long_term"],
    )
    assert lt_hv["approved"] is False
    meme_hv = evaluate_trade_intent(
        hv_payload, decision, account, open_positions=[], now_ms=now_ms,
        sleeve=sleeves["alt_meme"], sleeve_state=metrics["items"]["alt_meme"],
    )
    assert meme_hv["approved"] is True
    assert meme_hv["margin"] <= 150.0


def test_sleeves_api_get_put_and_watchlist_sync(tmp_path):
    db_path = tmp_path / "sleeves.db"
    transport = httpx.MockTransport(lambda _: httpx.Response(503))
    with TestClient(create_app(Settings(db=db_path), transport=transport)) as client:
        initial = client.get("/api/sleeves")
        assert initial.status_code == 200
        body = initial.json()
        assert body["configured"] is False
        assert body["allocated_pct"] == 100.0
        assert body["items"]["long_term"]["allocated_capital"] == 400.0

        updated_cfg = default_sleeves()
        updated_cfg["long_term"]["allocation_pct"] = 45.0
        updated_cfg["high_risk"]["allocation_pct"] = 5.0
        put = client.put("/api/sleeves", json={"sleeves": updated_cfg, "sync_watchlist": True})
        assert put.status_code == 200
        saved = put.json()
        assert saved["configured"] is True
        assert saved["items"]["long_term"]["allocated_capital"] == 450.0
        assert saved["items"]["high_risk"]["allocated_capital"] == 50.0

        # Watchlist synced to all 12 active sleeve symbols
        settings_res = client.get("/api/settings").json()
        assert "1000PEPEUSDT" in settings_res["watchlist_symbols"]
        assert "SUIUSDT" in settings_res["watchlist_symbols"]

        # Reject invalid >100% update
        bad = default_sleeves()
        bad["long_term"]["allocation_pct"] = 90.0
        err = client.put("/api/sleeves", json={"sleeves": bad})
        assert err.status_code == 422


def test_sleeves_edge_cases_rounding_enabled_priority_and_account_caps():
    # Rounding before validation rejects sums that round over 100% or positive values that round to 0
    over_round = default_sleeves()
    over_round["long_term"]["allocation_pct"] = 40.005
    over_round["trend"]["allocation_pct"] = 34.995
    with pytest.raises(ValueError, match="vượt quá 100%"):
        validate_sleeves(over_round)

    tiny_round = default_sleeves()
    tiny_round["high_risk"]["allocation_pct"] = 0.001
    with pytest.raises(ValueError, match="> 0%"):
        validate_sleeves(tiny_round)

    # sleeve_for_symbol prefers enabled sleeve over disabled sleeve with same symbol
    cfg = default_sleeves()
    cfg["long_term"]["enabled"] = False
    cfg["trend"]["symbols"].append("BTCUSDT")
    validated = validate_sleeves(cfg)
    assert sleeve_for_symbol(validated, "BTCUSDT")[0] == "trend"

    # Account caps and integer leverage floor apply to sleeve sizing
    sleeves = default_sleeves()
    sleeves["high_risk"]["max_leverage"] = 3.5
    account = {"cash": 1000.0, "risk_profile": "safe", "max_risk_pct": 0.5, "max_leverage": 3.5, "fee_bps": 5.0}
    metrics = compute_sleeve_metrics(sleeves, account)
    res = evaluate_trade_intent(
        {"regime": {"regime": "TRENDING_UP", "risk_multiplier": 1.0}},
        {"entry": 100.0, "stop": 99.0, "target": 104.0, "risk_reward": 4.0},
        account,
        open_positions=[],
        sleeve=sleeves["high_risk"],
        sleeve_state=metrics["items"]["high_risk"],
    )
    assert res["approved"] is True
    assert res["risk_pct"] <= 0.5
    assert res["leverage"] == 3.0  # floored to integer matching Binance broker

