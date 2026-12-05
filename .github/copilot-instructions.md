# Copilot Code Review Instructions

This repository (`LocalCryptoAnalyst`) is a deterministic Binance USDⓈ-M Futures trading bot (`lca/`) with a 5-tab vanilla JS dashboard (`lca/web/`) and pytest suite (`tests/`).

When reviewing Pull Requests:
- Focus strictly on **correctness, trading/execution safety, concurrency/locking, regressions, and security**.
- Critical invariants to protect:
  - `lca/execution.py` & `lca/config.py`: fail-closed defaults (`execution_mode=paper`, `live_trading_armed=false`), `STOP_MARKET` protection + emergency `reduceOnly` rollback, exact `Decimal` tick/step quantization.
  - `lca/risk.py`: Gate 0 Emergency Kill Switch must always block new entries and reject bypasses.
  - `lca/trader.py`: all account/position state mutations must hold `self._exec_lock`; preserve backward compatibility and clean error handling.
  - `lca/store.py`: SQLite WAL migrations must stay idempotent and safe against legacy databases.
  - `lca/live.py`: verify SSL/TLS certificate validation stays enforced (`CERT_REQUIRED`) and stale-quote guards remain intact.
  - Zero Mock Data Policy in production paths (`lca/`): never introduce hardcoded/fake market data outside `tests/`.
  - `lca/web/*.js`: prevent DOM XSS (use `textContent` / safe DOM builders rather than unsanitized `innerHTML`).
- Only open inline review comments for concrete bugs, safety gaps, logic errors, or missing error handling. Avoid style-only or trivial nitpicks when the change is sound.
