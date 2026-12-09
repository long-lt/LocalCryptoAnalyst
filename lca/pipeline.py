import time
from uuid import uuid4

from .agents import AGENT_PROMPT_VERSION, AgentCouncil, AgentError, LLMClient
from .binance import DataError, VENUE, analysis_symbol
from .decision import (
    decide_deterministic,
    deterministic_summary,
    eligible_deterministic_plans,
    plans,
)
from .market import Market, TIMEFRAMES
from .regime import detect_regime, filter_plans_by_regime
from .sleeves import sleeve_for_symbol, sleeve_profile
from .technicals import format_technicals_summary

METHOD_TITLES = {
    "trend": "Xu hướng đa khung",
    "momentum": "Động lượng và khối lượng",
    "structure": "Cấu trúc giá",
    "technicals": "VPVR, Fibo, FVG, RSI & CVD",
    "regime": "Trạng thái thị trường",
    "rotation": "Dòng tiền luân chuyển (BTC / ETH-BTC)",
    "futures": "Dữ liệu Futures",
    "plans": "Lập và lọc kịch bản",
    "ai": "AI Agent (Phân tích & Phản biện)",
    "decision": "Quyết định cuối cùng",
}

DETERMINISTIC_VERSION = "deterministic-2.0.0"
_SLEEVE_UNSET = object()


class Pipeline:
    def __init__(self, market, store, agent_council=None):
        self.market = market
        self.store = store
        self.agent_council = agent_council

    async def analyze(self, symbol, settings, universe=None, on_step=None, *, periodic=False, sleeve=_SLEEVE_UNSET, rotation=None):
        symbol = analysis_symbol(symbol)
        session = uuid4().hex
        return await self._analyze(
            symbol,
            settings,
            universe,
            on_step,
            session=session,
            periodic=periodic,
            sleeve=sleeve,
            rotation=rotation,
        )

    async def _analyze(self, symbol, settings, universe, on_step, *, session, periodic=False, sleeve=_SLEEVE_UNSET, rotation=None):
        trace = []
        if sleeve is _SLEEVE_UNSET:
            active_sleeve = None
            if hasattr(self.store, "get_sleeves"):
                try:
                    stored_sleeves = self.store.get_sleeves()
                    if stored_sleeves:
                        s_key, s_cfg = sleeve_for_symbol(stored_sleeves, symbol)
                        if s_key and s_cfg and s_cfg.get("enabled"):
                            active_sleeve = s_key
                            if hasattr(settings, "model_copy"):
                                settings = settings.model_copy(update={
                                    "trading_style": s_cfg["trading_style"],
                                    "min_rr": max(settings.min_rr, s_cfg["min_rr"]),
                                })
                except Exception:
                    active_sleeve = None
        else:
            active_sleeve = sleeve
        profile = sleeve_profile(active_sleeve)

        def emit(step_id, title, kind, status, summary="", details=None, duration_ms=None):
            entry = next((item for item in trace if item["id"] == step_id), None)
            if entry is None:
                entry = {
                    "id": step_id,
                    "title": title,
                    "kind": kind,
                    "status": status,
                    "summary": summary,
                    "details": details,
                    "duration_ms": duration_ms,
                }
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
            if kind != "method" and (status in ("done", "blocked", "error") or step_id == "market"):
                dur = f" ({duration_ms / 1000:.1f}s)" if duration_ms is not None else ""
                self.store.add_log(symbol, stage, f"{title}{dur}: {summary}", level=level)

        def method(key, status, summary="", duration_ms=None):
            emit("method:" + key, METHOD_TITLES[key], "method", status, summary, duration_ms=duration_ms)

        def frames_ready(frames):
            t_ta = time.monotonic()
            micro = frames.get("15m", {})
            ind = micro.get("indicators", {})
            method("momentum", "done", f"RSI14 {ind.get('rsi14', '—')} · MACD histogram {ind.get('macd_histogram', '—')}")
            method("structure", "done", f"Hỗ trợ {ind.get('support', '—')} · Kháng cự {ind.get('resistance', '—')}")
            if any((f or {}).get("technicals") for f in frames.values()):
                method("technicals", "done", format_technicals_summary(frames))
            method(
                "trend",
                "done",
                " · ".join(f"{tf.upper()} {frame['indicators'].get('trend', '—')}" for tf, frame in frames.items()),
                duration_ms=int((time.monotonic() - t_ta) * 1000),
            )
            method("futures", "running")

        result = {
            "agent_session": session,
            "symbol": symbol,
            "venue": VENUE,
            "sleeve": active_sleeve,
            "sleeve_profile": profile["label"],
            "snapshot": None,
            "model": "Deterministic Core",
            "decision_mode": "deterministic",
            "started_at": time.time_ns() // 1_000_000,
            "prompt_version": DETERMINISTIC_VERSION,
            "policy": {
                "min_rr": settings.min_rr,
                "trading_style": settings.trading_style,
                "sleeve": active_sleeve,
                "sleeve_profile": profile["label"],
            },
            "attempts": [],
            "summary": None,
            "timeframes": TIMEFRAMES,
            "trace": trace,
        }
        regime_state = market = None
        proposals, issues = {}, []
        try:
            t0 = time.monotonic()
            emit(
                "market",
                "Thu thập dữ liệu Binance (1D, 4H, 1H, 15m & Futures)",
                "data",
                "running",
                f"Đang tải nến đã đóng và dữ liệu Futures cho {symbol}…",
            )
            for key in ("trend", "momentum", "structure"):
                method(key, "running", "Đang nhận và xử lý nến đa khung")
            options = {"on_frames": frames_ready} if isinstance(self.market, Market) else {}
            market = await self.market.snapshot(symbol, universe=universe, **options)
            if not options:
                frames_ready(market["timeframes"])
            fut = market.get("futures") or {}
            sources = [name for name in ("funding", "oi_context", "order_book", "taker") if fut.get(name)]
            method("futures", "done" if sources else "unavailable", " · ".join(sources))
            result["snapshot"] = market
            close_15m = market["timeframes"]["15m"]["indicators"]["close"]
            emit(
                "market",
                "Thu thập dữ liệu Binance (1D, 4H, 1H, 15m & Futures)",
                "data",
                "done",
                f"Đã xác minh 4 khung thời gian · Giá đóng 15m: {close_15m:g}",
                duration_ms=int((time.monotonic() - t0) * 1000),
            )

            t_regime = time.monotonic()
            method("regime", "running")
            regime_state = detect_regime(market)
            method("regime", "done", regime_state["regime"])

            if isinstance(rotation, dict) and rotation.get("phase"):
                result["rotation"] = rotation
                eth_vs_btc = rotation.get("eth_vs_btc_pct")
                eb_txt = f" · ETH/BTC {eth_vs_btc:+.2f}%" if isinstance(eth_vs_btc, (int, float)) else ""
                method("rotation", "done", f"{rotation['phase']} ({rotation['label']}){eb_txt}")

            method("plans", "running")
            raw_proposals = plans(market, settings.min_rr, regime_state["regime"], sleeve=active_sleeve)
            result["regime"] = regime_state
            emit(
                "regime",
                f"Market Regime · {regime_state['regime']}",
                "gate",
                "done" if regime_state["tradable"] else "blocked",
                " · ".join(regime_state.get("reasons") or ()),
                details=regime_state,
                duration_ms=int((time.monotonic() - t_regime) * 1000),
            )
            t_selector = time.monotonic()
            proposals, selector_notes = filter_plans_by_regime(
                raw_proposals, regime_state, market, settings.min_rr, sleeve=active_sleeve
            )
            style = settings.trading_style
            if style != "intraday":
                proposals = {key: plan for key, plan in proposals.items() if plan["trigger_kind"] == style}
                selector_notes.append(f"Phong cách Intraday · {style}: còn {len(proposals)} kế hoạch")
            if selector_notes:
                emit(
                    "selector",
                    "Adaptive Strategy Selector",
                    "gate",
                    "done" if proposals else "blocked",
                    " | ".join(selector_notes),
                    details={"raw_plans": list(raw_proposals), "eligible_plans": list(proposals), "notes": selector_notes},
                    duration_ms=int((time.monotonic() - t_selector) * 1000),
                )
            method("plans", "done", ", ".join(proposals) or "Không có kịch bản hợp lệ")
            method("decision", "running")
            if not regime_state["tradable"]:
                issues.extend(regime_state.get("reasons") or [f"Regime {regime_state['regime']} chặn mở vị thế mới"])
        except DataError as exc:
            issues.append(str(exc))
            if trace and trace[-1]["status"] == "running":
                trace[-1]["status"] = "error"
                trace[-1]["summary"] = str(exc)
        except (KeyError, TypeError, ValueError, OverflowError):
            issues.append("Dữ liệu hoặc cấu hình phân tích không hợp lệ")
            if trace and trace[-1]["status"] == "running":
                trace[-1]["status"] = "error"
                trace[-1]["summary"] = issues[-1]

        if issues:
            for item in list(trace):
                if item["kind"] == "method" and item["status"] in ("running", "error"):
                    method(item["id"].split(":")[1], "error", issues[-1])

        result["plans"] = proposals
        strict_mode = bool(getattr(settings, "deterministic_strict", True))
        fut_filter = bool(getattr(settings, "futures_oi_mark_filter", False))
        ai_provider = getattr(settings, "ai_provider", "off")
        model_label = settings.active_ai_model() if hasattr(settings, "active_ai_model") else "Deterministic Core"
        result["model"] = model_label

        t_det = time.monotonic()
        eligible_proposals, det_notes, det_blocks = eligible_deterministic_plans(
            proposals,
            regime_state,
            market,
            strict_mode=strict_mode,
            futures_oi_mark_filter=fut_filter,
            sleeve=active_sleeve,
        )
        det_ready = not issues and bool(eligible_proposals)
        emit(
            "deterministic",
            "Bộ lọc Deterministic & Lọc Futures",
            "filter",
            "done" if det_ready else "blocked",
            (
                f"Đạt lọc {len(eligible_proposals)} kịch bản ({', '.join(eligible_proposals)})"
                if det_ready
                else "; ".join(issues or det_blocks or ["Không có kịch bản đạt lọc"])
            ),
            details={"strict_mode": strict_mode, "futures_oi_mark_filter": fut_filter, "notes": det_notes},
            duration_ms=int((time.monotonic() - t_det) * 1000),
        )

        periodic_scope = getattr(settings, "ai_periodic_scope", "eligible")
        if periodic:
            if periodic_scope == "all":
                should_run_ai = not issues
            elif periodic_scope == "candidates":
                should_run_ai = not issues and bool(proposals)
            else:
                should_run_ai = det_ready
        else:
            should_run_ai = det_ready or (not issues and ai_provider == "chatgpt_web")
        if ai_provider != "off":
            if should_run_ai:
                council = self.agent_council or AgentCouncil(LLMClient(store=self.store))
                method("ai", "running", f"Đang chạy {model_label}…")
                t_ai = time.monotonic()
                ai_step_t = [t_ai]

                def on_ai_event(role, st, msg):
                    title = "AI Analyst" if role == "analyst" else "AI Critic"
                    dur = int((time.monotonic() - ai_step_t[0]) * 1000) if st in ("done", "error", "blocked") else None
                    emit(f"ai_{role}", title, "ai", st, msg, duration_ms=dur)
                    if st in ("done", "error", "blocked") or st == "running":
                        ai_step_t[0] = time.monotonic()

                try:
                    ai_res = await council.run(
                        session=session,
                        symbol=symbol,
                        market=market,
                        regime_state=regime_state,
                        proposals=eligible_proposals,
                        settings=settings,
                        on_event=on_ai_event,
                        deterministic_blocks=det_blocks,
                    )
                    result["attempts"] = ai_res["attempts"]
                    decision = ai_res["decision"]
                    result["summary"] = ai_res["summary"]
                    result["decision_mode"] = "ai_agent"
                    if ai_provider == "chatgpt_web":
                        from .chatgpt_web import CHATGPT_WEB_PROMPT_VERSION

                        result["prompt_version"] = CHATGPT_WEB_PROMPT_VERSION
                    else:
                        result["prompt_version"] = AGENT_PROMPT_VERSION
                    method("ai", "done", f"{decision['direction']} · {decision.get('ai_verdict') or '—'}")
                except AgentError as exc:
                    self.store.add_log(symbol, "AI", f"AI Agent không khả dụng ({exc})", level="WARN")
                    method("ai", "error", str(exc))
                    emit("ai_fallback", "AI Agent", "ai", "error", str(exc), duration_ms=int((time.monotonic() - t_ai) * 1000))
                    if getattr(settings, "ai_fallback_to_deterministic", True):
                        decision = decide_deterministic(
                            proposals,
                            regime_state,
                            market,
                            issues,
                            strict_mode=strict_mode,
                            futures_oi_mark_filter=fut_filter,
                            sleeve=active_sleeve,
                        )
                        decision["selector_notes"] = [
                            *list(decision.get("selector_notes") or []),
                            f"Fallback sang Deterministic do AI lỗi: {exc}",
                        ]
                        result["decision_mode"] = "deterministic_fallback"
                        result["ai_fallback_reason"] = str(exc)
                        result["model"] = f"{model_label} → Deterministic Fallback"
                        result["summary"] = (
                            f"[Fallback Deterministic — AI lỗi: {exc}] "
                            + deterministic_summary(symbol, decision, regime_state, market)
                        )
                    else:
                        issues.append(f"AI Agent lỗi (fail-closed): {exc}")
                        decision = decide_deterministic(
                            proposals,
                            regime_state,
                            market,
                            issues,
                            strict_mode=strict_mode,
                            futures_oi_mark_filter=fut_filter,
                            sleeve=active_sleeve,
                        )
                        decision["decision_source"] = "ai_agent"
                        result["decision_mode"] = "ai_agent"
                        result["summary"] = deterministic_summary(symbol, decision, regime_state, market)
            else:
                method("ai", "skipped", "Không có kịch bản đạt lọc Deterministic — bỏ qua gọi AI")
                decision = decide_deterministic(
                    proposals,
                    regime_state,
                    market,
                    issues,
                    strict_mode=strict_mode,
                    futures_oi_mark_filter=fut_filter,
                    sleeve=active_sleeve,
                )
                result["summary"] = deterministic_summary(symbol, decision, regime_state, market)
        else:
            method("ai", "skipped", "AI Agent đang tắt (chỉ dùng Deterministic Core)")
            decision = decide_deterministic(
                proposals,
                regime_state,
                market,
                issues,
                strict_mode=strict_mode,
                futures_oi_mark_filter=fut_filter,
                sleeve=active_sleeve,
            )
            result["summary"] = deterministic_summary(symbol, decision, regime_state, market)

        t_gate = time.monotonic()
        if decision["direction"] != "NO TRADE":
            try:
                if await self.market.client.clock() >= decision["expires_at"]:
                    issues.append("Tín hiệu đã quá thời hạn hiệu lực trong khi phân tích")
            except (DataError, KeyError, TypeError, ValueError):
                issues.append("Không xác nhận được độ mới tại thời điểm ra quyết định")
            if issues:
                if result["decision_mode"] == "ai_agent":
                    decision = {
                        **decision,
                        "direction": "NO TRADE",
                        "plan_id": None,
                        "entry": None,
                        "stop": None,
                        "target": None,
                        "tp1": None,
                        "tp2": None,
                        "risk_reward": None,
                        "entry_condition": None,
                        "invalidation": None,
                        "stop_logic": None,
                        "target_logic": None,
                        "risk": None,
                        "unresolved_issues": list(issues),
                    }
                    result["summary"] = deterministic_summary(symbol, decision, regime_state, market)
                else:
                    decision = decide_deterministic(
                        proposals,
                        regime_state,
                        market,
                        issues,
                        strict_mode=strict_mode,
                        futures_oi_mark_filter=fut_filter,
                    )
                    prefix = (
                        f"[Fallback Deterministic — AI lỗi: {result['ai_fallback_reason']}] "
                        if result.get("ai_fallback_reason")
                        else ""
                    )
                    result["summary"] = prefix + deterministic_summary(symbol, decision, regime_state, market)

        gate_ok = decision["direction"] != "NO TRADE"
        gate_summary = (
            f"Quyết định {decision['direction']} · Entry {decision['entry']:g} · SL {decision['stop']:g} · TP {decision['target']:g} (R/R {decision['risk_reward']:.2f})"
            if gate_ok
            else "Quyết định NO TRADE" + (f" · {'; '.join(decision['unresolved_issues'])}" if decision["unresolved_issues"] else "")
        )
        method("decision", "done", gate_summary)
        emit(
            "gate",
            "Gate kiểm chứng & Quyết định cuối cùng",
            "gate",
            "done" if gate_ok else "blocked",
            gate_summary,
            duration_ms=int((time.monotonic() - t_gate) * 1000),
        )
        result["duration_ms"] = max(0, (time.time_ns() // 1_000_000) - result["started_at"])
        result["decision"] = decision
        result["id"] = self.store.save("analysis", symbol, result)
        return result
