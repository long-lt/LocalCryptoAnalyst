
# System Architecture

- Version: 1.0
- Status: Initial architecture specification
- Architecture style: Modular Monolith
- Deployment: Local macOS
- Execution mode: Paper trading only

---

## 1. Architecture Goals

Kiến trúc phải đáp ứng:

1. Dễ phát triển và kiểm thử trên một máy local.
2. Tách biệt business logic khỏi exchange, database và AI providers.
3. Không để AI có quyền thực thi giao dịch.
4. Đảm bảo Risk Engine hoạt động độc lập và có quyền veto.
5. Hỗ trợ Spot và USDⓈ-M Futures nhưng không trộn accounting.
6. Có thể tái tạo và audit quyết định giao dịch.
7. Có thể mở rộng module mà không phải chuyển sang microservices sớm.

## 2. High-Level Architecture

```text
                 Binance Public APIs
                  REST + WebSocket
                         |
                         v
              +---------------------+
              | Binance Data Adapter|
              +---------------------+
                         |
                         v
              +---------------------+
              | Market Data Module  |
              | Normalize/Validate  |
              | Persist/Backfill    |
              +---------------------+
                         |
              +----------+----------+
              |                     |
              v                     v
       PostgreSQL              Redis
       Source of Truth         Cache/Queue
              |
              v
      +--------------------+
      | Analysis Module    |
      | Technical Features |
      | Market Structure   |
      | Regime Detection   |
      +--------------------+
              |
              v
      +--------------------+
      | Strategy Module    |
      | Registry           |
      | Eligibility        |
      | Candidate Ranking  |
      +--------------------+
              |
              v
      +--------------------+
      | AI Analyst Module  |
      | Context Builder    |
      | LLM Provider       |
      | Schema Validation  |
      +--------------------+
              |
              v
      +--------------------+
      | Risk Engine        |
      | Deterministic      |
      | Independent Veto   |
      +--------------------+
              |
              v
      +--------------------+
      | Paper Execution    |
      | Orders/Fills       |
      | Positions/Ledger   |
      +--------------------+
              |
              v
      +--------------------+
      | Performance Module |
      | Journal/Analytics  |
      +--------------------+

              API / Dashboard
                    |
                    v
             Operator Controls
```

Redis is optional infrastructure for transient workloads. It is never the authoritative store for financial state.

## 3. Application Layers

### 3.1 Domain Layer

Contains core business concepts and rules:

- MarketSymbol
- Candle
- MarketRegime
- FeatureSnapshot
- Strategy
- StrategyCandidate
- TradeIntent
- RiskDecision
- PaperOrder
- PaperFill
- PaperPosition
- LedgerEntry
- PortfolioSnapshot

Domain layer must not depend on:

- FastAPI.
- SQLAlchemy.
- Binance SDK.
- Redis client.
- Specific LLM provider.
- HTTP clients.

Use Python dataclasses or validated domain objects where appropriate.

Use Decimal for financial values.

### 3.2 Application Layer

Coordinates use cases:

- IngestMarketData
- BackfillCandles
- BuildFeatureSnapshot
- DetectMarketRegime
- SelectStrategyCandidates
- RunAIAnalysis
- ValidateTradeIntent
- SubmitPaperOrder
- ProcessPaperFill
- ReconcilePaperAccount
- RunBacktest
- GeneratePerformanceReport

Application services coordinate ports and domain services. They must not contain provider-specific HTTP logic.

### 3.3 Ports Layer

Defines interfaces for external dependencies.

Examples:

```python
class MarketDataProvider:
    async def get_candles(self, request):
        ...

class AIAnalysisProvider:
    async def analyze(self, context):
        ...

class PaperExecutionPort:
    async def submit_order(self, order_request):
        ...

class CandleRepository:
    async def save_many(self, candles):
        ...

class EventPublisher:
    async def publish(self, event):
        ...
```

These are conceptual interfaces. Concrete implementation must use typed request and response models.

### 3.4 Adapters Layer

Initial adapters:

- Binance Spot public REST adapter.
- Binance Spot public WebSocket adapter.
- Binance USDⓈ-M public REST adapter.
- Binance USDⓈ-M public WebSocket adapter.
- PostgreSQL adapter.
- Redis adapter.
- AI provider adapters.
- Paper execution adapter.
- Clock adapter for deterministic tests.

Exchange adapters must only use public market-data capabilities.

### 3.5 API Layer

FastAPI exposes:

- Health and readiness.
- Market data.
- Analysis.
- Strategy candidates.
- AI decisions.
- Risk status.
- Paper account.
- Paper orders and positions.
- Performance.
- Backtesting.
- Operator controls.

API routes must call application use cases, not directly manipulate accounting tables.

## 4. Module Responsibilities

### 4.1 Core

Responsibilities:

- Configuration.
- Dependency injection.
- Logging.
- Clock.
- IDs.
- Error types.
- Decimal helpers.
- UTC helpers.
- Shared validation.

Do not put trading business rules in `core`.

### 4.2 Market Data

Responsibilities:

- Exchange connection management.
- Historical candle backfill.
- Public stream ingestion.
- Normalization.
- Deduplication.
- Data quality validation.
- Staleness detection.
- Market data health.

Canonical market identity:

`exchange + market_type + symbol`

Market types:

- `SPOT`
- `USD_M_FUTURES`

A Spot candle and Futures candle for the same symbol are different records.

### 4.3 Analysis

Responsibilities:

- Technical indicator calculation.
- Feature snapshots.
- Multi-timeframe analysis.
- Market structure.
- Volatility analysis.
- Regime detection.
- Fundamental evidence aggregation.

Feature computation must be reproducible from persisted source data and a versioned feature definition.

### 4.4 Fundamental Data

Provider interfaces may support:

- News.
- Sentiment.
- On-chain data.
- Macro events.
- Funding rates.
- Open interest.

Providers are optional and independently monitored.

Each evidence item must preserve source and event time.

A provider outage must not be represented as neutral evidence.

### 4.5 Strategy Engine

Responsibilities:

- Strategy registry.
- Strategy version management.
- Regime compatibility.
- Eligibility rules.
- Candidate generation.
- Candidate ranking.
- Entry and exit conditions.

Initial strategy families:

- Trend following.
- Pullback.
- Breakout.
- Mean reversion.

Strategy eligibility is deterministic.

### 4.6 AI Analyst

Responsibilities:

- Build bounded analysis context.
- Select the required prompt version.
- Call configured AI provider.
- Parse structured output.
- Validate JSON schema.
- Persist AI run and decision.
- Record model and token metadata where available.

The AI module has no dependency on the execution module.

Do not expose execution tools to the AI provider.

### 4.7 Risk Engine

Responsibilities:

- Validate trade intent.
- Validate data freshness.
- Validate symbol and market allowlists.
- Calculate position size.
- Validate stop-loss.
- Validate risk/reward.
- Validate aggregate risk.
- Validate daily loss.
- Validate open-position limits.
- Reject unsafe or incomplete intents.

Risk Engine must be deterministic for the same input state and configuration version.

### 4.8 Paper Trading

Responsibilities:

- Paper account state.
- Order lifecycle.
- Fill simulation.
- Fee calculation.
- Position lifecycle.
- Realized and unrealized PnL.
- Spot inventory accounting.
- Futures margin and position accounting.
- Ledger.
- Reconciliation.

Spot and Futures must use separate account identities and accounting rules.

### 4.9 Backtesting

Responsibilities:

- Historical replay.
- Strategy execution simulation.
- Fee and slippage modeling.
- Portfolio simulation.
- Metrics calculation.
- Backtest result persistence.

Backtest logic must reuse domain rules where practical, but it must not mutate the live paper account.

### 4.10 Performance

Responsibilities:

- Equity curve.
- Drawdown.
- Win rate.
- Profit factor.
- R multiple.
- Strategy performance.
- Regime performance.
- Symbol performance.
- Trade journal.

### 4.11 Observability

Responsibilities:

- Structured logs.
- Metrics.
- Health checks.
- Worker heartbeats.
- Data freshness monitoring.
- Error tracking.
- Audit events.

Audit records and operational logs are different concepts and must not be conflated.

## 5. Internal Event-Driven Workflow

Use application events to decouple modules.

Initial event types:

- `CandleClosed`
- `MarketDataUpdated`
- `MarketDataStale`
- `FeatureSnapshotCreated`
- `MarketRegimeUpdated`
- `StrategyCandidatesGenerated`
- `AIAnalysisCompleted`
- `TradeIntentCreated`
- `RiskCheckCompleted`
- `PaperOrderCreated`
- `PaperOrderUpdated`
- `PaperFillCreated`
- `PositionUpdated`
- `DailyLossLimitReached`
- `TradingPaused`

Every event should contain:

- Event ID.
- Event type.
- Event version.
- Occurred-at timestamp in UTC.
- Aggregate ID when applicable.
- Correlation ID.
- Payload.

### 5.1 Delivery Semantics

The system should assume at-least-once event delivery.

Consumers must be idempotent.

Use unique event IDs and processed-event tracking for operations that must not be applied twice.

Do not claim exactly-once delivery.

### 5.2 Transactional Outbox

When a database transaction changes important state and emits an event, use a transactional outbox.

The business state and outbox event must be committed in the same PostgreSQL transaction.

A worker publishes pending events and marks them delivered.

Redis may transport notifications, but PostgreSQL remains the durable event source.

## 6. Trade Decision Pipeline

```text
Candle Closed
    |
    v
Validate Market Data
    |
    v
Build Features
    |
    v
Detect Regime
    |
    v
Generate Eligible Strategies
    |
    v
Build AI Context
    |
    v
AI Structured Analysis
    |
    v
Validate AI Schema
    |
    v
Create Trade Intent
    |
    v
Deterministic Risk Check
    |
    +------ Rejected ------> Persist Rejection
    |
    v
Accepted Trade Intent
    |
    v
Paper Order Creation
    |
    v
Paper Fill Simulation
    |
    v
Accounting / Ledger
    |
    v
Performance and Journal
```

Any critical failure must stop the pipeline before paper order creation.

AI `WAIT` and `NO_TRADE` responses must not create executable trade intents.

## 7. Data Ownership

| Module | Owns |
|---|---|
| Market Data | Symbols, candles, stream health |
| Analysis | Features, regime snapshots, evidence aggregation |
| Strategy | Strategies, versions, candidates |
| AI Analyst | AI runs, decisions |
| Risk | Risk profiles, checks, risk events |
| Paper Trading | Accounts, orders, fills, positions, ledger |
| Backtesting | Backtest runs and results |
| Performance | Metrics, journal and reporting |
| Observability | Service health and operational events |

Modules may query other modules through application interfaces or read-only query services.

Do not allow arbitrary cross-module database writes.

## 8. Database Architecture

PostgreSQL is the system of record.

Requirements:

- Use UUID identifiers.
- Use NUMERIC for financial values.
- Use TIMESTAMPTZ for timestamps.
- Add indexes for common filters.
- Use unique constraints for exchange event identities.
- Use transactions for financial state changes.
- Store configuration versions.
- Store audit events.

Redis is used for:

- Short-lived cache.
- Job queue.
- Pub/sub notifications.
- Worker coordination.

Do not store the only copy of a financial event in Redis.

## 9. Deployment Architecture

Initial local environment:

```text
macOS
 |
 +-- Python API process
 |
 +-- Worker process
 |
 +-- Scheduler process
 |
 +-- PostgreSQL container
 |
 +-- Redis container
 |
 +-- Optional dashboard process
```

Use Docker Compose for PostgreSQL and Redis initially.

Application processes may run directly in the Python virtual environment for development.

Production-like local runs may containerize the application later.

## 10. Process Boundaries

Initial process types:

- API.
- Market data worker.
- Analysis worker.
- Trading orchestration worker.
- Backtest worker.
- Scheduler.

Do not create one process per module without evidence that isolation is needed.

Long-running workers must support graceful shutdown and reconnect.

## 11. Failure Handling

| Failure | Required behavior |
|---|---|
| Binance disconnected | Reconnect, backfill gap, mark data unhealthy |
| Stale candle | Block new trade intents using stale data |
| PostgreSQL unavailable | Stop state-changing workflows |
| Redis unavailable | Degrade or stop queue-dependent workflows safely |
| AI provider unavailable | No new AI-dependent trade intents |
| Invalid AI output | Reject output |
| Risk Engine error | Reject trade intent |
| Paper execution error | Preserve order state and reconcile |
| Duplicate event | Do not apply accounting mutation twice |
| Clock inconsistency | Stop time-sensitive decisions and alert |

## 12. Security Boundaries

- API binds to `127.0.0.1` by default.
- PostgreSQL and Redis ports should not be exposed beyond local development.
- No exchange trading credentials.
- No withdrawal credentials.
- AI provider keys are stored in local environment configuration.
- Secrets must be redacted from logs.
- No public remote-control endpoint.

## 13. Extensibility

Future extensions should use explicit ports:

- Additional exchanges.
- Additional AI providers.
- News providers.
- On-chain providers.
- Additional strategy families.
- Additional market types.

Do not add an extension point without a real use case.

## 14. Architecture Decision References

Important decisions are recorded in `tasks/DECISIONS.md`.

Any change to these areas requires a new decision record:

- Execution permissions.
- Exchange API permissions.
- Accounting model.
- Risk Engine authority.
- AI capabilities.
- Event delivery semantics.
- Database source of truth.
