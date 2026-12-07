"""Portfolio-level risk & quant performance metrics inspired by FinRL.

Includes pure-Python deterministic implementations using only local archived
Binance candles and closed positions in SQLite:
  1. Mahalanobis Portfolio Turbulence Index (cross-asset shock detector)
  2. Rolling Return Correlation Matrix & Same-Direction Correlation Penalty
  3. Quant Performance Metrics (Sharpe, Sortino, Max Drawdown, Profit Factor,
     Calmar, Expectancy, and BTC Buy-and-Hold Alpha baseline)
"""
from __future__ import annotations

import math
import time
from statistics import fmean, pstdev

from .binance import INTERVALS

PORTFOLIO_RISK_VERSION = "portfolio-risk-1.0.0"
DAY_MS = 86_400_000


def _finite(val) -> float | None:
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def load_archive_returns(
    archive,
    symbols,
    *,
    interval: str = "1h",
    limit: int = 96,
    now_ms: int | None = None,
) -> dict[str, list[tuple[int, float]]]:
    """Read closed candles from CandleArchive (no network I/O) and compute log returns."""
    if archive is None or not symbols or interval not in INTERVALS:
        return {}
    step = INTERVALS[interval]
    now = int(now_ms if now_ms is not None else time.time_ns() // 1_000_000)
    end = now // step * step - step
    if end <= 0:
        return {}
    start = max(0, end - max(2, limit) * step)

    out: dict[str, list[tuple[int, float]]] = {}
    for raw_sym in symbols:
        sym = str(raw_sym or "").strip().upper()
        if not sym or sym in out:
            continue
        rows = archive.read(sym, interval, start, end)
        if len(rows) < 3:
            continue
        series: list[tuple[int, float]] = []
        prev_close: float | None = None
        for row in rows:
            try:
                opened = int(row[0])
                close = float(row[4])
            except (IndexError, TypeError, ValueError):
                prev_close = None
                continue
            if not math.isfinite(close) or close <= 0:
                prev_close = None
                continue
            if prev_close is not None and prev_close > 0:
                series.append((opened, math.log(close / prev_close)))
            prev_close = close
        if series:
            out[sym] = series
    return out


def _solve_linear(matrix: list[list[float]], rhs: list[float]) -> list[float] | None:
    """Solve Ax = b using Gaussian elimination with partial pivoting (pure Python)."""
    n = len(rhs)
    if n == 0 or len(matrix) != n:
        return None
    aug = [list(matrix[i]) + [rhs[i]] for i in range(n)]
    for col in range(n):
        pivot_row = max(range(col, n), key=lambda r: abs(aug[r][col]))
        pivot_val = aug[pivot_row][col]
        if not math.isfinite(pivot_val) or abs(pivot_val) < 1e-15:
            return None
        if pivot_row != col:
            aug[col], aug[pivot_row] = aug[pivot_row], aug[col]
        diag = aug[col][col]
        for j in range(col, n + 1):
            aug[col][j] /= diag
        for r in range(n):
            if r == col:
                continue
            factor = aug[r][col]
            if factor == 0.0:
                continue
            for j in range(col, n + 1):
                aug[r][j] -= factor * aug[col][j]
    return [aug[i][n] for i in range(n)]


def _aligned_matrix(
    returns_by_symbol: dict[str, list[tuple[int, float]]],
    *,
    min_symbols: int = 3,
    min_points: int = 24,
    lookback: int = 72,
) -> tuple[list[str], list[list[float]]]:
    """Select symbols with sufficient overlapping timestamps and return aligned return rows."""
    if not returns_by_symbol:
        return [], []
    sym_maps: dict[str, dict[int, float]] = {
        sym: {int(ts): float(val) for ts, val in pts if math.isfinite(val)}
        for sym, pts in returns_by_symbol.items()
        if len(pts) >= min_points
    }
    if len(sym_maps) < min_symbols:
        return [], []

    ordered_syms = sorted(sym_maps)
    common_ts = sorted(set.intersection(*(set(sym_maps[s].keys()) for s in ordered_syms)))
    # If one stale/newly-listed symbol shrinks overlap, drop the shortest-overlap symbol greedily
    while len(ordered_syms) >= min_symbols and len(common_ts) < min_points:
        drop_sym = min(ordered_syms, key=lambda s: len(sym_maps[s]))
        ordered_syms.remove(drop_sym)
        if len(ordered_syms) < min_symbols:
            return [], []
        common_ts = sorted(set.intersection(*(set(sym_maps[s].keys()) for s in ordered_syms)))

    if len(common_ts) < min_points:
        return [], []
    window_ts = common_ts[-lookback:] if lookback and len(common_ts) > lookback else common_ts
    rows = [[sym_maps[s][ts] for s in ordered_syms] for ts in window_ts]
    return ordered_syms, rows


def compute_turbulence_index(
    returns_by_symbol: dict[str, list[tuple[int, float]]],
    *,
    lookback: int = 72,
) -> dict:
    """Compute Mahalanobis portfolio turbulence index across multi-asset return vectors."""
    syms, aligned = _aligned_matrix(returns_by_symbol, min_symbols=3, min_points=24, lookback=lookback)
    if len(syms) < 3 or len(aligned) < 24:
        return {
            "status": "insufficient_data",
            "state": "NORMAL",
            "value": None,
            "percentile": None,
            "risk_multiplier": 1.0,
            "block_speculative": False,
            "symbols_used": syms,
            "samples": len(aligned),
        }

    hist = aligned[:-1]
    latest = aligned[-1]
    n_assets = len(syms)
    n_hist = len(hist)
    mu = [fmean(row[i] for row in hist) for i in range(n_assets)]

    # Sample covariance with ridge regularization for numerical stability
    cov = [[0.0] * n_assets for _ in range(n_assets)]
    denom = max(1, n_hist - 1)
    for row in hist:
        centered = [row[i] - mu[i] for i in range(n_assets)]
        for i in range(n_assets):
            ci = centered[i]
            for j in range(i, n_assets):
                cov[i][j] += ci * centered[j]
    for i in range(n_assets):
        for j in range(i, n_assets):
            val = cov[i][j] / denom
            cov[i][j] = val
            cov[j][i] = val

    avg_var = fmean(max(0.0, cov[i][i]) for i in range(n_assets))
    ridge = max(1e-8, 0.05 * avg_var)
    for i in range(n_assets):
        cov[i][i] += ridge

    def _mahalanobis_norm(vec: list[float]) -> float | None:
        diff = [vec[i] - mu[i] for i in range(n_assets)]
        solved = _solve_linear(cov, diff)
        if solved is None:
            return None
        d2 = sum(diff[i] * solved[i] for i in range(n_assets))
        if not math.isfinite(d2):
            return None
        return max(0.0, d2 / n_assets)

    latest_norm = _mahalanobis_norm(latest)
    if latest_norm is None:
        return {
            "status": "insufficient_data",
            "state": "NORMAL",
            "value": None,
            "percentile": None,
            "risk_multiplier": 1.0,
            "block_speculative": False,
            "symbols_used": syms,
            "samples": len(aligned),
        }

    hist_norms: list[float] = []
    for row in hist:
        val = _mahalanobis_norm(row)
        if val is not None:
            hist_norms.append(val)

    if not hist_norms:
        percentile = 50.0
    else:
        below = sum(1 for v in hist_norms if v < latest_norm)
        equal = sum(1 for v in hist_norms if v == latest_norm)
        percentile = round(100.0 * (below + 0.5 * equal) / len(hist_norms), 1)

    value = round(latest_norm, 3)
    if percentile >= 95.0 and latest_norm >= 3.0:
        state = "EXTREME"
        mult = 0.5
        block_spec = True
    elif percentile >= 85.0 and latest_norm >= 1.8:
        state = "ELEVATED"
        mult = 0.65
        block_spec = False
    else:
        state = "NORMAL"
        mult = 1.0
        block_spec = False

    return {
        "status": "ok",
        "state": state,
        "value": value,
        "percentile": percentile,
        "risk_multiplier": mult,
        "block_speculative": block_spec,
        "symbols_used": syms,
        "samples": len(aligned),
    }


def compute_correlation_matrix(
    returns_by_symbol: dict[str, list[tuple[int, float]]],
    *,
    min_points: int = 24,
) -> dict[str, dict[str, float]]:
    """Compute pairwise Pearson correlation matrix across overlapping candle timestamps."""
    sym_maps = {
        str(sym).strip().upper(): {int(ts): float(val) for ts, val in pts if math.isfinite(val)}
        for sym, pts in (returns_by_symbol or {}).items()
        if pts
    }
    syms = sorted(sym_maps)
    matrix: dict[str, dict[str, float]] = {s: {} for s in syms}
    for i, a in enumerate(syms):
        matrix[a][a] = 1.0
        map_a = sym_maps[a]
        for b in syms[i + 1:]:
            map_b = sym_maps[b]
            common = sorted(set(map_a) & set(map_b))
            if len(common) < min_points:
                continue
            xs = [map_a[t] for t in common]
            ys = [map_b[t] for t in common]
            mx = fmean(xs)
            my = fmean(ys)
            sx2 = sum((x - mx) ** 2 for x in xs)
            sy2 = sum((y - my) ** 2 for y in ys)
            denom = math.sqrt(sx2 * sy2)
            if denom <= 1e-15:
                continue
            cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
            corr = round(max(-1.0, min(1.0, cov / denom)), 3)
            matrix[a][b] = corr
            matrix[b][a] = corr
    return matrix


def same_direction_correlation_penalty(
    symbol: str,
    direction: str,
    open_positions,
    corr_matrix: dict[str, dict[str, float]],
) -> dict:
    """Apply concentration penalty when opening a new position highly correlated with same-side open trades."""
    sym = str(symbol or "").strip().upper()
    if direction not in ("LONG", "SHORT") or not open_positions or not corr_matrix:
        return {"risk_multiplier": 1.0, "max_correlation": None, "paired_with": None, "reason": None}

    row = corr_matrix.get(sym) or {}
    best_corr: float | None = None
    best_peer: str | None = None
    for pos in open_positions:
        peer = str(pos.get("symbol") or "").strip().upper()
        if not peer or peer == sym or pos.get("direction") != direction:
            continue
        corr = row.get(peer)
        if corr is None:
            continue
        if best_corr is None or corr > best_corr:
            best_corr = corr
            best_peer = peer

    if best_corr is None:
        return {"risk_multiplier": 1.0, "max_correlation": None, "paired_with": None, "reason": None}
    if best_corr >= 0.85:
        return {
            "risk_multiplier": 0.5,
            "max_correlation": best_corr,
            "paired_with": best_peer,
            "reason": f"Tương quan cùng chiều {direction} rất cao với {best_peer} ({best_corr:.2f} ≥ 0.85) → giảm 50% rủi ro",
        }
    if best_corr >= 0.75:
        return {
            "risk_multiplier": 0.75,
            "max_correlation": best_corr,
            "paired_with": best_peer,
            "reason": f"Tương quan cùng chiều {direction} cao với {best_peer} ({best_corr:.2f} ≥ 0.75) → giảm 25% rủi ro",
        }
    return {"risk_multiplier": 1.0, "max_correlation": best_corr, "paired_with": best_peer, "reason": None}


def evaluate_portfolio_risk(
    archive,
    symbols,
    *,
    target_symbol: str | None = None,
    direction: str | None = None,
    open_positions=(),
    now_ms: int | None = None,
) -> dict:
    """Evaluate portfolio turbulence + cross-asset correlation penalty from archived candles."""
    returns = load_archive_returns(archive, symbols, interval="1h", limit=96, now_ms=now_ms)
    turbulence = compute_turbulence_index(returns, lookback=72)
    corr_matrix = compute_correlation_matrix(returns, min_points=24)

    pairs: list[dict] = []
    seen_pairs: set[tuple[str, str]] = set()
    for a, peers in corr_matrix.items():
        for b, val in peers.items():
            if a >= b:
                continue
            key = (a, b)
            if key not in seen_pairs and abs(val) >= 0.75:
                seen_pairs.add(key)
                pairs.append({"a": a, "b": b, "correlation": val})
    pairs.sort(key=lambda item: abs(item["correlation"]), reverse=True)

    correlation = (
        same_direction_correlation_penalty(target_symbol, direction, open_positions, corr_matrix)
        if target_symbol and direction in ("LONG", "SHORT")
        else {"risk_multiplier": 1.0, "max_correlation": None, "paired_with": None, "reason": None}
    )

    turb_mult = float(turbulence.get("risk_multiplier", 1.0))
    corr_mult = float(correlation.get("risk_multiplier", 1.0))
    combined_mult = round(min(turb_mult, corr_mult), 2)
    reasons: list[str] = []
    if turbulence.get("state") == "EXTREME":
        reasons.append(
            f"Turbulence EXTREME ({turbulence.get('value')} · P{turbulence.get('percentile')}) → giảm rủi ro & chặn rổ đầu cơ"
        )
    elif turbulence.get("state") == "ELEVATED":
        reasons.append(
            f"Turbulence ELEVATED ({turbulence.get('value')} · P{turbulence.get('percentile')}) → giảm 35% rủi ro"
        )
    if correlation.get("reason"):
        reasons.append(correlation["reason"])

    return {
        "version": PORTFOLIO_RISK_VERSION,
        "risk_multiplier": combined_mult,
        "block_speculative": bool(turbulence.get("block_speculative")),
        "reasons": reasons,
        "turbulence": turbulence,
        "correlation": correlation,
        "top_correlated_pairs": pairs[:5],
        "correlation_matrix": corr_matrix,
    }


def btc_baseline_return(
    archive,
    *,
    start_ms: int | None = None,
    now_ms: int | None = None,
) -> float | None:
    """Compute BTCUSDT Buy & Hold percentage return over the evaluation window from archived 1h candles."""
    if archive is None:
        return None
    step = INTERVALS["1h"]
    now = int(now_ms if now_ms is not None else time.time_ns() // 1_000_000)
    end = now // step * step - step
    if end <= 0:
        return None
    default_start = max(0, end - 7 * DAY_MS)
    start = int(start_ms) // step * step if start_ms is not None else default_start
    start = max(0, min(start, end - step))
    rows = archive.read("BTCUSDT", "1h", start, end)
    if len(rows) < 2:
        return None
    first_close = _finite(rows[0][4] if len(rows[0]) > 4 else None)
    last_close = _finite(rows[-1][4] if len(rows[-1]) > 4 else None)
    if first_close is None or last_close is None or first_close <= 0:
        return None
    return round((last_close - first_close) / first_close * 100.0, 2)


def compute_quant_metrics(
    initial_capital: float,
    current_equity: float | None,
    closed_positions,
    *,
    btc_baseline_return_pct: float | None = None,
) -> dict:
    """Compute FinRL-style portfolio performance statistics on closed trades + current equity."""
    init_cap = _finite(initial_capital)
    if init_cap is None or init_cap <= 0:
        init_cap = 1000.0
    cur_eq = _finite(current_equity)
    ordered = sorted(
        (p for p in (closed_positions or ()) if isinstance(p, dict)),
        key=lambda p: (int(p.get("closed_at") or 0), str(p.get("id") or "")),
    )

    pnls: list[float] = []
    returns: list[float] = []
    equity = init_cap
    peak = init_cap
    max_dd_usdt = 0.0
    max_dd_pct = 0.0

    for pos in ordered:
        pnl = _finite(pos.get("realized_pnl"))
        if pnl is None:
            continue
        eq_before = equity
        pnls.append(pnl)
        if eq_before > 0:
            returns.append(pnl / eq_before)
        equity += pnl
        if equity > peak:
            peak = equity
        dd_usdt = max(0.0, peak - equity)
        dd_pct = (dd_usdt / peak * 100.0) if peak > 0 else 0.0
        if dd_usdt > max_dd_usdt:
            max_dd_usdt = dd_usdt
        if dd_pct > max_dd_pct:
            max_dd_pct = dd_pct

    # Include mark-to-market current equity drawdown if live valuation is available
    eval_equity = cur_eq if cur_eq is not None else equity
    if eval_equity > peak:
        peak = eval_equity
    dd_cur_usdt = max(0.0, peak - eval_equity)
    dd_cur_pct = (dd_cur_usdt / peak * 100.0) if peak > 0 else 0.0
    max_dd_usdt = max(max_dd_usdt, dd_cur_usdt)
    max_dd_pct = max(max_dd_pct, dd_cur_pct)

    total_trades = len(pnls)
    wins_list = [p for p in pnls if p > 0]
    losses_list = [p for p in pnls if p < 0]
    gross_profit = sum(wins_list)
    gross_loss = abs(sum(losses_list))
    profit_factor = round(gross_profit / gross_loss, 2) if gross_loss > 0 else None
    win_rate_pct = round(len(wins_list) / total_trades * 100.0, 1) if total_trades else None
    expectancy = round(fmean(pnls), 2) if pnls else None
    avg_win = round(fmean(wins_list), 2) if wins_list else None
    avg_loss = round(fmean(losses_list), 2) if losses_list else None

    total_return_pct = round((eval_equity - init_cap) / init_cap * 100.0, 2)
    sharpe = None
    sortino = None
    if len(returns) >= 2:
        mean_r = fmean(returns)
        std_r = pstdev(returns)
        if std_r > 1e-12:
            sharpe = round(mean_r / std_r, 2)
        downside_sq = [min(0.0, r) ** 2 for r in returns]
        downside_dev = math.sqrt(fmean(downside_sq))
        if downside_dev > 1e-12:
            sortino = round(mean_r / downside_dev, 2)

    calmar = round(total_return_pct / max_dd_pct, 2) if max_dd_pct > 0 else None
    btc_base = _finite(btc_baseline_return_pct)
    alpha_vs_btc = round(total_return_pct - btc_base, 2) if btc_base is not None else None

    return {
        "total_trades": total_trades,
        "wins": len(wins_list),
        "losses": len(losses_list),
        "win_rate_pct": win_rate_pct,
        "gross_profit": round(gross_profit, 2),
        "gross_loss": round(gross_loss, 2),
        "profit_factor": profit_factor,
        "expectancy_usdt": expectancy,
        "avg_win_usdt": avg_win,
        "avg_loss_usdt": avg_loss,
        "total_return_pct": total_return_pct,
        "max_drawdown_pct": round(max_dd_pct, 2),
        "max_drawdown_usdt": round(max_dd_usdt, 2),
        "sharpe_ratio": sharpe,
        "sortino_ratio": sortino,
        "calmar_ratio": calmar,
        "btc_baseline_return_pct": round(btc_base, 2) if btc_base is not None else None,
        "alpha_vs_btc_pct": alpha_vs_btc,
    }
