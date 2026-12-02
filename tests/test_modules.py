import asyncio
from copy import deepcopy
import json
import sqlite3
import time
from types import SimpleNamespace

import httpx
import pytest

from lca.agents import Ollama, Review, Thesis
from lca.backtest import metrics
from lca.binance import Binance, DataError, INTERVALS
from lca.config import Settings
from lca.decision import decide, plans
from lca.futures import futures_snapshot
from lca.indicators import Candle
from lca.monitor import run_cycle
from lca.notifications import Telegram
from lca.scanner import Scanner
from lca.store import Store
from lca.trader import EntryBlocked, Trader, TraderConfigRequest


def _snapshot(close, support=98.0, resistance=102.0, macro_res=120.0, macro_sup=80.0):
    micro = {
        "last_closed_at": 900_000,
        "indicators": {"close": close, "support": support, "resistance": resistance},
        "structure": {"swing_highs": [], "swing_lows": []},
    }
    macro = deepcopy(micro)
    macro["indicators"].update(support=macro_sup, resistance=macro_res)
    return {"symbol": "BTCUSDT", "as_of": 900_010, "timeframes": {"15m": micro, "4h": macro}}


def test_plans_support_both_pre_breakout_and_post_breakout_retest():
    inside = plans(_snapshot(close=101.0), minimum_rr=1.5)
    assert "long-breakout" in inside and inside["long-breakout"]["entry"] == 102.0
    assert "short-breakout" in inside and inside["short-breakout"]["entry"] == 98.0
    assert inside["long-breakout"]["confirmation_at"] == 1_800_000
    assert inside["long-breakout"]["expires_at"] == 2_700_000

    broken_up = plans(_snapshot(close=104.0), minimum_rr=1.5)
    assert "long-retest" in broken_up
    assert broken_up["long-retest"]["entry"] == 102.0
    assert broken_up["long-retest"]["target"] == 120.0
    assert "long-breakout" not in broken_up

    broken_down = plans(_snapshot(close=96.0), minimum_rr=1.5)
    assert "short-retest" in broken_down
    assert broken_down["short-retest"]["entry"] == 98.0
    assert broken_down["short-retest"]["target"] == 80.0

    low_rr = plans(_snapshot(close=101.0, macro_res=104.0, macro_sup=96.0), minimum_rr=2.0)
    assert low_rr == {}


@pytest.mark.parametrize(("configured", "regime", "expected"), [
    (1.0, "TRENDING_UP", 108.0), (1.5, "TRENDING_UP", 108.0),
    (1.0, "HIGH_VOLATILITY", 109.5), (2.0, "HIGH_VOLATILITY", 110.0),
])
def test_plans_apply_rr_floor_before_selecting_tp(configured, regime, expected):
    snapshot = _snapshot(close=101.0)
    # Entry 102 and stop 98 give these targets 1.25R, 1.5R, 1.875R and 2R.
    snapshot["timeframes"]["4h"]["structure"]["swing_highs"] = [
        {"price": target} for target in (107.0, 108.0, 109.5, 110.0)
    ]
    assert plans(snapshot, configured, regime)["long-breakout"]["target"] == expected


def test_futures_flags_unusual_funding_crossed_book_and_stale_oi():
    as_of = 1_700_000_100_000
    candles = [
        Candle(as_of - 2 * 900_000, as_of - 900_001, 100, 102, 99, 101, 50, 25),
        Candle(as_of - 900_000, as_of - 1, 101, 103, 100, 102, 100, 70),
    ]

    class FakeClient:
        async def clock(self):
            return as_of

        async def get(self, route, **params):
            if route == "/fapi/v1/premiumIndex":
                return {"time": as_of, "lastFundingRate": "0.0012", "markPrice": "102", "nextFundingTime": as_of + 3600_000}
            if route == "/fapi/v1/fundingRate":
                return [{"fundingRate": "0.0001", "fundingTime": as_of - i * 28_800_000} for i in range(1, 6)]
            if route == "/fapi/v1/openInterest":
                return {"time": as_of, "openInterest": "5000"}
            if route == "/futures/data/openInterestHist":
                return [{"sumOpenInterest": "4500", "timestamp": as_of - 90 * 60_000}]
            if route == "/fapi/v1/depth":
                return {"T": as_of, "bids": [["105", "10"]], "asks": [["104", "10"]]}
            raise AssertionError(route)

    snap = asyncio.run(futures_snapshot(FakeClient(), "BTCUSDT", as_of, candles))
    assert snap["funding"]["unusual"] is True
    assert snap["funding"]["crowding_proxy"] == "POSITIVE"
    assert "oi_history" in snap["issues"] and "cũ" in snap["issues"]["oi_history"]
    assert "order_book" in snap["issues"] and "crossed" in snap["issues"]["order_book"]
    assert snap["taker"]["buy_share"] == pytest.approx(0.7)


def test_binance_rate_limit_pauses_subsequent_requests():
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(429, headers={"Retry-After": "30"}, json={"msg": "Too many requests"})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            client = Binance(http, min_interval=0)
            with pytest.raises(DataError, match="HTTP 429"):
                await client.get("/fapi/v1/time")
            with pytest.raises(DataError, match="giới hạn yêu cầu"):
                await client.get("/fapi/v1/time")

    asyncio.run(run())
    assert calls == 1


def test_scanner_filters_volume_ranks_and_records_excluded(tmp_path):
    store = Store(tmp_path / "scan.sqlite3")
    universe = {
        "BTCUSDT": {"symbol": "BTCUSDT", "quoteAsset": "USDT"},
        "ETHUSDT": {"symbol": "ETHUSDT", "quoteAsset": "USDT"},
        "BNBUSDT": {"symbol": "BNBUSDT", "quoteAsset": "USDT"},
        "SOLUSDT": {"symbol": "SOLUSDT", "quoteAsset": "USDT"},
    }
    ticker_requests = []

    async def get_tickers(route, *, symbol, **params):
        ticker_requests.append(symbol)
        volumes = {"BTCUSDT": "50000000", "ETHUSDT": "30000000",
                   "BNBUSDT": "1000", "SOLUSDT": "1000000000"}
        return {"symbol": symbol, "quoteVolume": volumes[symbol]}

    async def fake_snapshot(symbol, universe=None):
        if symbol == "ETHUSDT":
            raise DataError("Dữ liệu 15m bị hổng")
        frame = {
            "last_closed_at": 900_000,
            "indicators": {"trend": "BULLISH", "rsi14": 65.0, "close": 105.0,
                           "resistance": 102.0, "support": 98.0, "volume_ratio": 2.0, "atr14": 1.5},
            "structure": {"events": [{"kind": "BOS", "time": 900_000}]},
        }
        return {
            "symbol": symbol, "as_of": 900_010,
            "timeframes": {"15m": frame, "1h": frame, "4h": frame, "1d": frame},
            "futures": {"taker": {"buy_share": 0.7}, "oi_context": {"oi_change": 0.02},
                        "funding": {"unusual": False}, "issues": {}},
        }

    market = SimpleNamespace(
        universe=lambda: asyncio.sleep(0, result=universe),
        client=SimpleNamespace(get=get_tickers),
        snapshot=fake_snapshot,
    )
    scanner = Scanner(market, pipeline=None, telegram=None, store=store)
    result = asyncio.run(scanner.scan(Settings(scan_min_quote_volume=10_000_000, scan_ai_limit=0)))
    assert ticker_requests == ["BTCUSDT", "ETHUSDT", "BNBUSDT"]
    assert result["eligible"] == 2
    assert len(result["ranking"]) == 1 and result["ranking"][0]["symbol"] == "BTCUSDT"
    assert result["ranking"][0]["breakout"] is True
    assert result["excluded"] == [{"symbol": "ETHUSDT", "reason": "Dữ liệu 15m bị hổng"}]


def test_store_compresses_payload_and_reads_legacy_text(tmp_path):
    db_path = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(db_path) as db:
        db.executescript("""
            CREATE TABLE records (
                id TEXT PRIMARY KEY, kind TEXT NOT NULL, symbol TEXT NOT NULL,
                created_at INTEGER NOT NULL, payload TEXT NOT NULL
            );
        """)
        legacy_payload = {"symbol": "BTCUSDT", "decision": {"direction": "LONG"}, "candles": list(range(200))}
        db.execute("INSERT INTO records VALUES (?, ?, ?, ?, ?)", (
            "legacy1", "analysis", "BTCUSDT", 1000, json.dumps(legacy_payload),
        ))

    store = Store(db_path)
    legacy_row = store.get("legacy1")
    assert legacy_row["payload"]["decision"]["direction"] == "LONG"

    big_payload = {"symbol": "ETHUSDT", "decision": {"direction": "NO TRADE"}, "candles": [{"c": i} for i in range(500)]}
    new_id = store.save("analysis", "ETHUSDT", big_payload)
    with sqlite3.connect(db_path) as db:
        raw_stored = db.execute("SELECT payload FROM records WHERE id=?", (new_id,)).fetchone()[0]
    assert isinstance(raw_stored, bytes)
    assert len(raw_stored) < len(json.dumps(big_payload).encode("utf-8")) * 0.4
    assert store.get(new_id)["payload"] == big_payload

    hist = store.history("analysis", 10)
    by_id = {row["id"]: row["decision"] for row in hist}
    assert by_id == {"legacy1": "LONG", new_id: "NO TRADE"}


def test_backtest_metrics_clamps_drawdown_on_negative_equity():
    curve = [{"at": 0, "equity": 1000.0}, {"at": 1, "equity": 1200.0}, {"at": 2, "equity": -300.0}]
    m = metrics([], curve, INTERVALS["1h"], 1000.0)
    assert m["max_drawdown"] == 1.0


def test_evidence_schema_enum_and_plan_evidence_acceptance(tmp_path):
    captured = {}

    def handler(request):
        captured["body"] = json.loads(request.content)
        reply = {
            "direction": "LONG", "plan_id": "long-breakout", "thesis": "Breakout",
            "supporting_evidence": ["15m.indicators", "1d.structure"],
            "counter_thesis": "Khung lớn giảm", "activation": "Đóng trên cản",
            "invalidation": "Thủng hỗ trợ", "confidence": "MEDIUM",
        }
        return httpx.Response(200, json={"done": True, "message": {"content": json.dumps(reply)}})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            return await Ollama(http).chat(
                Settings(db=tmp_path / "model.sqlite3"), Thesis, "sys",
                {"evidence_ids": ["15m.indicators", "1d.structure"]},
            )

    thesis = asyncio.run(run())
    assert thesis.direction == "LONG"
    assert captured["body"]["format"]["properties"]["supporting_evidence"]["items"]["enum"] == [
        "15m.indicators", "1d.structure",
    ]

    plan_thesis = Thesis(
        direction="LONG", plan_id="long-breakout", thesis="Breakout",
        supporting_evidence=["15m.resistance", "1d.swing_highs.2"],
        counter_thesis="Khung lớn giảm", activation="Đóng trên cản",
        invalidation="Thủng hỗ trợ", confidence="MEDIUM",
    )
    review = Review(verdict="ACCEPT", blocking_issues=[], non_blocking_issues=[],
                    counter_thesis="Cẩn thận volume", corrections=[])
    proposals = {"long-breakout": {"direction": "LONG", "entry": 102.0, "stop": 98.0, "target": 120.0,
                                   "risk_reward": 4.5, "evidence": ["15m.resistance", "15m.support", "1d.swing_highs.2"]}}
    ok = decide(plan_thesis, review, proposals, {"15m.indicators", "1d.structure"})
    assert ok["direction"] == "LONG"

    fake_thesis = plan_thesis.model_copy(update={"supporting_evidence": ["15m.resistance", "1d.fake_level"]})
    blocked = decide(fake_thesis, review, proposals, {"15m.indicators", "1d.structure"})
    assert blocked["direction"] == "NO TRADE"


def test_telegram_format_includes_entry_sl_tp_rr_for_trade_signal(tmp_path):
    store = Store(tmp_path / "tg.sqlite3")
    tg = Telegram(None, store)
    text = tg.format_analysis({
        "symbol": "BTCUSDT",
        "snapshot": {"timeframes": {"15m": {"indicators": {"close": 61500.0}}}},
        "attempts": [{"reviewer": {"verdict": "ACCEPT"}}],
        "decision": {
            "direction": "LONG", "entry": 62000.0, "stop": 61200.0, "target": 64000.0,
            "risk_reward": 2.5, "confidence": "MEDIUM",
            "stop_logic": "Mức cấu trúc 15m.support", "target_logic": "Mức cấu trúc gần nhất 4h.resistance",
            "risk": {"fraction_of_entry": 0.0129},
            "entry_condition": "Nến 15m kế tiếp đóng trên 62000",
            "invalidation": "Giá ≤ 61200", "expires_at": 1795785300000,
        },
    })
    assert "BTCUSDT | LONG" in text
    assert "<code>62,000</code>" in text
    assert "<code>61,200</code>" in text
    assert "<code>64,000</code>" in text
    assert "<code>2.50</code>" in text


def test_telegram_auto_subscribes_on_start_unsubscribes_on_stop_and_broadcasts(tmp_path):
    store = Store(tmp_path / "tg_sub.sqlite3")
    sent = []
    updates_queue = [
        [
            {"update_id": 1, "message": {"chat": {"id": 1001, "type": "private", "username": "user1", "first_name": "User One"}, "text": "/start"}},
            {"update_id": 2, "message": {"chat": {"id": 1002, "type": "private", "username": "user2", "first_name": "User Two"}, "text": "/start"}},
        ],
        [
            {"update_id": 3, "message": {"chat": {"id": 1002, "type": "private", "username": "user2", "first_name": "User Two"}, "text": "/stop"}},
        ],
    ]

    def handler(request):
        if request.url.path.endswith("/getUpdates"):
            batch = updates_queue.pop(0) if updates_queue else []
            return httpx.Response(200, json={"ok": True, "result": batch})
        if request.url.path.endswith("/sendMessage"):
            sent.append(json.loads(request.content))
            return httpx.Response(200, json={"ok": True})
        raise AssertionError(request.url)

    async def run():
        settings = Settings(telegram_token="123:abc", telegram_chat_id="")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            tg = Telegram(http, store)
            st1 = await tg.publish(settings, "BTCUSDT", "src1", "Tin hieu 1")
            st2 = await tg.publish(settings, "BTCUSDT", "src2", "Tin hieu 2")
            return st1, st2

    st1, st2 = asyncio.run(run())
    assert st1 == "sent" and st2 == "sent"
    broadcast1 = [m["chat_id"] for m in sent if m["text"] == "Tin hieu 1"]
    broadcast2 = [m["chat_id"] for m in sent if m["text"] == "Tin hieu 2"]
    assert set(broadcast1) == {"1001", "1002"}
    assert broadcast2 == ["1001"]
    users = {u["chat_id"]: u for u in store.list_subscribers()}
    assert users["1001"]["active"] is True and users["1002"]["active"] is False

    # Khi bật lại người bạn hoặc switch Bật tất cả trên Web -> phải gửi đầy đủ cho cả 2
    store.set_all_subscribers_active(True)
    async def run_all():
        settings = Settings(telegram_token="123:abc", telegram_chat_id="1001")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            tg = Telegram(http, store)
            st3 = await tg.publish(settings, "BTCUSDT", "src3", "Tin hieu 3")
            store.set_all_subscribers_active(False)
            st4 = await tg.publish(settings, "BTCUSDT", "src4", "Tin hieu 4")
            return st3, st4

    st3, st4 = asyncio.run(run_all())
    assert st3 == "sent" and st4 == "filtered"
    broadcast3 = [m["chat_id"] for m in sent if m["text"] == "Tin hieu 3"]
    broadcast4 = [m["chat_id"] for m in sent if m["text"] == "Tin hieu 4"]
    assert set(broadcast3) == {"1001", "1002"}
    assert broadcast4 == []

    # Kiểm tra tách riêng 2 loại noti: user 1001 chỉ nhận Trader, user 1002 chỉ nhận Phân tích
    store.set_subscriber_active("1001", notify_analysis=False, notify_trader=True)
    store.set_subscriber_active("1002", notify_analysis=True, notify_trader=False)
    async def run_channels():
        settings = Settings(telegram_token="123:abc", telegram_chat_id="1001")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            tg = Telegram(http, store)
            st_a = await tg.publish(settings, "BTCUSDT", "src_a", "Noti Phan tich", channel="analysis")
            st_t = await tg.publish(settings, "BTCUSDT", "src_t", "Noti Trader", channel="trader")
            return st_a, st_t

    st_a, st_t = asyncio.run(run_channels())
    assert st_a == "sent" and st_t == "sent"
    assert [m["chat_id"] for m in sent if m["text"] == "Noti Phan tich"] == ["1002"]
    assert [m["chat_id"] for m in sent if m["text"] == "Noti Trader"] == ["1001"]


def _trade_signal(direction="LONG", kind="breakout", target=None, confirmation=900_000):
    sign = 1 if direction == "LONG" else -1
    return {"direction": direction, "entry": 100.0, "stop": 100.0 - 2 * sign,
            "target": target if target is not None else 100.0 + 6 * sign,
            "risk_reward": 3.0, "confidence": "MEDIUM", "trigger_kind": kind,
            "confirmation_at": confirmation, "expires_at": confirmation + 900_000}


class _TradeBinance:
    def __init__(self, now=900_001, low=99, high=101, close=101, prices=(100,), event_at=None):
        self.now, self.low, self.high, self.close = now, low, high, close
        self.prices = iter(prices)
        self.event_at = now if event_at is None else event_at
        self.candle_calls = 0

    async def clock(self):
        return self.now

    async def candles(self, symbol, interval, *, limit, startTime, endTime):
        self.candle_calls += 1
        assert interval == "15m" and limit == 1 and endTime - startTime == 899_999
        return [[startTime, self.close, self.high, self.low, self.close, 1, endTime, 0, 0, 0]]

    async def mark_quote(self, symbol):
        return {"mark_price": next(self.prices), "event_at": self.event_at}


def test_trader_opens_from_analysis_and_auto_triggers_tp(tmp_path):
    store = Store(tmp_path / "trader.sqlite3")
    analysis_id = store.save("analysis", "BTCUSDT", {
        "symbol": "BTCUSDT",
        "regime": {"regime": "TRENDING_UP", "risk_multiplier": 1.0},
        "snapshot": {"timeframes": {"15m": {"indicators": {"close": 100.0, "atr14": 1.0}}}},
        "decision": _trade_signal(),
    })
    binance = _TradeBinance(prices=(100, 103, 107))
    trader = Trader(binance, store, live_quotes=binance)

    async def run():
        await trader.configure(TraderConfigRequest(initial_capital=5000.0, reset_wallet=True))
        pos = await trader.open_from_analysis(analysis_id, force=True)
        # MEDIUM + R/R 3.0 + low vol -> AI chọn risk 1.5%, leverage 3x
        assert pos["leverage"] == 3.0
        assert pos["quantity"] == pytest.approx(5000.0 * 0.015 / 2.0)
        mid = await trader.state(execute=True)
        assert len(mid["open_positions"]) == 1 and mid["open_positions"][0]["unrealized_pnl"] > 0
        end = await trader.state(execute=True)
        return end

    final = asyncio.run(run())
    assert final["open_positions"] == []
    assert len(final["closed_positions"]) == 1
    assert final["closed_positions"][0]["close_reason"] == "TP"
    assert final["closed_positions"][0]["realized_pnl"] > 220.0
    assert final["account"]["cash"] > 5220.0


def test_monitor_only_analyzes_selected_three_symbols(tmp_path):
    allowed = ("BTCUSDT", "ETHUSDT", "BNBUSDT")
    universe = dict.fromkeys((*allowed, *(f"COIN{i:02d}USDT" for i in range(30))))
    analyzed = []

    async def analyze(symbol, settings, *, universe, periodic):
        analyzed.append(symbol)
        assert periodic
        assert settings.ollama_model == "other:8b" and settings.min_rr == 1.5
        return {"decision": {"direction": "NO TRADE"}, "plans": {},
                "snapshot": _snapshot(100), "attempts": [{"reviewer": {"verdict": "ACCEPT"}}]}

    market = SimpleNamespace(universe=lambda: asyncio.sleep(0, result=universe))
    settings = Settings(db=tmp_path / "monitor.db", ollama_model="other:8b", min_rr=1)
    result = asyncio.run(run_cycle(None, Store(settings.db), market,
                                   SimpleNamespace(analyze=analyze), None, settings))
    assert analyzed == list(allowed)
    assert result["scanned"] == result["analyzed"] == 3
    assert result["candidates"] == result["pending"] == 0


def test_paper_high_volatility_rechecks_rr_at_mark_and_can_retry(tmp_path):
    store = Store(tmp_path / "paper.db")
    binance = _TradeBinance(prices=(101, 100))
    trader = Trader(binance, store, live_quotes=binance)
    record_id = store.save("analysis", "ETHUSDT", {
        "regime": {"regime": "HIGH_VOLATILITY"},
        "decision": _trade_signal(target=106),
    })
    with pytest.raises(EntryBlocked, match="1.8") as err:
        asyncio.run(trader.open_from_analysis(record_id))
    assert not err.value.terminal
    assert asyncio.run(trader.open_from_analysis(record_id))["risk_reward"] == 3


def test_auto_trade_checks_reward_and_risk_from_prices(tmp_path):
    settings = Settings(db=tmp_path / "auto.sqlite3", min_rr=1)
    store = Store(settings.db)
    binance = _TradeBinance(close=99, prices=(99.9, 100))
    trader = Trader(binance, store, live_quotes=binance)
    threshold = store.save("analysis", "ETHUSDT", {
        "regime": {"regime": "TRENDING_DOWN", "risk_multiplier": 1.0},
        "decision": _trade_signal("SHORT", target=97),
    })
    # The valid fill for a short can move away from the trigger and make reward/risk worse.
    with pytest.raises(EntryBlocked, match="R/R tại giá vào"):
        asyncio.run(trader.open_from_analysis(threshold, settings=settings))
    opened = asyncio.run(trader.open_from_analysis(threshold, settings=settings))
    assert opened["analysis_id"] == threshold and opened["risk_reward"] == 1.5
    assert [item["symbol"] for item in store.list_positions(status="OPEN")] == ["ETHUSDT"]


@pytest.mark.parametrize(("clock", "prices", "event_at", "kind", "reason"), [
    (899_999, (101,), None, "breakout", "chờ nến xác nhận"),
    (1_800_000, (101,), None, "breakout", "hết hạn"),
    (900_001, (99.5,), None, "breakout", "chờ giá live chạm mức phá vỡ"),
    (900_001, (98.5,), None, "retest", "chờ giá live vào vùng kích hoạt"),
    (900_001, (98.0,), None, "retest", "chạm mức dừng lỗ"),
    (900_001, (101,), 800_000, "breakout", "live chưa hợp lệ hoặc đã cũ"),
    (900_001, (101,), 899_999, "breakout", "live chưa hợp lệ hoặc đã cũ"),
    (900_001, (101,), 900_002, "breakout", "live chưa hợp lệ hoặc đã cũ"),
])
def test_trader_blocks_untriggered_invalidated_and_expired_signals(tmp_path, clock, prices, event_at, kind, reason):
    store = Store(tmp_path / "blocked.sqlite3")
    binance = _TradeBinance(now=clock, prices=prices, event_at=event_at)
    trader = Trader(binance, store, live_quotes=binance)
    signal = store.save("analysis", "BTCUSDT", {"decision": _trade_signal(kind=kind)})
    with pytest.raises(EntryBlocked, match=reason):
        asyncio.run(trader.open_from_analysis(signal, force=True))
    assert store.list_positions() == []
    if clock < 900_000:
        assert binance.candle_calls == 0 and next(binance.prices) == 101


@pytest.mark.parametrize(("kind", "low", "close"), [
    ("breakout", 99, 100),
    ("retest", 100.5, 101),
    ("pullback", 98, 101),
    ("pullback", 99, 99.2),
])
def test_trader_requires_the_correct_closed_candle_before_getting_mark(tmp_path, kind, low, close):
    store = Store(tmp_path / "candle.sqlite3")
    signal = store.save("analysis", "BTCUSDT", {"decision": _trade_signal(kind=kind)})
    binance = _TradeBinance(low=low, close=close, prices=(101,))
    trader = Trader(binance, store, live_quotes=binance)

    with pytest.raises(EntryBlocked, match="Nến xác nhận 15m đóng") as blocked:
        asyncio.run(trader.open_from_analysis(signal))
    assert blocked.value.terminal
    assert next(binance.prices) == 101 and not store.list_positions()


def test_pending_orders_open_once_and_record_actual_fill(tmp_path):
    settings = Settings(db=tmp_path / "pending.sqlite3")
    store = Store(settings.db)
    confirmation = (time.time_ns() // 1_000_000) // 900_000 * 900_000
    decision = _trade_signal(kind="retest", confirmation=confirmation)
    signal = store.save("analysis", "BTCUSDT", {
        "regime": {"regime": "TRENDING_UP", "risk_multiplier": 1.0},
        "decision": decision,
    })
    store.save("analysis", "BTCUSDT", {
        "regime": {"regime": "TRENDING_UP", "risk_multiplier": 1.0},
        "decision": _trade_signal(confirmation=confirmation + 900_000),
    })
    binance = _TradeBinance(now=confirmation + 1, prices=(100.5,))
    trader = Trader(binance, store, live_quotes=binance)

    async def run():
        await trader.process_pending(settings)
        positions = store.list_positions()
        assert len(positions) == 1
        position = positions[0]
        assert position["analysis_id"] == signal
        assert position["entry"] == 100.5
        assert position["confirmation_at"] == confirmation
        assert position["confirmation_close"] == 101
        assert position["mark_event_at"] == confirmation + 1
        assert position["confirmation_at"] <= position["mark_event_at"] <= position["opened_at"]
        assert position["risk_reward"] == pytest.approx((106 - 100.5) / (100.5 - 98))
        await trader.close_position(position["id"], exit_price=102)
        await Trader(binance, store, live_quotes=binance).process_pending(settings)
        assert len(store.list_positions()) == 1

    asyncio.run(run())


def test_trader_refuses_stale_live_price(tmp_path):
    store = Store(tmp_path / "old-quote.sqlite3")
    signal = store.save("analysis", "BNBUSDT", {"decision": _trade_signal()})
    binance = _TradeBinance(now=920_000, event_at=900_000)
    trader = Trader(binance, store, live_quotes=binance)
    with pytest.raises(EntryBlocked, match="live chưa hợp lệ hoặc đã cũ"):
        asyncio.run(trader.open_from_analysis(signal))
    assert not store.list_positions()



