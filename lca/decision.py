from bisect import bisect_left
from math import isfinite

from .binance import INTERVALS
from .sleeves import sleeve_profile
from .technicals import confluence_for_plan

METHOD_VERSION = "decision-1.3.0"


MIN_AUTO_TRADE_RR = 1.5


def minimum_fill_rr(configured: float, regime: str | None) -> float:
    floor = 1.8 if regime == "HIGH_VOLATILITY" else MIN_AUTO_TRADE_RR
    return max(floor, configured)


def checked_fill_rr(direction: str, fill: float, stop: float, target: float,
                    minimum_rr: float, regime: str | None = None) -> float:
    """Validate the unrounded reward/risk ratio at the execution price."""
    sign = 1 if direction == "LONG" else -1
    risk = sign * (fill - stop)
    reward = sign * (target - fill)
    if not (risk > 0 and reward > 0):
        raise ValueError("Giá vào đã vượt qua SL hoặc TP")
    rr = reward / risk
    threshold = minimum_fill_rr(minimum_rr, regime)
    if not isfinite(rr) or rr < threshold:
        raise ValueError(f"R/R tại giá vào {rr:.2f} thấp hơn {threshold:g}")
    return rr


def confirmation_hold_level(direction: str, entry: float, stop: float) -> float:
    sign = 1 if direction == "LONG" else -1
    plan_risk = abs(entry - stop)
    return round(entry - sign * round(0.35 * plan_risk, 8), 8)


def select_confirmation_candle_index(close_times: list[int], confirmation_at: int) -> int | None:
    """Return index of the 15m candle closing at confirmation_at - 1 ms, or None if missing."""
    target = int(confirmation_at) - 1
    idx = bisect_left(close_times, target)
    if idx < len(close_times) and int(close_times[idx]) == target:
        return idx
    return None


def evaluate_confirmation_candle(
    direction: str,
    kind: str,
    entry: float,
    stop: float,
    *,
    high: float,
    low: float,
    close: float,
) -> tuple[bool, float]:
    """Shared 15m confirmation rule used by both Paper Trader and Historical Decision Replay."""
    sign = 1 if direction == "LONG" else -1
    hold_level = confirmation_hold_level(direction, entry, stop)
    if kind == "pullback":
        adverse_extreme = low if sign > 0 else high
        confirmed = sign * (close - hold_level) >= 0 and sign * (adverse_extreme - stop) > 0
        return confirmed, hold_level
    confirmed = sign * (close - entry) > 0
    if kind == "retest":
        confirmed = confirmed and (low <= entry <= high)
    return confirmed, hold_level


def _compute_tp1(
    direction: str,
    entry: float,
    stop: float,
    target: float,
    levels: dict | None = None,
    *,
    tp1_r_multiple: float = 1.0,
) -> float | None:
    sign = 1 if direction == "LONG" else -1
    risk = sign * (entry - stop)
    reward = sign * (target - entry)
    if not (isfinite(risk) and isfinite(reward) and risk > 0 and reward > 0):
        return None
    min_r = max(0.5, float(tp1_r_multiple or 1.0))
    if levels:
        candidates = []
        for val in levels.values():
            if isinstance(val, (int, float)) and isfinite(val) and val > 0:
                dist = sign * (val - entry)
                if min_r * risk <= dist <= 0.75 * reward:
                    candidates.append((dist, float(val)))
        if candidates:
            _, best = min(candidates, key=lambda item: item[0])
            return round(best, 8)
    if reward > min_r * risk:
        return round(entry + sign * min_r * risk, 8)
    return round(entry + sign * 0.5 * reward, 8)


def plans(snapshot, minimum_rr, regime=None, *, sleeve: str | None = None):
    minimum_rr = minimum_fill_rr(minimum_rr, regime)
    profile = sleeve_profile(sleeve)
    tp1_mult = float(profile.get("tp1_r_multiple", 1.0))
    frames = snapshot["timeframes"]
    micro = frames["15m"]["indicators"]
    price = micro["close"]
    atr14 = micro.get("atr14")
    levels = {}
    for tf, frame in frames.items():
        for kind in ("support", "resistance"):
            levels[f"{tf}.{kind}"] = frame["indicators"][kind]
        for side in ("highs", "lows"):
            for i, pivot in enumerate(frame["structure"][f"swing_{side}"]):
                levels[f"{tf}.swing_{side}.{i}"] = pivot["price"]
    proposals = {}
    as_of = snapshot.get("as_of")
    observed_at = as_of if isinstance(as_of, int) and as_of > 0 else frames["15m"]["last_closed_at"]
    step = INTERVALS["15m"]
    ready_at = (observed_at // step + 1) * step
    expires_at = ready_at + step
    for direction, sign, entry_key, stop_key in (
        ("LONG", 1, "15m.resistance", "15m.support"),
        ("SHORT", -1, "15m.support", "15m.resistance"),
    ):
        entry, struct_stop = levels[entry_key], levels[stop_key]
        stop = struct_stop
        stop_logic = f"Structural level {stop_key}"
        stop_evidence = stop_key
        if isinstance(atr14, (int, float)) and isfinite(atr14) and atr14 > 0:
            atr_stop = round(entry - sign * (2.0 * atr14), 8)
            if atr_stop > 0 and sign * (atr_stop - struct_stop) > 0 and sign * (price - atr_stop) > 0:
                stop = atr_stop
                stop_logic = f"Dynamic SL 2×ATR14 (tighter than {stop_key} {struct_stop:g})"
                stop_evidence = "15m.indicators"
        risk = sign * (entry - stop)
        if risk <= 0 or sign * (price - stop) <= 0:
            continue
        broken = sign * (price - entry) >= 0
        reference = price if broken else entry
        candidates = sorted(
            (sign * (value - entry), key, value)
            for key, value in levels.items()
            if not key.startswith("15m.") and sign * (value - reference) > 0
        )
        chosen = next(
            ((reward, target_key, target) for reward, target_key, target in candidates
             if isfinite(reward / risk) and (reward / risk) >= minimum_rr),
            None,
        )
        if chosen is None:
            continue
        reward, target_key, target = chosen
        rr = reward / risk
        kind = "retest" if broken else "breakout"
        tp1 = _compute_tp1(direction, entry, stop, target, levels, tp1_r_multiple=tp1_mult)
        condition = (
            f"Next 15m candle tests {entry:g} and closes {'above' if sign > 0 else 'below'} it; fill at live mark price if R/R >= {minimum_rr:g}."
            if broken else
            f"Next 15m candle closes {'above' if sign > 0 else 'below'} {entry:g}; fill at live mark price if R/R >= {minimum_rr:g}."
        )
        proposals[f"{direction.lower()}-{kind}"] = {
            "direction": direction, "entry": entry, "stop": stop, "target": target, "tp1": tp1, "tp2": target,
            "risk_reward": rr,
            "trigger_kind": kind,
            "entry_condition": condition,
            "invalidation": f"Live price {'<=' if sign > 0 else '>='} {stop:g} or signal expires.",
            "stop_logic": stop_logic,
            "target_logic": f"Nearest structural target meeting R/R ({target_key})",
            "risk": {"price_distance": risk, "fraction_of_entry": risk / entry},
            "evidence": [entry_key, stop_evidence, target_key],
            "confirmation_at": ready_at,
            "expires_at": expires_at,
        }

    # Chiến lược Trend-Pullback / Continuation từ vùng giá hiện tại khi có ATR14 & EMA20
    ema20 = micro.get("ema20")
    rsi15 = micro.get("rsi14")
    ind_1h = (frames.get("1h") or {}).get("indicators") or {}
    t1h = ind_1h.get("trend")
    atr1h = ind_1h.get("atr14")
    if isinstance(atr14, (int, float)) and isfinite(atr14) and atr14 > 0 and isinstance(ema20, (int, float)) and isfinite(ema20):
        for direction, sign, stop_key, local_target_key in (
            ("LONG", 1, "15m.support", "15m.resistance"),
            ("SHORT", -1, "15m.resistance", "15m.support"),
        ):
            # Yêu cầu đồng thuận xu hướng 1H (fail-closed khi thiếu hoặc giá trị lạ) và không mua/bán đuổi theo RSI15m
            if (sign > 0 and t1h != "BULLISH") or (sign < 0 and t1h != "BEARISH"):
                continue
            if isinstance(rsi15, (int, float)) and isfinite(rsi15):
                if (sign > 0 and rsi15 > 65.0) or (sign < 0 and rsi15 < 35.0):
                    continue
            struct_stop = levels.get(stop_key)
            if not isinstance(struct_stop, (int, float)) or not isfinite(struct_stop):
                continue
            entry = round(float(price), 8)
            if isinstance(atr1h, (int, float)) and isfinite(atr1h) and atr1h > 0:
                stop = round(entry - sign * (1.5 * atr1h), 8)
                stop_logic = "Noise-resistant SL 1.5×ATR14(1H)"
                stop_evidence = "1h.indicators"
            else:
                stop = struct_stop
                stop_logic = f"Structural level {stop_key}"
                stop_evidence = stop_key
                atr_stop = round(entry - sign * (1.8 * atr14), 8)
                if atr_stop > 0 and sign * (atr_stop - struct_stop) > 0 and sign * (entry - atr_stop) > 0:
                    stop = atr_stop
                    stop_logic = f"Dynamic SL 1.8×ATR14 (tighter than {stop_key} {struct_stop:g})"
                    stop_evidence = "15m.indicators"
            risk = sign * (entry - stop)
            if stop <= 0 or risk <= 0:
                continue
            req_rr = max(float(minimum_rr), 2.0) if stop_evidence == "1h.indicators" else float(minimum_rr)
            candidates = sorted(
                (sign * (value - entry), key, value)
                for key, value in levels.items()
                if (key == local_target_key or not key.startswith("15m.")) and sign * (value - entry) > 0
            )
            chosen = next(
                ((reward, target_key, target) for reward, target_key, target in candidates
                 if isfinite(reward / risk) and (reward / risk) >= req_rr),
                None,
            )
            if chosen is not None:
                reward, target_key, target = chosen
                target_logic = f"Nearest structural target meeting R/R ({target_key})"
            elif stop_evidence == "1h.indicators":
                reward = risk * req_rr
                target = round(entry + sign * reward, 8)
                target_key = "1h.indicators"
                target_logic = f"{req_rr:g}R target from ATR14(1H) risk distance"
            else:
                continue
            rr = reward / risk
            tp1 = _compute_tp1(direction, entry, stop, target, levels, tp1_r_multiple=tp1_mult)
            tol = round(0.35 * risk, 8)
            hold_level = round(entry - sign * tol, 8)
            condition = (
                f"Next 15m candle closes {'>=' if sign > 0 else '<='} {hold_level:g} without hitting SL {stop:g}; fill at live mark price if R/R >= {minimum_rr:g}."
            )
            proposals[f"{direction.lower()}-pullback"] = {
                "direction": direction, "entry": entry, "stop": stop, "target": target, "tp1": tp1, "tp2": target,
                "risk_reward": rr,
                "trigger_kind": "pullback",
                "entry_condition": condition,
                "invalidation": f"Live price {'<=' if sign > 0 else '>='} {stop:g} or signal expires.",
                "stop_logic": stop_logic,
                "target_logic": target_logic,
                "risk": {"price_distance": risk, "fraction_of_entry": risk / entry},
                "evidence": list(dict.fromkeys(["15m.indicators", stop_evidence, target_key])),
                "confirmation_at": ready_at,
                "expires_at": expires_at,
            }
    return proposals


def evaluate_futures_filters(
    plan: dict,
    market: dict,
    *,
    strict_oi_mark: bool = False,
) -> tuple[bool, list[str], list[str]]:
    """Evaluate deterministic Futures crowding, OI expansion, and mark-basis alignment."""
    futures = (market or {}).get("futures") or {}
    direction = (plan or {}).get("direction")
    sign = 1 if direction == "LONG" else (-1 if direction == "SHORT" else 0)
    blocking: list[str] = []
    notes: list[str] = []

    rate = (futures.get("funding") or {}).get("rate")
    if isinstance(rate, (int, float)) and isfinite(rate) and sign != 0:
        if (sign > 0 and rate >= 0.001) or (sign < 0 and rate <= -0.001):
            blocking.append(f"Futures filter: funding crowding cực đoan ({rate * 100:+.4f}%) cùng chiều {direction}")
        elif (sign > 0 and rate >= 0.0005) or (sign < 0 and rate <= -0.0005):
            notes.append(f"Cảnh báo funding cùng chiều cao ({rate * 100:+.4f}%)")

    if strict_oi_mark:
        oi_change = (futures.get("oi_context") or {}).get("oi_change")
        if not isinstance(oi_change, (int, float)) or not isfinite(oi_change):
            blocking.append("Futures filter: thiếu dữ liệu OI 15m")
        elif oi_change <= 0:
            blocking.append(f"Futures filter: OI 15m không tăng ({oi_change * 100:+.3f}%)")

        mark_price = (futures.get("funding") or {}).get("mark_price")
        close_15m = (((market or {}).get("timeframes") or {}).get("15m") or {}).get("indicators", {}).get("close")
        if (
            not isinstance(mark_price, (int, float))
            or not isinstance(close_15m, (int, float))
            or not isfinite(mark_price)
            or not isfinite(close_15m)
            or close_15m <= 0
        ):
            blocking.append("Futures filter: thiếu dữ liệu mark price hoặc giá đóng 15m")
        else:
            basis = ((mark_price / close_15m) - 1.0) * sign
            if basis < 0:
                blocking.append(f"Futures filter: mark basis ngược chiều {direction} ({basis * 10000:+.2f} bps)")

    return len(blocking) == 0, blocking, notes


def eligible_deterministic_plans(
    proposals: dict | None,
    regime_state: dict | None,
    market: dict | None,
    *,
    strict_mode: bool = True,
    futures_oi_mark_filter: bool = False,
    sleeve: str | None = None,
) -> tuple[dict[str, dict], list[str], list[str]]:
    """Filter proposals by regime, sleeve-aware trend alignment, and Futures checks."""
    if not proposals:
        return {}, [], ["Không có kế hoạch đủ điều kiện R/R"]

    profile = sleeve_profile(sleeve)
    regime = (regime_state or {}).get("regime") or "UNKNOWN"
    if not (regime_state or {}).get("tradable", False):
        reasons = list((regime_state or {}).get("reasons") or [f"Regime {regime} chặn mở vị thế mới"])
        return {}, [], reasons

    notes: list[str] = []
    blocking_reasons: list[str] = []
    if strict_mode and regime == "RANGE":
        return {}, notes, ["Deterministic strict: đứng ngoài trong trạng thái RANGE"]

    frames = (market or {}).get("timeframes") or {}
    t4h = ((frames.get("4h") or {}).get("indicators") or {}).get("trend")
    t1h = ((frames.get("1h") or {}).get("indicators") or {}).get("trend")
    req_4h = bool(profile.get("require_4h_trend", True))
    eligible: dict[str, dict] = {}
    for pid, plan in proposals.items():
        kind = plan.get("trigger_kind")
        direction = plan.get("direction")
        if strict_mode:
            if kind == "breakout":
                notes.append(f"Loại {pid}: chế độ strict chặn breakout")
                continue
            if req_4h:
                if (direction == "LONG" and t4h != "BULLISH") or (direction == "SHORT" and t4h != "BEARISH"):
                    notes.append(f"Loại {pid}: thiếu đồng thuận xu hướng 4H ({t4h or '—'})")
                    continue
            else:
                if (direction == "LONG" and t1h != "BULLISH") or (direction == "SHORT" and t1h != "BEARISH"):
                    notes.append(f"Loại {pid}: thiếu đồng thuận xu hướng 1H cho rổ {profile['label']} ({t1h or '—'})")
                    continue
        ok_fut, fut_blocks, fut_notes = evaluate_futures_filters(
            plan, market, strict_oi_mark=futures_oi_mark_filter
        )
        notes.extend(fut_notes)
        if not ok_fut:
            notes.extend(fut_blocks)
            blocking_reasons.extend(fut_blocks)
            continue
        eligible[pid] = plan

    if not eligible:
        reasons = blocking_reasons or notes or ["Không có kế hoạch đạt bộ lọc Deterministic"]
        return {}, notes, list(dict.fromkeys(reasons))
    return eligible, notes, []


def select_deterministic_plan(
    proposals: dict | None,
    regime_state: dict | None,
    market: dict | None,
    *,
    strict_mode: bool = True,
    futures_oi_mark_filter: bool = False,
    sleeve: str | None = None,
) -> tuple[str | None, dict | None, list[str], list[str]]:
    """Select the highest-priority deterministic plan after regime, sleeve trend, and Futures gates."""
    eligible, notes, blocks = eligible_deterministic_plans(
        proposals,
        regime_state,
        market,
        strict_mode=strict_mode,
        futures_oi_mark_filter=futures_oi_mark_filter,
        sleeve=sleeve,
    )
    if not eligible:
        return None, None, notes, blocks

    kind_rank = {"pullback": 0, "retest": 1, "breakout": 2}
    candidates = sorted(
        eligible.items(),
        key=lambda kv: (kind_rank.get(kv[1].get("trigger_kind"), 3), -float(kv[1].get("risk_reward") or 0.0), kv[0]),
    )
    best_id, best_plan = candidates[0]
    return best_id, best_plan, notes, []


def decide_deterministic(
    proposals: dict | None,
    regime_state: dict | None,
    market: dict | None,
    issues=(),
    *,
    strict_mode: bool = True,
    futures_oi_mark_filter: bool = False,
    forecast: dict | None = None,
    sleeve: str | None = None,
) -> dict:
    """Produce a locked deterministic trading decision without LLM intervention."""
    unresolved = list(issues)
    if unresolved:
        return {
            "direction": "NO TRADE", "plan_id": None, "entry": None, "stop": None, "target": None,
            "tp1": None, "tp2": None,
            "risk_reward": None, "entry_condition": None, "invalidation": None, "stop_logic": None,
            "target_logic": None, "risk": None, "confidence": None, "decision_source": "deterministic",
            "selector_notes": [], "forecast": forecast, "unresolved_issues": unresolved, "method": METHOD_VERSION,
        }

    plan_id, plan, notes, blocks = select_deterministic_plan(
        proposals, regime_state, market,
        strict_mode=strict_mode, futures_oi_mark_filter=futures_oi_mark_filter, sleeve=sleeve,
    )
    if not plan_id or not plan:
        return {
            "direction": "NO TRADE", "plan_id": None, "entry": None, "stop": None, "target": None,
            "tp1": None, "tp2": None,
            "risk_reward": None, "entry_condition": None, "invalidation": None, "stop_logic": None,
            "target_logic": None, "risk": None, "confidence": None, "decision_source": "deterministic",
            "selector_notes": notes, "forecast": forecast,
            "unresolved_issues": blocks or ["Không có kế hoạch phù hợp"],
            "method": METHOD_VERSION,
        }

    regime = (regime_state or {}).get("regime") or "UNKNOWN"
    rr = float(plan.get("risk_reward") or 0.0)
    confidence = "MEDIUM" if rr >= 2.0 and regime in ("TRENDING_UP", "TRENDING_DOWN") else "LOW"
    return {
        **plan,
        "tp1": plan.get("tp1"),
        "tp2": plan.get("tp2", plan.get("target")),
        "plan_id": plan_id,
        "confidence": confidence,
        "decision_source": "deterministic",
        "selector_notes": notes,
        "forecast": forecast,
        "unresolved_issues": [],
        "method": METHOD_VERSION,
    }


def deterministic_summary(
    symbol: str,
    decision: dict,
    regime_state: dict | None,
    market: dict | None,
    forecast: dict | None = None,
) -> str:
    """Build a concise Vietnamese factual summary for deterministic decisions."""
    regime = (regime_state or {}).get("regime") or "UNKNOWN"
    frames = (market or {}).get("timeframes") or {}
    trends = " · ".join(
        f"{tf.upper()} {frames[tf]['indicators'].get('trend', '—')}"
        for tf in ("1d", "4h", "1h", "15m") if tf in frames
    )
    ewma_txt = (
        f" · EWMA {forecast['horizon']}×{forecast['timeframe'].upper()} "
        f"[{forecast['p10_pct']:+.2f}% .. {forecast['p90_pct']:+.2f}%]"
        if forecast else ""
    )
    direction = decision.get("direction", "NO TRADE")
    if direction == "NO TRADE":
        reason = "; ".join(decision.get("unresolved_issues") or []) or "Chưa đạt điều kiện vào lệnh"
        return f"{symbol} [{regime}] đứng ngoài (NO TRADE): {reason}." + (f" ({trends}{ewma_txt})" if trends else "")
    return (
        f"{symbol} [{regime}] chọn {decision.get('plan_id') or direction} ({direction}) · "
        f"Entry {decision['entry']:g} · SL {decision['stop']:g} · TP {decision['target']:g} · "
        f"R/R {decision['risk_reward']:.2f}" + (f" · {trends}" if trends else "") + ewma_txt
    )


def signal_quality(result: dict) -> dict:
    """Compute a deterministic Signal Quality score (0..100), classification label, and review status."""
    decision = (result or {}).get("decision") or {}
    direction = decision.get("direction")
    frames = ((result or {}).get("snapshot") or {}).get("timeframes") or {}
    regime_name = ((result or {}).get("regime") or {}).get("regime")
    futures = ((result or {}).get("snapshot") or {}).get("futures") or {}
    attempts = (result or {}).get("attempts") or []
    mode = (result or {}).get("decision_mode") or decision.get("decision_source") or ""
    sleeve = (result or {}).get("sleeve") or ((result or {}).get("policy") or {}).get("sleeve")
    profile = sleeve_profile(sleeve)

    total = 0.0
    if direction in ("LONG", "SHORT"):
        expected_trend = "BULLISH" if direction == "LONG" else "BEARISH"
        tf_weights = profile["tf_weights"]
        for tf, (full_pts, mixed_pts) in tf_weights.items():
            trend = ((frames.get(tf) or {}).get("indicators") or {}).get("trend")
            if trend == expected_trend:
                total += full_pts
            elif trend == "MIXED":
                total += mixed_pts

        rr = float(decision.get("risk_reward") or 0.0)
        if rr >= 3.0:
            total += 20
        elif rr >= 2.5:
            total += 16
        elif rr >= 2.0:
            total += 12
        elif rr >= 1.5:
            total += 8

        if (regime_name == "TRENDING_UP" and direction == "LONG") or (
            regime_name == "TRENDING_DOWN" and direction == "SHORT"
        ):
            total += 15
        elif regime_name in ("HIGH_VOLATILITY", "RANGE"):
            total += 6

        last_rev = (attempts[-1].get("reviewer") or {}) if attempts else {}
        if last_rev.get("verdict") == "ACCEPT":
            total += 6 if last_rev.get("non_blocking_issues") else 10
        elif mode in ("deterministic", "deterministic_fallback"):
            total += 8

        funding = futures.get("funding") or {}
        rate = funding.get("rate")
        if isinstance(rate, (int, float)) and isfinite(rate) and not funding.get("unusual"):
            total += 2

        oi_change = (futures.get("oi_context") or {}).get("oi_change")
        if isinstance(oi_change, (int, float)) and isfinite(oi_change) and oi_change > 0:
            total += 2

        taker = (futures.get("taker") or {}).get("buy_share")
        if isinstance(taker, (int, float)) and isfinite(taker):
            if (direction == "LONG" and taker >= 0.5) or (direction == "SHORT" and taker <= 0.5):
                total += 1

        confluence = confluence_for_plan(direction, decision.get("entry"), (result or {}).get("snapshot"), sleeve=sleeve)
        total += confluence["score_delta"]

        rotation = (result or {}).get("rotation")
        rotation_delta = 0
        rotation_note = None
        if isinstance(rotation, dict) and rotation.get("phase") and sleeve:
            phase = rotation["phase"]
            if direction == "LONG":
                if phase == "ALT_ROTATION" and sleeve == "trend":
                    rotation_delta = 4
                    rotation_note = "Dòng tiền ALT_ROTATION ủng hộ mở rộng rổ Coin Trend"
                elif phase == "BTC_LEAD" and sleeve == "long_term":
                    rotation_delta = 4
                    rotation_note = "Dòng tiền BTC_LEAD ủng hộ rổ Coin Top"
                elif phase == "BTC_LEAD" and sleeve in ("alt_meme", "high_risk"):
                    rotation_delta = -3
                    rotation_note = "Cảnh báo BTC_LEAD: BTC đang hút dòng tiền, thận trọng LONG Meme/High-Risk"
                elif phase == "RISK_OFF" and sleeve in ("trend", "alt_meme", "high_risk"):
                    rotation_delta = -5
                    rotation_note = "Cảnh báo RISK_OFF: dòng tiền vĩ mô đang phòng thủ, hạn chế LONG rủi ro cao"
                elif phase == "EUPHORIA" and sleeve in ("alt_meme", "high_risk"):
                    rotation_note = "Thị trường EUPHORIA: chốt TP1 sớm và rút lãi về Coin Top / USDT"
            elif direction == "SHORT" and phase == "RISK_OFF":
                rotation_delta = 3
                rotation_note = "Dòng tiền RISK_OFF ủng hộ vị thế SHORT thuận xu hướng"
        total += rotation_delta
    else:
        confluence = {"score_delta": 0, "supporting": [], "warnings": [], "sleeve": profile["key"], "profile": profile["label"]}
        rotation_delta = 0
        rotation_note = None

    score = max(0, min(100, int(round(total))))
    conf = decision.get("confidence")
    if conf in ("HIGH", "MEDIUM", "LOW"):
        label = conf
    elif score >= 75:
        label = "HIGH"
    elif score >= 55:
        label = "MEDIUM"
    else:
        label = "LOW"

    last_rev = (attempts[-1].get("reviewer") or {}) if attempts else {}
    verdict = last_rev.get("verdict")
    if verdict:
        review_status = f"{verdict} (AI Reviewer)"
    elif mode == "deterministic_fallback":
        review_status = "FALLBACK (DETERMINISTIC)"
    elif mode == "deterministic":
        review_status = "PASSED (DETERMINISTIC GATE)"
    else:
        review_status = "PENDING"

    return {
        "score": score,
        "label": label,
        "review_status": review_status,
        "confluence": confluence,
        "sleeve": profile["key"],
        "sleeve_profile": profile["label"],
        "rotation_delta": rotation_delta,
        "rotation_note": rotation_note,
    }
