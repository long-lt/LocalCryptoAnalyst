"""Forecasting distribution metrics and post-cost trading metrics."""
from __future__ import annotations

import math
import random
import statistics

QUANTILE_GRID = (0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9)


def pinball_loss(y: float, q_pred: float, alpha: float) -> float:
    diff = y - q_pred
    return max(alpha * diff, (alpha - 1.0) * diff)


def approx_crps_one(y: float, q_preds: dict[float, float], grid: tuple[float, ...] = QUANTILE_GRID) -> float:
    """Approximate CRPS by averaging 2 * pinball_loss across a multi-quantile grid."""
    losses = [2.0 * pinball_loss(y, q_preds[a], a) for a in grid]
    return sum(losses) / len(losses)


def evaluate_forecasts(
    actuals: list[float],
    quantile_preds: list[dict[float, float]],
    grid: tuple[float, ...] = QUANTILE_GRID,
) -> dict:
    if not actuals or len(actuals) != len(quantile_preds):
        raise ValueError("actuals and quantile_preds must be non-empty and equal length")
    n = len(actuals)
    pinball_by_q: dict[str, float] = {}
    for a in grid:
        pinball_by_q[f"q{int(round(a * 100)):02d}"] = round(
            sum(pinball_loss(y, q[a], a) for y, q in zip(actuals, quantile_preds)) / n,
            7,
        )
    crps = sum(approx_crps_one(y, q, grid) for y, q in zip(actuals, quantile_preds)) / n
    covered = sum(1 for y, q in zip(actuals, quantile_preds) if q[0.1] <= y <= q[0.9])
    widths = [q[0.9] - q[0.1] for q in quantile_preds]
    mae_median = sum(abs(y - q[0.5]) for y, q in zip(actuals, quantile_preds)) / n
    return {
        "n": n,
        "approx_crps": round(crps, 7),
        "mae_p50": round(mae_median, 7),
        "p10_p90_coverage": round(covered / n, 4),
        "p10_p90_mean_width": round(sum(widths) / n, 7),
        "p10_p90_median_width": round(statistics.median(widths), 7),
        "pinball_by_quantile": pinball_by_q,
    }


def wilson_ci(wins: int, n: int, z: float = 1.959963984540054) -> list[float]:
    """95% Wilson score interval for a binomial proportion."""
    if n <= 0:
        return [0.0, 0.0]
    p = wins / n
    z2 = z * z
    denom = 1.0 + z2 / n
    center = (p + z2 / (2.0 * n)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + z2 / (4.0 * n)) / n)) / denom
    return [round(max(0.0, center - half), 4), round(min(1.0, center + half), 4)]


def bootstrap_mean_ci(
    values: list[float],
    *,
    n_boot: int = 2000,
    alpha: float = 0.05,
    seed: int = 42,
) -> list[float]:
    """Deterministic percentile bootstrap CI for the sample mean."""
    n = len(values)
    if n == 0:
        return [0.0, 0.0]
    if n == 1:
        v = round(float(values[0]), 4)
        return [v, v]
    rng = random.Random(seed)
    means = []
    for _ in range(n_boot):
        total = 0.0
        for _ in range(n):
            total += values[rng.randrange(n)]
        means.append(total / n)
    means.sort()
    lo_idx = max(0, min(n_boot - 1, int(math.floor((alpha / 2.0) * (n_boot - 1)))))
    hi_idx = max(0, min(n_boot - 1, int(math.ceil((1.0 - alpha / 2.0) * (n_boot - 1)))))
    return [round(means[lo_idx], 4), round(means[hi_idx], 4)]


def _core_trading_metrics(trades: list[dict], *, base_risk_pct: float = 0.01) -> dict:
    n = len(trades)
    if n == 0:
        return {
            "trades": 0,
            "win_rate": 0.0,
            "win_rate_ci95": [0.0, 0.0],
            "net_pnl_pct": 0.0,
            "sized_net_pnl_pct": 0.0,
            "profit_factor": 0.0,
            "payoff_ratio": 0.0,
            "max_drawdown_pct": 0.0,
            "sized_max_drawdown_pct": 0.0,
            "avg_return_pct": 0.0,
            "expectancy_r": 0.0,
            "expectancy_r_ci95": [0.0, 0.0],
            "total_r": 0.0,
            "exit_reasons": {"take_profit": 0, "stop_loss": 0, "timeout": 0},
            "brier_score": None,
        }
    rets = [float(t["net_return"]) for t in trades]
    wins = [r for r in rets if r > 0]
    losses = [-r for r in rets if r < 0]

    equity = 1.0
    peak = 1.0
    max_dd = 0.0
    for r in rets:
        equity *= max(1.0 + r, 1e-6)
        if equity > peak:
            peak = equity
        dd = (peak - equity) / peak
        if dd > max_dd:
            max_dd = dd

    r_vals: list[float] = []
    sized_equity = 1.0
    sized_peak = 1.0
    sized_max_dd = 0.0
    for t in trades:
        if t.get("r_multiple") is not None:
            r_mult = float(t["r_multiple"])
            r_vals.append(r_mult)
            risk_mult = float(t.get("risk_multiplier", 1.0))
            pnl_frac = r_mult * base_risk_pct * max(risk_mult, 0.0)
        else:
            pnl_frac = float(t["net_return"])
        sized_equity *= max(1.0 + pnl_frac, 1e-6)
        if sized_equity > sized_peak:
            sized_peak = sized_equity
        sdd = (sized_peak - sized_equity) / sized_peak
        if sdd > sized_max_dd:
            sized_max_dd = sdd

    gross_win = sum(wins)
    gross_loss = sum(losses)
    pf = (gross_win / gross_loss) if gross_loss > 0 else (math.inf if gross_win > 0 else 0.0)
    avg_win = (gross_win / len(wins)) if wins else 0.0
    avg_loss = (gross_loss / len(losses)) if losses else 0.0
    payoff = (avg_win / avg_loss) if avg_loss > 0 else (math.inf if avg_win > 0 else 0.0)
    exit_counts = {"take_profit": 0, "stop_loss": 0, "timeout": 0}
    for t in trades:
        reason = t.get("exit_reason") or "timeout"
        exit_counts[reason] = exit_counts.get(reason, 0) + 1
    brier_items = [
        (float(t["pred_prob"]) - (1.0 if t["net_return"] > 0 else 0.0)) ** 2
        for t in trades
        if t.get("pred_prob") is not None
    ]
    exp_r = (sum(r_vals) / len(r_vals)) if r_vals else 0.0
    return {
        "trades": n,
        "win_rate": round(len(wins) / n, 4),
        "win_rate_ci95": wilson_ci(len(wins), n),
        "net_pnl_pct": round((equity - 1.0) * 100.0, 3),
        "sized_net_pnl_pct": round((sized_equity - 1.0) * 100.0, 3),
        "profit_factor": round(pf, 3) if math.isfinite(pf) else "inf",
        "payoff_ratio": round(payoff, 3) if math.isfinite(payoff) else "inf",
        "max_drawdown_pct": round(max_dd * 100.0, 3),
        "sized_max_drawdown_pct": round(sized_max_dd * 100.0, 3),
        "avg_return_pct": round((sum(rets) / n) * 100.0, 4),
        "expectancy_r": round(exp_r, 4),
        "expectancy_r_ci95": bootstrap_mean_ci(r_vals) if r_vals else [0.0, 0.0],
        "total_r": round(sum(r_vals), 3),
        "exit_reasons": exit_counts,
        "brier_score": round(sum(brier_items) / len(brier_items), 5) if brier_items else None,
    }


def trading_metrics(trades: list[dict], *, base_risk_pct: float = 0.01) -> dict:
    """Compute post-cost strategy metrics from simulated trade records."""
    summary = _core_trading_metrics(trades, base_risk_pct=base_risk_pct)
    by_regime: dict[str, list[dict]] = {}
    by_kind: dict[str, list[dict]] = {}
    for t in trades:
        reg = str(t.get("regime") or "UNKNOWN")
        kind = str(t.get("trigger_kind") or "unknown")
        by_regime.setdefault(reg, []).append(t)
        by_kind.setdefault(kind, []).append(t)
    summary["by_regime"] = {
        k: _core_trading_metrics(v, base_risk_pct=base_risk_pct) for k, v in sorted(by_regime.items())
    }
    summary["by_trigger_kind"] = {
        k: _core_trading_metrics(v, base_risk_pct=base_risk_pct) for k, v in sorted(by_kind.items())
    }
    return summary
