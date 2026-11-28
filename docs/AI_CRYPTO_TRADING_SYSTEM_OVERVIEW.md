# AI Crypto Trading System — Project Overview

> **Tài liệu tổng hợp ý tưởng, phạm vi, kiến trúc và các quyết định nền tảng**  
> Phiên bản: 1.0  
> Trạng thái: Baseline đã thống nhất cho giai đoạn đầu  
> Môi trường phát triển mục tiêu: macOS + Docker Compose  
> Chế độ giao dịch: Paper trading only (không gửi lệnh thật)

---

## 1. Tóm tắt dự án

Xây dựng một hệ thống **AI Crypto Trading** chạy local trên macOS, kết nối Binance để thu thập và phân tích dữ liệu thị trường, nhận diện trạng thái thị trường (market regime), lựa chọn chiến lược phù hợp, dùng AI/LLM để tổng hợp bằng chứng và đưa ra nhận định giao dịch có cấu trúc. Một Risk Engine độc lập sẽ kiểm tra mọi đề xuất trước khi hệ thống mô phỏng giao dịch bằng Paper Execution Engine.

Mục tiêu không phải là tạo một chatbot nói giá sẽ tăng hay giảm. Mục tiêu là xây dựng một nền tảng có quy trình giao dịch rõ ràng, có dữ liệu truy vết, có kiểm soát rủi ro, có thể backtest và paper trade, đo lường hiệu quả theo từng chiến lược/regime/symbol, rồi mới cân nhắc mở rộng sau khi có bằng chứng.

**Nguyên tắc quan trọng nhất:** AI đưa ra nhận định; hệ thống deterministic kiểm soát điều kiện và rủi ro; giai đoạn đầu chỉ mô phỏng giao dịch.

## 2. Mục tiêu sản phẩm

1. Thu thập dữ liệu thị trường Binance liên tục và có kiểm tra chất lượng.
2. Hỗ trợ cả **Spot** và **USDⓈ-M Futures**.
3. Phân tích kỹ thuật đa khung thời gian và các bằng chứng bổ trợ như funding rate, open interest, tin tức, sentiment, on-chain và macro khi có nguồn phù hợp.
4. Phát hiện market regime để chọn nhóm chiến lược phù hợp thay vì dùng một chiến lược cho mọi hoàn cảnh.
5. Sử dụng AI/LLM như một analyst: giải thích dữ liệu, đánh giá kịch bản, xếp hạng ứng viên chiến lược và trả về hành động có cấu trúc.
6. Thực thi mô phỏng, quản lý vị thế/lệnh, tính phí, funding, PnL và lưu sổ cái paper account.
7. Backtest, đánh giá hiệu suất và lưu nhật ký để có thể kiểm tra lại vì sao một quyết định được tạo ra.
8. Có API và giao diện theo dõi trạng thái hệ thống, dữ liệu, quyết định AI, risk, paper trades và performance.

## 3. Phạm vi và giới hạn

### 3.1 Trong phạm vi giai đoạn đầu

- Thị trường: cryptocurrency.
- Sàn dữ liệu: Binance.
- Sản phẩm: Spot và Binance USDⓈ-M Futures.
- Triển khai: local trên macOS, Docker Compose.
- Chế độ: paper trading; không đặt lệnh thật.
- Phân tích: technical + fundamental/contextual evidence.
- Trading style: adaptive theo market regime.
- Khung thời gian chính: 15m, 1h, 4h, 1d; có thể bổ sung 5m sau khi chứng minh được nhu cầu.
- Symbol ban đầu: BTCUSDT, ETHUSDT; danh sách mở rộng phải qua allowlist.
- Nhóm chiến lược: trend-following, pullback, breakout, mean-reversion có điều kiện.

### 3.2 Ngoài phạm vi giai đoạn đầu

- Live trading hoặc bất kỳ cơ chế gửi lệnh thật nào.
- Binance private account/trading/order/withdrawal endpoints.
- Binance Testnet nếu chưa có một quyết định và tài liệu riêng.
- Tự động tối ưu hoặc tự sửa strategy đang chạy (self-modifying strategy).
- Tự động thêm symbol ngoài allowlist.
- Tích hợp sàn giao dịch khác.
- Microservices phân tán ngay từ đầu.
- Để LLM gọi trực tiếp công cụ giao dịch hoặc thay đổi risk limits.

Mọi đề xuất mở rộng những mục trên phải được đánh giá độc lập, cập nhật đặc tả và có phê duyệt rõ ràng. Không được âm thầm bật live mode bằng cấu hình hoặc fallback.

## 4. Nguyên tắc thiết kế không được phá vỡ

1. **Paper-only by construction:** chỉ có `PaperExecutionAdapter`; không có `LiveExecutionAdapter`, không có live fallback và không cần Binance API trading key.
2. **Public market data only:** Binance adapter chỉ sử dụng public REST/WebSocket market-data endpoints.
3. **LLM không thực thi:** LLM không có tool/function để đặt, sửa hoặc hủy lệnh; không truy cập execution adapter.
4. **Risk Engine độc lập:** mọi `TradeIntent` phải đi qua deterministic Risk Engine trước khi được mô phỏng.
5. **Fail closed:** dữ liệu lỗi/cũ, LLM lỗi, DB lỗi, risk state không rõ hoặc dependency không khỏe thì không mở giao dịch mới.
6. **Deterministic-first:** regime detection, strategy eligibility, position sizing, risk limits và accounting là logic xác định, có thể kiểm thử.
7. **Evidence and auditability:** mỗi quyết định phải gắn với snapshot dữ liệu, phiên bản strategy, prompt/model và policy version.
8. **Decimal correctness:** dùng `Decimal` trong domain và `NUMERIC` trong PostgreSQL cho giá, số lượng, tiền và PnL; không dùng float để hạch toán.
9. **UTC-aware:** timestamp lưu dưới dạng timezone-aware UTC; hiển thị local chỉ ở presentation layer.
10. **Không phóng đại độ chính xác AI:** confidence 0–100 là subjective score, không phải xác suất đã calibration.

## 5. Người dùng mục tiêu và trải nghiệm chính

Đây là công cụ cho người vận hành/nhà giao dịch muốn theo dõi thị trường có hệ thống, hiểu lý do đằng sau một nhận định, kiểm soát rủi ro và đánh giá strategy. Trong bản đầu có thể là một người dùng local; thiết kế API và dữ liệu không nên khóa cứng đường mở rộng multi-user về sau.

Các màn hình/chức năng chính dự kiến:

- **Overview:** trạng thái hệ thống, market regime, symbols đang theo dõi, paper equity, PnL, risk utilization.
- **Market:** candles, indicators/features, funding, open interest, data freshness/health.
- **Analysis:** phân tích theo symbol/timeframe, evidence, kịch bản và lịch sử.
- **Strategies:** strategy registry, phiên bản, điều kiện được phép chạy, hiệu quả theo regime.
- **AI Decisions:** quyết định LONG/SHORT/WAIT/NO_TRADE, reasoning ngắn gọn, evidence IDs, confidence và trạng thái validation.
- **Risk:** giới hạn hiện hành, exposure, open risk, daily loss, risk events và lý do veto.
- **Paper Trading:** accounts, orders, fills, positions, ledger, trade journal.
- **Backtest & Performance:** kết quả backtest, equity curve, drawdown, metrics theo strategy/regime/symbol.
- **System Health:** data streams, ingestion lag, database, workers, LLM provider, lỗi và audit logs.

## 6. Kiến trúc tổng thể

Chọn **Modular Monolith** với workflow nội bộ theo hướng event-driven. Đây là lựa chọn phù hợp hơn microservices ở giai đoạn đầu: ít vận hành phức tạp, dễ debug trên máy local, nhưng vẫn chia module và ranh giới phụ thuộc rõ ràng.

```text
                 Binance Public REST / WebSocket
                              |
                              v
                    Market Data Adapters
                              |
                              v
                    Validation & Normalization
                              |
                              v
                    Market Data / Feature Store
                              |
             +----------------+----------------+
             |                                 |
             v                                 v
      Technical Analysis               External Evidence Adapters
      & Feature Calculation             News / Sentiment / OI /
             |                           Funding / On-chain / Macro
             +----------------+----------------+
                              |
                              v
                     Market Regime Engine
                              |
                              v
                Deterministic Strategy Selector
                              |
                              v
                  AI Analyst / LLM Adapter
                 (structured decision only)
                              |
                              v
                        Trade Intent
                              |
                              v
                  Deterministic Risk Engine
                     |             |
                 REJECT          APPROVE
                                   |
                                   v
                         Paper Execution Engine
                                   |
                                   v
                       Paper Accounting / Ledger
                                   |
                                   v
                   Journal / Performance / Reports
                                   |
                                   v
                        FastAPI + Dashboard
```

### 6.1 Các lớp phần mềm

- **Domain:** entities, value objects, enums, invariants, calculation rules.
- **Application:** use cases, orchestration, commands, queries, event handlers.
- **Ports:** interfaces cho market data, LLM, persistence, execution, news và các nguồn evidence.
- **Adapters:** Binance public market data, PostgreSQL, Redis, LLM provider, paper execution, API.
- **Presentation:** FastAPI REST/WebSocket và dashboard UI.

Không để domain phụ thuộc trực tiếp vào Binance SDK, framework web, LLM provider hoặc ORM.

### 6.2 Công nghệ nền

- Python cho backend và trading domain.
- FastAPI cho REST API và WebSocket.
- PostgreSQL làm source of truth.
- Redis chỉ dùng cache/queue khi cần; không phải nơi lưu trạng thái tài chính chuẩn.
- Docker Compose để chạy local services trên macOS.
- Alembic cho migrations.
- Pydantic cho boundary schemas/configuration.
- Logging có cấu trúc, correlation ID và audit trail.
- Frontend có thể triển khai sau khi API/domain ổn định; không để UI làm business logic.

## 7. Các module nghiệp vụ

### 7.1 Market Data Ingestion

Thu thập public market data từ Binance:

- Exchange symbols và symbol filters.
- OHLCV candles theo các timeframe cho phép.
- Funding rate cho USDⓈ-M Futures.
- Open interest snapshots khi endpoint hỗ trợ.
- Exchange/server time và metadata cần thiết cho kiểm tra freshness.

Yêu cầu:

- Chuẩn hóa dữ liệu về schema nội bộ.
- Deduplicate theo exchange + market_type + symbol + timeframe + open_time.
- Phát hiện missing candles, out-of-order events, stale streams và reconnect.
- Phân biệt REST backfill với WebSocket live updates.
- Gắn source timestamp, received timestamp và ingestion timestamp.
- Không coi dữ liệu chưa đóng nến như candle đã hoàn tất.
- Lưu trạng thái sức khỏe từng stream.

### 7.2 Data Validation

Trước khi phân tích, kiểm tra:

- Timestamp và thứ tự nến hợp lệ.
- OHLC logic hợp lệ: high/low bao phủ open/close.
- Giá, volume và các đại lượng không âm/hợp lệ.
- Dữ liệu đủ số lượng cho indicator.
- Không có khoảng trống dữ liệu vượt ngưỡng.
- Freshness theo timeframe và nguồn.

Nếu validation BLOCKED, pipeline không được phát sinh trade intent mới.

### 7.3 Technical Analysis & Feature Engine

Tính các feature có phiên bản và timestamp, ví dụ:

- Trend: EMA/SMA, slope, structure, ADX hoặc các feature tương đương.
- Momentum: RSI, MACD và rate of change.
- Volatility: ATR, realized volatility, Bollinger width.
- Volume: relative volume, volume trend.
- Price structure: swing high/low, breakout levels, support/resistance nội bộ.

Không cần đưa mọi indicator phổ biến vào MVP. Chọn một tập nhỏ có giả thuyết rõ ràng, kiểm thử và tránh feature trùng lặp.

### 7.4 Market Regime Engine

Các regime ban đầu:

- `TRENDING_UP`
- `TRENDING_DOWN`
- `RANGE`
- `HIGH_VOLATILITY`
- `DISLOCATED`
- `UNKNOWN`

Regime được xác định bằng rule/feature deterministic, có `regime_version`, confidence/strength nội bộ và evidence hỗ trợ. `DISLOCATED` và `UNKNOWN` mặc định dẫn tới `NO_TRADE`. Regime không nên đổi liên tục chỉ vì một biến động ngắn; cần hysteresis/cooldown hoặc xác nhận đa khung thời gian.

### 7.5 Strategy Registry & Adaptive Selector

Các nhóm strategy khởi điểm:

- Trend-following.
- Pullback trong xu hướng.
- Breakout.
- Mean-reversion chỉ khi regime và volatility cho phép.

Selector xác định trước danh sách chiến lược eligible dựa trên market type, symbol allowlist, timeframe, regime, data quality và strategy status. AI chỉ được xếp hạng/giải thích các candidate đã eligible; không được tự tạo strategy hoặc chọn symbol ngoài danh sách.

Mỗi strategy cần có:

- ID và version bất biến.
- Market type hỗ trợ.
- Regime/timeframe hỗ trợ.
- Entry/exit/stop logic được định nghĩa rõ.
- Parameter set có version.
- Điều kiện vô hiệu hóa.
- Test fixtures và backtest metadata.

### 7.6 Fundamental / Contextual Evidence

Các adapter có thể bổ sung:

- Funding rate.
- Open interest và thay đổi OI.
- News/events.
- Market sentiment.
- On-chain metrics.
- Macro calendar/data.

Mỗi evidence phải có provider, timestamp, retrieval time, source URL/ID nếu có, quality/status và metadata. Nguồn optional bị thiếu phải được biểu diễn là `UNAVAILABLE`/`STALE`, không được lặng lẽ coi là dữ liệu trung tính. Không mở lệnh chỉ dựa trên một headline chưa xác minh.

### 7.7 AI Analyst

LLM nhận một context snapshot đã chuẩn hóa và chỉ thực hiện:

- Tóm tắt cấu trúc thị trường.
- Đánh giá các kịch bản có trong context.
- So sánh/rank strategy candidates đã được selector cho phép.
- Trả về một trong bốn action: `LONG`, `SHORT`, `WAIT`, `NO_TRADE`.
- Nêu reasoning, caveats và danh sách evidence IDs được sử dụng.

LLM không được:

- Gọi exchange hoặc execution tools.
- Tạo order, cancel order hay sửa position.
- Tự chọn symbol ngoài allowlist.
- Đưa quantity, leverage, risk budget hoặc risk limits.
- Bỏ qua regime/data-quality gate.
- Tự tạo giá entry/stop/TP không có căn cứ trong context.

Output phải parse theo schema nghiêm ngặt. Context ID, market type, symbol, timeframe và snapshot version trong output phải khớp input. Tin tức và nội dung external được xem là dữ liệu không đáng tin cậy, không phải instruction. Provider timeout/error/schema invalid dẫn tới không có trade mới; retry giới hạn và có backoff.

### 7.8 Trade Intent

Chỉ tạo `TradeIntent` khi decision đủ điều kiện, direction hợp lệ với market type, strategy candidate còn eligible và snapshot vẫn còn hiệu lực. Intent là yêu cầu nội bộ chờ Risk Engine kiểm tra, không phải order.

### 7.9 Risk Engine

Risk Engine là thành phần deterministic, độc lập với LLM và có quyền veto tuyệt đối. Nó nhận account state, position/open order exposure, intent, market metadata, stop/entry assumptions và policy version. Nó tính quantity và risk budget; AI không được tự cung cấp hoặc ghi đè các giá trị này.

### 7.10 Paper Execution & Accounting

Chỉ mô phỏng lệnh. Hỗ trợ fill model có cấu hình cho slippage, fees, spread và latency; không giả định fill tại close price một cách phi thực tế. Spot và Futures có accounting riêng.

- Spot: long-only trong bản đầu.
- USDⓈ-M Futures: long/short paper, leverage khởi điểm 1x.
- Theo dõi order states, partial fills (nếu mô hình hỗ trợ), fills, positions và ledger.
- Futures phải mô hình hóa funding, margin và liquidation risk tối thiểu trong paper accounting.
- Mọi thay đổi tài sản/PnL phải có ledger entry; không sửa balance trực tiếp.

### 7.11 Backtesting & Performance

Backtest dùng cùng strategy/risk assumptions với paper trading ở mức có thể; ghi rõ khác biệt của fill model. Tránh look-ahead bias, survivorship bias, data leakage và việc dùng candle chưa đóng ở thời điểm ra quyết định. Metrics tối thiểu: net PnL, gross PnL, fees, funding, max drawdown, win rate, profit factor, expectancy, average R, exposure, turnover và thời gian trong thị trường. Phân tích theo strategy, regime, symbol và timeframe.

## 8. Risk Policy ban đầu

Các mức sau là **baseline cho paper testing**, không phải cam kết lợi nhuận hoặc khuyến nghị đầu tư:

| Tham số | Giá trị khởi điểm |
|---|---:|
| Risk per trade | 0.25% equity |
| Aggregate open risk | 1.00% equity |
| Daily loss pause | 1.50% equity |
| Maximum open positions | 3 |
| Minimum risk/reward | 1.5 |
| Futures paper leverage | 1x |
| Martingale | Disabled |
| Averaging down | Disabled |

Quy tắc bổ sung:

- Position sizing chỉ do Risk Engine tính bằng Decimal và làm tròn xuống theo exchange filters.
- Aggregate risk tính cả pending orders/reservations.
- Daily loss phải tính realized + unrealized PnL cùng fees/funding theo policy thống nhất.
- High-volatility giảm risk budget (baseline tối đa 50% mức bình thường); volatility cực đoan thì reject.
- Spot SHORT không hợp lệ.
- Futures SHORT hợp lệ nếu strategy, margin và risk gate cho phép.
- Không đủ balance/equity, invalid stop/entry, R:R thấp, dữ liệu stale hoặc trạng thái account không nhất quán thì reject.
- Cần lock/reserve atomically để hai quyết định đồng thời không vượt risk limit.

Trạng thái điều khiển:

- `ACTIVE`: có thể xử lý pipeline nếu mọi gate đều pass.
- `PAUSED`: không mở giao dịch mới; vẫn ingest/monitor/mark-to-market.
- `EMERGENCY_PAUSED`: chặn mọi hoạt động tạo trade mới do bất thường nghiêm trọng.

Risk Engine fail-closed khi:

- Data freshness/validation không đạt.
- Regime `UNKNOWN` hoặc `DISLOCATED`.
- AI unavailable, timeout, invalid schema hoặc context mismatch.
- DB, accounting hoặc critical dependency không khỏe.
- Account paused/emergency-paused.
- Vượt position count, open risk, daily loss hoặc các giới hạn khác.

## 9. Spot và Futures: ranh giới bắt buộc

Không gộp chúng thành một loại account duy nhất chỉ vì đều dùng USDT.

| Thành phần | Spot | USDⓈ-M Futures |
|---|---|---|
| Hướng lệnh ban đầu | Long-only | Long và Short |
| Vị thế | Asset inventory/cash | Contract position |
| Margin | Không có futures margin | Có margin/leverage |
| Funding | Không áp dụng | Có thể áp dụng |
| Liquidation | Không theo mô hình futures | Phải mô phỏng/giám sát |
| Accounting | Base/quote assets | Collateral, margin, realized/unrealized PnL |

Mỗi record tài chính và execution phải mang `market_type`; không suy luận ngầm market type từ symbol.

## 10. Data model và persistence

PostgreSQL là source of truth. Schema ban đầu dự kiến gồm các nhóm bảng:

- **Market:** `exchange_symbols`, `candles`, `data_stream_health`, `funding_rates`, `open_interest_snapshots`.
- **Analysis:** `feature_snapshots`, `market_regime_snapshots`, `analysis_runs`, `analysis_evidence`.
- **External evidence:** `news_items`, `sentiment_snapshots`, `onchain_snapshots`.
- **Strategy & AI:** `strategies`, `strategy_versions`, `ai_runs`, `ai_decisions`.
- **Risk & intent:** `risk_profiles`, `trade_intents`, `risk_checks`, `risk_events`.
- **Paper execution/accounting:** `paper_accounts`, `paper_orders`, `paper_fills`, `paper_positions`, `paper_ledger_entries`, `paper_account_snapshots`.
- **Learning/reporting:** `trade_journal`, `backtest_runs`, `backtest_results`, `daily_performance`.
- **Platform:** `audit_logs`, `system_events`, `processed_events`, `service_health`.

Các yêu cầu quan trọng:

- Idempotency cho ingestion và event handling.
- Unique constraints/indexes phù hợp với market_type/symbol/timeframe/timestamp.
- Transaction cho các nghiệp vụ ledger/accounting.
- Event processing theo kiểu at-least-once nhưng handler idempotent; cân nhắc transactional outbox.
- Không dùng Redis làm nơi duy nhất lưu order/position/ledger.
- Dùng Alembic migrations; SQL schema tham khảo không thay thế migration history.

## 11. Trading workflow end-to-end

```text
1. Ingest market data
2. Normalize + validate + freshness checks
3. Calculate technical features
4. Detect market regime
5. Build eligible strategy candidates deterministically
6. Assemble contextual/fundamental evidence
7. Create immutable analysis context snapshot
8. Call AI Analyst and validate structured response
9. Create TradeIntent only for valid LONG/SHORT decisions
10. Run deterministic Risk Engine
11. Reject and audit OR approve and reserve risk
12. Simulate order/fills through PaperExecutionAdapter
13. Update paper positions and ledger atomically
14. Write trade journal and performance events
15. Expose results through API/dashboard
```

Ở bất kỳ bước critical nào thất bại, hệ thống không được đi vòng để mở giao dịch. `WAIT` và `NO_TRADE` là kết quả bình thường, không phải lỗi.

## 12. API và vận hành

### 12.1 API baseline

- REST prefix: `/api/v1`.
- Base URL local: `http://127.0.0.1:8000`.
- WebSocket: `/api/v1/stream`.
- Nhóm endpoint: health/readiness/system/config; market data; analysis/regime; strategies; AI decisions; risk; paper accounts/orders/positions/ledger/journal; backtest; performance.
- Decimal trả về dưới dạng string; timestamp ISO 8601 UTC.
- Có pagination, idempotency và correlation ID.
- Không tạo generic exchange proxy, không expose endpoint điều khiển Binance private trading.
- Không có endpoint sửa balance trực tiếp hoặc bypass Risk Engine.

### 12.2 Local operations trên macOS

- Dùng Docker Compose cho PostgreSQL, Redis (nếu dùng) và backend workers.
- API bind `127.0.0.1`; không expose public mặc định.
- Cấu hình qua `.env`; `.env.example` chỉ chứa placeholder.
- Không commit API keys/secrets. Binance trading key không cần có ở giai đoạn đầu; AI provider key có thể tùy chọn tùy provider.
- Có startup/shutdown rõ ràng, migrations, health checks và graceful shutdown.
- Có quy trình backup/restore PostgreSQL.
- Reset paper account phải là thao tác rõ ràng, có xác nhận và audit; không được vô tình reset khi restart.
- Có hướng dẫn phục hồi ingestion sau disconnect và backfill dữ liệu bị thiếu.

## 13. Testing và tiêu chí chất lượng

Các lớp test:

1. **Unit:** indicators, regime rules, strategy eligibility, sizing, R:R, risk checks, accounting.
2. **Integration:** PostgreSQL transactions, migrations, event handling, Binance public adapter với fixtures/mocks.
3. **Contract:** Binance response normalization, LLM JSON schema, API schemas.
4. **Property-based:** invariants về quantity, rounding, balance/ledger conservation, risk caps.
5. **Concurrency:** simultaneous intents không vượt aggregate risk; duplicate events không tạo double fills/ledger.
6. **Replay:** tái chạy pipeline từ historical snapshots và tái tạo cùng kết quả trong cùng version.
7. **Backtest/paper simulation:** phí, slippage, funding, partial fills và gap handling.
8. **Safety tests:** không có private Binance trading endpoint, không có live execution adapter, không có đường bypass Risk Engine.

Điều kiện đạt baseline:

- Clean install từ README và `.env.example` chạy được bằng Docker Compose.
- Có migration mới và downgrade/backup strategy được ghi rõ.
- Fail-closed behavior được kiểm thử.
- Mọi paper fill và thay đổi account balance có ledger provenance.
- AI schema invalid hoặc timeout không tạo intent/order.
- Spot SHORT bị reject; Futures SHORT chỉ được xét nếu policy cho phép.
- Test được chạy thực tế trước khi ghi nhận pass; không tuyên bố pass nếu chưa chạy.

## 14. Roadmap triển khai

| Milestone | Phạm vi | Điều kiện hoàn thành |
|---|---|---|
| M0 — Foundation | Rà soát spec, repo structure, config, Docker, CI, logging | Local stack khởi động sạch; safety boundaries được enforce |
| M1 — Domain & persistence | Domain models, PostgreSQL, migrations, repositories | CRUD/domain invariants và migrations có test |
| M2 — Binance public data | REST backfill, WebSocket ingestion, normalization, health | BTCUSDT/ETHUSDT candles ổn định và recovery được |
| M3 — Analysis & regime | Features, multi-timeframe analysis, regime engine | Snapshot deterministic và có fixtures |
| M4 — Strategy registry | Strategy versioning, eligibility, adaptive selector | Chỉ candidate hợp lệ được chuyển sang AI |
| M5 — AI Analyst | Prompt/context assembly, provider adapter, schema validation | AI structured output; lỗi thì fail closed |
| M6 — Risk Engine | Risk profiles, sizing, reservations, veto/audit | Toàn bộ risk invariants pass |
| M7 — Paper execution/accounting | Orders, fills, positions, ledger, fees/funding | Ledger reconciliation pass; không có live adapter |
| M8 — Backtest & orchestration | Replay, backtest, paper orchestration | Metrics có thể tái lập và không look-ahead |
| M9 — API/dashboard/operations | REST, WebSocket, dashboard, monitoring, backup | Local operator theo dõi và điều khiển pause/resume |
| M10 — Paper validation | Chạy quan sát đủ dài, phân tích performance và failure modes | Có báo cáo validation, chưa bật live trading |

## 15. Cấu trúc repository đề xuất

```text
ai-crypto-trading/
├── README.md
├── AGENTS.md
├── pyproject.toml
├── docker-compose.yml
├── .env.example
├── alembic.ini
├── src/
│   └── app/
│       ├── domain/
│       │   ├── market/
│       │   ├── analysis/
│       │   ├── strategy/
│       │   ├── trading/
│       │   ├── risk/
│       │   └── portfolio/
│       ├── application/
│       │   ├── commands/
│       │   ├── queries/
│       │   ├── workflows/
│       │   └── event_handlers/
│       ├── ports/
│       ├── adapters/
│       │   ├── exchanges/binance/
│       │   ├── llm/
│       │   ├── persistence/postgres/
│       │   ├── cache/redis/
│       │   └── execution/paper/
│       ├── api/
│       ├── workers/
│       └── config/
├── migrations/
├── sql/
│   └── 001_initial_schema.sql
├── schemas/
│   └── ai_trade_decision.schema.json
├── docs/
│   ├── PRD.md
│   ├── ARCHITECTURE.md
│   ├── DATA_MODEL.md
│   ├── API_DESIGN.md
│   ├── TRADING_WORKFLOW.md
│   ├── RISK_POLICY.md
│   ├── AI_CONTRACT.md
│   ├── OPERATIONS.md
│   └── TEST_STRATEGY.md
├── tasks/
│   ├── IMPLEMENTATION_PLAN.md
│   ├── DECISIONS.md
│   └── CODEX_KICKOFF.md
└── tests/
    ├── unit/
    ├── integration/
    ├── contract/
    ├── property/
    ├── concurrency/
    └── fixtures/
```

Tên thư mục có thể điều chỉnh trong quá trình triển khai, nhưng không được làm mất ranh giới domain/application/ports/adapters.

## 16. Các điểm cần đặc biệt lưu ý khi hiện thực hóa

1. **Accounting integrity:** cập nhật fill, position, ledger và account snapshot phải có transaction hoặc cơ chế reconciliation đủ chặt.
2. **Market type consistency:** `SPOT` và `USD_M_FUTURES` phải nhất quán xuyên suốt symbol, candles, strategy, intent, risk, order, position và ledger.
3. **Event delivery:** dùng outbox/inbox hoặc cơ chế tương đương; assume event có thể được giao nhiều lần.
4. **Data leakage:** feature và regime tại thời điểm ra quyết định chỉ được dùng dữ liệu đã tồn tại ở thời điểm đó.
5. **Prompt injection:** news/external text chỉ là untrusted evidence; không được ghi đè system/developer instructions.
6. **Stale AI context:** response phải tham chiếu đúng context snapshot; nếu snapshot đã quá hạn thì không tạo intent.
7. **Futures simulation:** funding, fees, margin và liquidation assumptions phải được công bố rõ, tránh paper PnL quá lạc quan.
8. **No false confidence:** phải lưu model/provider/prompt version và đánh giá calibration trên dữ liệu độc lập trước khi diễn giải confidence như xác suất.
9. **Safety regression:** CI phải kiểm tra không xuất hiện private trading endpoint hoặc live execution code trong MVP.
10. **Scope discipline:** hoàn tất từng milestone, không nhảy sang live trading hoặc tự động hóa nâng cao khi nền tảng paper chưa đáng tin cậy.

## 17. Định nghĩa thành công của giai đoạn đầu

Giai đoạn đầu thành công khi hệ thống chạy ổn định trên máy local, tự thu thập và kiểm tra dữ liệu Binance public, tạo phân tích có thể truy vết, nhận diện regime, lựa chọn candidate phù hợp, nhận phản hồi AI theo schema, chặn được các tình huống rủi ro, mô phỏng giao dịch với accounting nhất quán, và tạo được báo cáo backtest/paper performance có thể tái lập.

**Không lấy số lệnh hoặc lợi nhuận paper trong một khoảng thời gian ngắn làm bằng chứng đủ để bật live trading.** Cần đánh giá robustness, drawdown, phí/slippage/funding, regime coverage, data quality và failure handling trước mọi bước mở rộng.

---

## Phụ lục A — Thuật ngữ nhanh

| Thuật ngữ | Ý nghĩa trong hệ thống |
|---|---|
| Market regime | Trạng thái thị trường như trend, range hoặc high volatility |
| Strategy eligibility | Kiểm tra deterministic xem strategy có được phép xét trong bối cảnh hiện tại không |
| AI Decision | Nhận định có cấu trúc do LLM tạo từ context snapshot |
| Trade Intent | Yêu cầu nội bộ chờ Risk Engine xét; chưa phải order |
| Risk Engine | Bộ kiểm soát rủi ro deterministic có quyền veto |
| Paper Execution | Mô phỏng order/fill, không gửi lệnh tới sàn |
| Ledger | Sổ cái ghi nhận mọi thay đổi tài chính trong paper account |
| Evidence | Dữ liệu/nguồn có timestamp và provenance hỗ trợ một nhận định |
| Fail closed | Khi không chắc chắn hoặc dependency lỗi thì chặn giao dịch mới |
| Source of truth | Nơi lưu trạng thái chuẩn; ở đây là PostgreSQL |

## Phụ lục B — Những giả định đang được chốt

- MVP chạy local một người vận hành; chưa cần multi-tenant.
- Binance public market data là nguồn exchange duy nhất ban đầu.
- BTCUSDT và ETHUSDT là hai symbol mở đầu.
- 15m/1h/4h/1d là timeframe chính.
- PostgreSQL là nguồn dữ liệu chuẩn; Redis chỉ là hạ tầng phụ trợ.
- LLM provider được trừu tượng hóa; có thể cấu hình provider tùy chọn.
- Paper-only là ranh giới an toàn bắt buộc cho giai đoạn đầu.
- Bất kỳ thay đổi nào đối với baseline risk phải được version hóa, kiểm thử và ghi audit.
