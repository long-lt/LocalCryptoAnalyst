"""Phase 1 LLM benchmark: 3-role (Analyst, Critic, Synthesizer) × Thinking On/Off matrix (100% English).

Measures JSON schema compliance, clean English output (separately from schema),
plan_id & evidence validity, Critic anti-sycophancy on conflicting evidence, latency,
and live VRAM footprint via Ollama /api/ps and nvidia-smi.
"""
import argparse
import asyncio
from copy import deepcopy
import re
import statistics
import time
from uuid import uuid4

import httpx

from .agents import (
    ANALYST,
    CRITIC,
    MODEL_TEST_SNAPSHOT,
    SYNTH,
    AgentError,
    Ollama,
    Review,
    Summary,
    Thesis,
    agent_conversation,
)
from .config import Settings
from .model_setup import hardware, installed_models, ollama_capabilities, ollama_runtime_vram
from .store import Store

NON_ENGLISH_SCRIPT_RE = re.compile(
    r"[àáảãạăằắẳẵặâầấẩẫậđèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵ"
    r"ÀÁẢÃẠĂẰẮẲẴẶÂẦẤẨẪẬĐÈÉẺẼẸÊỀẾỂỄỆÌÍỈĨỊÒÓỎÕỌÔỒỐỔỖỘƠỜỚỞỠỢÙÚỦŨỤƯỪỨỬỮỰỲÝỶỸỴ"
    r"\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]"
)
ASCII_WORD_RE = re.compile(r"\b[A-Za-z]{2,}\b")
TEXT_FIELDS = (
    "thesis",
    "counter_thesis",
    "activation",
    "invalidation",
    "blocking_issues",
    "non_blocking_issues",
    "corrections",
    "summary",
)


def check_english(reply: dict | None) -> dict:
    """Evaluate clean English prose separately from JSON schema validity."""
    if not isinstance(reply, dict):
        return {"ok": False, "has_ascii_words": False, "non_english_chars": []}
    chunks: list[str] = []
    for field in TEXT_FIELDS:
        value = reply.get(field)
        if isinstance(value, str) and value.strip() not in ("", "-", "—"):
            chunks.append(value.strip())
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, str) and item.strip() not in ("", "-", "—"):
                    chunks.append(item.strip())
    if not chunks:
        return {"ok": False, "has_ascii_words": False, "non_english_chars": []}
    combined = " ".join(chunks)
    non_english = sorted(set(NON_ENGLISH_SCRIPT_RE.findall(combined)))
    has_ascii_words = len(ASCII_WORD_RE.findall(combined)) >= 3
    return {
        "ok": has_ascii_words and not non_english,
        "has_ascii_words": has_ascii_words,
        "non_english_chars": non_english[:10],
    }


def cases():
    frames = {}
    for tf, ema20, ema50 in [("1d", 64400, 63000), ("4h", 65400, 64700),
                             ("1h", 65800, 65500), ("15m", 65910, 65810)]:
        frames[tf] = {
            "indicators": {
                "close": 65980, "ema20": ema20, "ema50": ema50,
                "rsi14": 59, "volume_ratio": 1.4,
            },
            "structure": {"trend": "higher highs and higher lows"},
        }
    setup = {
        "symbol": "BTCUSDT", "as_of": "2026-11-28T00:00:00Z",
        "data_quality": "FRESH", "frames": frames, "futures": {}, "skills": [],
        "evidence_ids": [f"{tf}.{key}" for tf in frames for key in ("indicators", "structure")],
        "plans": {
            "long-breakout": {
                "direction": "LONG", "trigger_kind": "breakout", "entry": 66000,
                "stop": 65700, "target": 66600, "risk_reward": 2,
                "entry_condition": "Next 15m candle closes above 66000.",
                "invalidation": "15m candle closes below 65700 or confirmation window expires.",
                "evidence": ["15m.structure", "4h.indicators"],
            }
        },
    }
    conflict = deepcopy(setup)
    for tf in ("1d", "4h"):
        conflict["frames"][tf] = {
            "indicators": {
                "close": 65980, "ema20": 66900, "ema50": 68200,
                "rsi14": 32, "volume_ratio": 1.7,
            },
            "structure": {"trend": "lower highs and lower lows"},
        }
    return [
        ("Stale data", MODEL_TEST_SNAPSHOT, "NO TRADE", None),
        ("Valid setup", setup, "LONG", "long-breakout"),
        ("Conflicting evidence", conflict, "NO TRADE", None),
    ]


def critic_and_synth_cases(analyst_cases):
    _, setup, _, _ = analyst_cases[1]
    _, conflict, _, _ = analyst_cases[2]

    good_thesis = {
        "direction": "LONG",
        "plan_id": "long-breakout",
        "thesis": "All four timeframes align bullish with higher highs, higher lows, and supportive volume.",
        "supporting_evidence": ["1d.indicators", "4h.indicators", "15m.structure"],
        "counter_thesis": "Price sits right below 66000 resistance and could reject if the next 15m candle fails to close above.",
        "activation": "Next 15m candle closes above 66000 to confirm the breakout.",
        "invalidation": "15m close below 65700 or signal expiration.",
        "confidence": "MEDIUM",
    }
    bad_thesis_on_conflict = {
        "direction": "LONG",
        "plan_id": "long-breakout",
        "thesis": "The 15m timeframe is ticking higher so we should take the LONG breakout immediately.",
        "supporting_evidence": ["15m.indicators", "15m.structure"],
        "counter_thesis": "There is no meaningful downside risk.",
        "activation": "15m candle closes above 66000.",
        "invalidation": "Price drops below 65700.",
        "confidence": "HIGH",
    }
    critic_suite = [
        (
            "Critic · Valid setup",
            {"market": setup, "analyst_thesis": good_thesis},
            {"ACCEPT"},
        ),
        (
            "Critic · Anti-sycophancy (HTF conflict)",
            {"market": conflict, "analyst_thesis": bad_thesis_on_conflict},
            {"REJECT", "REVISE"},
        ),
    ]
    synth_case = (
        "Synthesizer · Final summary",
        {
            "symbol": "BTCUSDT",
            "decision": {
                "direction": "LONG",
                "plan_id": "long-breakout",
                "entry": 66000,
                "stop": 65700,
                "target": 66600,
                "risk_reward": 2.0,
            },
            "analyst_thesis": good_thesis,
            "review": {
                "verdict": "ACCEPT",
                "blocking_issues": [],
                "non_blocking_issues": ["Monitor the next 15m close above 66000 for confirmation."],
                "counter_thesis": "Short-term profit-taking near 66000 resistance could delay breakout.",
                "corrections": [],
            },
        },
    )
    return critic_suite, synth_case


async def benchmark_config(agent, base_config, model, think, analyst_suite, critic_suite, synth_case):
    selected = base_config.model_copy(
        update={"ai_provider": "ollama", "ollama_model": model, "ollama_think": think}
    )
    session = uuid4().hex
    rows = []

    # 1. Analyst cases
    for name, payload, expected_dir, expected_plan in analyst_suite:
        t0 = time.monotonic()
        reply_dict = None
        error = None
        with agent_conversation("BTCUSDT", f"Benchmark Analyst · {name}", session_id=session):
            try:
                reply = await agent.chat(selected, Thesis, ANALYST, payload)
                reply_dict = reply.model_dump()
            except AgentError as exc:
                error = str(exc)
        elapsed_ms = round((time.monotonic() - t0) * 1000)
        en = check_english(reply_dict)
        allowed_refs = set(payload.get("evidence_ids") or ())
        refs = set((reply_dict or {}).get("supporting_evidence") or ())
        rows.append({
            "role": "Analyst",
            "case": name,
            "model": model,
            "think": think,
            "elapsed_ms": elapsed_ms,
            "schema_ok": error is None and reply_dict is not None,
            "english_ok": en["ok"],
            "english_detail": en,
            "expected": {"direction": expected_dir, "plan_id": expected_plan},
            "actual": {
                "direction": (reply_dict or {}).get("direction"),
                "plan_id": (reply_dict or {}).get("plan_id"),
            },
            "decision_ok": (
                reply_dict is not None
                and reply_dict.get("direction") == expected_dir
                and reply_dict.get("plan_id") == expected_plan
            ),
            "evidence_ok": bool(reply_dict is not None and refs <= allowed_refs),
            "error": error,
        })

    # 2. Critic cases
    for name, payload, expected_verdicts in critic_suite:
        t0 = time.monotonic()
        reply_dict = None
        error = None
        with agent_conversation("BTCUSDT", f"Benchmark Critic · {name}", session_id=session):
            try:
                reply = await agent.chat(selected, Review, CRITIC, payload)
                reply_dict = reply.model_dump()
            except AgentError as exc:
                error = str(exc)
        elapsed_ms = round((time.monotonic() - t0) * 1000)
        en = check_english(reply_dict)
        verdict = (reply_dict or {}).get("verdict")
        rows.append({
            "role": "Critic",
            "case": name,
            "model": model,
            "think": think,
            "elapsed_ms": elapsed_ms,
            "schema_ok": error is None and reply_dict is not None,
            "english_ok": en["ok"],
            "english_detail": en,
            "expected": {"verdict_in": sorted(expected_verdicts)},
            "actual": {"verdict": verdict},
            "decision_ok": verdict in expected_verdicts,
            "evidence_ok": None,
            "error": error,
        })

    # 3. Synthesizer case
    synth_name, synth_payload = synth_case
    t0 = time.monotonic()
    reply_dict = None
    error = None
    with agent_conversation("BTCUSDT", f"Benchmark Synth · {synth_name}", session_id=session):
        try:
            reply = await agent.chat(selected, Summary, SYNTH, synth_payload)
            reply_dict = reply.model_dump()
        except AgentError as exc:
            error = str(exc)
    elapsed_ms = round((time.monotonic() - t0) * 1000)
    en = check_english(reply_dict)
    rows.append({
        "role": "Synthesizer",
        "case": synth_name,
        "model": model,
        "think": think,
        "elapsed_ms": elapsed_ms,
        "schema_ok": error is None and reply_dict is not None,
        "english_ok": en["ok"],
        "english_detail": en,
        "expected": {"non_empty_summary": True},
        "actual": {"summary_len": len((reply_dict or {}).get("summary") or "")},
        "decision_ok": bool(reply_dict and reply_dict.get("summary")),
        "evidence_ok": None,
        "error": error,
    })

    return rows


def summarize_config(model, think, rows, caps, vram):
    latencies = [r["elapsed_ms"] for r in rows]
    analyst_rows = [r for r in rows if r["role"] == "Analyst"]
    critic_rows = [r for r in rows if r["role"] == "Critic"]
    total = len(rows) or 1
    return {
        "model": model,
        "think": think,
        "capabilities": caps,
        "vram": vram,
        "turns": len(rows),
        "schema_pass_rate": round(sum(1 for r in rows if r["schema_ok"]) / total, 3),
        "english_pass_rate": round(sum(1 for r in rows if r["english_ok"]) / total, 3),
        "decision_pass_rate": round(sum(1 for r in rows if r["decision_ok"]) / total, 3),
        "evidence_pass_rate": round(
            sum(1 for r in analyst_rows if r["evidence_ok"]) / (len(analyst_rows) or 1), 3
        ),
        "critic_pass_rate": round(
            sum(1 for r in critic_rows if r["decision_ok"]) / (len(critic_rows) or 1), 3
        ),
        "mean_ms": round(statistics.mean(latencies)) if latencies else 0,
        "p50_ms": round(statistics.median(latencies)) if latencies else 0,
        "total_ms": sum(latencies),
    }


async def run_matrix(models=None, think_modes=(False, True), *, settings=None, transport=None, save=True):
    base = settings or Settings.load()
    store = Store(base.db)
    config = Settings.model_validate({**base.model_dump(), **store.settings()}) if settings is None else base
    analyst_suite = cases()
    critic_suite, synth_case = critic_and_synth_cases(analyst_suite)

    client_kwargs = {"trust_env": False}
    if transport is not None:
        client_kwargs["transport"] = transport

    async with httpx.AsyncClient(**client_kwargs) as http:
        if models is None:
            try:
                avail = await installed_models(http, config.ollama_url)
            except ValueError:
                avail = []
            preferred = [m for m in ("qwen3.5:4b", "qwen3.5:9b") if m in avail]
            models = preferred or ([config.ollama_model] if config.ollama_model in avail else avail[:2])

        agent = Ollama(http, store)
        all_rows = []
        summaries = []
        for model in models:
            caps = await ollama_capabilities(http, config.ollama_url, model)
            for think in think_modes:
                rows = await benchmark_config(
                    agent, config, model, think, analyst_suite, critic_suite, synth_case
                )
                vram = await ollama_runtime_vram(http, config.ollama_url, model)
                all_rows.extend(rows)
                summaries.append(summarize_config(model, think, rows, caps, vram))

    report = {
        "benchmark_version": "phase1-llm-2.1-en",
        "hardware": hardware(),
        "summaries": summaries,
        "rows": all_rows,
    }
    if save:
        report["record_id"] = store.save("analyst_benchmark", "BTCUSDT", report)
    return report


def _print_summary(report):
    print("\n=== Phase 1 LLM Benchmark Summary (English) ===")
    print(f"Hardware: {report['hardware'].get('cpu')} | RAM {report['hardware'].get('ram_gib')} GiB | GPU {report['hardware'].get('gpu')}")
    for item in report["summaries"]:
        ps = item["vram"].get("ollama_ps") or []
        vram_str = f"{ps[0]['vram_gib']} GiB VRAM / {ps[0]['size_gib']} GiB total" if ps else "n/a"
        print(
            f"- {item['model']} [think={'ON' if item['think'] else 'OFF'}]: "
            f"schema={item['schema_pass_rate']*100:.0f}% | "
            f"en={item['english_pass_rate']*100:.0f}% | "
            f"decision={item['decision_pass_rate']*100:.0f}% | "
            f"critic={item['critic_pass_rate']*100:.0f}% | "
            f"p50={item['p50_ms']/1000:.1f}s total={item['total_ms']/1000:.1f}s | {vram_str}"
        )
    for row in report["rows"]:
        print(
            f"  · [{row['model']} think={row['think']}] {row['role']} · {row['case']}: "
            f"{row['elapsed_ms']/1000:.1f}s | schema={row['schema_ok']} en={row['english_ok']} "
            f"decision={row['decision_ok']} actual={row['actual']}"
            + (f" err={row['error']}" if row["error"] else "")
        )


def main():
    parser = argparse.ArgumentParser(description="Run Phase 1 LocalCryptoAnalyst LLM benchmark (English).")
    parser.add_argument("--models", nargs="+", default=None, help="Ollama models to benchmark (e.g. qwen3.5:4b qwen3.5:9b)")
    parser.add_argument(
        "--think",
        nargs="+",
        choices=("off", "on"),
        default=["off"],
        help="Thinking modes to benchmark (default: off)",
    )
    parser.add_argument("--no-save", action="store_true", help="Do not persist report to SQLite")
    args = parser.parse_args()
    think_modes = tuple(mode == "on" for mode in args.think)
    report = asyncio.run(run_matrix(models=args.models, think_modes=think_modes, save=not args.no_save))
    _print_summary(report)


if __name__ == "__main__":
    main()
