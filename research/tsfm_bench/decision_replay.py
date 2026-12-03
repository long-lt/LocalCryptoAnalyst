"""Historical Decision Replay for LocalCryptoAnalyst (Phase 2).

Replays the REAL LocalCryptoAnalyst decision logic (indicators, structure, detect_regime,
plans [breakout/retest/pullback], filter_plans_by_regime) at historical timestamps without
look-ahead bias, then compares:
  1. Strategy Baseline: Python Core rules only
  2. Strategy + Forecast Risk Filter: Same rules gated by quantile forecasts from tsfm_runner.py
"""
from __future__ import annotations

import argparse
import asyncio
from bisect import bisect_right
from dataclasses import asdict
from datetime import datetime, timezone
import gzip
import json
import sqlite3
from contextlib import closing
from pathlib import Path
import time

import httpx

from lca.agents import ANALYST, CRITIC, AgentError, Ollama, Review, Thesis
from lca.binance import INTERVALS, VENUE
from lca.config import Settings
from lca.decision import MIN_AUTO_TRADE_RR, checked_fill_rr, decide, evaluate_confirmation_candle, plans, select_confirmation_candle_index
from lca.indicators import METHOD_VERSION, indicators, normalize
from lca.futures_archive import HistoricalFutures
from lca.market import TIMEFRAMES
from lca.pipeline import prompt_frame
from lca.regime import detect_regime, filter_plans_by_regime
from lca.structure import structure

from .metrics import trading_metrics


def _load_raw(data_dir: Path, symbol: str, suffix: str) -> list:
    path = data_dir / f"{symbol}-{suffix}.json.gz"
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return json.load(f)


class _HistoricalSeries:
    def __init__(self, data_dir: Path, symbol: str, archive_db: Path | None = None):
        self.symbol = symbol
        points = {"oi": {}, "mark": {}, "funding": {}}
        self.raw = {}
        funding_file = data_dir / f"{symbol}-funding.json.gz"
        if funding_file.exists() or archive_db is None:
            points["funding"].update((int(row["fundingTime"]), float(row["fundingRate"]))
                                     for row in _load_raw(data_dir, symbol, "funding"))
        if archive_db is not None:
            uri = Path(archive_db).resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True)) as db:
                db.execute("BEGIN")
                for source, at, value in db.execute(
                    "SELECT source, at, value FROM futures_history WHERE symbol=?", (symbol,)
                ):
                    points[source][at] = value
                for tf in TIMEFRAMES:
                    if not (data_dir / f"{symbol}-{tf}.json.gz").exists():
                        self.raw[tf] = [json.loads(raw) for (raw,) in db.execute(
                            "SELECT raw FROM contract_candles WHERE symbol=? AND interval=? ORDER BY opened",
                            (symbol, tf))]
                        if not self.raw[tf]:
                            raise ValueError(f"Missing archived candles for {symbol} {tf}")
        for tf in TIMEFRAMES:
            if tf not in self.raw:
                self.raw[tf] = _load_raw(data_dir, symbol, tf)
        self.close_times = {tf: [int(r[6]) for r in rows] for tf, rows in self.raw.items()}
        self.funding = sorted(points["funding"].items())
        self.context = HistoricalFutures(points)
        self.coverage = {"snapshots": 0, "funding": 0, "oi": 0, "mark": 0}

    def snapshot_at(self, as_of: int, limit: int = 350) -> dict | None:
        frames = {}
        for tf in TIMEFRAMES:
            step = INTERVALS[tf]
            end_target = as_of // step * step - 1
            idx = bisect_right(self.close_times[tf], end_target)
            if idx < 200:
                return None
            window = self.raw[tf][max(0, idx - limit) : idx]
            try:
                candles, _ = normalize(window, tf, as_of, minimum=200)
            except Exception:
                return None
            if tf == "15m":
                candles_15m = candles
            frames[tf] = {
                "last_closed_at": candles[-1].end + 1,
                "age_ms": as_of - candles[-1].end - 1,
                "forming_since": as_of // step * step,
                "indicators": indicators(candles),
                "structure": structure(candles),
                "candles": [asdict(c) for c in candles],
            }
        futures = self.context.snapshot(frames["15m"]["last_closed_at"] - 1, candles_15m)
        self.coverage["snapshots"] += 1
        for source, quality in futures["data_quality"].items():
            self.coverage[source] += int(quality == "fresh")
        return {
            "symbol": self.symbol,
            "venue": VENUE,
            "as_of": as_of,
            "timeframes": frames,
            "indicator_method": METHOD_VERSION,
            "futures": futures,
        }

    def simulate_plan(
        self,
        plan: dict,
        *,
        min_rr: float = MIN_AUTO_TRADE_RR,
        fee_rate: float = 0.0004,
        slippage: float = 0.0002,
        friction_mult: float = 1.0,
        max_hold_15m_bars: int = 48,
    ) -> dict | None:
        """Simulate 15m confirmation + gap-aware conservative SL/TP execution + real funding."""
        direction = plan["direction"]
        sign = 1 if direction == "LONG" else -1
        kind = plan["trigger_kind"]
        entry_lvl = float(plan["entry"])
        stop_lvl = float(plan["stop"])
        target_lvl = float(plan["target"])
        ready_at = int(plan["confirmation_at"])
        expires_at = int(plan["expires_at"])
        eff_fee = float(fee_rate) * float(friction_mult)
        eff_slip = float(slippage) * float(friction_mult)

        rows_15m = self.raw["15m"]
        cts_15m = self.close_times["15m"]
        confirm_idx = select_confirmation_candle_index(cts_15m, ready_at)
        if confirm_idx is None:
            return None

        row = rows_15m[confirm_idx]
        close_time = int(row[6])
        if close_time > expires_at:
            return None
        high, low, close = float(row[2]), float(row[3]), float(row[4])
        confirmed, _ = evaluate_confirmation_candle(
            direction, kind, entry_lvl, stop_lvl,
            high=high, low=low, close=close,
        )
        if not confirmed:
            return None

        fill_idx = confirm_idx
        fill_price = close * (1.0 + sign * eff_slip)
        fill_time = close_time
        try:
            checked_fill_rr(direction, fill_price, stop_lvl, target_lvl, min_rr, plan.get("regime"))
        except ValueError:
            return None

        exit_price = None
        exit_time = None
        exit_reason = "timeout"
        gap_fill = False
        end_idx = min(len(rows_15m), fill_idx + 1 + max_hold_15m_bars)
        for j in range(fill_idx + 1, end_idx):
            row = rows_15m[j]
            if int(row[0]) != int(rows_15m[j-1][6]) + 1:
                return None
            open_p, high, low, close = float(row[1]), float(row[2]), float(row[3]), float(row[4])
            ct = int(row[6])
            gap_sl = (open_p <= stop_lvl) if sign > 0 else (open_p >= stop_lvl)
            gap_tp = (open_p >= target_lvl) if sign > 0 else (open_p <= target_lvl)
            if gap_sl:
                exit_price = open_p * (1.0 - sign * eff_slip)
                exit_time = ct
                exit_reason = "stop_loss"
                gap_fill = True
                break
            if gap_tp:
                exit_price = open_p * (1.0 - sign * eff_slip)
                exit_time = ct
                exit_reason = "take_profit"
                gap_fill = True
                break
            hit_sl = (low <= stop_lvl) if sign > 0 else (high >= stop_lvl)
            hit_tp = (high >= target_lvl) if sign > 0 else (low <= target_lvl)
            # Conservative intrabar rule: if both SL and TP hit in same 15m candle, SL triggers first
            if hit_sl:
                exit_price = stop_lvl * (1.0 - sign * eff_slip)
                exit_time = ct
                exit_reason = "stop_loss"
                break
            if hit_tp:
                exit_price = target_lvl * (1.0 - sign * eff_slip)
                exit_time = ct
                exit_reason = "take_profit"
                break
        if exit_price is None:
            last_row = rows_15m[end_idx - 1]
            exit_price = float(last_row[4]) * (1.0 - sign * eff_slip)
            exit_time = int(last_row[6])

        # Sum real funding rates incurred while position was open
        funding_cost = 0.0
        for ft, rate in self.funding:
            if fill_time < ft <= exit_time:
                funding_cost += sign * rate

        gross_ret = sign * (exit_price - fill_price) / fill_price
        net_ret = gross_ret - (2.0 * eff_fee) - funding_cost
        initial_risk_frac = sign * (fill_price - stop_lvl) / fill_price
        r_multiple = (net_ret / initial_risk_frac) if initial_risk_frac > 0 else 0.0
        return {
            "direction": direction,
            "trigger_kind": kind,
            "fill_time": fill_time,
            "exit_time": exit_time,
            "fill_price": round(fill_price, 6),
            "exit_price": round(exit_price, 6),
            "exit_reason": exit_reason,
            "gap_fill": gap_fill,
            "gross_return": round(gross_ret, 6),
            "funding_cost": round(funding_cost, 6),
            "net_return": round(net_ret, 6),
            "initial_risk_pct": round(initial_risk_frac * 100.0, 4),
            "r_multiple": round(r_multiple, 4),
            "risk_multiplier": float(plan.get("risk_multiplier", 1.0)),
        }


def _select_deterministic_plan(eligible: dict) -> tuple[str, dict] | None:
    if not eligible:
        return None
    # Match ANALYST prompt preference: pullback first, then highest R/R
    ranked = sorted(
        eligible.items(),
        key=lambda kv: (0 if kv[1].get("trigger_kind") == "pullback" else 1, -kv[1]["risk_reward"]),
    )
    return ranked[0]


def _passes_forecast_filter(
    plan: dict,
    q: dict[str, float] | None,
    *,
    min_favorable_return: float = 0.0036,
    min_asymmetry: float = 0.85,
) -> tuple[bool, float | None]:
    """Filter plan by forecast quantile distribution without inventing Entry/SL/TP."""
    if q is None:
        return True, None
    sign = 1 if plan["direction"] == "LONG" else -1
    favorable_tail = q["q90"] if sign > 0 else -q["q10"]
    adverse_tail = -q["q10"] if sign > 0 else q["q90"]
    median_aligned = sign * q["q50"]
    asymmetry = favorable_tail / max(adverse_tail, 1e-6)
    # Calibrated-style directional probability proxy from quantile mass > 0
    positive_q = sum(1 for k in ("q10", "q20", "q30", "q40", "q50", "q60", "q70", "q80", "q90") if sign * q[k] > 0)
    pred_prob = round(positive_q / 9.0, 4)
    allowed = (
        favorable_tail >= min_favorable_return
        and asymmetry >= min_asymmetry
        and median_aligned >= -0.001
    )
    return allowed, pred_prob


def _precompute_setups(
    series: _HistoricalSeries,
    eval_times: list[int],
    *,
    min_rr: float = 1.5,
) -> list[tuple[int, dict, str, dict]]:
    """Compute (as_of, regime, plan_id, plan) once per timestamp so stress/holdout reuse it."""
    setups: list[tuple[int, dict, str, dict]] = []
    for as_of in eval_times:
        snap = series.snapshot_at(as_of)
        if snap is None:
            continue
        regime = detect_regime(snap)
        raw_plans = plans(snap, min_rr, regime["regime"])
        eligible, _ = filter_plans_by_regime(raw_plans, regime, snap, min_rr)
        chosen = _select_deterministic_plan(eligible)
        if chosen is None:
            continue
        plan_id, plan = chosen
        setups.append((as_of, regime, plan_id, plan))
    return setups


def _run_eval_window(
    series: _HistoricalSeries,
    eval_times: list[int],
    *,
    precomputed: list[tuple[int, dict, str, dict]] | None = None,
    forecast_map: dict[int, dict[str, float]] | None = None,
    min_rr: float = 1.5,
    friction_mult: float = 1.0,
) -> tuple[list[dict], list[dict]]:
    baseline_trades: list[dict] = []
    filtered_trades: list[dict] = []
    next_free_base = 0
    next_free_filt = 0

    setups = precomputed if precomputed is not None else _precompute_setups(series, eval_times, min_rr=min_rr)
    for as_of, regime, plan_id, plan in setups:
        if as_of >= next_free_base:
            sim = series.simulate_plan(plan, min_rr=min_rr, friction_mult=friction_mult)
            if sim is not None:
                sim["plan_id"] = plan_id
                sim["regime"] = regime["regime"]
                baseline_trades.append(sim)
                next_free_base = sim["exit_time"]

        if forecast_map is not None and as_of >= next_free_filt:
            q = forecast_map.get(as_of - 1)
            ok, pred_prob = _passes_forecast_filter(plan, q)
            if ok:
                sim_f = series.simulate_plan(plan, min_rr=min_rr, friction_mult=friction_mult)
                if sim_f is not None:
                    sim_f["plan_id"] = plan_id
                    sim_f["regime"] = regime["regime"]
                    sim_f["pred_prob"] = pred_prob
                    filtered_trades.append(sim_f)
                    next_free_filt = sim_f["exit_time"]

    return baseline_trades, filtered_trades


def _parse_split_date_ms(split_date: str | None) -> int | None:
    if not split_date:
        return None
    dt = datetime.fromisoformat(split_date)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def replay_symbol(
    data_dir: Path,
    symbol: str,
    *,
    archive_db: Path | None = None,
    forecast_map: dict[int, dict[str, float]] | None = None,
    min_rr: float = 1.5,
    step_hours: int = 4,
    step_minutes: int | None = None,
    max_evals: int = 200,
    holdout_ratio: float | None = None,
    split_ts: int | None = None,
    friction_mult: float = 1.0,
    include_double_friction: bool = False,
) -> dict:
    series = _HistoricalSeries(data_dir, symbol, archive_db)
    eff_minutes = step_minutes if step_minutes is not None else step_hours * 60
    if eff_minutes == 15:
        tf_key = "15m"
        rows = series.raw[tf_key]
        # Skip warm-up so 1d/4h/1h/15m all have >= 200 closed bars, and leave 48 bars tail
        eval_times = [int(r[6]) + 1 for r in rows[220:-50]]
    else:
        tf_key = "4h" if eff_minutes >= 240 else "1h"
        rows = series.raw[tf_key]
        eval_times = [int(r[6]) + 1 for r in rows[220:-16]]

    if forecast_map:
        eval_times = [t for t in eval_times if (t - 1) in forecast_map]
    if max_evals and len(eval_times) > max_evals:
        eval_times = eval_times[-max_evals:]

    precomputed = _precompute_setups(series, eval_times, min_rr=min_rr)
    baseline_trades, filtered_trades = _run_eval_window(
        series, eval_times, precomputed=precomputed, forecast_map=forecast_map, min_rr=min_rr, friction_mult=friction_mult,
    )
    window_days = round((eval_times[-1] - eval_times[0]) / 86_400_000, 1) if len(eval_times) >= 2 else 0.0
    result = {
        "symbol": symbol,
        "timeframe": tf_key,
        "futures_coverage": series.coverage,
        "evaluated_timestamps": len(eval_times),
        "window_days": window_days,
        "friction_mult": friction_mult,
        "strategy_baseline": trading_metrics(baseline_trades),
        "with_forecast_filter": trading_metrics(filtered_trades) if forecast_map is not None else None,
    }

    if include_double_friction:
        stress_trades, _ = _run_eval_window(
            series, eval_times, precomputed=precomputed, forecast_map=None, min_rr=min_rr, friction_mult=friction_mult * 2.0,
        )
        result["double_friction"] = trading_metrics(stress_trades)

    if split_ts is not None or (holdout_ratio is not None and 0.0 < holdout_ratio < 1.0):
        if split_ts is not None:
            in_times = [t for t in eval_times if t < split_ts]
            oos_times = [t for t in eval_times if t >= split_ts]
            actual_split_ts = split_ts
        else:
            cut = max(1, min(len(eval_times) - 1, int(len(eval_times) * (1.0 - float(holdout_ratio)))))
            in_times = eval_times[:cut]
            oos_times = eval_times[cut:]
            actual_split_ts = oos_times[0] if oos_times else None
        in_setups = [item for item in precomputed if actual_split_ts is None or item[0] < actual_split_ts]
        oos_setups = [item for item in precomputed if actual_split_ts is not None and item[0] >= actual_split_ts]
        in_trades, _ = _run_eval_window(series, in_times, precomputed=in_setups, min_rr=min_rr, friction_mult=friction_mult)
        oos_trades, _ = _run_eval_window(series, oos_times, precomputed=oos_setups, min_rr=min_rr, friction_mult=friction_mult)
        holdout_block = {
            "split_ts": actual_split_ts,
            "in_sample_bars": len(in_times),
            "out_of_sample_bars": len(oos_times),
            "in_sample": trading_metrics(in_trades),
            "out_of_sample": trading_metrics(oos_trades),
        }
        if include_double_friction:
            oos_stress, _ = _run_eval_window(
                series, oos_times, precomputed=oos_setups, min_rr=min_rr, friction_mult=friction_mult * 2.0,
            )
            holdout_block["out_of_sample_double_friction"] = trading_metrics(oos_stress)
        result["holdout"] = holdout_block

    return result


async def replay_symbol_with_llm(
    data_dir: Path,
    symbol: str,
    *,
    archive_db: Path | None = None,
    model: str = "qwen3.5:4b",
    min_rr: float = 1.5,
    step_hours: int = 4,
    max_setups: int = 10,
) -> dict:
    """Compare Python Core vs Python Core + LLM (Analyst -> Critic -> decide()) on identical setups."""
    series = _HistoricalSeries(data_dir, symbol, archive_db)
    tf_key = "4h" if step_hours == 4 else "1h"
    rows = series.raw[tf_key]
    eval_times = [int(r[6]) + 1 for r in rows[220:-16]]

    # Collect recent candidate setups where Python Core actually has an eligible plan & simulated fill
    candidate_setups = []
    next_free = 0
    for as_of in eval_times:
        if as_of < next_free:
            continue
        snap = series.snapshot_at(as_of)
        if snap is None:
            continue
        regime = detect_regime(snap)
        raw_plans = plans(snap, min_rr, regime["regime"])
        eligible, _ = filter_plans_by_regime(raw_plans, regime, snap, min_rr)
        chosen = _select_deterministic_plan(eligible)
        if chosen is None:
            continue
        sim = series.simulate_plan(chosen[1], min_rr=min_rr)
        if sim is None:
            continue
        next_free = sim["exit_time"]
        candidate_setups.append((as_of, snap, regime, eligible, chosen, sim))

    selected = candidate_setups[-max_setups:]
    base_trades = [item[5] for item in selected]
    llm_trades: list[dict] = []
    audit_log: list[dict] = []

    cfg = Settings.load().model_copy(
        update={"ai_provider": "ollama", "ollama_model": model, "ollama_think": False, "ollama_timeout": 180}
    )
    async with httpx.AsyncClient(trust_env=False) as http:
        agent = Ollama(http)
        for as_of, snap, regime, eligible, chosen, base_sim in selected:
            t0 = time.monotonic()
            features = {tf: prompt_frame(data) for tf, data in snap["timeframes"].items()}
            evidence = {f"{tf}.{group}" for tf in features for group in ("indicators", "structure")}
            evidence.update(f"futures.{key}" for key in snap["futures"] if key != "data_quality")
            payload = {
                "symbol": symbol,
                "as_of": as_of,
                "data_quality": "FRESH",
                "regime": {"regime": regime["regime"], "reasons": regime.get("reasons", [])},
                "frames": features,
                "futures": snap["futures"],
                "skills": [],
                "evidence_ids": sorted(evidence),
                "plans": {
                    pid: {k: v for k, v in p.items() if k not in ("confirmation_at", "expires_at")}
                    for pid, p in eligible.items()
                },
            }
            thesis = review = None
            err = None
            try:
                thesis = await agent.chat(cfg, Thesis, ANALYST, payload)
                if thesis.direction != "NO TRADE":
                    review = await agent.chat(
                        cfg,
                        Review,
                        CRITIC,
                        {"market": payload, "analyst_thesis": thesis.model_dump()},
                    )
            except AgentError as exc:
                err = str(exc)

            if thesis and thesis.direction == "NO TRADE":
                final = {"direction": "NO TRADE", "plan_id": None}
            else:
                final = decide(thesis, review, eligible, evidence)
                if final["direction"] != "NO TRADE" and thesis:
                    final["plan_id"] = thesis.plan_id

            accepted_sim = None
            if final["direction"] != "NO TRADE" and final.get("plan_id") in eligible:
                accepted_sim = series.simulate_plan(eligible[final["plan_id"]], min_rr=min_rr)
                if accepted_sim is not None:
                    llm_trades.append(accepted_sim)

            elapsed_s = round(time.monotonic() - t0, 1)
            audit_log.append({
                "as_of": as_of,
                "regime": regime["regime"],
                "base_plan": chosen[0],
                "base_net_return": base_sim["net_return"],
                "llm_direction": final["direction"],
                "llm_plan": final.get("plan_id"),
                "reviewer_verdict": review.verdict if review else None,
                "llm_net_return": accepted_sim["net_return"] if accepted_sim else None,
                "elapsed_s": elapsed_s,
                "error": err,
            })

    return {
        "symbol": symbol,
        "model": model,
        "futures_coverage": series.coverage,
        "setups_evaluated": len(selected),
        "python_core_same_setups": trading_metrics(base_trades),
        "python_plus_llm": trading_metrics(llm_trades),
        "audit": audit_log,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Historical Decision Replay on LocalCryptoAnalyst rules.")
    parser.add_argument("--archive-db", type=Path, help="SQLite history for Futures and missing candle files")
    parser.add_argument("--data-dir", default="data/calibration-2026-12-01")
    parser.add_argument("--symbols", nargs="+", default=["BTCUSDT", "ETHUSDT"])
    parser.add_argument("--forecast-json", default="research/tsfm_bench/results_forecast.json")
    parser.add_argument("--filter-model", default="ewma_t")
    parser.add_argument("--timeframe", choices=("15m", "1h", "4h"), default="4h")
    parser.add_argument("--horizon", type=int, default=4)
    parser.add_argument("--min-rr", type=float, default=1.5)
    parser.add_argument("--max-evals", type=int, default=200, help="Max evaluation timestamps (0 = full history)")
    parser.add_argument("--holdout-ratio", type=float, default=None, help="Chronological OOS fraction, e.g. 0.3")
    parser.add_argument("--split-date", default=None, help="Fixed UTC ISO split date for holdout, e.g. 2026-09-01")
    parser.add_argument("--stress-friction", action="store_true", help="Also evaluate with 2x fees and slippage")
    parser.add_argument("--with-llm", action="store_true", help="Run A/B comparison with real Ollama Analyst -> Critic")
    parser.add_argument("--llm-model", default="qwen3.5:4b")
    parser.add_argument("--llm-max-setups", type=int, default=10)
    parser.add_argument("--out", default="research/tsfm_bench/results_replay.json")
    args = parser.parse_args()

    step_minutes = 15 if args.timeframe == "15m" else (60 if args.timeframe == "1h" else 240)
    step_hours = 4 if args.timeframe == "4h" else 1
    split_ts = _parse_split_date_ms(args.split_date)
    if args.with_llm:
        async def _run_all():
            rows = []
            for sym in args.symbols:
                res = await replay_symbol_with_llm(
                    Path(args.data_dir),
                    sym,
                    archive_db=args.archive_db,
                    model=args.llm_model,
                    min_rr=args.min_rr,
                    step_hours=step_hours,
                    max_setups=args.llm_max_setups,
                )
                b = res["python_core_same_setups"]
                l = res["python_plus_llm"]
                print(
                    f"[LLM Replay {sym} {args.timeframe} ({res['setups_evaluated']} setups)] "
                    f"Python: n={b['trades']} WR={b['win_rate']*100:.1f}% Net={b['net_pnl_pct']:+.2f}% PF={b['profit_factor']} DD={b['max_drawdown_pct']:.2f}% | "
                    f"+{args.llm_model}: n={l['trades']} WR={l['win_rate']*100:.1f}% Net={l['net_pnl_pct']:+.2f}% PF={l['profit_factor']} DD={l['max_drawdown_pct']:.2f}%"
                )
                rows.append(res)
            return rows

        llm_rows = asyncio.run(_run_all())
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps({"llm_model": args.llm_model, "results": llm_rows}, indent=2) + "\n", encoding="utf-8")
        print(f"Saved LLM Historical Decision Replay results to {out_path}")
        return

    forecast_by_symbol: dict[str, dict[int, dict[str, float]]] = {}
    f_path = Path(args.forecast_json)
    if f_path.exists():
        data = json.loads(f_path.read_text(encoding="utf-8"))
        for entry in data.get("results", []):
            if (
                entry.get("model") == args.filter_model
                and entry.get("timeframe") == args.timeframe
                and entry.get("horizon") == args.horizon
            ):
                forecast_by_symbol[entry["symbol"]] = {
                    int(rec["close_time"]): rec["quantiles"] for rec in entry["forecasts"]
                }

    out_rows = []
    for sym in args.symbols:
        res = replay_symbol(
            Path(args.data_dir),
            sym,
            archive_db=args.archive_db,
            forecast_map=forecast_by_symbol.get(sym),
            min_rr=args.min_rr,
            step_minutes=step_minutes,
            max_evals=args.max_evals,
            holdout_ratio=args.holdout_ratio,
            split_ts=split_ts,
            include_double_friction=args.stress_friction,
        )
        out_rows.append(res)
        b = res["strategy_baseline"]
        f = res["with_forecast_filter"]
        ci = b["win_rate_ci95"]
        rci = b["expectancy_r_ci95"]
        ex = b["exit_reasons"]
        extra = ""
        if res.get("double_friction"):
            df = res["double_friction"]
            extra += f" | 2xFric: ExpR={df['expectancy_r']:+.3f}R SizedNet={df['sized_net_pnl_pct']:+.2f}%"
        if res.get("holdout"):
            oos = res["holdout"]["out_of_sample"]
            extra += (
                f" | OOS(n={oos['trades']}): ExpR={oos['expectancy_r']:+.3f}R "
                f"(CI95 {oos['expectancy_r_ci95'][0]:+.3f}..{oos['expectancy_r_ci95'][1]:+.3f}) "
                f"SizedNet={oos['sized_net_pnl_pct']:+.2f}%"
            )
        print(
            f"[Replay {sym} {args.timeframe} · {res['evaluated_timestamps']} bars ({res['window_days']}d)] "
            f"Base: trades={b['trades']} WR={b['win_rate']*100:.1f}% (CI95 {ci[0]*100:.1f}-{ci[1]*100:.1f}%) "
            f"ExpR={b['expectancy_r']:+.3f}R (CI95 {rci[0]:+.3f}..{rci[1]:+.3f}) "
            f"SizedNet={b['sized_net_pnl_pct']:+.2f}% SizedDD={b['sized_max_drawdown_pct']:.2f}% "
            f"PF={b['profit_factor']} Payoff={b['payoff_ratio']} "
            f"Exits(TP/SL/TO)={ex['take_profit']}/{ex['stop_loss']}/{ex['timeout']}"
            + (
                f" | +{args.filter_model}: trades={f['trades']} WR={f['win_rate']*100:.1f}% "
                f"Net={f['net_pnl_pct']:+.2f}% PF={f['profit_factor']} DD={f['max_drawdown_pct']:.2f}% Brier={f['brier_score']}"
                if f
                else ""
            )
            + extra
        )

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({"filter_model": args.filter_model, "results": out_rows}, indent=2) + "\n", encoding="utf-8")
    print(f"Saved Historical Decision Replay results to {out_path}")


if __name__ == "__main__":
    main()
