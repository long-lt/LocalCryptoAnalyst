
# API Design Specification

- Version: 1.0
- API style: REST + WebSocket
- Framework: FastAPI
- API prefix: `/api/v1`
- Deployment: Localhost only
- Execution mode: Paper trading only

---

## 1. API Principles

1. API chỉ là lớp giao tiếp, không chứa business logic giao dịch.
2. Mọi thao tác thay đổi trạng thái phải đi qua application services.
3. Không cung cấp endpoint đặt lệnh thật.
4. Không cung cấp generic Binance proxy.
5. Không cho phép client bypass Risk Engine.
6. Mọi operator action phải có audit record.
7. Financial values được truyền dưới dạng decimal strings.
8. Timestamps sử dụng ISO 8601 UTC.
9. API phải có pagination cho danh sách lớn.
10. Các endpoint có side effect phải hỗ trợ idempotency khi phù hợp.

## 2. Base Configuration

Development base URL:

`http://127.0.0.1:8000`

API prefix:

`/api/v1`

Documentation:

- `/docs`
- `/redoc`

Các trang API documentation chỉ nên bật trong môi trường local development hoặc được bảo vệ trong môi trường khác.

Bind mặc định:

`127.0.0.1`

Không bind `0.0.0.0` trong cấu hình mặc định.

## 3. Common Response Format

### 3.1 Success

```json
{
  "data": {},
  "meta": {
    "request_id": "uuid",
    "timestamp": "2026-11-28T02:00:00Z"
  }
}
```

### 3.2 Error

```json
{
  "error": {
    "code": "DATA_STALE",
    "message": "Required market data is stale.",
    "details": {}
  },
  "meta": {
    "request_id": "uuid",
    "timestamp": "2026-11-28T02:00:00Z"
  }
}
```

### 3.3 Pagination

Request:

`?limit=50&cursor=<opaque-cursor>`

Response:

```json
{
  "data": [],
  "meta": {
    "next_cursor": null,
    "has_more": false
  }
}
```

Use opaque cursors for large time-series and event lists.

## 4. Common Data Types

### Market Type

- `SPOT`
- `USD_M_FUTURES`

### Timeframe

- `5m`
- `15m`
- `1h`
- `4h`
- `1d`

### Direction

- `LONG`
- `SHORT`

### AI Action

- `LONG`
- `SHORT`
- `WAIT`
- `NO_TRADE`

### Decimal

Financial numbers are returned as strings.

Example:

```json
{
  "price": "67250.12000000",
  "quantity": "0.00100000",
  "pnl": "-2.45000000"
}
```

Do not serialize financial values as binary floating-point JSON numbers.

## 5. Health and System

### GET `/health`

Liveness check.

Response:

```json
{
  "data": {
    "status": "ok"
  }
}
```

This endpoint should not depend on every external integration being healthy.

### GET `/ready`

Readiness check.

Checks required dependencies for serving the relevant application functions.

Response:

```json
{
  "data": {
    "status": "ready",
    "checks": {
      "database": "healthy",
      "redis": "healthy"
    }
  }
}
```

### GET `/api/v1/system/status`

Returns operational status.

Fields:

- API status.
- Database status.
- Redis status.
- Worker status.
- Exchange connectivity.
- AI provider status.
- Paper trading status.
- Trading pause state.
- Last successful data ingestion.

### GET `/api/v1/config/public`

Returns non-secret configuration:

- Enabled market types.
- Allowed symbols.
- Supported timeframes.
- Current paper trading configuration.
- Active risk profile version.
- Enabled strategies.

Never return environment secrets, API keys or internal credentials.

## 6. Market Data API

### GET `/api/v1/market/symbols`

Query:

- `market_type`
- `status`
- `limit`
- `cursor`

Returns supported exchange instruments.

### GET `/api/v1/market/candles`

Required query parameters:

- `symbol`
- `market_type`
- `interval`

Optional:

- `start_time`
- `end_time`
- `limit`
- `cursor`

Example:

`GET /api/v1/market/candles?symbol=BTCUSDT&market_type=SPOT&interval=1h&limit=100`

Response item:

```json
{
  "symbol": "BTCUSDT",
  "market_type": "SPOT",
  "interval": "1h",
  "open_time": "2026-11-28T01:00:00Z",
  "close_time": "2026-11-28T01:59:59Z",
  "open": "67000.00",
  "high": "67500.00",
  "low": "66800.00",
  "close": "67250.00",
  "volume": "123.456",
  "is_closed": true
}
```

### GET `/api/v1/market/data-health`

Returns:

- Last event timestamp.
- Last received timestamp.
- Data lag.
- Connection status.
- Reconnect count.
- Backfill status.
- Data quality status.

## 7. Analysis API

### GET `/api/v1/analysis/regimes`

Query:

- `symbol`
- `market_type`
- `timeframe`

Returns latest regime snapshots.

### GET `/api/v1/analysis/snapshots`

Query:

- `symbol`
- `market_type`
- `timeframe`
- `from`
- `to`

Returns feature and analysis snapshots.

### GET `/api/v1/analysis/runs/{run_id}`

Returns:

- Run status.
- Input references.
- Evidence.
- Feature versions.
- Regime result.
- AI run reference.
- Errors.

## 8. Strategy API

### GET `/api/v1/strategies`

Returns registered strategies and current enabled status.

### GET `/api/v1/strategies/{strategy_id}`

Returns strategy metadata and versions.

### GET `/api/v1/strategies/candidates`

Query:

- `symbol`
- `market_type`
- `timeframe`

Returns eligible strategy candidates.

Each candidate must include:

- Strategy ID.
- Strategy version.
- Eligibility.
- Supported regime.
- Required features.
- Eligibility explanation.
- Exclusion reasons where applicable.

Do not return a candidate as eligible if required data is missing or stale.

## 9. AI Decision API

### GET `/api/v1/decisions`

Query:

- `symbol`
- `market_type`
- `action`
- `from`
- `to`
- `limit`
- `cursor`

Returns historical AI decisions.

### GET `/api/v1/decisions/{decision_id}`

Returns:

- AI action.
- Symbol.
- Market type.
- Direction.
- Entry zone.
- Stop-loss.
- Take-profit levels.
- Confidence score.
- Supporting evidence.
- Conflicting evidence.
- Invalidation conditions.
- Prompt version.
- Model metadata.
- Source analysis run.

This endpoint returns an assessment, not an execution instruction.

## 10. Risk API

### GET `/api/v1/risk/status`

Returns:

- Active risk profile.
- Daily loss usage.
- Aggregate open risk.
- Current open position count.
- Trading pause status.
- Active risk blocks.

### GET `/api/v1/risk/events`

Returns risk events with pagination.

### GET `/api/v1/risk/checks`

Query:

- `status`
- `symbol`
- `from`
- `to`
- `limit`
- `cursor`

Returns historical risk evaluations.

Do not expose an endpoint that lets a client mark a rejected risk check as accepted.

## 11. Paper Trading API

All paper endpoints must explicitly contain `/paper`.

### GET `/api/v1/paper/accounts`

Returns paper accounts.

### GET `/api/v1/paper/accounts/{account_id}`

Returns account details and balances.

### GET `/api/v1/paper/orders`

Query:

- `account_id`
- `symbol`
- `status`
- `from`
- `to`
- `limit`
- `cursor`

### GET `/api/v1/paper/orders/{order_id}`

Returns order state and associated fills.

### GET `/api/v1/paper/positions`

Query:

- `account_id`
- `symbol`
- `status`

### GET `/api/v1/paper/positions/{position_id}`

Returns position details and lifecycle.

### GET `/api/v1/paper/ledger`

Query:

- `account_id`
- `asset`
- `from`
- `to`
- `limit`
- `cursor`

Returns append-only ledger entries.

### GET `/api/v1/paper/journal`

Returns completed trade journal records.

### POST `/api/v1/paper/controls/pause`

Pauses creation of new paper trades.

Existing positions remain open unless explicitly closed.

Request:

```json
{
  "reason": "Manual operator pause"
}
```

### POST `/api/v1/paper/controls/resume`

Resumes new paper trade processing only after system health and risk conditions are validated.

Request:

```json
{
  "reason": "Operator approved resume"
}
```

### POST `/api/v1/paper/positions/{position_id}/close`

Closes a paper position through the paper execution workflow.

This operation must:

- Validate position state.
- Generate a simulated closing order.
- Apply the configured fill model.
- Apply fees.
- Update ledger and position atomically.
- Write an audit record.

### POST `/api/v1/paper/orders/{order_id}/cancel`

Cancels an open simulated order.

### POST `/api/v1/paper/accounts/{account_id}/reset`

Dangerous operator action.

Requirements:

- Explicit confirmation.
- No open positions or orders, unless a separately approved reset procedure handles them.
- Preserve audit history.
- Create a new account generation or reset record.
- Never silently delete ledger or audit history.

## 12. Backtesting API

### POST `/api/v1/backtests`

Creates a backtest job.

Request:

```json
{
  "name": "BTC trend strategy test",
  "market_type": "SPOT",
  "symbols": ["BTCUSDT"],
  "timeframes": ["1h"],
  "strategy_version_ids": ["uuid"],
  "start_time": "2025-01-01T00:00:00Z",
  "end_time": "2025-06-30T23:59:59Z",
  "initial_equity": "10000",
  "fee_model": "default",
  "slippage_model": "conservative"
}
```

Validation:

- Symbol must be allowlisted.
- Date range must be valid.
- Strategy version must exist.
- Required historical data must be available.
- Backtest must not mutate paper account state.

### GET `/api/v1/backtests`

Lists backtest runs.

### GET `/api/v1/backtests/{run_id}`

Returns status and configuration.

### GET `/api/v1/backtests/{run_id}/results`

Returns:

- Equity curve.
- Metrics.
- Trade summary.
- Strategy performance.
- Regime performance.
- Warnings and data gaps.

## 13. Performance API

### GET `/api/v1/performance/summary`

Returns account-level performance.

### GET `/api/v1/performance/equity-curve`

Query:

- `account_id`
- `from`
- `to`
- `interval`

### GET `/api/v1/performance/by-strategy`

Returns performance grouped by strategy version.

### GET `/api/v1/performance/by-regime`

Returns performance grouped by market regime.

### GET `/api/v1/performance/by-symbol`

Returns performance grouped by symbol.

## 14. WebSocket

Endpoint:

`/api/v1/stream`

Initial event channels:

- `market.candle.closed`
- `market.data.health`
- `analysis.regime.updated`
- `analysis.completed`
- `ai.decision.created`
- `risk.event`
- `paper.order.updated`
- `paper.fill.created`
- `paper.position.updated`
- `system.health.updated`

Example message:

```json
{
  "event_id": "uuid",
  "event_type": "paper.position.updated",
  "event_version": 1,
  "occurred_at": "2026-11-28T02:00:00Z",
  "correlation_id": "uuid",
  "payload": {
    "position_id": "uuid",
    "symbol": "BTCUSDT",
    "market_type": "SPOT",
    "status": "OPEN"
  }
}
```

WebSocket is a notification channel.

Clients must use REST APIs to retrieve authoritative current state after reconnecting.

## 15. Error Codes

Initial codes:

- `VALIDATION_ERROR`
- `NOT_FOUND`
- `CONFLICT`
- `DATA_STALE`
- `DATA_INVALID`
- `SYMBOL_NOT_ALLOWED`
- `STRATEGY_NOT_ELIGIBLE`
- `AI_OUTPUT_INVALID`
- `AI_PROVIDER_UNAVAILABLE`
- `RISK_REJECTED`
- `TRADING_PAUSED`
- `ACCOUNT_INACTIVE`
- `POSITION_NOT_OPEN`
- `ORDER_NOT_OPEN`
- `INSUFFICIENT_PAPER_BALANCE`
- `DEPENDENCY_UNAVAILABLE`
- `INTERNAL_ERROR`

## 16. Idempotency

Use `Idempotency-Key` for side-effecting operator endpoints where duplicate submission could cause an unintended result.

The server must:

- Store the key.
- Associate it with the operation and request fingerprint.
- Return the original result for a valid duplicate.
- Reject reuse of the same key with a different request body.

Database constraints remain the final protection against duplicate financial mutations.

## 17. Explicitly Forbidden API Capabilities

Do not implement:

- `POST /binance/orders`
- `POST /live/orders`
- `POST /trading/execute`
- Generic exchange proxy endpoints.
- Endpoints that directly modify paper balances.
- Endpoints that override risk decisions.
- Endpoints that modify immutable fills or ledger entries.
- Endpoints that expose secrets.

The API surface must make paper-only behavior explicit.
