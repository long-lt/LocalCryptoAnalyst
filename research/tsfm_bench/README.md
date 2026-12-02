# Phase 2: TSFM Offline Benchmark & Historical Decision Replay

Thư mục nghiên cứu độc lập cho Giai đoạn 2 của `LocalCryptoAnalyst` (tách hoàn toàn khỏi `pyproject.toml` và `.venv` chính).

## 1. Sinh Dataset Manifest (SHA-256)
```bash
.venv/bin/python research/tsfm_bench/manifest.py
```

## 2. Chạy Walk-Forward Forecasting Baselines (không cần PyTorch)
```bash
PYTHONPATH=. .venv/bin/python -m research.tsfm_bench.tsfm_runner \
  --symbols BTCUSDT ETHUSDT \
  --timeframes 1h 4h \
  --horizons 4 12 \
  --models ewma_t ewma_empirical \
  --stride 4 --max-origins 200
```

## 3. Chạy Historical Decision Replay (chuẩn quy tắc `lca.decision` + `lca.regime`)
```bash
PYTHONPATH=. .venv/bin/python -m research.tsfm_bench.decision_replay \
  --symbols BTCUSDT ETHUSDT \
  --timeframe 4h --horizon 4 \
  --filter-model ewma_t
```

## 4. Chạy Chronos-2 & Timestral-209M trong `.venv` nghiên cứu riêng (trên GPU RTX 3060/4060 hoặc CPU)
```bash
python3.12 -m venv research/tsfm_bench/.venv-tsfm
research/tsfm_bench/.venv-tsfm/bin/pip install -r research/tsfm_bench/requirements.txt

# Univariate (Mode A)
PYTHONPATH=. research/tsfm_bench/.venv-tsfm/bin/python -m research.tsfm_bench.tsfm_runner \
  --models ewma_t ewma_empirical chronos2 timestral \
  --mode univariate --device cuda --out research/tsfm_bench/results_tsfm_uni.json

# Multivariate + Past Covariates (Mode B)
PYTHONPATH=. research/tsfm_bench/.venv-tsfm/bin/python -m research.tsfm_bench.tsfm_runner \
  --models chronos2 timestral \
  --mode multivariate --device cuda --out research/tsfm_bench/results_tsfm_multi.json
```
