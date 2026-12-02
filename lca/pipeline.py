import time
from uuid import uuid4

from .agents import (agent_conversation, ANALYST, CRITIC, PERIODIC_ANALYST, PERIODIC_CRITIC, PERIODIC_PROMPT_VERSION,
                     PROMPT_VERSION, SYNTH, AgentError, Review, Summary, Thesis, active_model_label)
from .binance import DataError, VENUE, analysis_symbol
from .decision import decide, plans
from .market import TIMEFRAMES
from .regime import detect_regime, filter_plans_by_regime


def prompt_frame(frame):
    source = frame["structure"]
    indicators = {
        key: float(f"{value:.7g}") if isinstance(value, float) else value
        for key, value in frame["indicators"].items()
        if key != "volume_sma20"
    }
    return {
        "last_closed_at": frame["last_closed_at"], "indicators": indicators,
        "structure": {
            "bias": source.get("bias"),
            "swing_highs": source["swing_highs"][-2:],
            "swing_lows": source["swing_lows"][-2:],
            "events": source.get("events", [])[-2:],
        },
    }


def compact_periodic_payload(payload):
    indicators = ("close", "trend", "rsi14", "macd_histogram", "atr14", "volume_ratio", "support", "resistance")
    rows = {}
    for timeframe, frame in payload["frames"].items():
        structure = frame["structure"]
        events = structure["events"]
        event = events[-1] if events else {}
        rows[timeframe] = [*(frame["indicators"].get(key) for key in indicators),
                           structure["bias"], event.get("kind"), event.get("sweep_number")]
    futures = {name: {key: payload["futures"][name][key]} for name, key in (
        ("funding", "rate"), ("oi_context", "oi_change"), ("taker", "buy_share"),
        ("order_book", "imbalance"),
    ) if (payload["futures"].get(name) or {}).get(key) is not None}
    return {
        **payload,
        "frame_columns": [*indicators, "structure_bias", "last_structure_event", "sweep_number"],
        "frames": rows,
        "futures": futures,
        "evidence_ids": [ref for ref in payload["evidence_ids"]
                         if not ref.startswith("futures.") or ref.split(".", 1)[1] in futures],
        "skills": [skill["name"] for skill in payload["skills"]],
    }


def prompt_skills(selected):
    sections = {"Methodology", "Conditions", "Limitations", "Phương pháp", "Điều kiện", "Hạn chế"}
    compact = []
    for skill in selected:
        excerpts = {}
        for part in skill["text"].split("\n## ")[1:]:
            heading, _, body = part.partition("\n")
            if heading in sections:
                excerpts[heading] = body.strip()[:240]
        compact.append({"name": skill["name"], "sections": excerpts})
    return compact


def skill_observation(skill, market, proposals, min_rr):
    tags = set(skill.get("tags") or ())
    name = skill.get("name", "")
    frames = market.get("timeframes") or {}
    f15 = (frames.get("15m") or {}).get("indicators") or {}
    s15 = (frames.get("15m") or {}).get("structure") or {}
    fut = market.get("futures") or {}
    parts = []
    if name == "trend" or tags.intersection({"trend", "momentum"}):
        trends = " · ".join(
            f"{tf.upper()} {frames[tf]['indicators'].get('trend', '—')}" for tf in TIMEFRAMES if tf in frames
        )
        rsi = f15.get("rsi14")
        vr = f15.get("volume_ratio")
        parts.append(f"Xu hướng: {trends}" + (f" | RSI 15m: {rsi:.1f}" if rsi is not None else "") + (f" | Vol ratio: {vr:.2f}x" if vr is not None else ""))
    if name == "structure" or "structure" in tags:
        biases = " · ".join(
            f"{tf.upper()} {frames[tf]['structure'].get('bias', '—')}" for tf in TIMEFRAMES if tf in frames
        )
        events = s15.get("events") or []
        last_ev = f"{events[-1]['kind']}@{events[-1]['price']:g}" if events else "chưa có"
        parts.append(f"Cấu trúc: {biases} | Sự kiện 15m gần nhất: {last_ev}")
    if name == "futures" or "futures" in tags:
        rate = (fut.get("funding") or {}).get("rate")
        oi = (fut.get("oi_context") or {}).get("oi_change")
        taker = (fut.get("taker") or {}).get("buy_share")
        ob = (fut.get("order_book") or {}).get("imbalance")
        f_items = []
        if rate is not None:
            f_items.append(f"Funding {rate * 100:+.4f}%")
        if oi is not None:
            f_items.append(f"OI {oi * 100:+.2f}%")
        if taker is not None:
            f_items.append(f"Taker buy {taker * 100:.1f}%")
        if ob is not None:
            f_items.append(f"Sổ lệnh {ob * 100:+.1f}%")
        parts.append(" · ".join(f_items) or "Thiếu dữ liệu Futures")
    if name == "risk" or "risk" in tags:
        if proposals:
            p_items = [
                f"{pid}: Entry {p['entry']:g} · SL {p['stop']:g} · TP {p['target']:g} (R/R {p['risk_reward']:.2f})"
                for pid, p in proposals.items()
            ]
            parts.append("Kế hoạch đạt chuẩn: " + " | ".join(p_items))
        else:
            parts.append(f"Không có kế hoạch breakout/retest đạt R/R ≥ {min_rr:g}")
    return " — ".join(parts) if parts else f"Áp dụng quy tắc Skill {name} v{skill.get('version', '?')}"


class Pipeline:
    def __init__(self, market, agents, skills, store):
        self.market = market
        self.agents = agents
        self.skills = skills
        self.store = store

    async def analyze(self, symbol, settings, universe=None, on_step=None, *, periodic=False):
        symbol = analysis_symbol(symbol)
        session = uuid4().hex
        with agent_conversation(symbol, "Monitor" if periodic else "Phân tích", session_id=session):
            return await self._analyze(symbol, settings, universe, on_step, periodic=periodic, session=session)

    async def _analyze(self, symbol, settings, universe, on_step, *, periodic, session):
        trace = []

        def emit(step_id, title, kind, status, summary="", details=None, duration_ms=None):
            entry = next((item for item in trace if item["id"] == step_id), None)
            if entry is None:
                entry = {"id": step_id, "title": title, "kind": kind, "status": status,
                         "summary": summary, "details": details, "duration_ms": duration_ms}
                trace.append(entry)
            else:
                entry.update(title=title, status=status, summary=summary)
                if details is not None:
                    entry["details"] = details
                if duration_ms is not None:
                    entry["duration_ms"] = duration_ms
            if on_step:
                on_step([dict(item) for item in trace])
            stage = kind.upper()
            level = "ERROR" if status == "error" else "WARN" if status == "blocked" else "INFO"
            if status in ("done", "blocked", "error") or step_id in ("market", "analyst:1", "reviewer:1"):
                dur = f" ({duration_ms / 1000:.1f}s)" if duration_ms is not None else ""
                self.store.add_log(symbol, stage, f"{title}{dur}: {summary}", level=level)

        model_label = active_model_label(settings)
        result = {"agent_session": session, "symbol": symbol, "venue": VENUE, "snapshot": None, "model": model_label,
                  "started_at": time.time_ns() // 1_000_000,
                  "prompt_version": PROMPT_VERSION, "policy": {"min_rr": settings.min_rr},
                  "skill_refs": [], "attempts": [], "summary": None, "timeframes": TIMEFRAMES, "trace": trace}
        thesis = review = None
        compact_periodic = False
        proposals, evidence, issues = {}, set(), []
        try:
            t0 = time.monotonic()
            emit("market", "Thu thập dữ liệu Binance (1D, 4H, 1H, 15m & Futures)", "data", "running",
                 f"Đang tải nến đã đóng và dữ liệu Futures cho {symbol}…")
            market = await self.market.snapshot(symbol, universe=universe)
            result["snapshot"] = market
            close_15m = market["timeframes"]["15m"]["indicators"]["close"]
            emit("market", "Thu thập dữ liệu Binance (1D, 4H, 1H, 15m & Futures)", "data", "done",
                 f"Đã xác minh 4 khung thời gian · Giá đóng 15m: {close_15m:g}",
                 duration_ms=int((time.monotonic() - t0) * 1000))

            regime_state = detect_regime(market)
            raw_proposals = plans(market, settings.min_rr, regime_state["regime"])
            result["regime"] = regime_state
            emit(
                "regime",
                f"Market Regime · {regime_state['regime']}",
                "gate",
                "done" if regime_state["tradable"] else "blocked",
                " · ".join(regime_state.get("reasons") or ()),
                details=regime_state,
            )
            proposals, selector_notes = filter_plans_by_regime(raw_proposals, regime_state, market, settings.min_rr)
            if selector_notes:
                emit(
                    "selector",
                    "Adaptive Strategy Selector",
                    "gate",
                    "done" if proposals else "blocked",
                    " | ".join(selector_notes),
                    details={"raw_plans": list(raw_proposals), "eligible_plans": list(proposals), "notes": selector_notes},
                )
            if not regime_state["tradable"]:
                issues.extend(regime_state.get("reasons") or [f"Regime {regime_state['regime']} chặn mở vị thế mới"])

            features = {tf: prompt_frame(data) for tf, data in market["timeframes"].items()}
            futures = {k: ({n: x for n, x in v.items() if n not in {"bids", "asks"}} if k == "order_book" else v)
                       for k, v in market["futures"].items()
                       if k not in {"funding_history", "oi_history", "method"}}
            evidence = {f"{tf}.{group}" for tf in features for group in ("indicators", "structure")}
            evidence.update(f"futures.{field}" for field, value in futures.items()
                            if value and field not in {"issues", "observed_at"})
            tags = {"trend", "structure", "risk", "futures", "momentum"}
            selected = self.skills.select(tags)
            result["skill_refs"] = selected
            compact_skills = prompt_skills(selected)
            compact_by_name = {item["name"]: item["sections"] for item in compact_skills}
            for skill in selected:
                emit(
                    f"skill:{skill['name']}",
                    f"Skill · {skill.get('title') or skill['name']}",
                    "skill",
                    "done",
                    skill_observation(skill, market, proposals, settings.min_rr),
                    details={"name": skill["name"], "version": skill.get("version"), "tags": skill.get("tags"),
                             "sha256": (skill.get("sha256") or "")[:12], "sections": compact_by_name.get(skill["name"], {})},
                )

            payload = {"symbol": symbol, "as_of": market["as_of"], "regime": {
                "regime": regime_state["regime"],
                "risk_multiplier": regime_state["risk_multiplier"],
                "reasons": regime_state["reasons"],
            }, "frames": features,
                       "futures": futures, "evidence_ids": sorted(evidence), "plans": proposals,
                       "skills": compact_skills}
            skip_ai = (not regime_state["tradable"]) or (periodic and getattr(settings, "monitor_skip_no_setup", False) and not proposals)
            compact_periodic = periodic and not proposals and not skip_ai
            if not regime_state["tradable"]:
                emit("ai_skip", f"Bỏ qua AI (Regime {regime_state['regime']})", "gate", "blocked",
                     "Regime không cho phép mở giao dịch mới; fail-closed trước khi gọi LLM")
            elif skip_ai:
                emit("ai_skip", "Bỏ qua AI (chưa có setup đạt R/R)", "gate", "blocked",
                     f"Không có kế hoạch breakout/retest đạt R/R ≥ {settings.min_rr:g}; bỏ qua lượt gọi Ollama để tối ưu GPU")
                issues.append(f"Chưa có kế hoạch đạt R/R ≥ {settings.min_rr:g} (đã bỏ qua AI)")
            else:
                if compact_periodic:
                    payload = compact_periodic_payload(payload)
                    result["prompt_version"] = PERIODIC_PROMPT_VERSION
                for idx in range(1, 3):
                    t_a = time.monotonic()
                    emit(f"analyst:{idx}", f"Analyst · Lượt {idx} ({model_label})", "agent", "running",
                         "Đang tổng hợp dữ liệu đa khung và các Skill để lập luận điểm…")
                    thesis = await self.agents.chat(settings, Thesis, PERIODIC_ANALYST if compact_periodic else ANALYST,
                                                    payload)
                    attempt = {"analyst": thesis.model_dump(), "reviewer": None}
                    result["attempts"].append(attempt)
                    emit(f"analyst:{idx}", f"Analyst · Lượt {idx} ({model_label})", "agent", "done",
                         f"Đề xuất {thesis.direction} ({thesis.confidence}) · {thesis.thesis}",
                         details={"direction": thesis.direction, "plan_id": thesis.plan_id,
                                  "supporting_evidence": thesis.supporting_evidence},
                         duration_ms=int((time.monotonic() - t_a) * 1000))

                    t_r = time.monotonic()
                    emit(f"reviewer:{idx}", f"Reviewer · Phản biện lượt {idx}", "agent", "running",
                         "Đang kiểm tra độc lập bằng chứng, cấu trúc và rủi ro…")
                    reviewer_payload = {
                        **payload,
                        "skills": [s["name"] if isinstance(s, dict) else s for s in payload.get("skills", [])],
                        "analyst": thesis.model_dump(),
                    }
                    review = await self.agents.chat(settings, Review, PERIODIC_CRITIC if compact_periodic else CRITIC,
                                                    reviewer_payload)
                    attempt["reviewer"] = review.model_dump()
                    rv_status = "done" if review.verdict == "ACCEPT" else "blocked"
                    emit(f"reviewer:{idx}", f"Reviewer · Phản biện lượt {idx}", "agent", rv_status,
                         f"Phán quyết {review.verdict}" + (f" · Chặn: {', '.join(review.blocking_issues)}" if review.blocking_issues else f" · {review.counter_thesis}"),
                         details={"verdict": review.verdict, "blocking_issues": review.blocking_issues,
                                  "non_blocking_issues": review.non_blocking_issues},
                         duration_ms=int((time.monotonic() - t_r) * 1000))
                    if compact_periodic or review.verdict != "REVISE":
                        break
                    payload["revision"] = attempt
        except (DataError, AgentError) as exc:
            issues.append(str(exc))
            if trace and trace[-1]["status"] == "running":
                trace[-1]["status"] = "error"
                trace[-1]["summary"] = str(exc)
        except (KeyError, TypeError, ValueError, OverflowError):
            issues.append("Dữ liệu hoặc cấu hình phân tích không hợp lệ")
            if trace and trace[-1]["status"] == "running":
                trace[-1]["status"] = "error"
                trace[-1]["summary"] = issues[-1]
        result["plans"] = proposals
        decision = decide(thesis, review, proposals, evidence, issues)
        if compact_periodic and thesis and review and not issues:
            result["summary"] = thesis.thesis
        elif thesis and review and not issues:
            try:
                t_s = time.monotonic()
                emit("summary", "Synthesizer · Tóm tắt quyết định", "agent", "running",
                     "Đang viết bản tóm tắt cuối cùng…")
                summary = await self.agents.chat(settings, Summary, SYNTH, {
                    "decision": decision, "reviewer": review.model_dump(), "thesis": thesis.thesis,
                })
                result["summary"] = summary.summary
                emit("summary", "Synthesizer · Tóm tắt quyết định", "agent", "done",
                     summary.summary, duration_ms=int((time.monotonic() - t_s) * 1000))
            except AgentError as exc:
                result["summary_issue"] = str(exc)
                issues.append(str(exc))
                emit("summary", "Synthesizer · Tóm tắt quyết định", "agent", "error", str(exc))
                decision = decide(thesis, review, proposals, evidence, issues)
        if decision["direction"] != "NO TRADE":
            try:
                if await self.market.client.clock() >= decision["expires_at"]:
                    issues.append("Tín hiệu đã quá thời hạn hiệu lực trong khi phân tích")
            except (DataError, KeyError, TypeError, ValueError):
                issues.append("Không xác nhận được độ mới tại thời điểm ra quyết định")
            if issues:
                decision = decide(thesis, review, proposals, evidence, issues)
                result["summary"] = None
        gate_ok = decision["direction"] != "NO TRADE"
        gate_summary = (
            f"Quyết định {decision['direction']} · Entry {decision['entry']:g} · SL {decision['stop']:g} · TP {decision['target']:g} (R/R {decision['risk_reward']:.2f})"
            if gate_ok else
            "Quyết định NO TRADE" + (f" · {'; '.join(decision['unresolved_issues'])}" if decision["unresolved_issues"] else "")
        )
        emit("gate", "Gate kiểm chứng & Quyết định cuối cùng", "gate", "done" if gate_ok else "blocked", gate_summary)
        result["decision"] = decision
        result["id"] = self.store.save("analysis", symbol, result)
        return result
