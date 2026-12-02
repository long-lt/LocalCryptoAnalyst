"""Historical Decision Replay for LocalCryptoAnalyst (Phase 2).

Replays the REAL LocalCryptoAnalyst decision logic (indicators, structure, detect_regime,
plans [breakout/retest/pullback], filter_plans_by_regime) at historical timestamps without
look-ahead bias, then compares:
  1. Strategy Baseline: Python Core rules only
  2. Strategy + Forecast Risk Filter: Same rules gated by quantile forecasts from tsfm_runner.py
"""
from __future__ import annotations

import argparse
from bisect import bisect_right
from dataclasses import asdict
import gzip
import json
from pathlib import Path

from lca.binance import INTERVALS, VENUE
from lca.decision import plans
from lca.indicators import METHOD_VERSION, indicators, normalize
from lca.market import TIMEFRAMES
from lca.regime import detect_regime, filter_plans_by_regime
from lca.structure import structure

from .metrics import trading_metrics


def _load_raw(data_dir: Path, symbol: str, suffix: str) -> list:
    path = data_dir / f"{symbol}-{suffix}.json.gz"
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return json.load(f)


class _HistoricalSeries:
    def __init__(self, data_dir: Path, symbol: str):
        self.symbol = symbol
        self.raw = {tf: _load_raw(data_dir, symbol, tf) for tf in TIMEFRAMES}
        self.close_times = {tf: [int(r[6]) for r in rows] for tf, rows in self.raw.items()}
        self.funding = sorted(
            (int(ev["fundingTime"]), float(ev["fundingRate"]))
            for ev in _load_raw(data_dir, symbol, "funding")
        )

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
            frames[tf] = {
                "last_closed_at": candles[-1].end + 1,
                "age_ms": as_of - candles[-1].end - 1,
                "forming_since": as_of // step * step,
                "indicators": indicators(candles),
                "structure": structure(candles),
                "candles": [asdict(c) for c in candles],
            }
        return {
            "symbol": self.symbol,
            "venue": VENUE,
            "as_of": as_of,
            "timeframes": frames,
            "indicator_method": METHOD_VERSION,
            "futures": {},
        }

    def simulate_plan(
        self,
        plan: dict,
        *,
        fee_rate: float = 0.0004,
        slippage: float = 0.0002,
        max_hold_15m_bars: int = 48,
    ) -> dict | None:
        """Simulate 15m confirmation + conservative SL/TP execution + real funding."""
        direction = plan["direction"]
        sign = 1 if direction == "LONG" else -1
        kind = plan["trigger_kind"]
        entry_lvl = float(plan["entry"])
        stop_lvl = float(plan["stop"])
        target_lvl = float(plan["target"])
        ready_at = int(plan["confirmation_at"])
        expires_at = int(plan["expires_at"])

        rows_15m = self.raw["15m"]
        cts_15m = self.close_times["15m"]
        start_idx = bisect_right(cts_15m, ready_at - 1)

        fill_idx = None
        fill_price = None
        fill_time = None
        for i in range(start_idx, min(len(rows_15m), start_idx + 4)):
            row = rows_15m[i]
            close_time = int(row[6])
            if close_time > expires_at:
                break
            high, low, close = float(row[2]), float(row[3]), float(row[4])
            # Check invalidation before fill
            if (sign > 0 and low <= stop_lvl) or (sign < 0 and high >= stop_lvl):
                return None
            risk = abs(entry_lvl - stop_lvl)
            if kind == "pullback":
                hold_level = entry_lvl - sign * (0.35 * risk)
                confirmed = (close >= hold_level) if sign > 0 else (close <= hold_level)
            elif kind == "retest":
                touched = low <= entry_lvl <= high
                confirmed = touched and ((close > entry_lvl) if sign > 0 else (close < entry_lvl))
            else:  # breakout
                confirmed = (close > entry_lvl) if sign > 0 else (close < entry_lvl)
            if confirmed:
                fill_idx = i
                fill_price = close * (1.0 + sign * slippage)
                fill_time = close_time
                break

        if fill_idx is None or fill_price is None or fill_time is None:
            return None

        exit_price = None
        exit_time = None
        exit_reason = "timeout"
        end_idx = min(len(rows_15m), fill_idx + 1 + max_hold_15m_bars)
        for j in range(fill_idx + 1, end_idx):
            row = rows_15m[j]
            high, low, close = float(row[2]), float(row[3]), float(row[4])
            ct = int(row[6])
            hit_sl = (low <= stop_lvl) if sign > 0 else (high >= stop_lvl)
            hit_tp = (high >= target_lvl) if sign > 0 else (low <= target_lvl)
            # Conservative intrabar rule: if both SL and TP hit in same 15m candle, SL triggers first
            if hit_sl:
                exit_price = stop_lvl * (1.0 - sign * slippage)
                exit_time = ct
                exit_reason = "stop_loss"
                break
            if hit_tp:
                exit_price = target_lvl * (1.0 - sign * slippage)
                exit_time = ct
                exit_reason = "take_profit"
                break
        if exit_price is None:
            last_row = rows_15m[end_idx - 1]
            exit_price = float(last_row[4]) * (1.0 - sign * slippage)
            exit_time = int(last_row[6])

        # Sum real funding rates incurred while position was open
        funding_cost = 0.0
        for ft, rate in self.funding:
            if fill_time < ft <= exit_time:
                funding_cost += sign * rate

        gross_ret = sign * (exit_price - fill_price) / fill_price
        net_ret = gross_ret - (2.0 * fee_rate) - funding_cost
        return {
            "direction": direction,
            "trigger_kind": kind,
            "fill_time": fill_time,
            "exit_time": exit_time,
            "fill_price": round(fill_price, 6),
            "exit_price": round(exit_price, 6),
            "exit_reason": exit_reason,
            "gross_return": round(gross_ret, 6),
            "funding_cost": round(funding_cost, 6),
            "net_return": round(net_ret, 6),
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


def replay_symbol(
    data_dir: Path,
    symbol: str,
    *,
    forecast_map: dict[int, dict[str, float]] | None = None,
    min_rr: float = 1.5,
    step_hours: int = 4,
    max_evals: int = 200,
) -> dict:
    series = _HistoricalSeries(data_dir, symbol)
    tf_key = "4h" if step_hours == 4 else "1h"
    rows = series.raw[tf_key]
    eval_times = [int(r[6]) + 1 for r in rows[220:-16]]
    if forecast_map:
        eval_times = [t for t in eval_times if (t - 1) in forecast_map]
    if max_evals and len(eval_times) > max_evals:
        eval_times = eval_times[-max_evals:]

    baseline_trades: list[dict] = []
    filtered_trades: list[dict] = []
    next_free_base = 0
    next_free_filt = 0

    for as_of in eval_times:
        snap = series.snapshot_at(as_of)
        if snap is None:
            continue
        raw_plans = plans(snap, min_rr)
        regime = detect_regime(snap)
        eligible, _ = filter_plans_by_regime(raw_plans, regime, snap, min_rr)
        chosen = _select_deterministic_plan(eligible)
        if chosen is None:
            continue
        plan_id, plan = chosen

        if as_of >= next_free_base:
            sim = series.simulate_plan(plan)
            if sim is not None:
                sim["plan_id"] = plan_id
                sim["regime"] = regime["regime"]
                baseline_trades.append(sim)
                next_free_base = sim["exit_time"]

        if forecast_map is not None and as_of >= next_free_filt:
            q = forecast_map.get(as_of - 1)
            ok, pred_prob = _passes_forecast_filter(plan, q)
            if ok:
                sim_f = series.simulate_plan(plan)
                if sim_f is not None:
                    sim_f["plan_id"] = plan_id
                    sim_f["regime"] = regime["regime"]
                    sim_f["pred_prob"] = pred_prob
                    filtered_trades.append(sim_f)
                    next_free_filt = sim_f["exit_time"]

    return {
        "symbol": symbol,
        "evaluated_timestamps": len(eval_times),
        "strategy_baseline": trading_metrics(baseline_trades),
        "with_forecast_filter": trading_metrics(filtered_trades) if forecast_map is not None else None,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Historical Decision Replay on LocalCryptoAnalyst rules.")
    parser.add_argument("--data-dir", default="data/calibration-2026-12-01")
    parser.add_argument("--symbols", nargs="+", default=["BTCUSDT", "ETHUSDT"])
    parser.add_argument("--forecast-json", default="research/tsfm_bench/results_forecast.json")
    parser.add_argument("--filter-model", default="ewma_t")
    parser.add_argument("--timeframe", choices=("1h", "4h"), default="4h")
    parser.add_argument("--horizon", type=int, default=4)
    parser.add_argument("--min-rr", type=float, default=1.5)
    parser.add_argument("--out", default="research/tsfm_bench/results_replay.json")
    args = parser.parse_args()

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

    step_hours = 4 if args.timeframe == "4h" else 1
    out_rows = []
    for sym in args.symbols:
        res = replay_symbol(
            Path(args.data_dir),
            sym,
            forecast_map=forecast_by_symbol.get(sym),
            min_rr=args.min_rr,
            step_hours=step_hours,
        )
        out_rows.append(res)
        b = res["strategy_baseline"]
        f = res["with_forecast_filter"]
        print(
            f"[Replay {sym} {args.timeframe}] Base: trades={b['trades']} WR={b['win_rate']*100:.1f}% "
            f"Net={b['net_pnl_pct']:+.2f}% PF={b['profit_factor']} DD={b['max_drawdown_pct']:.2f}%"
            + (
                f" | +{args.filter_model}: trades={f['trades']} WR={f['win_rate']*100:.1f}% "
                f"Net={f['net_pnl_pct']:+.2f}% PF={f['profit_factor']} DD={f['max_drawdown_pct']:.2f}% Brier={f['brier_score']}"
                if f
                else ""
            )
        )

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({"filter_model": args.filter_model, "results": out_rows}, indent=2) + "\n", encoding="utf-8")
    print(f"Saved Historical Decision Replay results to {out_path}")


if __name__ == "__main__":
    main()
