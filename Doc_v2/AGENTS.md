
# AGENTS.md

# Instructions for AI Coding Agents

## 1. Project Mission

Build a local-first AI Crypto Trading System for Binance Spot and Binance USDⓈ-M Futures.

The initial release is strictly paper-trading only.

The system collects market data, performs technical and fundamental analysis, identifies market regimes, selects eligible strategies, generates structured AI assessments, validates trade intents through a deterministic Risk Engine, and simulates execution.

## 2. Mandatory Reading

Before modifying code, read:

1. `README.md`
2. `docs/PRD.md`
3. `docs/ARCHITECTURE.md`
4. `docs/TRADING_WORKFLOW.md`
5. `docs/RISK_POLICY.md`
6. `docs/AI_CONTRACT.md`
7. `tasks/DECISIONS.md`
8. `tasks/IMPLEMENTATION_PLAN.md`

If a referenced file does not exist yet, do not invent its contents. Continue only when the current task can be completed safely.

## 3. Non-Negotiable Safety Rules

### 3.1 Paper Trading Only

- Implement only `PaperExecutionAdapter`.
- Do not implement live order placement.
- Do not implement live account trading.
- Do not add a live execution mode.
- Do not add automatic paper-to-live fallback.
- Do not create generic execution interfaces that silently route to a real exchange.

### 3.2 Binance Restrictions

Only public market-data endpoints and public market-data streams may be used.

Never implement or call:

- Private account endpoints.
- Private order endpoints.
- Trading endpoints.
- Withdrawal endpoints.
- Transfer endpoints.
- API key permission management endpoints.

Do not request or store Binance trading credentials.

If an endpoint's permission requirements are unclear, stop and document the uncertainty instead of assuming it is public.

### 3.3 AI Restrictions

The AI component is an analyst, not a trading authority.

AI must never:

- Call an execution adapter.
- Place, modify or cancel orders.
- Change risk limits.
- Change account balances.
- Bypass Risk Engine validation.
- Select a symbol outside the configured allowlist.
- Invent market data or claim that missing evidence exists.
- Convert an uncertain assessment into an executable trade without deterministic validation.

AI output must conform to the versioned JSON schema.

### 3.4 Risk Engine

Risk Engine must be deterministic and independent of the LLM.

It must be able to reject every trade intent.

Fail closed when:

- Market data is stale.
- Market data is invalid or incomplete.
- Required prices are unavailable.
- Position sizing cannot be calculated safely.
- Risk limits are exceeded.
- Database state is inconsistent.
- Required system components are unhealthy.
- AI output is invalid or unavailable when AI analysis is required.

Never weaken a risk check merely to make a test pass.

## 4. Architecture Rules

Use a modular monolith.

Maintain clear separation between:

- Domain.
- Application.
- Ports.
- Adapters.
- API.
- Workers.

Business rules belong in the domain or application layer, not in API route handlers.

External systems must be accessed through explicit ports and adapters.

Do not introduce microservices without an approved architecture decision.

PostgreSQL is the source of truth.

Redis is not the authoritative store for orders, positions, balances, risk checks or audit records.

## 5. Financial Data Rules

- Use Python `Decimal` for financial arithmetic.
- Use PostgreSQL `NUMERIC` for prices, quantities, fees, balances and PnL.
- Never use binary floating-point arithmetic for financial calculations.
- Store timestamps as timezone-aware UTC.
- Explicitly define rounding and precision rules.
- Validate exchange tick size, lot size and minimum notional constraints for simulated orders.
- Never assume a market order fills at the requested reference price.

All financial calculations must have unit tests covering edge cases.

## 6. Trading Domain Rules

Spot and USDⓈ-M Futures must have separate accounting and execution simulation logic.

Spot:

- Long-only in the initial version.
- No short selling.
- No margin borrowing.

USDⓈ-M Futures:

- Paper long and short positions.
- Initial paper leverage is 1x.
- Model funding payments where sufficient data is available.
- Model trading fees.
- Model mark price and liquidation risk conservatively.

Do not mix Spot and Futures balances or PnL.

## 7. Strategy Rules

Initial strategy families:

- Trend following.
- Pullback.
- Breakout.
- Mean reversion with strict regime gating.

Initial market regimes:

- `TRENDING_UP`
- `TRENDING_DOWN`
- `RANGE`
- `HIGH_VOLATILITY`
- `DISLOCATED`
- `UNKNOWN`

`DISLOCATED` and `UNKNOWN` must default to `NO_TRADE`.

Strategy selection must be deterministic-first.

AI may rank or explain only candidates already marked eligible by deterministic rules.

## 8. Data Quality Rules

Every market-data record used for a decision must be traceable to:

- Exchange.
- Symbol.
- Market type.
- Timeframe, where applicable.
- Event or candle timestamp.
- Ingestion timestamp.
- Source.
- Validation status.

Never silently replace missing values with fabricated values.

Missing optional fundamental evidence must be represented explicitly as unavailable.

A headline alone is not sufficient evidence for a trade.

## 9. Coding Workflow

Work in small, reviewable steps.

For each task:

1. Identify the relevant milestone.
2. Inspect existing code and tests.
3. State the intended changes.
4. Implement the smallest coherent change.
5. Add or update tests.
6. Run relevant tests.
7. Run formatting and static checks where configured.
8. Update documentation.
9. Summarize changed files and verification results.

Do not implement multiple unrelated milestones in one change.

Do not overwrite existing user work without inspection.

## 10. Database Rules

- Use Alembic migrations.
- Do not modify production schema by editing an old migration.
- Add a new migration for schema changes.
- Add appropriate indexes for time-series and query patterns.
- Use explicit transaction boundaries for accounting operations.
- Preserve auditability.
- Do not store API secrets in database records.

## 11. API Rules

- Validate request and response models.
- Use explicit error responses.
- Do not expose internal stack traces.
- Bind the local API to `127.0.0.1` by default.
- Do not create a generic Binance proxy.
- Do not expose endpoints that can bypass Risk Engine.
- Pause and resume controls must be audited.

## 12. Testing Requirements

Required test categories:

- Unit tests for domain rules.
- Risk Engine tests.
- AI schema and contract tests.
- Exchange adapter contract tests.
- Database integration tests.
- Paper execution tests.
- Accounting reconciliation tests.
- Backtest determinism tests.
- API tests.
- End-to-end paper trading tests.

For safety-critical logic, test both acceptance and rejection paths.

## 13. Prohibited Shortcuts

Never:

- Disable failing safety tests.
- Replace Decimal with float for convenience.
- Ignore stale-data checks.
- Treat AI confidence as a calibrated probability.
- Allow AI to determine its own risk limits.
- Silently skip failed database writes.
- Ignore duplicate exchange events.
- Create fake fills without a documented simulation model.
- Claim tests passed if they were not executed.
- Claim an integration works without verifying it.

## 14. Secrets and Configuration

- Use environment variables for local configuration.
- Commit `.env.example`, never `.env`.
- Never log secrets.
- Never include credentials in test fixtures.
- No Binance trading key is required for the initial version.

## 15. Definition of Done

A task is complete only when:

- The implementation matches the relevant specification.
- Safety constraints remain intact.
- Tests are added or updated.
- Relevant tests have been executed.
- Documentation is updated.
- Migrations are included when required.
- Failure modes are handled explicitly.
- The final report distinguishes verified behavior from assumptions or incomplete work.

## 16. When Requirements Conflict

Priority order:

1. Safety and risk constraints.
2. Approved architecture decisions in `tasks/DECISIONS.md`.
3. Product requirements in `docs/PRD.md`.
4. Detailed technical specifications.
5. Convenience or implementation preference.

If a conflict cannot be resolved safely, stop and ask for clarification.
