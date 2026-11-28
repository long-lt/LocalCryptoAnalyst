
# Product Requirements Document (PRD)

# AI Crypto Trading System

- Document version: 1.0
- Status: Initial specification
- Product type: Local trading analysis and paper trading system
- Exchange: Binance
- Markets: Spot and USDⓈ-M Futures

---

## 1. Product Vision

Xây dựng một hệ thống AI Crypto Trading có khả năng theo dõi thị trường, phân tích dữ liệu, nhận diện trạng thái thị trường, lựa chọn chiến lược phù hợp, đánh giá cơ hội giao dịch và quản lý rủi ro một cách có hệ thống.

Hệ thống không chỉ đưa ra tín hiệu BUY hoặc SELL.

Nó phải giải thích được:

- Thị trường hiện tại đang ở trạng thái nào?
- Dữ liệu nào hỗ trợ nhận định đó?
- Chiến lược nào phù hợp với trạng thái thị trường?
- Cơ hội giao dịch nào đáp ứng điều kiện?
- Điều gì sẽ làm nhận định mất hiệu lực?
- Mức rủi ro của giao dịch là bao nhiêu?
- Vì sao một giao dịch được chấp nhận hoặc từ chối?
- Hiệu quả của quyết định được đánh giá ra sao sau khi kết thúc?

Mục tiêu là xây dựng một hệ thống có thể kiểm chứng, truy vết và cải tiến dựa trên dữ liệu.

## 2. Product Goals

### 2.1 Primary Goals

1. Thu thập dữ liệu thị trường từ Binance.
2. Hỗ trợ Spot và USDⓈ-M Futures.
3. Phân tích kỹ thuật đa khung thời gian.
4. Nhận diện market regime.
5. Kết hợp dữ liệu fundamental khi có nguồn đáng tin cậy.
6. Chọn chiến lược thích nghi với market regime.
7. Dùng AI để phân tích và giải thích cơ hội.
8. Dùng Risk Engine độc lập để kiểm soát rủi ro.
9. Mô phỏng giao dịch bằng paper execution.
10. Đo lường hiệu quả chiến lược và chất lượng nhận định.
11. Cung cấp API và dashboard để theo dõi hệ thống.

### 2.2 Secondary Goals

- Có khả năng mở rộng thêm exchange khác.
- Có thể bổ sung nhiều AI providers.
- Có thể bổ sung nhiều data providers.
- Có thể bổ sung đồng bộ dữ liệu hoặc giao diện từ xa trong tương lai.
- Có thể đánh giá nhiều chiến lược song song.

Các mục tiêu thứ cấp không được làm phức tạp quá mức phiên bản đầu.

## 3. Non-Goals

Không thuộc phạm vi phiên bản đầu:

- Live trading.
- Binance private account APIs.
- Binance order placement.
- Binance Testnet execution.
- Quản lý tài sản thật.
- Quản lý API trading keys.
- Tự động tối ưu chiến lược bằng reinforcement learning.
- Tự sửa đổi code hoặc tự triển khai chiến lược.
- Social trading.
- Copy trading.
- Multi-user SaaS.
- Hỗ trợ nhiều sàn ngay từ đầu.

## 4. Target User

Người sử dụng chính là một cá nhân vận hành hệ thống trên máy macOS.

Yêu cầu:

- Có thể chạy toàn bộ hệ thống local.
- Có thể theo dõi hoạt động từ dashboard.
- Có thể kiểm tra từng quyết định giao dịch.
- Có thể dừng hệ thống nhanh chóng.
- Có thể xem lịch sử phân tích và giao dịch.
- Có thể điều chỉnh cấu hình thông qua giao diện hoặc cấu hình được kiểm soát.

Phiên bản đầu không cần hệ thống phân quyền nhiều người dùng.

## 5. Supported Markets

### 5.1 Binance Spot

Initial behavior:

- Long-only.
- Không short.
- Không margin.
- Mô phỏng mua và bán tài sản Spot.
- Theo dõi base asset và quote asset balances.
- Tính phí giao dịch.
- Tính realized và unrealized PnL.

### 5.2 Binance USDⓈ-M Futures

Initial behavior:

- Hỗ trợ paper long và short.
- Initial leverage: 1x.
- Theo dõi position side.
- Tính trading fees.
- Mô phỏng funding payments khi có dữ liệu.
- Theo dõi mark price.
- Ước tính liquidation risk.
- Tách biệt hoàn toàn với Spot accounting.

Không được gộp số dư Spot và Futures thành một tài khoản kế toán.

## 6. Initial Trading Universe

Symbols:

- BTCUSDT
- ETHUSDT

Timeframes:

- 15m
- 1h
- 4h
- 1d

Optional:

- 5m

Hệ thống phải sử dụng symbol allowlist.

Việc thêm symbol mới cần thông qua cấu hình được xác thực, không để AI tự thêm symbol.

## 7. Functional Requirements

### FR-01: Market Data Ingestion

Hệ thống phải:

- Lấy historical candles.
- Nhận public market-data streams.
- Hỗ trợ Spot và USDⓈ-M Futures.
- Chuẩn hóa dữ liệu.
- Lưu dữ liệu vào PostgreSQL.
- Phát hiện dữ liệu thiếu hoặc trùng.
- Theo dõi độ trễ ingestion.
- Theo dõi kết nối exchange.
- Phát hiện dữ liệu stale.
- Có cơ chế reconnect và backfill.

Mỗi record phải lưu source timestamp và ingestion timestamp.

### FR-02: Technical Analysis

Hệ thống phải tính toán các nhóm feature:

- Trend.
- Momentum.
- Volatility.
- Volume.
- Support/resistance.
- Market structure.
- Breakout conditions.
- Pullback conditions.
- Mean-reversion conditions.

Các feature phải có version hoặc metadata đủ để tái tạo kết quả.

### FR-03: Market Regime Detection

Hệ thống phải phân loại thị trường thành:

- `TRENDING_UP`
- `TRENDING_DOWN`
- `RANGE`
- `HIGH_VOLATILITY`
- `DISLOCATED`
- `UNKNOWN`

Regime detection phải dựa trên các quy tắc có thể kiểm thử.

`DISLOCATED` và `UNKNOWN` mặc định không được phép tạo trade intent mới.

### FR-04: Fundamental Analysis

Hệ thống có thể tích hợp:

- News.
- Market sentiment.
- On-chain metrics.
- Macro events.
- Futures funding rate.
- Open interest.
- Liquidation data nếu có nguồn phù hợp.

Mỗi provider phải có interface riêng.

Dữ liệu phải có:

- Source.
- Timestamp.
- Ingestion time.
- Confidence hoặc quality metadata nếu provider cung cấp.
- Validation status.

Nếu dữ liệu không có, hệ thống phải ghi nhận là unavailable, không được tự tạo dữ liệu thay thế.

### FR-05: Strategy Registry

Hệ thống phải hỗ trợ registry cho chiến lược.

Chiến lược ban đầu:

1. Trend following.
2. Pullback.
3. Breakout.
4. Mean reversion.

Mỗi chiến lược phải khai báo:

- Strategy ID.
- Version.
- Supported market types.
- Supported regimes.
- Required features.
- Entry conditions.
- Exit conditions.
- Stop-loss logic.
- Take-profit logic.
- Invalidating conditions.

### FR-06: Adaptive Strategy Selection

Hệ thống phải:

1. Xác định market regime.
2. Lấy danh sách chiến lược tương thích.
3. Kiểm tra dữ liệu đầu vào.
4. Kiểm tra điều kiện eligibility.
5. Loại bỏ chiến lược không phù hợp.
6. Xếp hạng các candidate hợp lệ.
7. Ghi lại lý do chọn hoặc loại bỏ.

Deterministic rules là cơ sở quyết định eligibility.

AI chỉ được rank hoặc giải thích candidate đã hợp lệ.

### FR-07: AI Analyst

AI phải nhận một context có cấu trúc, gồm:

- Market data summary.
- Technical features.
- Market regime.
- Eligible strategies.
- Fundamental evidence.
- Data quality information.
- Current paper positions.
- Existing risk constraints.

AI phải trả về structured output.

Các action được phép:

- `LONG`
- `SHORT`
- `WAIT`
- `NO_TRADE`

AI phải cung cấp:

- Symbol.
- Market type.
- Direction.
- Suggested entry zone.
- Stop-loss.
- Take-profit levels.
- Invalidation conditions.
- Supporting evidence.
- Conflicting evidence.
- Risks.
- Time horizon.
- Confidence score.
- Reasoning summary.

Confidence score nằm trong khoảng 0–100 và không được hiểu là xác suất thành công đã hiệu chuẩn.

AI không được đặt lệnh hoặc điều khiển Risk Engine.

### FR-08: Risk Engine

Risk Engine phải kiểm tra:

- Market data freshness.
- Symbol allowlist.
- Market type.
- Strategy eligibility.
- Entry validity.
- Stop-loss validity.
- Position sizing.
- Per-trade risk.
- Aggregate open risk.
- Daily loss.
- Maximum open positions.
- Minimum risk/reward.
- Available paper balance.
- Duplicate trade intents.
- System health.

Risk Engine có quyền veto bất kỳ trade intent nào.

### FR-09: Paper Execution

Hệ thống phải:

- Mô phỏng order lifecycle.
- Mô phỏng fills.
- Tính trading fees.
- Theo dõi positions.
- Tính realized PnL.
- Tính unrealized PnL.
- Theo dõi balances.
- Lưu ledger entries.
- Hỗ trợ pause và resume.
- Ghi audit logs.

Không được giả định tất cả market orders đều fill tại giá yêu cầu.

Fill model phải được định nghĩa rõ và kiểm thử.

### FR-10: Backtesting

Hệ thống phải hỗ trợ:

- Historical backtesting.
- Strategy-level metrics.
- Regime-level metrics.
- Fee modeling.
- Slippage modeling.
- Equity curve.
- Maximum drawdown.
- Win rate.
- Profit factor.
- Average R multiple.
- Trade duration.

Backtest phải tránh look-ahead bias và survivorship bias trong phạm vi dữ liệu được hỗ trợ.

### FR-11: Performance Analytics

Theo dõi:

- Total trades.
- Winning trades.
- Losing trades.
- Win rate.
- Net PnL.
- Gross PnL.
- Fees.
- Funding costs.
- Profit factor.
- Maximum drawdown.
- Average R.
- Strategy performance.
- Market regime performance.
- Symbol performance.

### FR-12: Monitoring and Controls

Dashboard/API phải hiển thị:

- Exchange connectivity.
- Data freshness.
- Worker status.
- AI provider status.
- Database status.
- Redis status.
- Paper account status.
- Current positions.
- Open orders.
- Recent decisions.
- Risk events.
- Performance metrics.

Controls:

- Pause new trades.
- Resume new trades.
- Close paper position.
- Cancel paper order.
- Reset paper account, có xác nhận rõ ràng và audit log.

## 8. Initial Risk Configuration

Giá trị mặc định cho paper trading:

| Parameter | Default |
|---|---:|
| Risk per trade | 0.25% equity |
| Aggregate open risk | 1.00% equity |
| Daily loss pause | 1.50% equity |
| Maximum open positions | 3 |
| Minimum R:R | 1.5 |
| Futures leverage | 1x |
| Martingale | Disabled |
| Averaging down | Disabled |

Risk configuration phải được version hóa.

Mọi thay đổi cấu hình phải được audit.

## 9. User Experience Requirements

Giao diện cần ưu tiên khả năng quan sát và kiểm soát.

Các màn hình chính:

1. Overview dashboard.
2. Market watchlist.
3. Market regime.
4. Technical analysis.
5. AI decisions.
6. Strategy performance.
7. Paper account.
8. Open positions.
9. Orders and fills.
10. Risk monitor.
11. Backtesting.
12. System health.
13. Settings.

Mỗi AI decision phải có thể xem lại dữ liệu đầu vào và lý do Risk Engine chấp nhận hoặc từ chối.

## 10. Non-Functional Requirements

### Reliability

- Worker có thể reconnect.
- Job có thể retry có kiểm soát.
- Event processing phải xử lý duplicate.
- Accounting operations phải có transaction boundary.
- Failure quan trọng phải được ghi log.

### Performance

- Không đặt latency target cứng trước khi có benchmark.
- Market data ingestion không được bị chặn bởi LLM response.
- AI analysis chạy bất đồng bộ.
- Dashboard không được truy vấn toàn bộ time-series dữ liệu không giới hạn.

### Security

- API mặc định bind `127.0.0.1`.
- Không lưu trading credentials.
- Không log secrets.
- Không expose database hoặc Redis ra public network.
- Không có live trading endpoints.

### Auditability

Mỗi quyết định phải truy vết được:

- Market snapshot.
- Feature snapshot.
- Regime snapshot.
- Strategy version.
- AI model/provider.
- AI prompt/schema version.
- Risk profile version.
- Risk result.
- Paper execution result.

## 11. Acceptance Criteria

Phiên bản đầu được xem là đạt yêu cầu khi:

1. Kết nối được Binance public market data.
2. Thu thập và lưu candles cho symbol/timeframe được cấu hình.
3. Phát hiện được stale hoặc invalid data.
4. Tính được technical features.
5. Phân loại được market regimes.
6. Chọn được strategy candidates theo regime.
7. AI trả về output đúng schema hoặc bị từ chối.
8. Risk Engine có thể accept/reject trade intent độc lập.
9. Paper execution tạo được orders và fills theo fill model.
10. Spot và Futures accounting được tách biệt.
11. PnL và fees được tính bằng Decimal.
12. Có audit log cho quyết định và giao dịch mô phỏng.
13. Có backtest cơ bản.
14. Có dashboard/API quan sát trạng thái.
15. Không có đường thực thi lệnh thật.
16. Các safety-critical tests đều pass.

## 12. Success Metrics

Các chỉ số đánh giá sản phẩm:

- Data ingestion completeness.
- Data freshness.
- Worker uptime.
- Invalid AI response rate.
- Risk rejection rate.
- Duplicate trade intent rate.
- Paper accounting reconciliation errors.
- Backtest reproducibility.
- Strategy performance by regime.
- Maximum drawdown.
- Net PnL after modeled fees and slippage.

Không đánh giá hệ thống chỉ bằng win rate hoặc lợi nhuận ngắn hạn.

## 13. Release Strategy

### Phase 1: Foundation

- Project structure.
- Configuration.
- Database.
- Logging.
- Health checks.

### Phase 2: Market Data

- Binance public REST.
- Binance public WebSocket.
- Historical backfill.
- Data validation.

### Phase 3: Analysis

- Technical features.
- Market regime detection.
- Fundamental provider interfaces.

### Phase 4: Strategy

- Strategy registry.
- Eligibility rules.
- Adaptive selection.

### Phase 5: AI Analyst

- Context builder.
- Structured output.
- Schema validation.
- Provider abstraction.

### Phase 6: Risk and Paper Execution

- Risk Engine.
- Position sizing.
- Paper orders.
- Fills.
- Ledger.
- Accounting.

### Phase 7: Backtesting and Analytics

- Backtest engine.
- Performance metrics.
- Regime analytics.

### Phase 8: API and Dashboard

- REST API.
- WebSocket updates.
- Monitoring.
- Operator controls.

### Phase 9: Paper Validation

- Continuous paper trading.
- Reconciliation.
- Failure testing.
- Strategy evaluation.
- Release candidate review.

## 14. Future Considerations

Các hướng phát triển có thể xem xét sau khi phiên bản paper trading ổn định:

- Family account synchronization.
- Additional exchanges.
- More data providers.
- Advanced portfolio allocation.
- Strategy parameter optimization.
- Advanced market microstructure analysis.
- Live trading as a separately specified and explicitly approved product phase.

Không tự động triển khai các hạng mục này trong phiên bản đầu.
