import asyncio
import json
import time

import httpx
import pytest

from lca.agents import AgentError, Summary, parse_agy_output
from lca.binance import DataError
from lca.decision import plans
from lca.live import LOCAL_LIVE_URL, LiveQuotes, LocalLiveQuotes, parse_mark_update
from lca.live_monitor import LiveMonitor, percentile
from lca.trader import decide_sizing


def test_mark_update_accepts_only_verified_positive_values():
    event = {"e": "markPriceUpdate", "s": "BNBUSDT", "p": "553.12", "E": 12345}
    parsed = parse_mark_update(json.dumps({"data": event}))
    assert parsed == {"symbol": "BNBUSDT", "mark_price": 553.12, "event_at": 12345}
    assert parse_mark_update(json.dumps({"data": {**event, "p": "NaN"}})) is None
    assert parse_mark_update(json.dumps({"data": {**event, "s": "SOLUSDT"}})) is None
    assert parse_mark_update("invalid data") is None


def test_live_quote_retains_timestamp_when_connection_drops():
    feed = LiveQuotes()
    now = time.time_ns() // 1_000_000
    feed.connected = True
    feed.quotes["BNBUSDT"] = {"symbol": "BNBUSDT", "mark_price": 553.12, "event_at": now}
    assert feed.snapshot()["quotes"][-1]["status"] == "live"
    feed.connected = False
    quote = feed.snapshot()["quotes"][-1]
    assert quote["status"] == "stale" and quote["event_at"] == now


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


def test_live_monitor_latency_sequence_gaps_and_csv(tmp_path):
    async def exercise():
        async with httpx.AsyncClient() as http:
            mon = LiveMonitor(http, log_dir=tmp_path, depth_symbols=["BTCUSDT"], latency_window=200)
            base_ms = 1_700_000_000_000
            mon.handle_ticker_batch([
                {"s": "BTCUSDT", "c": "95000.5", "P": "2.45", "q": "1234567890", "E": base_ms - 40},
                {"s": "SOLUSDT", "c": "210.1", "P": "-1.20", "q": "321000000", "E": base_ms - 80},
                {"s": "BTCUSD", "c": "95000", "P": "1.0", "q": "10", "E": base_ms - 10},
            ], received=base_ms)
            mon.handle_mark_batch([
                {"s": "BTCUSDT", "p": "95001.0", "i": "94999.0", "r": "0.0001", "T": base_ms + 3600_000, "E": base_ms - 120},
            ], received=base_ms)

            assert set(mon.symbols) == {"BTCUSDT", "SOLUSDT"}
            stats = mon.public_stats()
            assert stats["latency"]["samples"] == 3
            assert stats["latency"]["p50"] == 80.0
            assert stats["latency"]["p95"] is not None and stats["latency"]["p99"] is not None
            assert percentile([], 0.5) is None

            # Depth continuity: pu matches previous u -> no gap; mismatch -> gap increments
            assert mon.handle_depth_update("BTCUSDT", {"e": "depthUpdate", "U": 100, "u": 105, "pu": 99, "E": base_ms - 20}, base_ms) is False
            assert mon.handle_depth_update("BTCUSDT", {"e": "depthUpdate", "U": 106, "u": 110, "pu": 105, "E": base_ms - 15}, base_ms) is False
            assert mon.handle_depth_update("BTCUSDT", {"e": "depthUpdate", "U": 115, "u": 120, "pu": 112, "E": base_ms - 10}, base_ms) is True
            assert mon.public_stats()["depth_gaps"]["BTCUSDT"] == 1
            assert mon.public_stats()["total_sequence_gaps"] == 1

            # Flush CSV queue via writer task
            writer_task = asyncio.create_task(mon._csv_writer())
            await asyncio.wait_for(mon.csv_queue.join(), timeout=3)
            writer_task.cancel()
            await asyncio.gather(writer_task, return_exceptions=True)

            latest = mon.latest_csv()
            assert latest is not None and latest.exists()
            assert mon.stats["csv_rows"] == 6
            assert mon.csv_file("../secret.csv") is None
            assert mon.csv_file(latest.name) == latest.resolve()

    asyncio.run(exercise())


def test_decide_sizing_respects_risk_profile_and_caps():
    payload = {"snapshot": {"timeframes": {"15m": {"indicators": {"atr14": 100.0, "close": 60000.0}}}}}
    decision = {"confidence": "MEDIUM", "risk_reward": 2.6, "entry": 60000.0, "stop": 59500.0}

    safe_risk, safe_lev = decide_sizing(payload, decision, {"risk_profile": "safe", "max_risk_pct": 0.75, "max_leverage": 2.0})
    bal_risk, bal_lev = decide_sizing(payload, decision, {"risk_profile": "balanced", "max_risk_pct": 1.5, "max_leverage": 3.0})
    agg_risk, agg_lev = decide_sizing(payload, decision, {"risk_profile": "aggressive", "max_risk_pct": 2.5, "max_leverage": 5.0})

    assert safe_risk <= 0.75 and safe_lev <= 2.0
    assert bal_risk == 1.5 and bal_lev == 3.0
    assert agg_risk > bal_risk and agg_risk <= 2.5 and agg_lev <= 5.0


def test_parse_agy_output_structured_and_fallback():
    ok_envelope = json.dumps({
        "status": "SUCCESS",
        "structured_output": {"summary": "Quyết định NO TRADE."},
    })
    assert parse_agy_output(ok_envelope, Summary).summary == "Quyết định NO TRADE."

    stream_ndjson = "\n".join([
        json.dumps({"event": "init", "conversation_id": "c1"}),
        json.dumps({"event": "result", "result": {"status": "SUCCESS", "structured_output": {"summary": "Stream NDJSON OK."}}}),
    ])
    assert parse_agy_output(stream_ndjson, Summary).summary == "Stream NDJSON OK."

    nested_fallback = json.dumps({
        "status": "SUCCESS",
        "response": 'Note {"ignored": {"inner": 1}} then {"summary": "Nested {braces} OK"}',
    })
    assert parse_agy_output(nested_fallback, Summary).summary == "Nested {braces} OK"

    fallback_envelope = json.dumps({
        "status": "SUCCESS",
        "response": '```json\n{"summary": "Fallback JSON"}\n```',
    })
    assert parse_agy_output(fallback_envelope, Summary).summary == "Fallback JSON"

    with pytest.raises(AgentError):
        parse_agy_output(json.dumps({"status": "ERROR"}), Summary)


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
    # Entry LONG = 102, struct_stop = 90 (risk=12), atr_stop = 102 - 4 = 98 (risk=4, vẫn < close 100).
    # 1h.resistance = 104 cho R/R = 2/4 = 0.5 < 1.5 -> bỏ qua, chọn 1h.swing_highs.0 = 109 (R/R = 7/4 = 1.75 >= 1.5).
    result = plans(snap, minimum_rr=1.5)
    assert "long-breakout" in result
    plan = result["long-breakout"]
    assert plan["entry"] == 102.0
    assert plan["stop"] == 98.0
    assert plan["target"] == 109.0
    assert plan["risk_reward"] == pytest.approx(1.75)
    assert "2×ATR14" in plan["stop_logic"]
