
# Data Model Specification

- Version: 1.0
- Database: PostgreSQL
- Primary key: UUID
- Financial precision: NUMERIC
- Timestamp standard: TIMESTAMPTZ in UTC

---

## 1. Data Modeling Principles

### 1.1 Source of Truth

PostgreSQL là nguồn dữ liệu chuẩn cho:

- Market data đã lưu.
- Feature và regime snapshots.
- AI analysis.
- Risk checks.
- Paper orders.
- Paper fills.
- Positions.
- Balances và ledger.
- Audit records.
- Backtest results.

Redis không được dùng làm nguồn dữ liệu chuẩn.

### 1.2 Identifier

Sử dụng UUID cho primary key.

Các định danh nghiệp vụ bên ngoài như Binance symbol, exchange event ID và strategy key phải có unique constraint phù hợp.

### 1.3 Financial Precision

Dùng PostgreSQL `NUMERIC`, không dùng `REAL` hoặc `DOUBLE PRECISION` cho:

- Price.
- Quantity.
- Balance.
- Fee.
- Margin.
- PnL.
- Risk amount.
- Funding payment.

Application layer phải dùng Python `Decimal`.

Không áp đặt một precision chung cho mọi symbol. Exchange metadata quyết định tick size, step size và giới hạn giao dịch.

### 1.4 Time

Dùng `TIMESTAMPTZ` cho mọi thời điểm.

Quy ước:

- `event_time`: thời gian sự kiện tại nguồn.
- `open_time`: thời điểm mở candle.
- `close_time`: thời điểm đóng candle.
- `ingested_at`: thời điểm hệ thống nhận dữ liệu.
- `created_at`: thời điểm record được tạo.
- `updated_at`: thời điểm record được cập nhật.

Application phải xử lý timestamp dưới dạng timezone-aware UTC.

## 2. Core Enumerations

Các giá trị dưới đây được lưu dưới dạng text có CHECK constraint để dễ mở rộng qua Alembic migrations.

### Exchange

- `BINANCE`

### Market Type

- `SPOT`
- `USD_M_FUTURES`

### Candle Interval

- `5m`
- `15m`
- `1h`
- `4h`
- `1d`

### Market Regime

- `TRENDING_UP`
- `TRENDING_DOWN`
- `RANGE`
- `HIGH_VOLATILITY`
- `DISLOCATED`
- `UNKNOWN`

### AI Action

- `LONG`
- `SHORT`
- `WAIT`
- `NO_TRADE`

### Order Side

- `BUY`
- `SELL`

### Order Type

- `MARKET`
- `LIMIT`

### Order Status

- `PENDING`
- `OPEN`
- `PARTIALLY_FILLED`
- `FILLED`
- `CANCELED`
- `REJECTED`
- `EXPIRED`

### Position Side

- `LONG`
- `SHORT`

### Risk Status

- `ACCEPTED`
- `REJECTED`

## 3. Entity Groups

## 3.1 Market Data

### `exchange_symbols`

Stores exchange instrument metadata.

Important fields:

- `id`
- `exchange`
- `market_type`
- `symbol`
- `base_asset`
- `quote_asset`
- `status`
- `price_precision`
- `quantity_precision`
- `tick_size`
- `step_size`
- `min_quantity`
- `max_quantity`
- `min_notional`
- `metadata`
- `updated_at`

Unique key:

`exchange + market_type + symbol`

This table must distinguish Spot BTCUSDT from USDⓈ-M Futures BTCUSDT.

### `candles`

Stores normalized OHLCV data.

Important fields:

- `id`
- `exchange`
- `market_type`
- `symbol`
- `interval`
- `open_time`
- `close_time`
- `open`
- `high`
- `low`
- `close`
- `volume`
- `quote_volume`
- `trade_count`
- `is_closed`
- `source`
- `ingested_at`

Unique key:

`exchange + market_type + symbol + interval + open_time`

Validation:

- Prices must be positive.
- Volume cannot be negative.
- High must be greater than or equal to open, close and low.
- Low must be less than or equal to open and close.

### `data_stream_health`

Tracks public data stream health.

Important fields:

- `id`
- `exchange`
- `market_type`
- `stream_name`
- `symbol`
- `status`
- `last_event_at`
- `last_received_at`
- `last_error`
- `reconnect_count`
- `updated_at`

### `funding_rates`

Stores Futures funding observations.

Important fields:

- `exchange`
- `symbol`
- `funding_rate`
- `funding_time`
- `mark_price`
- `ingested_at`

### `open_interest_snapshots`

Stores open-interest observations.

Important fields:

- `exchange`
- `symbol`
- `open_interest`
- `open_interest_value`
- `observed_at`
- `ingested_at`

## 3.2 Analysis

### `feature_snapshots`

Stores calculated technical features.

Important fields:

- `id`
- `exchange`
- `market_type`
- `symbol`
- `timeframe`
- `candle_open_time`
- `feature_version`
- `features`
- `quality_status`
- `created_at`

`features` is JSONB for flexible feature payloads.

The feature version is mandatory for reproducibility.

### `market_regime_snapshots`

Stores market regime classification.

Important fields:

- `id`
- `exchange`
- `market_type`
- `symbol`
- `timeframe`
- `regime`
- `score`
- `evidence`
- `detector_version`
- `observed_at`
- `created_at`

Regime score is a model-specific score, not a calibrated probability unless separately validated.

### `news_items`

Stores normalized news evidence.

Important fields:

- `id`
- `provider`
- `external_id`
- `title`
- `summary`
- `url`
- `published_at`
- `ingested_at`
- `symbols`
- `sentiment`
- `metadata`

Avoid storing large article bodies unless licensing and storage policy allow it.

### `sentiment_snapshots`

Stores aggregated sentiment evidence.

Important fields:

- `id`
- `provider`
- `symbol`
- `score`
- `sample_size`
- `quality_status`
- `observed_at`
- `metadata`

### `onchain_snapshots`

Stores provider-based on-chain metrics.

Important fields:

- `id`
- `provider`
- `asset`
- `metric`
- `value`
- `unit`
- `quality_status`
- `observed_at`
- `metadata`

Missing data must be represented as unavailable, not as zero.

### `analysis_runs`

Tracks an analysis pipeline execution.

Important fields:

- `id`
- `correlation_id`
- `exchange`
- `market_type`
- `symbol`
- `timeframe`
- `status`
- `started_at`
- `completed_at`
- `error`

### `analysis_evidence`

Stores evidence references used in an analysis.

Important fields:

- `id`
- `analysis_run_id`
- `evidence_type`
- `source`
- `reference_id`
- `observed_at`
- `quality_status`
- `summary`
- `metadata`

This table supports traceability between an analysis and its inputs.

## 3.3 Strategy

### `strategies`

Stores strategy identity.

Important fields:

- `id`
- `strategy_key`
- `name`
- `description`
- `family`
- `enabled`
- `created_at`
- `updated_at`

### `strategy_versions`

Stores immutable strategy versions.

Important fields:

- `id`
- `strategy_id`
- `version`
- `configuration`
- `supported_market_types`
- `supported_regimes`
- `required_features`
- `created_at`

Unique key:

`strategy_id + version`

A strategy version used by a trade intent must remain available for audit.

## 3.4 AI Analysis

### `ai_runs`

Tracks provider calls.

Important fields:

- `id`
- `analysis_run_id`
- `provider`
- `model`
- `prompt_version`
- `schema_version`
- `status`
- `request_metadata`
- `response_metadata`
- `input_tokens`
- `output_tokens`
- `latency_ms`
- `error`
- `created_at`

Do not store API keys or secrets.

### `ai_decisions`

Stores validated AI output.

Important fields:

- `id`
- `ai_run_id`
- `action`
- `symbol`
- `market_type`
- `direction`
- `entry_zone`
- `stop_loss`
- `take_profit`
- `confidence_score`
- `supporting_evidence`
- `conflicting_evidence`
- `invalidation_conditions`
- `risk_notes`
- `decision_payload`
- `created_at`

Confidence score is an assessment score from 0 to 100, not a calibrated probability.

Only schema-valid output can be stored as a validated decision.

## 3.5 Risk

### `risk_profiles`

Stores versioned risk configurations.

Important fields:

- `id`
- `profile_key`
- `version`
- `configuration`
- `enabled`
- `created_at`

### `risk_checks`

Stores every risk evaluation.

Important fields:

- `id`
- `trade_intent_id`
- `risk_profile_id`
- `status`
- `rejection_codes`
- `calculated_risk`
- `calculated_quantity`
- `check_details`
- `created_at`

A rejected check must be retained.

### `risk_events`

Stores risk-related events.

Examples:

- Daily loss threshold reached.
- Aggregate risk threshold reached.
- Trading paused.
- Data quality block.
- Position limit reached.

Important fields:

- `id`
- `event_type`
- `severity`
- `details`
- `occurred_at`

## 3.6 Paper Trading

### `paper_accounts`

Stores independent simulated accounts.

Important fields:

- `id`
- `account_key`
- `market_type`
- `quote_asset`
- `initial_balance`
- `status`
- `created_at`

Use separate accounts for Spot and USDⓈ-M Futures.

### `trade_intents`

Stores proposed trades before execution.

Important fields:

- `id`
- `correlation_id`
- `ai_decision_id`
- `strategy_version_id`
- `exchange`
- `market_type`
- `symbol`
- `direction`
- `entry_reference`
- `stop_loss`
- `take_profit`
- `requested_quantity`
- `status`
- `created_at`

A trade intent is not an order.

Only an accepted risk check can authorize paper order creation.

### `paper_orders`

Stores simulated orders.

Important fields:

- `id`
- `paper_account_id`
- `trade_intent_id`
- `client_order_id`
- `symbol`
- `side`
- `order_type`
- `position_side`
- `quantity`
- `limit_price`
- `average_fill_price`
- `filled_quantity`
- `status`
- `created_at`
- `updated_at`

### `paper_fills`

Stores simulated executions.

Important fields:

- `id`
- `paper_order_id`
- `fill_price`
- `fill_quantity`
- `fee_amount`
- `fee_asset`
- `slippage`
- `fill_model_version`
- `filled_at`

Fills are immutable after creation. Corrections must use explicit compensating records.

### `paper_positions`

Stores current simulated positions.

Important fields:

- `id`
- `paper_account_id`
- `symbol`
- `position_side`
- `quantity`
- `average_entry_price`
- `mark_price`
- `unrealized_pnl`
- `realized_pnl`
- `initial_margin`
- `status`
- `opened_at`
- `closed_at`
- `updated_at`

For Spot, position side is `LONG`.

For Futures, position side may be `LONG` or `SHORT`.

The initial version should not silently support unsupported hedge-mode behavior.

### `paper_ledger_entries`

Append-only accounting ledger.

Important fields:

- `id`
- `paper_account_id`
- `entry_type`
- `asset`
- `amount`
- `reference_type`
- `reference_id`
- `idempotency_key`
- `metadata`
- `created_at`

Every financial state mutation must be traceable to ledger entries.

Ledger entries must not be updated or deleted during normal application operation.

### `paper_account_snapshots`

Stores periodic account snapshots.

Important fields:

- `id`
- `paper_account_id`
- `balances`
- `equity`
- `used_margin`
- `unrealized_pnl`
- `realized_pnl`
- `observed_at`

### `trade_journal`

Stores completed trade summaries.

Important fields:

- `id`
- `paper_account_id`
- `position_id`
- `trade_intent_id`
- `strategy_version_id`
- `symbol`
- `market_type`
- `direction`
- `entry_time`
- `exit_time`
- `gross_pnl`
- `fees`
- `funding`
- `net_pnl`
- `initial_risk`
- `realized_r_multiple`
- `notes`
- `created_at`

## 3.7 Backtesting and Performance

### `backtest_runs`

Stores backtest configuration and execution status.

Important fields:

- `id`
- `name`
- `configuration`
- `status`
- `started_at`
- `completed_at`
- `created_at`

### `backtest_results`

Stores metrics and output references.

Important fields:

- `id`
- `backtest_run_id`
- `strategy_version_id`
- `metrics`
- `equity_curve`
- `trade_summary`
- `created_at`

### `daily_performance`

Stores daily aggregated performance.

Important fields:

- `id`
- `paper_account_id`
- `trading_date`
- `starting_equity`
- `ending_equity`
- `realized_pnl`
- `unrealized_pnl`
- `fees`
- `funding`
- `trade_count`
- `created_at`

## 3.8 Audit and Operations

### `audit_logs`

Stores security- and business-relevant actions.

Examples:

- Pause trading.
- Resume trading.
- Change risk profile.
- Reset paper account.
- Close paper position.
- Change symbol allowlist.

Important fields:

- `id`
- `actor`
- `action`
- `entity_type`
- `entity_id`
- `before_state`
- `after_state`
- `correlation_id`
- `created_at`

### `system_events`

Stores durable application events and outbox messages.

Important fields:

- `id`
- `event_type`
- `event_version`
- `aggregate_type`
- `aggregate_id`
- `correlation_id`
- `payload`
- `occurred_at`
- `published_at`
- `created_at`

### `processed_events`

Tracks consumer idempotency.

Important fields:

- `consumer_name`
- `event_id`
- `processed_at`

Unique key:

`consumer_name + event_id`

### `service_health`

Stores worker and dependency health observations.

Important fields:

- `id`
- `service_name`
- `status`
- `last_heartbeat_at`
- `details`
- `updated_at`

## 4. Important Relationships

```text
exchange_symbols
    |
    +---- candles
    |
    +---- feature_snapshots
    |
    +---- market_regime_snapshots

analysis_runs
    |
    +---- analysis_evidence
    |
    +---- ai_runs
              |
              +---- ai_decisions
                         |
                         v
                    trade_intents
                         |
             +-----------+-----------+
             |                       |
             v                       v
         risk_checks             paper_orders
                                     |
                                     v
                                 paper_fills
                                     |
                                     v
                               paper_positions
                                     |
                                     v
                              trade_journal

strategies
    |
    +---- strategy_versions
                |
                +---- trade_intents
                +---- backtest_results

paper_accounts
    |
    +---- paper_orders
    +---- paper_positions
    +---- paper_ledger_entries
    +---- paper_account_snapshots
    +---- trade_journal
```

## 5. Accounting Invariants

These rules are mandatory.

### 5.1 Ledger

- Ledger entries are append-only.
- Each mutation has an idempotency key.
- Duplicate idempotency keys must not apply twice.
- Account state must be reconcilable from the ledger and documented opening state.
- A failed ledger write must prevent the corresponding financial mutation from being committed.

### 5.2 Orders and Fills

- An order may have zero or more fills.
- Sum of fill quantities cannot exceed order quantity.
- Filled quantity must equal the sum of accepted fills.
- Fill records are immutable.
- Order state changes must be transactional.

### 5.3 Positions

- Position quantity cannot be negative.
- Closed positions must have zero remaining quantity.
- Average entry price must be calculated from fill history using a documented method.
- Realized PnL must be reproducible from fills and accounting rules.
- Unrealized PnL must identify the mark-price source and timestamp.

### 5.4 Market Separation

- Spot and Futures use separate paper accounts.
- A Spot balance cannot fund a Futures position.
- Futures margin cannot be represented as Spot inventory.
- Market type is required on market data, trade intents and orders.

## 6. Indexing Strategy

Initial indexes:

- Candles: `(exchange, market_type, symbol, interval, open_time DESC)`.
- Features: `(exchange, market_type, symbol, timeframe, candle_open_time DESC)`.
- Regimes: `(exchange, market_type, symbol, timeframe, observed_at DESC)`.
- AI decisions: `(created_at DESC, symbol)`.
- Orders: `(paper_account_id, status, created_at DESC)`.
- Fills: `(paper_order_id, filled_at)`.
- Positions: `(paper_account_id, status, symbol)`.
- Ledger: `(paper_account_id, created_at)`.
- Audit: `(created_at DESC, action)`.
- Events: `(published_at, created_at)` for pending outbox scans.

Add indexes based on measured query patterns.

## 7. Retention and Archival

Initial policy:

- Keep paper ledger and audit records.
- Keep trade decisions and risk checks for reproducibility.
- Keep candles required for backtesting.
- Keep feature snapshots according to storage budget.
- Keep raw provider payloads only when permitted and useful.
- Avoid unbounded storage of duplicate news content.

Do not delete accounting or audit records as a routine cleanup operation.

## 8. Migration Policy

The SQL file in `sql/001_initial_schema.sql` is a reference baseline.

Application schema changes must be managed through Alembic.

Never edit an already-applied migration to change an existing environment.

Use new forward migrations and explicit data migration procedures.
