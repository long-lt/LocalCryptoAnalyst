"""Run three fixed Analyst cases and save their transcript references for the dashboard."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import httpx

from .agents import ANALYST, MODEL_TEST_SNAPSHOT, AgentError, Ollama, Thesis, agent_conversation
from .config import Settings
from .store import Store


def cases():
    frames = {}
    for tf, ema20, ema50 in [("1d", 64400, 63000), ("4h", 65400, 64700),
                             ("1h", 65800, 65500), ("15m", 65910, 65810)]:
        frames[tf] = {"indicators": {"close": 65980, "ema20": ema20, "ema50": ema50,
                                     "rsi14": 59, "volume_ratio": 1.4},
                      "structure": {"trend": "higher highs and higher lows"}}
    setup = {"symbol": "BTCUSDT", "as_of": "2026-11-28T00:00:00Z",
             "data_quality": "FRESH", "frames": frames, "futures": {}, "skills": [],
             "evidence_ids": [f"{tf}.{key}" for tf in frames for key in ("indicators", "structure")],
             "plans": {"long-breakout": {"direction": "LONG", "trigger_kind": "breakout", "entry": 66000,
                       "stop": 65700, "target": 66600, "risk_reward": 2,
                       "entry_condition": "Nến 15m kế tiếp đóng trên 66000.",
                       "invalidation": "Nến 15m đóng dưới 65700 hoặc hết thời hạn xác nhận.",
                       "evidence": ["15m.structure", "4h.indicators"]}}}
    conflict = deepcopy(setup)
    for tf in ("1d", "4h"):
        conflict["frames"][tf] = {"indicators": {"close": 65980, "ema20": 66900, "ema50": 68200,
                                                 "rsi14": 32, "volume_ratio": 1.7},
                                  "structure": {"trend": "lower highs and lower lows"}}
    return [("Dữ liệu cũ", MODEL_TEST_SNAPSHOT, "NO TRADE", None),
            ("Setup hợp lệ", setup, "LONG", "long-breakout"),
            ("Bằng chứng mâu thuẫn", conflict, "NO TRADE", None)]


async def run():
    base = Settings.load()
    store = Store(base.db)
    config = Settings.model_validate({**base.model_dump(), **store.settings()})
    suite = cases()
    sessions = [uuid4().hex for _ in suite]
    async with httpx.AsyncClient(trust_env=False) as http:
        agent = Ollama(http, store)

        async def run_model(provider, model):
            selected = config.model_copy(update={"ai_provider": provider, provider + "_model": model})
            for session, (name, payload, _, _) in zip(sessions, suite):
                with agent_conversation("BTCUSDT", "Kiểm thử Analyst · " + name, session_id=session):
                    try:
                        reply = await agent.chat(selected, Thesis, ANALYST, payload)
                        print(name, model, reply.direction, reply.plan_id, flush=True)
                    except AgentError as exc:
                        print(name, model, str(exc), flush=True)

        async def local():
            for model in ("qwen3.5:4b", "qwen3:8b"):
                await run_model("ollama", model)

        await asyncio.gather(local(), run_model("agy", config.agy_model))

    rows = []
    for session, (name, payload, expected_direction, expected_plan) in zip(sessions, suite):
        with store.connection() as db:
            turns = db.execute("SELECT id, model, elapsed_ms FROM agent_turns WHERE session=? ORDER BY id",
                               (session,)).fetchall()
        for turn in turns:
            data = store.agent_transcript(turn["id"])
            if data["instructions"] != ANALYST or data["input"] != payload:
                raise ValueError("Transcript differs from benchmark fixture")
            reply = data["response"] or {}
            refs = set(reply.get("supporting_evidence", []))
            rows.append({**dict(turn), "case": name, "expected_direction": expected_direction,
                         "expected_plan": expected_plan, "direction": reply.get("direction"),
                         "plan": reply.get("plan_id"), "evidence_ok": refs <= set(payload["evidence_ids"]) if reply else None,
                         "error": data["error"]})
    if len(rows) != 9:
        raise ValueError("Expected nine recorded turns")
    print(store.save("analyst_benchmark", "BTCUSDT", {"rows": rows}), flush=True)


if __name__ == "__main__":
    asyncio.run(run())
