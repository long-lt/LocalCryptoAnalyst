import time
from uuid import uuid4

from .binance import DataError, VENUE, analysis_symbol
from .decision import decide_deterministic, deterministic_summary, plans
from .market import Market, TIMEFRAMES
from .regime import detect_regime, filter_plans_by_regime

METHOD_TITLES = {
    "trend": "Xu hướng đa khung",
    "momentum": "Động lượng và khối lượng",
    "structure": "Cấu trúc giá",
    "regime": "Trạng thái thị trường",
    "futures": "Dữ liệu Futures",
    "plans": "Lập và lọc kịch bản",
    "decision": "Quyết định cuối cùng",
}

DETERMINISTIC_VERSION = "deterministic-2.0.0"


class Pipeline:
    def __init__(self, market, store):
        self.market = market
        self.store = store

    async def analyze(self, symbol, settings, universe=None, on_step=None, *, periodic=False):
        _ = periodic
        symbol = analysis_symbol(symbol)
        session = uuid4().hex
        return await self._analyze(symbol, settings, universe, on_step, session=session)

    async def _analyze(self, symbol, settings, universe, on_step, *, session):
        trace = []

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

        def method(key, status, summary=""):
            emit("method:" + key, METHOD_TITLES[key], "method", status, summary)

        def frames_ready(frames):
            micro = frames.get("15m", {})
            ind = micro.get("indicators", {})
            method(
                "trend",
                "done",
                " · ".join(f"{tf.upper()} {frame['indicators'].get('trend', '—')}" for tf, frame in frames.items()),
            )
            method("momentum", "done", f"RSI14 {ind.get('rsi14', '—')} · MACD histogram {ind.get('macd_histogram', '—')}")
            method("structure", "done", f"Hỗ trợ {ind.get('support', '—')} · Kháng cự {ind.get('resistance', '—')}")
            method("futures", "running")

        result = {
            "agent_session": session,
            "symbol": symbol,
            "venue": VENUE,
            "snapshot": None,
            "model": "Deterministic Core",
            "decision_mode": "deterministic",
            "started_at": time.time_ns() // 1_000_000,
            "prompt_version": DETERMINISTIC_VERSION,
            "policy": {"min_rr": settings.min_rr, "trading_style": settings.trading_style},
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

            method("regime", "running")
            regime_state = detect_regime(market)
            method("regime", "done", regime_state["regime"])
            method("plans", "running")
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
        decision = decide_deterministic(
            proposals,
            regime_state,
            market,
            issues,
            strict_mode=strict_mode,
            futures_oi_mark_filter=fut_filter,
        )
        det_ok = decision["direction"] != "NO TRADE"
        emit(
            "deterministic",
            "Bộ chọn Deterministic & Lọc Futures",
            "filter",
            "done" if det_ok else "blocked",
            (
                f"Chọn {decision['plan_id']} ({decision['direction']}) · R/R {decision['risk_reward']:.2f}"
                if det_ok
                else "; ".join(decision["unresolved_issues"])
            ),
            details={"strict_mode": strict_mode, "futures_oi_mark_filter": fut_filter,
                     "notes": decision.get("selector_notes") or []},
        )
        if det_ok:
            try:
                if await self.market.client.clock() >= decision["expires_at"]:
                    issues.append("Tín hiệu đã quá thời hạn hiệu lực trong khi phân tích")
            except (DataError, KeyError, TypeError, ValueError):
                issues.append("Không xác nhận được độ mới tại thời điểm ra quyết định")
            if issues:
                decision = decide_deterministic(
                    proposals,
                    regime_state,
                    market,
                    issues,
                    strict_mode=strict_mode,
                    futures_oi_mark_filter=fut_filter,
                )
        result["summary"] = deterministic_summary(symbol, decision, regime_state, market)

        gate_ok = decision["direction"] != "NO TRADE"
        gate_summary = (
            f"Quyết định {decision['direction']} · Entry {decision['entry']:g} · SL {decision['stop']:g} · TP {decision['target']:g} (R/R {decision['risk_reward']:.2f})"
            if gate_ok
            else "Quyết định NO TRADE" + (f" · {'; '.join(decision['unresolved_issues'])}" if decision["unresolved_issues"] else "")
        )
        method("decision", "done", gate_summary)
        emit("gate", "Gate kiểm chứng & Quyết định cuối cùng", "gate", "done" if gate_ok else "blocked", gate_summary)
        result["decision"] = decision
        result["id"] = self.store.save("analysis", symbol, result)
        return result
