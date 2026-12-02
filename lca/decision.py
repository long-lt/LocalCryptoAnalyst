from bisect import bisect_left
from math import isfinite

from .binance import INTERVALS

METHOD_VERSION = "decision-1.0.0"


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


def plans(snapshot, minimum_rr, regime=None):
    minimum_rr = minimum_fill_rr(minimum_rr, regime)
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
        condition = (
            f"Next 15m candle tests {entry:g} and closes {'above' if sign > 0 else 'below'} it; fill at live mark price if R/R >= {minimum_rr:g}."
            if broken else
            f"Next 15m candle closes {'above' if sign > 0 else 'below'} {entry:g}; fill at live mark price if R/R >= {minimum_rr:g}."
        )
        proposals[f"{direction.lower()}-{kind}"] = {
            "direction": direction, "entry": entry, "stop": stop, "target": target, "risk_reward": rr,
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
            # Yêu cầu đồng thuận xu hướng 1H và không mua/bán đuổi theo RSI15m
            if t1h in ("BULLISH", "BEARISH", "MIXED"):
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
            tol = round(0.35 * risk, 8)
            hold_level = round(entry - sign * tol, 8)
            condition = (
                f"Next 15m candle closes {'>=' if sign > 0 else '<='} {hold_level:g} without hitting SL {stop:g}; fill at live mark price if R/R >= {minimum_rr:g}."
            )
            proposals[f"{direction.lower()}-pullback"] = {
                "direction": direction, "entry": entry, "stop": stop, "target": target, "risk_reward": rr,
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


def decide(thesis=None, review=None, proposals=None, evidence=None, issues=()):
    unresolved = list(issues)
    if review:
        unresolved.extend(review.blocking_issues)
        if review.verdict != "ACCEPT":
            unresolved.append(f"Reviewer: {review.verdict}")
    if not thesis or not review:
        unresolved.append("Chưa có đủ kết quả Analyst và Reviewer")
    plan = (proposals or {}).get(thesis.plan_id) if thesis else None
    if thesis and thesis.direction != "NO TRADE":
        if not plan or plan["direction"] != thesis.direction:
            unresolved.append("Không có kế hoạch phù hợp với mức giá đã kiểm chứng")
        refs = set(thesis.supporting_evidence)
        allowed = set(evidence or ()) | set((plan or {}).get("evidence") or ())
        frames = {ref.split(".", 1)[0] for ref in refs & allowed}
        if (refs - allowed or "15m" not in frames
                or not frames.intersection({"1d", "4h", "1h"})):
            unresolved.append("Bằng chứng cần hợp lệ và bao gồm 15m cùng ít nhất một khung lớn hơn")
    if not thesis or thesis.direction == "NO TRADE" or unresolved:
        return {"direction": "NO TRADE", "entry": None, "stop": None, "target": None, "risk_reward": None,
                "entry_condition": None, "invalidation": None, "stop_logic": None, "target_logic": None,
                "risk": None, "confidence": None, "unresolved_issues": unresolved, "method": METHOD_VERSION}
    return {**plan, "confidence": "MEDIUM" if thesis.confidence == "HIGH" else thesis.confidence,
            "unresolved_issues": [], "method": METHOD_VERSION}
