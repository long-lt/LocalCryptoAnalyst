"""Forecasting distribution metrics and post-cost trading metrics."""
from __future__ import annotations

import math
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


def trading_metrics(trades: list[dict]) -> dict:
    """Compute post-cost strategy metrics from simulated trade records."""
    n = len(trades)
    if n == 0:
        return {
            "trades": 0,
            "win_rate": 0.0,
            "win_rate_ci95": [0.0, 0.0],
            "net_pnl_pct": 0.0,
            "profit_factor": 0.0,
            "payoff_ratio": 0.0,
            "max_drawdown_pct": 0.0,
            "avg_return_pct": 0.0,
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
    return {
        "trades": n,
        "win_rate": round(len(wins) / n, 4),
        "win_rate_ci95": wilson_ci(len(wins), n),
        "net_pnl_pct": round((equity - 1.0) * 100.0, 3),
        "profit_factor": round(pf, 3) if math.isfinite(pf) else "inf",
        "payoff_ratio": round(payoff, 3) if math.isfinite(payoff) else "inf",
        "max_drawdown_pct": round(max_dd * 100.0, 3),
        "avg_return_pct": round((sum(rets) / n) * 100.0, 4),
        "exit_reasons": exit_counts,
        "brier_score": round(sum(brier_items) / len(brier_items), 5) if brier_items else None,
    }
