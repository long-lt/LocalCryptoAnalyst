import asyncio
from copy import deepcopy
from types import SimpleNamespace

import pytest

from lca.agents import AgentError, Review, Summary, Thesis
from lca.binance import DataError
from lca.config import Settings
from lca.decision import decide
from lca.pipeline import Pipeline
from lca.skills import Skills
from lca.store import Store

THESIS = Thesis(direction="LONG", plan_id="long-breakout", thesis="Phá vỡ vùng",
                supporting_evidence=["15m.indicators", "4h.structure"], counter_thesis="Vẫn đi ngang",
                activation="Nến đóng trên cản", invalidation="Thủng hỗ trợ", confidence="HIGH")


def verdict(value, blocks=None):
    return Review(verdict=value, blocking_issues=blocks or [], non_blocking_issues=[],
                  counter_thesis="Volume còn thấp", corrections=[])


def sample():
    micro = {"last_closed_at": 0, "indicators": {"close": 101, "support": 98, "resistance": 102},
             "structure": {"swing_highs": [], "swing_lows": []}}
    macro = deepcopy(micro)
    macro["indicators"].update(resistance=120, support=84)
    return {"symbol": "BTCUSDT", "as_of": 10,
            "timeframes": {"15m": micro, "4h": macro}, "futures": {"issues": {}}}


def test_review_and_evidence_cannot_be_bypassed():
    plan = {"long-breakout": {"direction": "LONG", "entry": 101}}
    result = decide(THESIS, verdict("REJECT"), plan, set(THESIS.supporting_evidence))
    assert result["direction"] == "NO TRADE" and result["entry"] is None
    assert decide(THESIS, verdict("ACCEPT", ["evidence missing"]), plan,
                  set(THESIS.supporting_evidence))["direction"] == "NO TRADE"
    assert decide(THESIS, verdict("ACCEPT"), plan, {"15m.indicators"})["direction"] == "NO TRADE"


@pytest.mark.parametrize(("responses", "stale", "failed", "direction", "attempts"), [
    ([THESIS, verdict("REVISE", ["Volume"]), THESIS, verdict("ACCEPT"), Summary(summary="Tóm tắt")],
     False, False, "LONG", 2),
    ([THESIS, verdict("ACCEPT"), Summary(summary="Tóm tắt")], True, False, "NO TRADE", 1),
    ([THESIS, verdict("REJECT"), Summary(summary="Tóm tắt")], False, False, "NO TRADE", 1),
    ([THESIS, verdict("ACCEPT"), AgentError("Tóm tắt lỗi")], False, False, "NO TRADE", 1),
    ([], False, True, "NO TRADE", 0),
])
def test_pipeline_records_trace_and_fails_safe(tmp_path, responses, stale, failed, direction, attempts):
    async def snapshot(*args, **kwargs):
        if failed:
            raise DataError("Dữ liệu 4h đã cũ")
        return sample()

    async def clock():
        return 2_000_000 if stale else 40

    replies = iter(responses)

    async def chat(settings, schema, instructions, payload):
        reply = next(replies)
        if isinstance(reply, Exception):
            raise reply
        assert isinstance(reply, schema)
        return reply

    store = Store(tmp_path / "test.sqlite3")
    pipeline = Pipeline(SimpleNamespace(snapshot=snapshot, client=SimpleNamespace(clock=clock)),
                        SimpleNamespace(chat=chat), Skills(tmp_path / "skills", store), store)
    result = asyncio.run(pipeline.analyze("btcusdt", Settings()))
    assert result["decision"]["direction"] == direction
    assert len(result["attempts"]) == attempts
    assert store.get(result["id"])["payload"]["decision"] == result["decision"]
    assert bool(result["skill_refs"]) is not failed
    if direction == "LONG":
        assert result["decision"]["entry"] == 102
        assert result["decision"]["target"] == 120
        assert result["decision"]["confidence"] == "MEDIUM"


def test_periodic_no_setup_runs_both_roles_with_all_four_frames(tmp_path):
    market = sample()
    frames = market["timeframes"]
    frames["1h"] = deepcopy(frames["4h"])
    frames["1d"] = deepcopy(frames["4h"])
    thesis = THESIS.model_copy(update={"direction": "NO TRADE", "plan_id": None})
    calls = []

    async def snapshot(*args, **kwargs):
        return market

    async def chat(settings, schema, instructions, payload):
        calls.append(schema)
        assert not payload["plans"]
        assert set(payload["frames"]) == {"1d", "4h", "1h", "15m"}
        assert all(len(row) == len(payload["frame_columns"]) for row in payload["frames"].values())
        return thesis if schema is Thesis else verdict("ACCEPT")

    store = Store(tmp_path / "monitor.db")
    pipeline = Pipeline(SimpleNamespace(snapshot=snapshot), SimpleNamespace(chat=chat),
                        Skills(tmp_path / "skills", store), store)
    result = asyncio.run(pipeline.analyze("BTCUSDT", Settings(min_rr=10, monitor_skip_no_setup=False), periodic=True))
    assert calls == [Thesis, Review]
    assert result["decision"]["direction"] == "NO TRADE"
    assert store.get(result["id"])["payload"]["snapshot"] == market


def test_periodic_skips_ai_when_no_setup_by_default(tmp_path):
    market = sample()
    frames = market["timeframes"]
    frames["1h"] = deepcopy(frames["4h"])
    frames["1d"] = deepcopy(frames["4h"])
    calls = []

    async def snapshot(*args, **kwargs):
        return market

    async def chat(settings, schema, instructions, payload):
        calls.append(schema)
        raise AssertionError("Ollama should be skipped when monitor_skip_no_setup=True and no plans")

    store = Store(tmp_path / "monitor-skip.db")
    pipeline = Pipeline(SimpleNamespace(snapshot=snapshot), SimpleNamespace(chat=chat),
                        Skills(tmp_path / "skills", store), store)
    result = asyncio.run(pipeline.analyze("BTCUSDT", Settings(min_rr=10), periodic=True))
    assert calls == []
    assert result["decision"]["direction"] == "NO TRADE"
    assert any(step["id"] == "ai_skip" for step in result["trace"])
