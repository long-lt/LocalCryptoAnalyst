import asyncio
from html.parser import HTMLParser
import json
import time

import httpx
import pytest

from lca.config import Settings
from lca.decision import decide_deterministic, plans, signal_quality
from lca.funding import reconcile_wallet
from lca.notifications import Telegram, _fmt_price
from lca.store import Store
from lca.trader import Trader, TraderConfigRequest
from lca.trader_backup import TraderBackup
from test_modules import _TradeBinance


class _TagBalanceChecker(HTMLParser):
    def __init__(self):
        super().__init__()
        self.stack = []

    def handle_starttag(self, tag, attrs):
        self.stack.append(tag)

    def handle_endtag(self, tag):
        assert self.stack and self.stack[-1] == tag, f"Unbalanced HTML tag </{tag}>; stack={self.stack}"
        self.stack.pop()


def _assert_valid_telegram_html(text: str):
    assert len(text) <= 4000
    assert "<text>" not in text and "</text>" not in text
    parser = _TagBalanceChecker()
    parser.feed(text)
    parser.close()
    assert parser.stack == [], f"Unclosed HTML tags: {parser.stack}"


def _sample_analysis_result(symbol="BTCUSDT", direction="SHORT", *, as_of=900_000):
    sign = 1 if direction == "LONG" else -1
    trend = "BULLISH" if direction == "LONG" else "BEARISH"
    regime = "TRENDING_UP" if direction == "LONG" else "TRENDING_DOWN"
    entry = 53071.9 if direction == "SHORT" else 62000.0
    stop = 53600.0 if direction == "SHORT" else 61200.0
    tp1 = 52543.8 if direction == "SHORT" else 62800.0
    tp2 = 51500.0 if direction == "SHORT" else 64400.0
    mark = 53110.0 if direction == "SHORT" else 61950.0
    frames = {
        tf: {
            "last_closed_at": as_of,
            "indicators": {
                "close": mark,
                "trend": trend,
                "rsi14": 44.0 if direction == "SHORT" else 56.0,
                "atr14": 250.0,
                "support": 52400.0,
                "resistance": 53700.0,
            },
            "structure": {"bias": "DOWNTREND" if direction == "SHORT" else "UPTREND", "swing_highs": [], "swing_lows": []},
        }
        for tf in ("1d", "4h", "1h", "15m")
    }
    return {
        "id": "sig-test-001",
        "symbol": symbol,
        "decision_mode": "deterministic",
        "timeframes": ("1d", "4h", "1h", "15m"),
        "policy": {"min_rr": 1.5, "trading_style": "intraday"},
        "regime": {"regime": regime, "tradable": True, "risk_multiplier": 1.0},
        "forecast": {"timeframe": "1h", "horizon": 4, "p10_pct": -1.4, "p90_pct": 1.4},
        "snapshot": {
            "timeframes": frames,
            "futures": {
                "funding": {"rate": 0.0001, "mark_price": mark, "unusual": False},
                "oi_context": {"oi_change": 0.025},
                "taker": {"buy_share": 0.42 if direction == "SHORT" else 0.58},
            },
        },
        "attempts": [],
        "decision": {
            "direction": direction,
            "plan_id": f"{direction.lower()}-pullback",
            "trigger_kind": "pullback",
            "entry": entry,
            "stop": stop,
            "target": tp2,
            "tp1": tp1,
            "tp2": tp2,
            "risk_reward": abs(tp2 - entry) / abs(entry - stop),
            "confidence": "MEDIUM",
            "entry_condition": f"Nến 15m đóng {'dưới' if sign < 0 else 'trên'} {entry:g} & giữ cấu trúc <test>",
            "invalidation": f"Giá live >= {stop:g} hoặc hết hạn",
            "confirmation_at": as_of,
            "expires_at": as_of + 900_000,
            "decision_source": "deterministic",
        },
    }


def test_plans_populate_real_tp1_and_tp2_for_long_and_short():
    frames_common = {
        "last_closed_at": 900_000,
        "indicators": {"close": 101.0, "support": 98.0, "resistance": 102.0, "atr14": 0.5, "ema20": 100.5, "rsi14": 50.0, "trend": "BULLISH"},
        "structure": {"swing_highs": [{"price": 106.5}, {"price": 110.0}], "swing_lows": [{"price": 94.0}]},
    }
    snap = {
        "symbol": "BTCUSDT",
        "as_of": 900_010,
        "timeframes": {
            "15m": frames_common,
            "1h": {**frames_common, "indicators": {**frames_common["indicators"], "support": 95.0, "resistance": 108.0}},
            "4h": {**frames_common, "indicators": {**frames_common["indicators"], "support": 90.0, "resistance": 112.0}},
        },
    }
    p = plans(snap, minimum_rr=1.5)
    assert "long-breakout" in p
    lb = p["long-breakout"]
    assert lb["tp2"] == lb["target"]
    assert lb["tp1"] is not None
    assert lb["entry"] < lb["tp1"] < lb["tp2"]

    dec = decide_deterministic(p, {"regime": "TRENDING_UP", "tradable": True, "risk_multiplier": 1.0}, {
        **snap,
        "timeframes": {**snap["timeframes"], "4h": {**snap["timeframes"]["4h"], "indicators": {**snap["timeframes"]["4h"]["indicators"], "trend": "BULLISH"}}},
    })
    assert dec["tp1"] is not None and dec["tp2"] == dec["target"]


@pytest.mark.parametrize("direction", ["SHORT", "LONG"])
def test_new_signal_template_separates_pending_signal_from_paper_execution(tmp_path, direction):
    store = Store(tmp_path / "tg_sig.sqlite3")
    store.trader_account()
    tg = Telegram(None, store)
    res = _sample_analysis_result(direction=direction)

    text = tg.format_analysis(res)
    _assert_valid_telegram_html(text)

    assert f"BTCUSDT | {direction}" in text
    assert "PENDING" in text
    assert "TRADE SETUP" in text
    assert "• Entry:" in text
    assert "• TP1:" in text
    assert "• TP2:" in text
    assert "Confidence:" in text
    assert "✅ PASSED" in text
    assert "sig-test-001" in text
    assert "&lt;test&gt;" in text
    assert "UTC+7" in text
    assert "Chờ kích hoạt, chưa có vị thế." in text
    # Strictly no paper execution fields in NEW SIGNAL
    assert "Unrealized PnL" not in text
    assert "Trade ID" not in text

    q = signal_quality(res)
    assert 70 <= q["score"] <= 100


def test_full_paper_lifecycle_notifications_tp1_partial_close_and_tp2_hit(tmp_path):
    settings = Settings(db=tmp_path / "lifecycle.sqlite3", telegram_token="1:test", telegram_chat_id="42")
    store = Store(settings.db)
    sent = []

    def upstream(request):
        if request.url.path.endswith("getUpdates"):
            return httpx.Response(200, json={"ok": True, "result": []})
        sent.append(json.loads(request.content)["text"])
        return httpx.Response(200, json={"ok": True})

    confirmation = 900_000
    # Planned SHORT entry=100.0, stop=102.0, tp1=98.0, tp2=94.0
    # Live simulated fill=99.6 (slippage = -0.4 USDT), mark sequence:
    # 1) open at 99.6 -> 2) move to tp1 (97.5 <= 98.0) -> 3) move to tp2 (93.5 <= 94.0)
    analysis = {
        "symbol": "BTCUSDT",
        "decision_mode": "deterministic",
        "timeframes": ("1d", "4h", "1h", "15m"),
        "regime": {"regime": "TRENDING_DOWN", "tradable": True, "risk_multiplier": 1.0},
        "snapshot": {
            "timeframes": {
                tf: {"indicators": {"close": 99.6, "trend": "BEARISH", "atr14": 0.4}}
                for tf in ("1d", "4h", "1h", "15m")
            },
            "futures": {
                "funding": {"rate": 0.0001, "mark_price": 99.6, "unusual": False},
                "oi_context": {"oi_change": 0.02},
                "taker": {"buy_share": 0.4},
            },
        },
        "attempts": [],
        "decision": {
            "direction": "SHORT",
            "plan_id": "short-pullback",
            "trigger_kind": "pullback",
            "entry": 100.0,
            "stop": 102.0,
            "target": 94.0,
            "tp1": 98.0,
            "tp2": 94.0,
            "risk_reward": 3.0,
            "confidence": "MEDIUM",
            "entry_condition": "Next 15m closes <= 100.7",
            "invalidation": "Live >= 102",
            "confirmation_at": confirmation,
            "expires_at": confirmation + 900_000,
            "decision_source": "deterministic",
        },
    }
    analysis_id = store.save("analysis", "BTCUSDT", analysis)
    analysis["id"] = analysis_id
    binance = _TradeBinance(now=confirmation + 1, low=99.0, high=100.5, close=99.5, prices=(99.6, 97.5, 93.5))

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
            tg = Telegram(http, store)
            trader = Trader(binance, store, tg, live_quotes=binance)
            await trader.configure(TraderConfigRequest(initial_capital=5000.0, reset_wallet=True))

            # 1. NEW SIGNAL
            assert await tg.analysis(settings, analysis) == "sent"
            # 2. PAPER TRADE OPENED (distinct simulated fill 99.6 vs planned 100.0)
            pos = await trader.open_from_analysis(analysis_id, settings)
            assert pos["planned_entry"] == 100.0
            assert pos["entry"] == 99.6
            assert pos["tp1"] == 98.0
            assert pos["risk_reward"] == pytest.approx((99.6 - 94.0) / (102.0 - 99.6))

            # Check equity continuity right before TP1 trigger is tested via valuation
            init_qty = pos["initial_quantity"]
            init_margin = pos["initial_margin"]

            # 3. TP1 HIT (mark = 97.5 <= 98.0) -> 50% partial close + SL moved to breakeven (99.6)
            enriched, closed_now = await trader.sync_positions(settings)
            assert closed_now == []
            assert len(enriched) == 1
            after_tp1 = store.get_position(pos["id"])
            assert after_tp1["tp1_hit"] == 1
            assert after_tp1["stop"] == 99.6
            assert after_tp1["quantity"] == pytest.approx(init_qty * 0.5)
            assert after_tp1["tp1_closed_qty"] == pytest.approx(init_qty * 0.5)
            assert after_tp1["tp1_price"] == 98.0
            assert after_tp1["tp1_realized_pnl"] > 0

            # 4. TP2 HIT (mark = 93.5 <= 94.0) -> remaining 50% closed at target 94.0
            _, closed_final = await trader.sync_positions(settings)
            assert len(closed_final) == 1
            final_pos = closed_final[0]
            assert final_pos["close_reason"] == "TP"
            assert final_pos["exit_price"] == 94.0
            assert final_pos["initial_margin"] == init_margin

            acct = store.trader_account()
            assert acct["cash"] == pytest.approx(5000.0 + final_pos["realized_pnl"], abs=0.02)
            return pos, final_pos

    pos, final_pos = asyncio.run(exercise())
    assert len(sent) == 4
    sig_msg, open_msg, tp1_msg, close_msg = sent
    for msg in sent:
        _assert_valid_telegram_html(msg)

    assert "BTCUSDT | SHORT" in sig_msg
    assert "• Entry: <code>100</code>" in sig_msg
    assert "UTC+7" in sig_msg
    assert "Trade ID" not in sig_msg

    assert "PAPER TRADE OPENED" in open_msg
    assert "BTCUSDT | SHORT" in open_msg
    assert "• Entry: <code>99.6</code>" in open_msg
    assert "UTC+7" in open_msg
    assert analysis_id in open_msg and pos["id"] in open_msg

    # Partial TP1 must NEVER send PAPER TRADE CLOSED
    assert "TP1 HIT (PARTIAL)" in tp1_msg
    assert "PAPER TRADE CLOSED" not in tp1_msg
    assert "Breakeven" in tp1_msg
    assert analysis_id in tp1_msg and pos["id"] in tp1_msg

    assert "PAPER TRADE CLOSED" in close_msg
    assert "• Entry: <code>99.6</code>" in close_msg
    assert "• Exit: <code>96</code>" in close_msg  # weighted avg of 50% @ 98.0 + 50% @ 94.0
    assert "• Close Reason: <code>TP2</code>" in close_msg
    assert "• Gross PnL:" in close_msg
    assert "• Trading Fees:" in close_msg
    assert "• Funding:" in close_msg
    assert "• Net PnL:" in close_msg
    assert "• ROI (Margin):" in close_msg
    assert "• Result:" in close_msg
    assert "<code>WIN</code>" in close_msg
    assert analysis_id in close_msg and pos["id"] in close_msg


def test_tp1_then_breakeven_sl_close_preserves_profit_and_funding_split(tmp_path):
    settings = Settings(db=tmp_path / "be.sqlite3", telegram_token="1:test", telegram_chat_id="42")
    store = Store(settings.db)
    sent = []

    def upstream(request):
        if request.url.path.endswith("getUpdates"):
            return httpx.Response(200, json={"ok": True, "result": []})
        sent.append(json.loads(request.content)["text"])
        return httpx.Response(200, json={"ok": True})

    confirmation = 900_000
    analysis_id = store.save("analysis", "ETHUSDT", {
        "symbol": "ETHUSDT",
        "regime": {"regime": "TRENDING_UP", "tradable": True, "risk_multiplier": 1.0},
        "decision": {
            "direction": "LONG", "trigger_kind": "breakout",
            "entry": 100.0, "stop": 98.0, "target": 106.0, "tp1": 102.0, "tp2": 106.0,
            "risk_reward": 3.0, "confidence": "MEDIUM",
            "confirmation_at": confirmation, "expires_at": confirmation + 900_000,
        },
    })
    binance = _TradeBinance(now=confirmation + 1, low=99.0, high=101.0, close=101.0, prices=(100.0, 102.5, 99.5))

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
            tg = Telegram(http, store)
            trader = Trader(binance, store, tg, live_quotes=binance)
            await trader.configure(TraderConfigRequest(initial_capital=2000.0, reset_wallet=True))
            pos = await trader.open_from_analysis(analysis_id, settings)
            # Advance quote clock before TP1 trigger so tp1_hit_at > opened_at within the 8h funding window
            binance.event_at = pos["opened_at"] + 20_000
            # Hit TP1 -> moves SL to 100.0
            await trader.sync_positions(settings)
            mid = store.get_position(pos["id"])
            assert mid["tp1_hit"] == 1 and mid["stop"] == 100.0

            # Funding event before TP1 uses initial_quantity, funding event after TP1 uses remaining quantity
            t_before = mid["tp1_hit_at"] - 10_000
            t_after = mid["tp1_hit_at"] + 10_000

            class FundingClient:
                async def get(self, route, *, startTime, endTime, **kwargs):
                    return [
                        {"fundingTime": t_before, "markPrice": 101.0, "fundingRate": 0.001},
                        {"fundingTime": t_after, "markPrice": 101.0, "fundingRate": 0.001},
                    ]

            await reconcile_wallet(FundingClient(), store, t_after + 300_001)
            mid_funded = store.get_position(pos["id"])
            expected_funding = -1 * (mid["initial_quantity"] * 101.0 * 0.001 + mid["quantity"] * 101.0 * 0.001)
            assert mid_funded["funding_net"] == pytest.approx(expected_funding)

            # Reversal hits breakeven SL (99.5 <= 100.0)
            _, closed = await trader.sync_positions(settings)
            assert len(closed) == 1
            c = closed[0]
            assert c["close_reason"] == "SL"
            assert c["realized_pnl"] > 0  # TP1 profit outweighs breakeven exit fees
            assert store.trader_account()["cash"] == pytest.approx(2000.0 + c["realized_pnl"], abs=0.02)
            return c

    asyncio.run(exercise())
    assert "PAPER TRADE CLOSED" in sent[-1]
    assert "• Close Reason: <code>SL (Breakeven)</code>" in sent[-1]
    assert "<code>WIN</code>" in sent[-1]


def test_backup_roundtrip_with_tp1_and_legacy_v1_compatibility(tmp_path):
    store = Store(tmp_path / "bkp.sqlite3")
    store.trader_account()
    pos = store.create_position({
        "analysis_id": "a1", "symbol": "BTCUSDT", "direction": "LONG",
        "entry": 100.5, "stop": 98.0, "target": 106.0, "tp1": 103.0,
        "planned_entry": 100.0, "planned_rr": 3.0,
        "quantity": 4.0, "margin": 200.0, "leverage": 2.0, "entry_fee": 0.2,
        "opened_at": 900_010, "confirmation_at": 900_000, "confirmation_close": 101.0,
        "risk_reward": 2.2, "mark_event_at": 900_005,
        "strategy": "long-pullback", "confidence_score": 82, "confidence_label": "MEDIUM",
    }, risk_pct=1.0, fee_bps=5.0, force=True)
    store.apply_tp1_partial_close(
        pos["id"], tp1_price=103.0, closed_qty=2.0, remaining_qty=2.0,
        remaining_margin=100.0, new_stop=100.5, remaining_risk_amount=0.0,
        tp1_exit_fee=0.103, tp1_realized_pnl=4.797, cash_return=104.897, hit_at=950_000,
    )
    backup_json = store.trader_backup().model_dump_json()

    store2 = Store(tmp_path / "restore.sqlite3")
    store2.restore_trader(TraderBackup.model_validate_json(backup_json))
    restored = store2.get_position(pos["id"])
    assert restored["tp1_hit"] == 1
    assert restored["planned_entry"] == 100.0
    assert restored["initial_quantity"] == 4.0
    assert restored["strategy"] == "long-pullback"

    # Legacy v1 backup JSON without new TP1/planned fields must still validate and restore cleanly
    legacy_dict = json.loads(backup_json)
    legacy_pos = legacy_dict["positions"][0]
    for new_field in (
        "planned_entry", "planned_rr", "tp1", "tp1_hit", "tp1_hit_at", "tp1_price",
        "tp1_closed_qty", "tp1_exit_fee", "tp1_realized_pnl", "tp1_cash_return",
        "initial_quantity", "initial_stop", "initial_margin", "initial_risk_amount",
        "strategy", "confidence_score", "confidence_label",
    ):
        legacy_pos.pop(new_field, None)
    store3 = Store(tmp_path / "legacy_restore.sqlite3")
    store3.restore_trader(TraderBackup.model_validate_json(json.dumps(legacy_dict)))
    assert store3.get_position(pos["id"])["tp1_hit"] == 0


def test_telegram_formatting_precision_units_and_vietnamese_localization(tmp_path):
    assert _fmt_price(100000.5) == "100,000.5"
    assert _fmt_price(1000000.0) == "1,000,000"
    assert _fmt_price(0.00001234) == "0.00001234"
    assert _fmt_price(None) == "—"

    store = Store(tmp_path / "fmt.sqlite3")
    tg = Telegram(None, store)
    res = _sample_analysis_result(direction="SHORT")
    res["decision"]["entry_condition"] = (
        "Next 15m candle closes <= 53256.7 without hitting SL 53600; fill at live mark price if R/R >= 1.5."
    )
    res["decision"]["invalidation"] = "Live price >= 53600 or signal expires."
    res["decision"]["stop"] = None  # force None price_risk_pct to check clean "—"
    sig_text = tg.format_analysis(res)
    _assert_valid_telegram_html(sig_text)
    assert "—%" not in sig_text
    assert "— USDT" not in sig_text
    assert "Nến 15m đóng ≤ 53,256.7" in sig_text
    assert "Next 15m candle" not in sig_text
    assert "Live price" not in sig_text

    opened_text = tg.format_paper_trade_opened({
        "id": "pos-1",
        "analysis_id": "sig-1",
        "symbol": "BTCUSDT",
        "direction": "SHORT",
        "entry": 53071.9,
        "planned_entry": 53071.9,
        "stop": 53600.0,
        "target": 51500.0,
        "tp1": 52543.8,
        "quantity": 0.1,
        "margin": 1769.06,
        "leverage": 3.0,
        "entry_fee": 2.65,
        "risk_reward": 2.98,
        "risk_pct": 1.5,
        "risk_amount": None,
        "opened_at": 900_010,
    })
    _assert_valid_telegram_html(opened_text)
    assert "PAPER TRADE OPENED" in opened_text
    assert "• Entry: <code>53,071.9</code>" in opened_text
    assert "UTC+7" in opened_text
    assert "— USDT" not in opened_text

    closed_text = tg.format_paper_trade_closed({
        "id": "pos-1",
        "analysis_id": "sig-1",
        "symbol": "BTCUSDT",
        "direction": "SHORT",
        "entry": 53071.9,
        "planned_entry": 53071.9,
        "exit_price": 51500.0,
        "quantity": 0.1,
        "margin": 0.0,
        "initial_margin": 0.0,
        "entry_fee": 2.65,
        "exit_fee": 2.57,
        "realized_pnl": 152.0,
        "close_reason": "TP",
        "opened_at": 900_000,
        "closed_at": 1_800_000,
    })
    _assert_valid_telegram_html(closed_text)
    assert "—%" not in closed_text


def test_telegram_dedup_suppresses_identical_2min_signals_and_resends_on_change(tmp_path):
    db_path = tmp_path / "dedup.sqlite3"
    settings = Settings(db=db_path, telegram_token="1:test", telegram_chat_id="42", telegram_notify_no_trade=False)
    store = Store(db_path)
    sent = []
    fail_http = [False]

    def upstream(request):
        if request.url.path.endswith("getUpdates"):
            return httpx.Response(200, json={"ok": True, "result": []})
        if fail_http[0]:
            return httpx.Response(500, json={"ok": False})
        sent.append(json.loads(request.content)["text"])
        return httpx.Response(200, json={"ok": True})

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
            tg = Telegram(http, store)

            # 1. Failed delivery must NOT mark signal as sent -> next retry sends cleanly
            fail_http[0] = True
            sig1 = _sample_analysis_result(direction="SHORT")
            assert await tg.analysis(settings, sig1) == "failed"
            assert store.get_notification_tracker("analysis:BTCUSDT") is None

            fail_http[0] = False
            assert await tg.analysis(settings, sig1) == "sent"
            assert len(sent) == 1

            # 2. Same signal 2 minutes later (different current_price, Signal ID, expires_at) -> deduplicated
            sig2 = _sample_analysis_result(direction="SHORT", as_of=1_020_000)
            sig2["id"] = "sig-test-002"
            sig2["snapshot"]["futures"]["funding"]["mark_price"] = 52990.0
            sig2["snapshot"]["timeframes"]["15m"]["indicators"]["close"] = 52990.0
            assert await tg.analysis(settings, sig2) == "deduplicated"
            assert len(sent) == 1
            tracker = store.get_notification_tracker("analysis:BTCUSDT")
            assert tracker is not None and tracker["suppressed_count"] == 1

            # 3. Persistence across Store/Telegram restart
            store_restarted = Store(db_path)
            tg_restarted = Telegram(http, store_restarted)
            assert await tg_restarted.analysis(settings, sig2) == "deduplicated"
            assert len(sent) == 1

            # 4. Manual override (dedup=False) still sends immediately
            assert await tg_restarted.analysis(settings, sig2, dedup=False) == "sent"
            assert len(sent) == 2

            # 5. Different setup price -> sends immediately
            sig3 = _sample_analysis_result(direction="SHORT", as_of=1_140_000)
            sig3["id"] = "sig-test-003"
            sig3["decision"]["entry"] = 52800.0
            assert await tg_restarted.analysis(settings, sig3) == "sent"
            assert len(sent) == 3

            # 6. NO TRADE gap (even with telegram_notify_no_trade=False) resets tracker so reappearing SHORT sends
            no_trade = {
                "id": "sig-nt-1",
                "symbol": "BTCUSDT",
                "regime": {"regime": "RANGE"},
                "decision": {"direction": "NO TRADE", "unresolved_issues": ["Đứng ngoài RANGE"]},
            }
            assert await tg_restarted.analysis(settings, no_trade) == "filtered"
            assert await tg_restarted.analysis(settings, sig3) == "sent"
            assert len(sent) == 4

            # 7. Same-direction signal suppressed while an OPEN paper position exists; opposite direction allowed
            store_restarted.trader_account()
            pos = store_restarted.create_position({
                "analysis_id": "sig-test-003", "symbol": "BTCUSDT", "direction": "SHORT",
                "entry": 52805.0, "stop": 53600.0, "target": 51500.0, "tp1": 52200.0,
                "planned_entry": 52800.0, "quantity": 0.02, "margin": 352.0, "leverage": 3.0,
                "entry_fee": 0.53, "opened_at": 1_140_010, "confirmation_at": 900_000,
                "confirmation_close": 52790.0, "risk_reward": 1.64, "mark_event_at": 1_140_005,
            }, risk_pct=1.5, fee_bps=5.0, force=True)
            assert pos is not None
            sig4_diff_entry = _sample_analysis_result(direction="SHORT", as_of=1_260_000)
            sig4_diff_entry["id"] = "sig-test-004"
            sig4_diff_entry["decision"]["entry"] = 52600.0
            assert await tg_restarted.analysis(settings, sig4_diff_entry) == "deduplicated"
            assert len(sent) == 4

            sig_long = _sample_analysis_result(direction="LONG", as_of=1_260_000)
            sig_long["id"] = "sig-test-005"
            assert await tg_restarted.analysis(settings, sig_long) == "sent"
            assert len(sent) == 5

            # 8. Duplicate trade lifecycle events for the same pos_id are deduplicated
            assert await tg_restarted.paper_trade_opened(settings, pos) == "sent"
            assert await tg_restarted.paper_trade_opened(settings, pos) == "deduplicated"
            assert len(sent) == 6

            closed = store_restarted.close_position(pos["id"], 51500.0, 2.5, 125.0, "TP", 1885.0)
            assert await tg_restarted.paper_trade_closed(settings, closed, cash_after=1125.0) == "sent"
            assert await tg_restarted.paper_trade_closed(settings, closed, cash_after=1125.0) == "deduplicated"
            assert len(sent) == 7

            # After closing BTCUSDT SHORT, new SHORT signal sends normally
            assert await tg_restarted.analysis(settings, sig4_diff_entry) == "sent"
            assert len(sent) == 8

    asyncio.run(exercise())


