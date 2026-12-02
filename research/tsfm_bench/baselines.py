"""Statistical forecasting baselines for cumulative forward log-returns.

Completely decoupled from trading strategies: produces calibrated quantile distributions
for cumulative forward log-return ln(C_{t+H} / C_t) using only past observations <= t.
"""
from __future__ import annotations

import math

from .metrics import QUANTILE_GRID

# Exact Student-t(df=5) quantiles scaled by sqrt((df - 2) / df) = sqrt(3/5) so variance = 1.
# t_5 raw quantiles for 0.1..0.9:
# 0.10: -1.475884, 0.20: -0.919544, 0.30: -0.559430, 0.40: -0.267181, 0.50: 0.0
_STUDENT_T5_RAW = {
    0.1: -1.475884,
    0.2: -0.919544,
    0.3: -0.559430,
    0.4: -0.267181,
    0.5: 0.0,
    0.6: 0.267181,
    0.7: 0.559430,
    0.8: 0.919544,
    0.9: 1.475884,
}
_UNIT_VAR_SCALE_DF5 = math.sqrt(3.0 / 5.0)
UNIT_STUDENT_T5_QUANTILES = {a: q * _UNIT_VAR_SCALE_DF5 for a, q in _STUDENT_T5_RAW.items()}


def ewma_volatility_series(closes: list[float], lam: float = 0.94) -> list[float]:
    """Causal EWMA 1-step log-return volatility sigma_t using only closes[:t+1]."""
    n = len(closes)
    if n < 2:
        return [0.0] * n
    log_rets = [0.0] + [
        math.log(closes[i] / closes[i - 1]) if closes[i] > 0 and closes[i - 1] > 0 else 0.0
        for i in range(1, n)
    ]
    init_window = log_rets[1 : min(21, n)]
    var = sum(r * r for r in init_window) / max(len(init_window), 1)
    vols = [math.sqrt(var)]
    for i in range(1, n):
        r = log_rets[i]
        var = lam * var + (1.0 - lam) * (r * r)
        vols.append(math.sqrt(max(var, 1e-12)))
    return vols


def forecast_ewma_student_t(
    closes_past: list[float],
    horizon: int,
    lam: float = 0.94,
    grid: tuple[float, ...] = QUANTILE_GRID,
) -> dict[float, float]:
    """Zero-return + EWMA volatility + unit-variance Student-t(df=5) cumulative return forecast."""
    sigma_1 = ewma_volatility_series(closes_past, lam=lam)[-1]
    sigma_h = sigma_1 * math.sqrt(horizon)
    return {a: UNIT_STUDENT_T5_QUANTILES[a] * sigma_h for a in grid}


def _empirical_quantile(sorted_vals: list[float], alpha: float) -> float:
    if not sorted_vals:
        return 0.0
    pos = alpha * (len(sorted_vals) - 1)
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def forecast_ewma_empirical(
    closes_past: list[float],
    horizon: int,
    lam: float = 0.94,
    lookback_samples: int = 400,
    grid: tuple[float, ...] = QUANTILE_GRID,
) -> dict[float, float]:
    """Zero-return + EWMA volatility + causal empirical standardized cumulative-return quantiles.

    Uses only historical H-step windows that fully closed on or before t (strictly no look-ahead).
    """
    vols = ewma_volatility_series(closes_past, lam=lam)
    n = len(closes_past)
    sigma_now = vols[-1] * math.sqrt(horizon)
    # Only indices s where s + horizon <= n - 1 (fully realized inside closes_past)
    end_s = n - 1 - horizon
    start_s = max(20, end_s - lookback_samples)
    z_samples: list[float] = []
    for s in range(start_s, end_s + 1):
        denom = vols[s] * math.sqrt(horizon)
        if denom > 1e-12 and closes_past[s] > 0 and closes_past[s + horizon] > 0:
            cum_ret = math.log(closes_past[s + horizon] / closes_past[s])
            z_samples.append(cum_ret / denom)
    if len(z_samples) < 30:
        return forecast_ewma_student_t(closes_past, horizon, lam=lam, grid=grid)
    z_samples.sort()
    return {a: _empirical_quantile(z_samples, a) * sigma_now for a in grid}
