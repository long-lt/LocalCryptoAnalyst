"""Strategy Replay Backtester using the exact deterministic bot rules (zero look-ahead)."""
from __future__ import annotations

import asyncio
from bisect import bisect_right
from dataclasses import asdict
from datetime import datetime
from math import isfinite
from statistics import fmean, stdev
from typing import Literal

from pydantic import BaseModel, Field

from .binance import DataError, INTERVALS, VENUE, analysis_symbol
from .decision import (
    checked_fill_rr,
    evaluate_confirmation_candle,
    plans,
    select_confirmation_candle_index,
    select_deterministic_plan,
)
from .indicators import indicators, normalize
from .regime import detect_regime, filter_plans_by_regime
from .structure import structure

METHOD_VERSION = "strategy-replay-2.0.0"
REPLAY_TIMEFRAMES = ("1d", "4h", "1h", "15m")


class BacktestSpec(BaseModel):
    symbol: str = Field(default="BTCUSDT", max_length=24)
    interval: Literal["1h", "4h"] = "4h"
    start: datetime
    end: datetime
    initial_equity: float = Field(default=1000.0, gt=0, le=1e12)
    risk_fraction: float = Field(default=0.01, ge=0.0025, le=0.05)
    fee_bps: float = Field(default=4.0, ge=0.0, le=100.0)
    slippage_bps: float = Field(default=2.0, ge=0.0, le=100.0)
    min_rr: float = Field(default=1.5, ge=1.0, le=10.0)
    strict_mode: bool = True
    enable_tp1_be: bool = True
    max_hold_hours: int = Field(default=12, ge=1, le=72)
    funding: bool = True


def range_ms(spec: BacktestSpec) -> tuple[int, int]:
    values = []
    step = INTERVALS[spec.interval]
    for point in (spec.start, spec.end):
        if point.tzinfo is None:
            raise DataError("Thời gian replay cần múi giờ UTC")
        ms = int(point.timestamp() * 1000)
        if point.microsecond or ms % step:
            raise DataError("Mốc thời gian cần khớp kỳ mở nến UTC")
        values.append(ms)
    start, end = values
    bars = (end - start) // step
    min_bars = 40 if spec.interval == "4h" else 120
    max_bars = 1500 if spec.interval == "4h" else 5000
    if start < 0 or not min_bars <= bars <= max_bars:
        raise DataError(f"Replay khung {spec.interval} cần {min_bars}–{max_bars} nến")
    return start, end


def build_snapshot_at(symbol: str, candles_by_tf: dict, close_times_by_tf: dict, as_of: int, limit: int = 350) -> dict | None:
    """Build a strictly causal multi-timeframe snapshot using only candles closed <= as_of - 1."""
    frames = {}
    for tf in REPLAY_TIMEFRAMES:
        step = INTERVALS[tf]
        end_target = as_of // step * step - 1
        idx = bisect_right(close_times_by_tf[tf], end_target)
        if idx < 200:
            return None
        window = candles_by_tf[tf][max(0, idx - limit) : idx]
        if len(window) < 200:
            return None
        frames[tf] = {
            "last_closed_at": window[-1].end + 1,
            "age_ms": as_of - window[-1].end - 1,
            "forming_since": as_of // step * step,
            "indicators": indicators(window),
            "structure": structure(window),
            "candles": [asdict(c) for c in window],
        }
    return {
        "symbol": symbol,
        "venue": VENUE,
        "as_of": as_of,
        "timeframes": frames,
        "futures": {"issues": {}},
    }


def _simulate_plan(
    candles_15m: list,
    close_times_15m: list[int],
    plan: dict,
    regime_name: str,
    funding_events: list[dict],
    *,
    spec: BacktestSpec,
    friction_mult: float = 1.0,
) -> dict | None:
    direction = plan["direction"]
    sign = 1 if direction == "LONG" else -1
    kind = plan["trigger_kind"]
    entry_lvl = float(plan["entry"])
    stop_lvl = float(plan["stop"])
    target_lvl = float(plan["target"])
    tp1_lvl = float(plan["tp1"]) if (spec.enable_tp1_be and plan.get("tp1")) else None
    if tp1_lvl is not None and not (sign * (tp1_lvl - entry_lvl) > 0 and sign * (target_lvl - tp1_lvl) > 0):
        tp1_lvl = None

    ready_at = int(plan["confirmation_at"])
    expires_at = int(plan["expires_at"])
    eff_fee = (spec.fee_bps * friction_mult) / 10_000.0
    eff_slip = (spec.slippage_bps * friction_mult) / 10_000.0

    confirm_idx = select_confirmation_candle_index(close_times_15m, ready_at)
    if confirm_idx is None:
        return None
    confirm_bar = candles_15m[confirm_idx]
    close_time = confirm_bar.end + 1
    if close_time > expires_at:
        return None
    confirmed, _ = evaluate_confirmation_candle(
        direction, kind, entry_lvl, stop_lvl,
        high=confirm_bar.high, low=confirm_bar.low, close=confirm_bar.close,
    )
    if not confirmed:
        return None

    fill_price = confirm_bar.close * (1.0 + sign * eff_slip)
    try:
        checked_fill_rr(direction, fill_price, stop_lvl, target_lvl, spec.min_rr, regime_name)
    except ValueError:
        return None

    initial_risk_frac = sign * (fill_price - stop_lvl) / fill_price
    if initial_risk_frac <= 0:
        return None

    max_bars = spec.max_hold_hours * 4
    end_idx = min(len(candles_15m), confirm_idx + 1 + max_bars)
    if end_idx <= confirm_idx + 1:
        return None

    active_stop = stop_lvl
    remaining = 1.0
    tp1_hit = False
    weighted_gross = 0.0
    weighted_exit_fee = 0.0
    exit_reason = "timeout"
    exit_price = None
    exit_time = None

    for j in range(confirm_idx + 1, end_idx):
        bar = candles_15m[j]
        if bar.start != candles_15m[j - 1].end + 1:
            return None
        ct = bar.end + 1
        gap_sl = (bar.open <= active_stop) if sign > 0 else (bar.open >= active_stop)
        gap_tp = (bar.open >= target_lvl) if sign > 0 else (bar.open <= target_lvl)
        if gap_sl:
            px = bar.open * (1.0 - sign * eff_slip)
            weighted_gross += remaining * sign * (px - fill_price) / fill_price
            weighted_exit_fee += remaining * eff_fee * (px / fill_price)
            exit_price, exit_time, exit_reason = px, ct, "stop_loss"
            remaining = 0.0
            break
        if gap_tp:
            px = bar.open * (1.0 - sign * eff_slip)
            weighted_gross += remaining * sign * (px - fill_price) / fill_price
            weighted_exit_fee += remaining * eff_fee * (px / fill_price)
            exit_price, exit_time, exit_reason = px, ct, "take_profit"
            remaining = 0.0
            break

        hit_sl = (bar.low <= active_stop) if sign > 0 else (bar.high >= active_stop)
        hit_tp1 = (tp1_lvl is not None and not tp1_hit) and (
            (bar.high >= tp1_lvl) if sign > 0 else (bar.low <= tp1_lvl)
        )
        hit_tp2 = (bar.high >= target_lvl) if sign > 0 else (bar.low <= target_lvl)

        # Conservative intrabar ordering: adverse SL triggers before favourable TP/TP1.
        if hit_sl:
            px = active_stop * (1.0 - sign * eff_slip)
            weighted_gross += remaining * sign * (px - fill_price) / fill_price
            weighted_exit_fee += remaining * eff_fee * (px / fill_price)
            exit_price, exit_time = px, ct
            exit_reason = "breakeven" if tp1_hit else "stop_loss"
            remaining = 0.0
            break

        if hit_tp1:
            weighted_gross += 0.5 * sign * (tp1_lvl - fill_price) / fill_price
            weighted_exit_fee += 0.5 * eff_fee * (tp1_lvl / fill_price)
            remaining = 0.5
            tp1_hit = True
            active_stop = fill_price

        if hit_tp2:
            weighted_gross += remaining * sign * (target_lvl - fill_price) / fill_price
            weighted_exit_fee += remaining * eff_fee * (target_lvl / fill_price)
            exit_price, exit_time, exit_reason = target_lvl, ct, "take_profit"
            remaining = 0.0
            break

    if remaining > 0.0:
        last_bar = candles_15m[end_idx - 1]
        px = last_bar.close * (1.0 - sign * eff_slip)
        weighted_gross += remaining * sign * (px - fill_price) / fill_price
        weighted_exit_fee += remaining * eff_fee * (px / fill_price)
        exit_price, exit_time = px, last_bar.end + 1

    funding_ret = 0.0
    for ev in funding_events:
        if close_time < ev["time"] <= exit_time:
            funding_ret += -sign * ev["rate"]

    net_ret = weighted_gross - eff_fee - weighted_exit_fee + funding_ret
    r_mult = net_ret / initial_risk_frac
    return {
        "entry_at": close_time,
        "exit_at": exit_time,
        "side": direction,
        "trigger_kind": kind,
        "regime": regime_name,
        "entry": round(fill_price, 6),
        "exit": round(exit_price, 6),
        "stop": stop_lvl,
        "target": target_lvl,
        "tp1_hit": tp1_hit,
        "reason": exit_reason,
        "net_return": net_ret,
        "funding_return": funding_ret,
        "fee_return": eff_fee + weighted_exit_fee,
        "r": r_mult,
        "risk_multiplier": float(plan.get("risk_multiplier", 1.0)),
    }


def simulate_window(
    candles_by_tf: dict,
    close_times_by_tf: dict,
    eval_times: list[int],
    funding_events: list[dict],
    spec: BacktestSpec,
    *,
    friction_mult: float = 1.0,
) -> dict:
    equity = float(spec.initial_equity)
    curve = [{"at": eval_times[0], "equity": equity}] if eval_times else []
    trades = []
    next_free = 0

    for as_of in eval_times:
        if as_of < next_free:
            continue
        snap = build_snapshot_at(spec.symbol, candles_by_tf, close_times_by_tf, as_of)
        if snap is None:
            continue
        regime_state = detect_regime(snap)
        raw_plans = plans(snap, spec.min_rr, regime_state["regime"])
        eligible, _ = filter_plans_by_regime(raw_plans, regime_state, snap, spec.min_rr)
        pid, chosen, _, _ = select_deterministic_plan(
            eligible,
            regime_state,
            snap,
            strict_mode=spec.strict_mode,
            futures_oi_mark_filter=False,
        )
        if not pid or not chosen:
            continue
        sim = _simulate_plan(
            candles_by_tf["15m"],
            close_times_by_tf["15m"],
            chosen,
            regime_state["regime"],
            funding_events,
            spec=spec,
            friction_mult=friction_mult,
        )
        if sim is None:
            continue
        risk_mult = 0.5 if sim["regime"] == "HIGH_VOLATILITY" else float(sim["risk_multiplier"] or 1.0)
        risk_budget = equity * spec.risk_fraction * max(0.25, min(1.0, risk_mult))
        net_usd = risk_budget * sim["r"]
        equity = max(0.0, equity + net_usd)
        next_free = sim["exit_at"]
        trades.append({
            **sim,
            "plan_id": pid,
            "net": round(net_usd, 4),
            "fees": round(risk_budget * (sim["fee_return"] / (abs(sim["entry"] - sim["stop"]) / sim["entry"])), 4),
            "funding": round(risk_budget * (sim["funding_return"] / (abs(sim["entry"] - sim["stop"]) / sim["entry"])), 4),
        })
        curve.append({"at": sim["exit_at"], "equity": round(equity, 4)})

    return {
        "trades": trades,
        "equity_curve": curve,
        "metrics": metrics(trades, curve, INTERVALS[spec.interval], spec.initial_equity),
    }


def _group_metrics(trades: list[dict], key: str) -> dict:
    groups: dict[str, list[dict]] = {}
    for t in trades:
        groups.setdefault(str(t.get(key) or "UNKNOWN"), []).append(t)
    out = {}
    for name, items in sorted(groups.items()):
        wins = sum(1 for t in items if t["net"] > 0)
        out[name] = {
            "count": len(items),
            "win_rate": round(wins / len(items), 4),
            "expectancy_r": round(fmean(t["r"] for t in items), 4),
            "net": round(sum(t["net"] for t in items), 2),
        }
    return out


def metrics(trades, curve, step, initial_equity):
    wins = [trade["net"] for trade in trades if trade["net"] > 0]
    losses = [-trade["net"] for trade in trades if trade["net"] < 0]
    peak = initial_equity
    drawdown = 0.0
    levels = [point["equity"] for point in curve] or [initial_equity]
    for level in levels:
        peak = max(peak, level)
        if peak > 0:
            drawdown = max(drawdown, min(1.0, (peak - level) / peak))
    returns = [b / a - 1 for a, b in zip(levels, levels[1:]) if a > 0]
    sigma = stdev(returns) if len(returns) > 1 else 0
    exit_reasons = {}
    for t in trades:
        r = t.get("reason") or "unknown"
        exit_reasons[r] = exit_reasons.get(r, 0) + 1
    return {
        "total_return": levels[-1] / initial_equity - 1,
        "max_drawdown": drawdown,
        "count": len(trades),
        "win_rate": len(wins) / len(trades) if trades else None,
        "profit_factor": sum(wins) / sum(losses) if losses else None,
        "sharpe": fmean(returns) / sigma * (365 * 86_400_000 / step) ** 0.5 if sigma else None,
        "average_r": fmean(t["r"] for t in trades) if trades else None,
        "fees": sum(t["fees"] for t in trades),
        "funding": sum(t["funding"] for t in trades),
        "exit_reasons": exit_reasons,
        "by_regime": _group_metrics(trades, "regime"),
        "by_trigger_kind": _group_metrics(trades, "trigger_kind"),
        "sides": {
            side: {
                "count": sum(t["side"] == side for t in trades),
                "net": sum(t["net"] for t in trades if t["side"] == side),
            }
            for side in ("LONG", "SHORT")
        },
    }


class Backtester:
    def __init__(self, client, store, archive=None):
        self.client = client
        self.store = store
        self.archive = archive

    async def _fetch_candles(self, symbol: str, interval: str, start: int, end: int, clock: int):
        step = INTERVALS[interval]
        aligned_start = max(0, (start // step) * step - 220 * step)
        aligned_end = ((end - 1) // step) * step
        if aligned_end + step > clock:
            aligned_end = (clock // step) * step - step
        if aligned_end < aligned_start:
            raise DataError(f"Không đủ nến lịch sử khung {interval}")

        if self.archive is not None:
            await self.archive.repair(self.client, symbol, interval, aligned_start, aligned_end, as_of=clock)
            rows = self.archive.read(symbol, interval, aligned_start, aligned_end)
            candles, _ = normalize(rows, interval, clock, minimum=200, live=False)
            return candles

        cursor = aligned_start
        rows = []
        end_bound = aligned_end + step - 1
        while cursor <= aligned_end:
            batch = await self.client.candles(symbol, interval, limit=1000, startTime=cursor, endTime=end_bound)
            if not batch:
                break
            candles, _ = normalize(batch, interval, end_bound + 1, live=False)
            if candles[-1].start < cursor:
                break
            rows.extend(batch)
            cursor = candles[-1].start + step
        candles, _ = normalize(rows, interval, end_bound + 1, minimum=200, live=False)
        return candles

    async def run(self, spec: BacktestSpec) -> dict:
        symbol = analysis_symbol(spec.symbol)
        spec = spec.model_copy(update={"symbol": symbol})
        start, end = range_ms(spec)
        clock = await self.client.clock()
        step = INTERVALS[spec.interval]
        if end > clock // step * step:
            raise DataError("Khoảng replay bao gồm nến chưa đóng")

        fetched = await asyncio.gather(*(self._fetch_candles(symbol, tf, start, end, clock) for tf in REPLAY_TIMEFRAMES))
        candles_by_tf = dict(zip(REPLAY_TIMEFRAMES, fetched))
        close_times_by_tf = {tf: [c.end + 1 - 1 for c in cs] for tf, cs in candles_by_tf.items()}
        eval_times = [
            c.end + 1
            for c in candles_by_tf[spec.interval]
            if start <= (c.end + 1) <= end - INTERVALS["15m"] * 4
        ]
        if len(eval_times) < 20:
            raise DataError("Không đủ mốc đánh giá trong khoảng thời gian đã chọn")

        funding = await self.funding(symbol, start, end) if spec.funding else []
        split_idx = max(1, min(len(eval_times) - 1, int(len(eval_times) * 0.7)))
        evaluation = await asyncio.to_thread(
            self.evaluate, candles_by_tf, close_times_by_tf, eval_times, funding, spec, split_idx
        )
        report = {
            "symbol": symbol,
            "venue": VENUE,
            "method": METHOD_VERSION,
            "config": spec.model_dump(mode="json"),
            "split_at": eval_times[split_idx],
            "assumptions": [
                "Pure Deterministic Bot Rules (detect_regime + plans + filter_plans_by_regime + select_deterministic_plan)",
                "Zero look-ahead: 1D/4H/1H/15m strictly closed before evaluation timestamp",
                "15m confirmation candle rule + slippage at entry & exit (TP limit fill)",
                "Conservative intrabar order: SL checked before TP/TP1 on same 15m bar",
                "70/30 chronological In-Sample / Out-of-Sample split + 2x friction OOS stress test",
            ],
            **evaluation,
        }
        report["id"] = self.store.save("backtest", symbol, report)
        return report

    @staticmethod
    def evaluate(candles_by_tf, close_times_by_tf, eval_times, funding, spec: BacktestSpec, split_idx: int) -> dict:
        in_times = eval_times[:split_idx]
        oos_times = eval_times[split_idx:]
        in_sample = simulate_window(candles_by_tf, close_times_by_tf, in_times, funding, spec, friction_mult=1.0)
        out_of_sample = simulate_window(candles_by_tf, close_times_by_tf, oos_times, funding, spec, friction_mult=1.0)
        double_friction = simulate_window(
            candles_by_tf, close_times_by_tf, oos_times, funding, spec, friction_mult=2.0
        )["metrics"]
        return {
            "in_sample": in_sample,
            "out_of_sample": out_of_sample,
            "robustness": {"double_friction": double_friction},
        }

    async def funding(self, symbol: str, start: int, end: int) -> list[dict]:
        cursor = max(0, start)
        events = []
        while cursor < end:
            page = await self.client.get("/fapi/v1/fundingRate", symbol=symbol, startTime=cursor, endTime=end, limit=1000)
            if not isinstance(page, list):
                raise DataError("Dữ liệu funding lịch sử sai định dạng")
            if not page:
                break
            for row in page:
                try:
                    at = row["fundingTime"]
                    rate = float(row["fundingRate"])
                except (KeyError, TypeError, ValueError, OverflowError) as exc:
                    raise DataError("Dữ liệu funding lịch sử sai định dạng") from exc
                if type(at) is not int or not isfinite(rate):
                    raise DataError("Dữ liệu funding lịch sử không hợp lệ")
                events.append({"time": at, "rate": rate})
                cursor = at + 1
            if len(page) < 1000:
                break
        return events
