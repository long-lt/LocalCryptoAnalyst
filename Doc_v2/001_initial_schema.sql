
-- ============================================================
-- AI CRYPTO TRADING SYSTEM
-- Initial PostgreSQL Schema
-- Version: 001
-- Execution: PAPER TRADING ONLY
-- ============================================================

BEGIN;

-- ============================================================
-- 1. MARKET DATA
-- ============================================================

CREATE TABLE exchange_symbols (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    exchange VARCHAR(32) NOT NULL,
    market_type VARCHAR(32) NOT NULL
        CHECK (market_type IN ('SPOT', 'USD_M_FUTURES')),

    symbol VARCHAR(64) NOT NULL,
    base_asset VARCHAR(32) NOT NULL,
    quote_asset VARCHAR(32) NOT NULL,

    status VARCHAR(32) NOT NULL DEFAULT 'TRADING',

    price_precision INTEGER,
    quantity_precision INTEGER,

    tick_size NUMERIC(38, 18),
    step_size NUMERIC(38, 18),
    min_quantity NUMERIC(38, 18),
    max_quantity NUMERIC(38, 18),
    min_notional NUMERIC(38, 18),

    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT uq_exchange_symbol
        UNIQUE (exchange, market_type, symbol)
);

CREATE TABLE candles (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    exchange VARCHAR(32) NOT NULL,
    market_type VARCHAR(32) NOT NULL
        CHECK (market_type IN ('SPOT', 'USD_M_FUTURES')),

    symbol VARCHAR(64) NOT NULL,
    interval VARCHAR(8) NOT NULL
        CHECK (interval IN ('5m', '15m', '1h', '4h', '1d')),

    open_time TIMESTAMPTZ NOT NULL,
    close_time TIMESTAMPTZ NOT NULL,

    open NUMERIC(38, 18) NOT NULL CHECK (open > 0),
    high NUMERIC(38, 18) NOT NULL CHECK (high > 0),
    low NUMERIC(38, 18) NOT NULL CHECK (low > 0),
    close NUMERIC(38, 18) NOT NULL CHECK (close > 0),

    volume NUMERIC(38, 18) NOT NULL DEFAULT 0
        CHECK (volume >= 0),

    quote_volume NUMERIC(38, 18)
        CHECK (quote_volume IS NULL OR quote_volume >= 0),

    trade_count BIGINT CHECK (trade_count IS NULL OR trade_count >= 0),

    is_closed BOOLEAN NOT NULL DEFAULT FALSE,
    source VARCHAR(64) NOT NULL DEFAULT 'BINANCE',

    ingested_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT ck_candle_ohlc
        CHECK (
            high >= open
            AND high >= close
            AND high >= low
            AND low <= open
            AND low <= close
        ),

    CONSTRAINT ck_candle_time
        CHECK (close_time >= open_time),

    CONSTRAINT uq_candle_identity
        UNIQUE (
            exchange,
            market_type,
            symbol,
            interval,
            open_time
        )
);

CREATE INDEX idx_candles_lookup
ON candles (
    exchange,
    market_type,
    symbol,
    interval,
    open_time DESC
);

CREATE TABLE data_stream_health (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    exchange VARCHAR(32) NOT NULL,
    market_type VARCHAR(32) NOT NULL,
    stream_name VARCHAR(128) NOT NULL,
    symbol VARCHAR(64),

    status VARCHAR(32) NOT NULL DEFAULT 'UNKNOWN',

    last_event_at TIMESTAMPTZ,
    last_received_at TIMESTAMPTZ,

    reconnect_count INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,

    details JSONB NOT NULL DEFAULT '{}'::jsonb,

    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT uq_stream_health
        UNIQUE (
            exchange,
            market_type,
            stream_name,
            symbol
        )
);

CREATE TABLE funding_rates (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    exchange VARCHAR(32) NOT NULL,
    symbol VARCHAR(64) NOT NULL,

    funding_rate NUMERIC(30, 18) NOT NULL,
    mark_price NUMERIC(38, 18),

    funding_time TIMESTAMPTZ NOT NULL,
    ingested_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT uq_funding_rate
        UNIQUE (exchange, symbol, funding_time)
);

CREATE INDEX idx_funding_rates_lookup
ON funding_rates (exchange, symbol, funding_time DESC);

CREATE TABLE open_interest_snapshots (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    exchange VARCHAR(32) NOT NULL,
    symbol VARCHAR(64) NOT NULL,

    open_interest NUMERIC(38, 18) NOT NULL,
    open_interest_value NUMERIC(38, 18),

    observed_at TIMESTAMPTZ NOT NULL,
    ingested_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    metadata JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE INDEX idx_open_interest_lookup
ON open_interest_snapshots (exchange, symbol, observed_at DESC);

-- ============================================================
-- 2. ANALYSIS AND FEATURES
-- ============================================================

CREATE TABLE feature_snapshots (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    exchange VARCHAR(32) NOT NULL,
    market_type VARCHAR(32) NOT NULL,
    symbol VARCHAR(64) NOT NULL,
    timeframe VARCHAR(8) NOT NULL,

    candle_open_time TIMESTAMPTZ NOT NULL,

    feature_version VARCHAR(64) NOT NULL,
    features JSONB NOT NULL,

    quality_status VARCHAR(32) NOT NULL DEFAULT 'VALID',

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT uq_feature_snapshot
        UNIQUE (
            exchange,
            market_type,
            symbol,
            timeframe,
            candle_open_time,
            feature_version
        )
);

CREATE INDEX idx_feature_snapshots_lookup
ON feature_snapshots (
    exchange,
    market_type,
    symbol,
    timeframe,
    candle_open_time DESC
);

CREATE TABLE market_regime_snapshots (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    exchange VARCHAR(32) NOT NULL,
    market_type VARCHAR(32) NOT NULL,
    symbol VARCHAR(64) NOT NULL,
    timeframe VARCHAR(8) NOT NULL,

    regime VARCHAR(32) NOT NULL
        CHECK (
            regime IN (
                'TRENDING_UP',
                'TRENDING_DOWN',
                'RANGE',
                'HIGH_VOLATILITY',
                'DISLOCATED',
                'UNKNOWN'
            )
        ),

    score NUMERIC(8, 4),
    evidence JSONB NOT NULL DEFAULT '{}'::jsonb,

    detector_version VARCHAR(64) NOT NULL,

    observed_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_market_regime_lookup
ON market_regime_snapshots (
    exchange,
    market_type,
    symbol,
    timeframe,
    observed_at DESC
);

CREATE TABLE news_items (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    provider VARCHAR(64) NOT NULL,
    external_id VARCHAR(256),

    title TEXT NOT NULL,
    summary TEXT,
    url TEXT,

    published_at TIMESTAMPTZ,
    ingested_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    symbols JSONB NOT NULL DEFAULT '[]'::jsonb,
    sentiment JSONB NOT NULL DEFAULT '{}'::jsonb,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE UNIQUE INDEX uq_news_provider_external
ON news_items (provider, external_id)
WHERE external_id IS NOT NULL;

CREATE INDEX idx_news_published_at
ON news_items (published_at DESC);

CREATE TABLE sentiment_snapshots (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    provider VARCHAR(64) NOT NULL,
    symbol VARCHAR(64) NOT NULL,

    score NUMERIC(12, 6),
    sample_size BIGINT CHECK (sample_size IS NULL OR sample_size >= 0),

    quality_status VARCHAR(32) NOT NULL DEFAULT 'UNKNOWN',

    observed_at TIMESTAMPTZ NOT NULL,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE INDEX idx_sentiment_lookup
ON sentiment_snapshots (provider, symbol, observed_at DESC);

CREATE TABLE onchain_snapshots (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    provider VARCHAR(64) NOT NULL,
    asset VARCHAR(32) NOT NULL,
    metric VARCHAR(128) NOT NULL,

    value NUMERIC(38, 18),
    unit VARCHAR(32),

    quality_status VARCHAR(32) NOT NULL DEFAULT 'UNKNOWN',

    observed_at TIMESTAMPTZ NOT NULL,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE INDEX idx_onchain_lookup
ON onchain_snapshots (provider, asset, metric, observed_at DESC);

CREATE TABLE analysis_runs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    correlation_id UUID NOT NULL,

    exchange VARCHAR(32) NOT NULL,
    market_type VARCHAR(32) NOT NULL,
    symbol VARCHAR(64) NOT NULL,
    timeframe VARCHAR(8) NOT NULL,

    status VARCHAR(32) NOT NULL DEFAULT 'PENDING',

    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    completed_at TIMESTAMPTZ,

    error TEXT
);

CREATE INDEX idx_analysis_runs_lookup
ON analysis_runs (symbol, started_at DESC);

CREATE TABLE analysis_evidence (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    analysis_run_id UUID NOT NULL
        REFERENCES analysis_runs(id),

    evidence_type VARCHAR(64) NOT NULL,
    source VARCHAR(128) NOT NULL,
    reference_id UUID,

    observed_at TIMESTAMPTZ,
    quality_status VARCHAR(32) NOT NULL DEFAULT 'UNKNOWN',

    summary TEXT,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_analysis_evidence_run
ON analysis_evidence (analysis_run_id);

-- ============================================================
-- 3. STRATEGIES
-- ============================================================

CREATE TABLE strategies (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    strategy_key VARCHAR(128) NOT NULL UNIQUE,
    name VARCHAR(256) NOT NULL,
    description TEXT,

    family VARCHAR(64) NOT NULL,

    enabled BOOLEAN NOT NULL DEFAULT TRUE,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE strategy_versions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    strategy_id UUID NOT NULL
        REFERENCES strategies(id),

    version VARCHAR(64) NOT NULL,

    configuration JSONB NOT NULL DEFAULT '{}'::jsonb,

    supported_market_types JSONB NOT NULL,
    supported_regimes JSONB NOT NULL,
    required_features JSONB NOT NULL DEFAULT '[]'::jsonb,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT uq_strategy_version
        UNIQUE (strategy_id, version)
);

-- ============================================================
-- 4. AI ANALYSIS
-- ============================================================

CREATE TABLE ai_runs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    analysis_run_id UUID
        REFERENCES analysis_runs(id),

    provider VARCHAR(128) NOT NULL,
    model VARCHAR(128) NOT NULL,

    prompt_version VARCHAR(64) NOT NULL,
    schema_version VARCHAR(64) NOT NULL,

    status VARCHAR(32) NOT NULL DEFAULT 'PENDING',

    request_metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    response_metadata JSONB NOT NULL DEFAULT '{}'::jsonb,

    input_tokens INTEGER,
    output_tokens INTEGER,
    latency_ms INTEGER,

    error TEXT,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_ai_runs_created
ON ai_runs (created_at DESC);

CREATE TABLE ai_decisions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    ai_run_id UUID NOT NULL
        REFERENCES ai_runs(id),

    action VARCHAR(32) NOT NULL
        CHECK (action IN ('LONG', 'SHORT', 'WAIT', 'NO_TRADE')),

    symbol VARCHAR(64) NOT NULL,
    market_type VARCHAR(32) NOT NULL,

    direction VARCHAR(16),

    entry_zone JSONB,
    stop_loss NUMERIC(38, 18),
    take_profit JSONB,

    confidence_score NUMERIC(5, 2)
        CHECK (
            confidence_score IS NULL
            OR confidence_score BETWEEN 0 AND 100
        ),

    supporting_evidence JSONB NOT NULL DEFAULT '[]'::jsonb,
    conflicting_evidence JSONB NOT NULL DEFAULT '[]'::jsonb,
    invalidation_conditions JSONB NOT NULL DEFAULT '[]'::jsonb,
    risk_notes JSONB NOT NULL DEFAULT '[]'::jsonb,

    decision_payload JSONB NOT NULL,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_ai_decisions_lookup
ON ai_decisions (symbol, market_type, created_at DESC);

-- ============================================================
-- 5. RISK MANAGEMENT
-- ============================================================

CREATE TABLE risk_profiles (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    profile_key VARCHAR(128) NOT NULL,
    version VARCHAR(64) NOT NULL,

    configuration JSONB NOT NULL,

    enabled BOOLEAN NOT NULL DEFAULT FALSE,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT uq_risk_profile_version
        UNIQUE (profile_key, version)
);

CREATE TABLE trade_intents (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    correlation_id UUID NOT NULL,

    ai_decision_id UUID
        REFERENCES ai_decisions(id),

    strategy_version_id UUID
        REFERENCES strategy_versions(id),

    exchange VARCHAR(32) NOT NULL,
    market_type VARCHAR(32) NOT NULL
        CHECK (market_type IN ('SPOT', 'USD_M_FUTURES')),

    symbol VARCHAR(64) NOT NULL,

    direction VARCHAR(16) NOT NULL
        CHECK (direction IN ('LONG', 'SHORT')),

    entry_reference NUMERIC(38, 18) NOT NULL,
    stop_loss NUMERIC(38, 18) NOT NULL,
    take_profit JSONB NOT NULL DEFAULT '[]'::jsonb,

    requested_quantity NUMERIC(38, 18),

    status VARCHAR(32) NOT NULL DEFAULT 'PENDING',

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_trade_intents_status
ON trade_intents (status, created_at DESC);

CREATE INDEX idx_trade_intents_symbol
ON trade_intents (symbol, market_type, created_at DESC);

CREATE TABLE risk_checks (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    trade_intent_id UUID NOT NULL
        REFERENCES trade_intents(id),

    risk_profile_id UUID NOT NULL
        REFERENCES risk_profiles(id),

    status VARCHAR(32) NOT NULL
        CHECK (status IN ('ACCEPTED', 'REJECTED')),

    rejection_codes JSONB NOT NULL DEFAULT '[]'::jsonb,

    calculated_risk NUMERIC(38, 18),
    calculated_quantity NUMERIC(38, 18),

    check_details JSONB NOT NULL DEFAULT '{}'::jsonb,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_risk_checks_intent
ON risk_checks (trade_intent_id, created_at DESC);

CREATE TABLE risk_events (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    event_type VARCHAR(128) NOT NULL,
    severity VARCHAR(32) NOT NULL,

    details JSONB NOT NULL DEFAULT '{}'::jsonb,

    occurred_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_risk_events_time
ON risk_events (occurred_at DESC);

-- ============================================================
-- 6. PAPER ACCOUNTS AND EXECUTION
-- ============================================================

CREATE TABLE paper_accounts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    account_key VARCHAR(128) NOT NULL UNIQUE,

    market_type VARCHAR(32) NOT NULL
        CHECK (market_type IN ('SPOT', 'USD_M_FUTURES')),

    quote_asset VARCHAR(32) NOT NULL,

    initial_balance NUMERIC(38, 18) NOT NULL
        CHECK (initial_balance >= 0),

    status VARCHAR(32) NOT NULL DEFAULT 'ACTIVE',

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    UNIQUE (id, market_type)
);

CREATE TABLE paper_orders (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    paper_account_id UUID NOT NULL
        REFERENCES paper_accounts(id),

    trade_intent_id UUID NOT NULL
        REFERENCES trade_intents(id),

    client_order_id VARCHAR(128) NOT NULL UNIQUE,

    symbol VARCHAR(64) NOT NULL,

    side VARCHAR(8) NOT NULL
        CHECK (side IN ('BUY', 'SELL')),

    order_type VARCHAR(16) NOT NULL
        CHECK (order_type IN ('MARKET', 'LIMIT')),

    position_side VARCHAR(16)
        CHECK (position_side IN ('LONG', 'SHORT')),

    quantity NUMERIC(38, 18) NOT NULL
        CHECK (quantity > 0),

    limit_price NUMERIC(38, 18),

    average_fill_price NUMERIC(38, 18),

    filled_quantity NUMERIC(38, 18) NOT NULL DEFAULT 0
        CHECK (filled_quantity >= 0),

    status VARCHAR(32) NOT NULL DEFAULT 'PENDING'
        CHECK (
            status IN (
                'PENDING',
                'OPEN',
                'PARTIALLY_FILLED',
                'FILLED',
                'CANCELED',
                'REJECTED',
                'EXPIRED'
            )
        ),

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT ck_order_filled_quantity
        CHECK (filled_quantity <= quantity)
);

CREATE INDEX idx_paper_orders_account_status
ON paper_orders (
    paper_account_id,
    status,
    created_at DESC
);

CREATE INDEX idx_paper_orders_intent
ON paper_orders (trade_intent_id);

CREATE TABLE paper_fills (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    paper_order_id UUID NOT NULL
        REFERENCES paper_orders(id),

    fill_price NUMERIC(38, 18) NOT NULL
        CHECK (fill_price > 0),

    fill_quantity NUMERIC(38, 18) NOT NULL
        CHECK (fill_quantity > 0),

    fee_amount NUMERIC(38, 18) NOT NULL DEFAULT 0
        CHECK (fee_amount >= 0),

    fee_asset VARCHAR(32) NOT NULL,

    slippage NUMERIC(38, 18),

    fill_model_version VARCHAR(64) NOT NULL,

    filled_at TIMESTAMPTZ NOT NULL,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_paper_fills_order
ON paper_fills (paper_order_id, filled_at);

CREATE TABLE paper_positions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    paper_account_id UUID NOT NULL
        REFERENCES paper_accounts(id),

    symbol VARCHAR(64) NOT NULL,

    position_side VARCHAR(16) NOT NULL
        CHECK (position_side IN ('LONG', 'SHORT')),

    quantity NUMERIC(38, 18) NOT NULL DEFAULT 0
        CHECK (quantity >= 0),

    average_entry_price NUMERIC(38, 18),

    mark_price NUMERIC(38, 18),

    unrealized_pnl NUMERIC(38, 18) NOT NULL DEFAULT 0,
    realized_pnl NUMERIC(38, 18) NOT NULL DEFAULT 0,

    initial_margin NUMERIC(38, 18) NOT NULL DEFAULT 0,

    status VARCHAR(32) NOT NULL DEFAULT 'OPEN'
        CHECK (status IN ('OPEN', 'CLOSED')),

    opened_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    closed_at TIMESTAMPTZ,

    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_paper_positions_account_status
ON paper_positions (
    paper_account_id,
    status,
    symbol
);

CREATE TABLE paper_ledger_entries (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    paper_account_id UUID NOT NULL
        REFERENCES paper_accounts(id),

    entry_type VARCHAR(64) NOT NULL,

    asset VARCHAR(32) NOT NULL,

    amount NUMERIC(38, 18) NOT NULL,

    reference_type VARCHAR(64),
    reference_id UUID,

    idempotency_key VARCHAR(256) NOT NULL UNIQUE,

    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_paper_ledger_account_time
ON paper_ledger_entries (
    paper_account_id,
    created_at
);

CREATE TABLE paper_account_snapshots (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    paper_account_id UUID NOT NULL
        REFERENCES paper_accounts(id),

    balances JSONB NOT NULL DEFAULT '{}'::jsonb,

    equity NUMERIC(38, 18) NOT NULL,
    used_margin NUMERIC(38, 18) NOT NULL DEFAULT 0,

    unrealized_pnl NUMERIC(38, 18) NOT NULL DEFAULT 0,
    realized_pnl NUMERIC(38, 18) NOT NULL DEFAULT 0,

    observed_at TIMESTAMPTZ NOT NULL
);

CREATE INDEX idx_paper_account_snapshots_time
ON paper_account_snapshots (
    paper_account_id,
    observed_at DESC
);

CREATE TABLE trade_journal (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    paper_account_id UUID NOT NULL
        REFERENCES paper_accounts(id),

    position_id UUID
        REFERENCES paper_positions(id),

    trade_intent_id UUID
        REFERENCES trade_intents(id),

    strategy_version_id UUID
        REFERENCES strategy_versions(id),

    symbol VARCHAR(64) NOT NULL,
    market_type VARCHAR(32) NOT NULL,

    direction VARCHAR(16) NOT NULL,

    entry_time TIMESTAMPTZ,
    exit_time TIMESTAMPTZ,

    gross_pnl NUMERIC(38, 18),
    fees NUMERIC(38, 18) NOT NULL DEFAULT 0,
    funding NUMERIC(38, 18) NOT NULL DEFAULT 0,
    net_pnl NUMERIC(38, 18),

    initial_risk NUMERIC(38, 18),
    realized_r_multiple NUMERIC(18, 8),

    notes TEXT,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_trade_journal_account
ON trade_journal (paper_account_id, exit_time DESC);

-- ============================================================
-- 7. BACKTESTING AND PERFORMANCE
-- ============================================================

CREATE TABLE backtest_runs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    name VARCHAR(256) NOT NULL,

    configuration JSONB NOT NULL,

    status VARCHAR(32) NOT NULL DEFAULT 'PENDING',

    started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE backtest_results (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    backtest_run_id UUID NOT NULL
        REFERENCES backtest_runs(id),

    strategy_version_id UUID
        REFERENCES strategy_versions(id),

    metrics JSONB NOT NULL DEFAULT '{}'::jsonb,
    equity_curve JSONB NOT NULL DEFAULT '[]'::jsonb,
    trade_summary JSONB NOT NULL DEFAULT '{}'::jsonb,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_backtest_results_run
ON backtest_results (backtest_run_id);

CREATE TABLE daily_performance (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    paper_account_id UUID NOT NULL
        REFERENCES paper_accounts(id),

    trading_date DATE NOT NULL,

    starting_equity NUMERIC(38, 18) NOT NULL,
    ending_equity NUMERIC(38, 18) NOT NULL,

    realized_pnl NUMERIC(38, 18) NOT NULL DEFAULT 0,
    unrealized_pnl NUMERIC(38, 18) NOT NULL DEFAULT 0,

    fees NUMERIC(38, 18) NOT NULL DEFAULT 0,
    funding NUMERIC(38, 18) NOT NULL DEFAULT 0,

    trade_count INTEGER NOT NULL DEFAULT 0,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT uq_daily_performance
        UNIQUE (paper_account_id, trading_date)
);

-- ============================================================
-- 8. AUDIT, EVENTS AND OPERATIONS
-- ============================================================

CREATE TABLE audit_logs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    actor VARCHAR(128) NOT NULL,

    action VARCHAR(128) NOT NULL,

    entity_type VARCHAR(128),
    entity_id UUID,

    before_state JSONB,
    after_state JSONB,

    correlation_id UUID,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_audit_logs_time
ON audit_logs (created_at DESC);

CREATE INDEX idx_audit_logs_action
ON audit_logs (action, created_at DESC);

CREATE TABLE system_events (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    event_type VARCHAR(128) NOT NULL,
    event_version INTEGER NOT NULL DEFAULT 1,

    aggregate_type VARCHAR(128),
    aggregate_id UUID,

    correlation_id UUID,

    payload JSONB NOT NULL,

    occurred_at TIMESTAMPTZ NOT NULL,
    published_at TIMESTAMPTZ,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_system_events_pending
ON system_events (created_at)
WHERE published_at IS NULL;

CREATE TABLE processed_events (
    consumer_name VARCHAR(128) NOT NULL,

    event_id UUID NOT NULL
        REFERENCES system_events(id),

    processed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    PRIMARY KEY (consumer_name, event_id)
);

CREATE TABLE service_health (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    service_name VARCHAR(128) NOT NULL UNIQUE,

    status VARCHAR(32) NOT NULL DEFAULT 'UNKNOWN',

    last_heartbeat_at TIMESTAMPTZ,

    details JSONB NOT NULL DEFAULT '{}'::jsonb,

    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ============================================================
-- 9. INITIAL SAFETY CONFIGURATION
-- ============================================================

INSERT INTO risk_profiles (
    profile_key,
    version,
    configuration,
    enabled
)
VALUES (
    'default_paper',
    '1.0.0',
    '{
        "risk_per_trade_pct": "0.25",
        "aggregate_open_risk_pct": "1.00",
        "daily_loss_pause_pct": "1.50",
        "max_open_positions": 3,
        "minimum_risk_reward": "1.5",
        "futures_leverage": "1",
        "martingale_enabled": false,
        "averaging_down_enabled": false
    }'::jsonb,
    TRUE
);

-- ============================================================
-- 10. INITIAL STRATEGY REGISTRY
-- ============================================================

INSERT INTO strategies (
    strategy_key,
    name,
    description,
    family,
    enabled
)
VALUES
(
    'trend_following',
    'Trend Following',
    'Follow validated directional market trends.',
    'TREND',
    TRUE
),
(
    'pullback',
    'Pullback',
    'Enter during qualified pullbacks within a trend.',
    'PULLBACK',
    TRUE
),
(
    'breakout',
    'Breakout',
    'Trade validated range or structure breakouts.',
    'BREAKOUT',
    TRUE
),
(
    'mean_reversion',
    'Mean Reversion',
    'Trade mean reversion only under approved regime conditions.',
    'MEAN_REVERSION',
    TRUE
);

COMMIT;
