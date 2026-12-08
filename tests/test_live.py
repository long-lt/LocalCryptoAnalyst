import asyncio
import json
import ssl
import time

import httpx
import pytest

from lca.binance import DataError
from lca.decision import plans
from lca.live import LOCAL_LIVE_URL, LiveQuotes, LocalLiveQuotes, _ws_ssl_context, parse_mark_update
from lca.trader import decide_sizing


def test_mark_update_accepts_only_verified_positive_values():
    event = {"e": "markPriceUpdate", "s": "BNBUSDT", "p": "553.12", "E": 12345}
    parsed = parse_mark_update(json.dumps({"data": event}))
    assert parsed == {"symbol": "BNBUSDT", "mark_price": 553.12, "event_at": 12345}
    assert parse_mark_update(json.dumps({"data": {**event, "p": "NaN"}})) is None
    assert parse_mark_update(json.dumps({"data": {**event, "s": "DOGEUSDT"}})) is None
    assert parse_mark_update(json.dumps({"data": {**event, "s": "DOGEUSDT"}}), allowed_symbols=("DOGEUSDT",)) == {
        "symbol": "DOGEUSDT", "mark_price": 553.12, "event_at": 12345
    }
    assert parse_mark_update("invalid data") is None


def test_live_quote_retains_timestamp_when_connection_drops_and_updates_watchlist():
    feed = LiveQuotes()
    now = time.time_ns() // 1_000_000
    feed.connected = True
    feed.quotes["BNBUSDT"] = {"symbol": "BNBUSDT", "mark_price": 553.12, "event_at": now}
    snap = feed.snapshot()
    bnb_live = next(q for q in snap["quotes"] if q["symbol"] == "BNBUSDT")
    assert bnb_live["status"] == "live"
    assert snap["health"]["connected"] is True
    feed.connected = False
    quote = next(q for q in feed.snapshot()["quotes"] if q["symbol"] == "BNBUSDT")
    assert quote["status"] == "stale" and quote["event_at"] == now

    feed.set_symbols(("BTCUSDT", "SOLUSDT"))
    assert feed.symbols == ("BTCUSDT", "SOLUSDT")
    assert "BNBUSDT" not in feed.quotes
    assert "solusdt@markPrice@1s" in feed.stream_url()


def test_local_live_consumer_rejects_an_old_event_even_if_marked_live():
    now = time.time_ns() // 1_000_000
    quote = {"symbol": "BNBUSDT", "mark_price": 553.12, "event_at": now, "status": "live"}

    def handler(request):
        assert str(request.url) == LOCAL_LIVE_URL
        return httpx.Response(200, json={"quotes": [quote]})

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            feed = LocalLiveQuotes(http)
            assert (await feed.mark_quote("BNBUSDT"))["mark_price"] == 553.12
            quote["event_at"] = now - 11_000
            with pytest.raises(DataError, match="đã cũ"):
                await feed.mark_quote("BNBUSDT")

    asyncio.run(exercise())


def test_decide_sizing_respects_risk_profile_and_caps():
    payload = {"regime": {"regime": "TRENDING_UP", "risk_multiplier": 1.0},
               "snapshot": {"timeframes": {"15m": {"indicators": {"atr14": 100.0, "close": 60000.0}}}}}
    decision = {"confidence": "MEDIUM", "risk_reward": 2.6, "entry": 60000.0, "stop": 59500.0}

    safe_risk, safe_lev = decide_sizing(payload, decision, {"risk_profile": "safe", "max_risk_pct": 0.75, "max_leverage": 2.0})
    bal_risk, bal_lev = decide_sizing(payload, decision, {"risk_profile": "balanced", "max_risk_pct": 1.5, "max_leverage": 3.0})
    agg_risk, agg_lev = decide_sizing(payload, decision, {"risk_profile": "aggressive", "max_risk_pct": 2.5, "max_leverage": 5.0})

    assert safe_risk <= 0.75 and safe_lev <= 2.0
    assert bal_risk == 1.5 and bal_lev == 3.0
    assert agg_risk > bal_risk and agg_risk <= 2.5 and agg_lev <= 5.0


def test_plans_picks_nearest_target_meeting_rr_and_tightens_sl_by_atr():
    snap = {
        "timeframes": {
            "15m": {
                "last_closed_at": 900_000,
                "indicators": {"close": 100.0, "support": 90.0, "resistance": 102.0, "atr14": 2.0},
                "structure": {"swing_highs": [], "swing_lows": []},
            },
            "1h": {
                "last_closed_at": 3_600_000,
                "indicators": {"close": 100.0, "support": 88.0, "resistance": 104.0},
                "structure": {"swing_highs": [{"price": 109.0}], "swing_lows": []},
            },
        },
    }
    result = plans(snap, minimum_rr=1.5)
    assert "long-breakout" in result
    plan = result["long-breakout"]
    assert plan["entry"] == 102.0
    assert plan["stop"] == 98.0
    assert plan["target"] == 109.0
    assert plan["risk_reward"] == pytest.approx(1.75)
    assert "2×ATR14" in plan["stop_logic"]


def test_ws_ssl_context_requires_certificate_verification():
    ctx = _ws_ssl_context()
    assert isinstance(ctx, ssl.SSLContext)
    assert ctx.verify_mode == ssl.CERT_REQUIRED


def test_live_quotes_rest_fallback_populates_and_recovers():
    class StubBinance:
        def __init__(self):
            self.fail = False

        async def get(self, route, ttl=0, **params):
            assert route == "/fapi/v1/premiumIndex"
            if self.fail:
                raise DataError("Binance timeout")
            return [
                {"symbol": "BTCUSDT", "markPrice": "52000.5", "time": time.time_ns() // 1_000_000},
                {"symbol": "ETHUSDT", "markPrice": "1566.4"},
                {"symbol": "IGNOREDUSDT", "markPrice": "10.0"},
            ]

    async def exercise():
        stub = StubBinance()
        feed = LiveQuotes(symbols=("BTCUSDT", "ETHUSDT"), binance=stub)
        ok = await feed.poll_rest_once()
        assert ok is True
        snap = feed.snapshot()
        assert snap["source"] == "Binance USDⓈ-M REST Fallback"
        assert snap["health"]["connected"] is True
        assert snap["health"]["transport"] == "rest_fallback"
        by_sym = {q["symbol"]: q for q in snap["quotes"]}
        assert by_sym["BTCUSDT"]["status"] == "live" and by_sym["BTCUSDT"]["mark_price"] == 52000.5
        assert by_sym["ETHUSDT"]["status"] == "live" and by_sym["ETHUSDT"]["mark_price"] == 1566.4

        stub.fail = True
        assert await feed.poll_rest_once() is False
        assert feed.snapshot()["health"]["connected"] is False
        assert feed.snapshot()["health"]["transport"] == "disconnected"

    asyncio.run(exercise())
