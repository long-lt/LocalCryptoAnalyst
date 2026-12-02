"""Walk-forward offline benchmark runner for Forecasting Baselines, Chronos-2, and Timestral-209M.

Predicts cumulative forward log-return ln(C_{t+H} / C_t) directly:
- Baselines: ewma_t, ewma_empirical (pure Python, zero PyTorch dependency).
- TSFMs (optional research venv): chronos2 (amazon/chronos-2), timestral (mistralai/Timestral-209M).
  TSFMs forecast log(close) over H steps; Q_alpha(ln C_{t+H} - ln C_t) = Q_alpha(ln C_{t+H}) - ln C_t,
  which is mathematically exact for cumulative forward log-return without summing per-step quantiles.
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
from pathlib import Path
import statistics
import time

from .baselines import forecast_ewma_empirical, forecast_ewma_student_t
from .metrics import QUANTILE_GRID, evaluate_forecasts


def load_candles(data_dir: Path, symbol: str, timeframe: str) -> list[dict]:
    path = data_dir / f"{symbol}-{timeframe}.json.gz"
    with gzip.open(path, "rt", encoding="utf-8") as f:
        raw = json.load(f)
    return [
        {
            "open_time": int(r[0]),
            "open": float(r[1]),
            "high": float(r[2]),
            "low": float(r[3]),
            "close": float(r[4]),
            "volume": float(r[5]),
            "close_time": int(r[6]),
        }
        for r in raw
    ]


def load_funding_map(data_dir: Path, symbol: str) -> list[tuple[int, float]]:
    path = data_dir / f"{symbol}-funding.json.gz"
    if not path.exists():
        return []
    with gzip.open(path, "rt", encoding="utf-8") as f:
        raw = json.load(f)
    return sorted((int(item["fundingTime"]), float(item["fundingRate"])) for item in raw)


def align_past_covariates(candles: list[dict], funding: list[tuple[int, float]]) -> tuple[list[float], list[float]]:
    """Build causal volume_ratio (vol / SMA20) and latest known funding_rate aligned to each candle."""
    vols = [c["volume"] for c in candles]
    vol_ratios: list[float] = []
    for i, v in enumerate(vols):
        win = vols[max(0, i - 19) : i + 1]
        avg = sum(win) / len(win) if win else 1.0
        vol_ratios.append(v / avg if avg > 0 else 1.0)

    fund_series: list[float] = []
    f_idx = 0
    last_rate = 0.0
    for c in candles:
        ct = c["close_time"]
        while f_idx < len(funding) and funding[f_idx][0] <= ct:
            last_rate = funding[f_idx][1]
            f_idx += 1
        fund_series.append(last_rate)
    return vol_ratios, fund_series


class _Chronos2Adapter:
    def __init__(self, device: str = "cpu"):
        import torch
        from chronos import Chronos2Pipeline

        t0 = time.monotonic()
        self.torch = torch
        self.device = device
        dtype = torch.bfloat16 if device.startswith("cuda") else torch.float32
        self.pipeline = Chronos2Pipeline.from_pretrained("amazon/chronos-2", device_map=device, torch_dtype=dtype)
        self.cold_start_ms = round((time.monotonic() - t0) * 1000.0, 2)

    def forecast_cum_log_return(
        self,
        log_closes: list[float],
        horizon: int,
        past_covariates: dict[str, list[float]] | None = None,
    ) -> dict[float, float]:
        import numpy as np

        inputs = [{"target": np.asarray(log_closes, dtype=np.float32)}]
        if past_covariates:
            inputs[0]["past_covariates"] = {
                k: np.asarray(v, dtype=np.float32) for k, v in past_covariates.items()
            }
        quantiles, _ = self.pipeline.predict_quantiles(
            inputs=inputs,
            prediction_length=horizon,
            quantile_levels=list(QUANTILE_GRID),
        )
        # quantiles[0] shape: (n_variates=1, horizon, n_quantiles)
        arr = quantiles[0]
        if hasattr(arr, "detach"):
            arr = arr.detach().cpu().numpy()
        last_step = arr[0, -1, :] if arr.ndim == 3 else arr[-1, :]
        last_log_close = log_closes[-1]
        return {a: float(last_step[idx]) - last_log_close for idx, a in enumerate(QUANTILE_GRID)}


class _TimestralAdapter:
    def __init__(self, device: str = "cpu"):
        import torch
        from timestral import TimestralForecaster

        t0 = time.monotonic()
        self.torch = torch
        self.device = device
        self.forecaster = TimestralForecaster.from_pretrained("mistralai/Timestral-209M", device=device)
        self.cold_start_ms = round((time.monotonic() - t0) * 1000.0, 2)

    def forecast_cum_log_return(
        self,
        log_closes: list[float],
        horizon: int,
        past_covariates: dict[str, list[float]] | None = None,
    ) -> dict[float, float]:
        import numpy as np

        ctx = np.asarray(log_closes, dtype=np.float32)[None, None, :]  # (1, 1, T)
        covs = None
        if past_covariates:
            stacked = np.stack([np.asarray(v, dtype=np.float32) for v in past_covariates.values()], axis=0)
            covs = stacked[None, :, :]  # (1, C_past, T)
        fc = self.forecaster.forecast(
            ctx,
            prediction_length=horizon,
            past_covariates=covs,
            clip_nonnegative=False,
        )
        last_q = fc.quantiles[0, 0, -1, :].detach().cpu().numpy()
        levels = np.asarray(fc.quantile_levels, dtype=np.float64)
        interp_vals = np.interp(list(QUANTILE_GRID), levels, last_q)
        last_log_close = log_closes[-1]
        return {a: float(interp_vals[idx]) - last_log_close for idx, a in enumerate(QUANTILE_GRID)}


def _build_adapter(model_name: str, device: str):
    if model_name in ("ewma_t", "ewma_empirical"):
        return None, 0.0
    if model_name == "chronos2":
        adapter = _Chronos2Adapter(device=device)
        return adapter, adapter.cold_start_ms
    if model_name == "timestral":
        adapter = _TimestralAdapter(device=device)
        return adapter, adapter.cold_start_ms
    raise ValueError(f"Unknown model: {model_name}")


def run_walk_forward(
    data_dir: Path,
    symbol: str,
    timeframe: str,
    horizon: int,
    model_name: str,
    *,
    mode: str = "univariate",
    context_len: int = 512,
    stride: int = 12,
    max_origins: int = 200,
    inject_nan_rate: float = 0.0,
    device: str = "cpu",
    adapter=None,
    cold_start_ms: float = 0.0,
) -> dict:
    candles = load_candles(data_dir, symbol, timeframe)
    funding = load_funding_map(data_dir, symbol)
    vol_ratios, fund_series = align_past_covariates(candles, funding)
    closes = [c["close"] for c in candles]
    log_closes = [math.log(c) for c in closes]

    # Walk-forward out-of-sample origins: strictly past context >= context_len, target at t + horizon
    first_origin = max(context_len, 220)
    last_origin = len(candles) - 1 - horizon
    origins = list(range(first_origin, last_origin + 1, stride))
    if max_origins and len(origins) > max_origins:
        origins = origins[-max_origins:]

    actuals: list[float] = []
    q_preds: list[dict[float, float]] = []
    latencies_ms: list[float] = []
    forecast_records: list[dict] = []

    for idx_pos, t in enumerate(origins):
        start = max(0, t + 1 - context_len)
        actual_cum_ret = log_closes[t + horizon] - log_closes[t]
        t0 = time.monotonic()
        if model_name == "ewma_t":
            q = forecast_ewma_student_t(closes[start : t + 1], horizon=horizon)
        elif model_name == "ewma_empirical":
            q = forecast_ewma_empirical(closes[: t + 1], horizon=horizon)
        else:
            covs = None
            if mode == "multivariate":
                vr = list(vol_ratios[start : t + 1])
                fr = list(fund_series[start : t + 1])
                if inject_nan_rate > 0:
                    step_nan = max(1, int(round(1.0 / inject_nan_rate)))
                    for k in range(0, len(fr) - 1, step_nan):
                        fr[k] = float("nan")
                covs = {"volume_ratio": vr, "funding_rate": fr}
            q = adapter.forecast_cum_log_return(log_closes[start : t + 1], horizon=horizon, past_covariates=covs)
        lat_ms = (time.monotonic() - t0) * 1000.0
        latencies_ms.append(lat_ms)
        actuals.append(actual_cum_ret)
        q_preds.append(q)
        forecast_records.append({
            "origin_index": t,
            "close_time": candles[t]["close_time"],
            "close": closes[t],
            "horizon": horizon,
            "actual_cum_log_return": round(actual_cum_ret, 7),
            "quantiles": {f"q{int(round(a * 100)):02d}": round(q[a], 7) for a in QUANTILE_GRID},
        })

    metrics = evaluate_forecasts(actuals, q_preds)
    sorted_lat = sorted(latencies_ms)
    p95_idx = min(len(sorted_lat) - 1, int(math.ceil(0.95 * len(sorted_lat))) - 1) if sorted_lat else 0
    return {
        "model": model_name,
        "mode": mode,
        "symbol": symbol,
        "timeframe": timeframe,
        "horizon": horizon,
        "context_len": context_len,
        "stride": stride,
        "inject_nan_rate": inject_nan_rate,
        "latency": {
            "cold_start_ms": cold_start_ms,
            "warm_p50_ms": round(statistics.median(latencies_ms), 3) if latencies_ms else 0.0,
            "warm_p95_ms": round(sorted_lat[p95_idx], 3) if sorted_lat else 0.0,
        },
        "metrics": metrics,
        "forecasts": forecast_records,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Phase 2 Walk-Forward TSFM/Baseline offline benchmark.")
    parser.add_argument("--data-dir", default="data/calibration-2026-12-01")
    parser.add_argument("--symbols", nargs="+", default=["BTCUSDT", "ETHUSDT"])
    parser.add_argument("--timeframes", nargs="+", default=["1h", "4h"])
    parser.add_argument("--horizons", nargs="+", type=int, default=[4, 12])
    parser.add_argument("--models", nargs="+", default=["ewma_t", "ewma_empirical"])
    parser.add_argument("--mode", choices=("univariate", "multivariate"), default="univariate")
    parser.add_argument("--context-len", type=int, default=512)
    parser.add_argument("--stride", type=int, default=12)
    parser.add_argument("--max-origins", type=int, default=200)
    parser.add_argument("--inject-nan-rate", type=float, default=0.0)
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--out", default="research/tsfm_bench/results_forecast.json")
    args = parser.parse_args()

    data_dir = Path(args.data_dir)
    results = []
    for model_name in args.models:
        adapter, cold_ms = _build_adapter(model_name, args.device)
        for symbol in args.symbols:
            for tf in args.timeframes:
                for h in args.horizons:
                    res = run_walk_forward(
                        data_dir,
                        symbol,
                        tf,
                        h,
                        model_name,
                        mode=args.mode,
                        context_len=args.context_len,
                        stride=args.stride,
                        max_origins=args.max_origins,
                        inject_nan_rate=args.inject_nan_rate,
                        device=args.device,
                        adapter=adapter,
                        cold_start_ms=cold_ms,
                    )
                    m = res["metrics"]
                    print(
                        f"[{model_name:14s} {args.mode[:4]}] {symbol} {tf} H={h:2d} (n={m['n']:3d}): "
                        f"CRPS={m['approx_crps']:.5f} | P10-P90 cov={m['p10_p90_coverage']*100:5.1f}% "
                        f"width={m['p10_p90_mean_width']:.5f} | p50={res['latency']['warm_p50_ms']:.2f}ms"
                    )
                    results.append(res)

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({"results": results}, indent=2) + "\n", encoding="utf-8")
    print(f"Saved detailed forecast benchmark to {out_path}")


if __name__ == "__main__":
    main()
