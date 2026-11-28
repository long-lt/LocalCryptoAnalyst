
# Trading Workflow Specification

- Version: 1.0
- Scope: Automated analysis and paper trading
- Markets: Binance Spot and USDⓈ-M Futures

---

## 1. Overview

Mỗi giao dịch mô phỏng phải đi qua một pipeline xác định, có thể truy vết và kiểm thử.

Pipeline tổng quát:

```text
Market Data
    |
    v
Data Validation
    |
    v
Technical Analysis
    |
    v
Market Regime Detection
    |
    v
Strategy Eligibility
    |
    v
AI Analysis
    |
    v
Trade Intent
    |
    v
Risk Engine
    |
    v
Paper Execution
    |
    v
Accounting
    |
    v
Performance Evaluation
```

Không module nào được phép bỏ qua bước Risk Engine.

## 2. Workflow Trigger

Pipeline có thể được kích hoạt bởi:

- Candle vừa đóng.
- Scheduled analysis.
- Data update event.
- Operator yêu cầu chạy phân tích.

Initial design ưu tiên candle-close analysis.

Không chạy một quyết định mới cho cùng một candle, symbol, market type, timeframe và strategy context nếu quyết định trước đó đã được xử lý, trừ khi có một workflow revision được định nghĩa rõ.

## 3. Step 1: Market Data Ingestion

Market Data Adapter lấy dữ liệu từ Binance public endpoints.

Dữ liệu có thể gồm:

- OHLCV candles.
- Mark price.
- Funding rate.
- Open interest.
- Exchange symbol metadata.
- Các public market events cần thiết.

Mỗi record phải có:

- Exchange.
- Market type.
- Symbol.
- Source timestamp.
- Ingestion timestamp.
- Source identifier.
- Validation state.

### Validation

Kiểm tra:

1. Timestamp hợp lệ.
2. Symbol nằm trong allowlist.
3. Giá lớn hơn zero.
4. OHLC logic hợp lệ.
5. Volume không âm.
6. Không bị duplicate.
7. Không thiếu candle trong khoảng cần thiết.
8. Dữ liệu chưa stale.
9. Candle đã đóng nếu workflow yêu cầu candle-close.

Dữ liệu không hợp lệ phải bị quarantine hoặc đánh dấu invalid.

Không được âm thầm sửa dữ liệu gốc.

## 4. Step 2: Data Quality Gate

Trước khi phân tích, kiểm tra:

- Market stream health.
- Latest closed candle.
- Data lag.
- Missing candles.
- Time synchronization.
- Required timeframe availability.
- Feature input completeness.

Kết quả:

- `PASS`
- `BLOCKED`

Nếu blocked:

- Không tạo trade intent.
- Ghi lại lý do.
- Phát event `MarketDataStale` hoặc `MarketDataInvalid`.
- Có thể tiếp tục thu thập dữ liệu và backfill.

Optional fundamental data có thể thiếu mà không nhất thiết chặn toàn bộ pipeline, nhưng phải được biểu diễn là unavailable.

Required technical data thiếu thì phải block.

## 5. Step 3: Technical Analysis

Tính feature theo timeframe.

Initial feature groups:

### Trend

- EMA.
- SMA.
- Trend slope.
- Higher highs / lower lows.
- Market structure.

### Momentum

- RSI.
- MACD.
- Rate of change.
- Momentum divergence candidates.

### Volatility

- ATR.
- Bollinger Band width.
- Realized volatility.
- Volatility expansion/contraction.

### Volume

- Volume moving average.
- Relative volume.
- Volume breakout.
- Volume confirmation.

### Price Structure

- Support/resistance candidates.
- Recent swing highs/lows.
- Breakout levels.
- Pullback zones.

Mỗi feature phải lưu:

- Value.
- Feature version.
- Input candle references.
- Calculation timestamp.
- Quality status.

Không dùng dữ liệu tương lai trong tính toán tại thời điểm quyết định.

## 6. Step 4: Multi-Timeframe Context

Initial timeframes:

- 15m.
- 1h.
- 4h.
- 1d.

Vai trò tham khảo:

| Timeframe | Purpose |
|---|---|
| 15m | Entry context |
| 1h | Short-term structure |
| 4h | Main trend and regime |
| 1d | Higher-timeframe context |

Quy tắc:

- Không bắt buộc mọi timeframe phải cùng hướng.
- Xác định timeframe chính cho từng strategy.
- Ghi nhận xung đột giữa các timeframe.
- Không tự tạo dữ liệu khi timeframe chưa đủ candles.
- Xung đột lớn phải làm giảm eligibility hoặc dẫn tới NO_TRADE theo strategy rules.

## 7. Step 5: Market Regime Detection

Regime detector phân loại:

- `TRENDING_UP`
- `TRENDING_DOWN`
- `RANGE`
- `HIGH_VOLATILITY`
- `DISLOCATED`
- `UNKNOWN`

Mỗi kết quả cần có:

- Regime.
- Detector version.
- Evidence.
- Relevant features.
- Confidence/score theo định nghĩa của detector.
- Observation timestamp.

### Default behavior

| Regime | Default strategy behavior |
|---|---|
| TRENDING_UP | Trend following, pullback, qualified breakout |
| TRENDING_DOWN | Short-capable Futures strategies; Spot stays long-only |
| RANGE | Range strategy; mean reversion only if eligible |
| HIGH_VOLATILITY | Restrictive eligibility and reduced risk |
| DISLOCATED | NO_TRADE |
| UNKNOWN | NO_TRADE |

Regime không tự quyết định giao dịch.

Strategy eligibility vẫn phải được kiểm tra riêng.

## 8. Step 6: Fundamental Evidence Aggregation

Thu thập nếu có:

- News.
- Sentiment.
- On-chain.
- Macro.
- Funding rate.
- Open interest.

Mỗi evidence phải được đánh giá:

- Source reliability.
- Event timestamp.
- Ingestion delay.
- Data completeness.
- Relevance to symbol.
- Whether evidence is stale.

Không sử dụng headline chưa xác minh như lý do duy nhất để tạo trade intent.

Nếu hai nguồn mâu thuẫn, phải lưu cả hai và ghi nhận xung đột.

Không biến missing evidence thành neutral evidence.

## 9. Step 7: Strategy Eligibility

Strategy Engine lấy danh sách strategy versions đang được bật.

Mỗi candidate phải vượt qua:

1. Supported market type.
2. Supported regime.
3. Required feature availability.
4. Data freshness.
5. Entry condition.
6. Risk/reward feasibility.
7. Strategy-specific filters.
8. Symbol allowlist.

Output:

```json
{
  "strategy_key": "trend_following",
  "strategy_version": "1.0.0",
  "eligible": true,
  "reason_codes": [],
  "supporting_factors": [
    "TREND_CONFIRMED",
    "MOMENTUM_ALIGNED"
  ]
}
```

Candidate không hợp lệ không được đưa vào danh sách AI có thể xếp hạng.

Nếu không có candidate eligible, kết thúc bằng `NO_TRADE`.

## 10. Step 8: Strategy Candidate Ranking

Deterministic ranking có thể dựa trên:

- Regime fit.
- Signal quality.
- Multi-timeframe alignment.
- Volatility suitability.
- Historical performance context.
- Current portfolio exposure.

AI có thể hỗ trợ giải thích hoặc xếp hạng các candidate đã eligible.

AI không thể:

- Thêm strategy mới.
- Bật strategy đang disabled.
- Thay đổi eligibility.
- Bỏ qua strategy-specific restrictions.
- Chọn candidate không có trong input.

## 11. Step 9: AI Context Builder

Context Builder tạo một snapshot có giới hạn và truy vết được.

Input bao gồm:

- Symbol.
- Market type.
- Current market snapshot.
- Closed candle references.
- Technical features.
- Multi-timeframe summary.
- Market regime.
- Eligible strategy candidates.
- Fundamental evidence.
- Data quality status.
- Current paper positions.
- Risk constraints.
- Context timestamp.

Context phải tránh:

- Future data.
- Duplicate evidence.
- Unbounded news payloads.
- Unverified values.
- Hidden execution capabilities.

Persist context reference hoặc snapshot đủ để tái tạo AI analysis.

## 12. Step 10: AI Analysis

AI chỉ thực hiện phân tích.

Output actions:

- `LONG`
- `SHORT`
- `WAIT`
- `NO_TRADE`

AI phải cung cấp:

- Direction.
- Entry zone.
- Stop-loss.
- Take-profit.
- Supporting evidence.
- Conflicting evidence.
- Invalidation conditions.
- Risk notes.
- Time horizon.
- Confidence score.

### AI validation

Kiểm tra:

1. JSON hợp lệ.
2. JSON Schema hợp lệ.
3. Action hợp lệ.
4. Symbol khớp context.
5. Market type khớp context.
6. Direction phù hợp với action.
7. Strategy reference nằm trong eligible candidates.
8. Giá trị numeric hợp lệ.
9. Stop-loss hợp lệ theo direction.
10. Không chứa symbol ngoài allowlist.
11. Không yêu cầu thực thi hành động ngoài phạm vi.

Output không hợp lệ bị reject.

Không sửa output sai theo cách tự suy đoán.

### AI failure

Nếu provider lỗi hoặc timeout:

- Ghi ai_run status.
- Ghi lỗi.
- Không tạo executable trade intent.
- Không tự thay bằng quyết định LONG hoặc SHORT.

## 13. Step 11: Trade Intent Creation

Chỉ tạo trade intent khi:

- AI action là LONG hoặc SHORT.
- AI output hợp lệ.
- Candidate strategy vẫn eligible.
- Context chưa hết hạn.
- Symbol nằm trong allowlist.
- Market type hợp lệ.

`WAIT` và `NO_TRADE` chỉ được lưu thành decision, không tạo executable trade intent.

Trade intent chứa đề xuất giao dịch, chưa phải order.

## 14. Step 12: Risk Engine

Risk Engine nhận:

- Trade intent.
- Current paper account state.
- Open positions.
- Open orders.
- Latest market data.
- Risk profile version.
- Daily PnL.
- Strategy metadata.

Risk Engine kiểm tra toàn bộ risk policy.

Kết quả:

- `ACCEPTED`
- `REJECTED`

Mỗi kết quả phải lưu:

- Risk profile version.
- Calculated quantity.
- Estimated risk.
- Rejection codes.
- Check details.
- Timestamp.

Chỉ `ACCEPTED` mới được tiếp tục.

## 15. Step 13: Paper Order Creation

Sau khi Risk Engine accept:

1. Recheck account state.
2. Recheck idempotency.
3. Validate exchange symbol filters.
4. Validate quantity and notional.
5. Convert trade intent into paper order.
6. Persist order and outbox event transactionally.

Paper execution phải dùng adapter riêng.

Không gọi Binance order endpoints.

## 16. Step 14: Paper Fill Simulation

Initial fill model:

### Market Orders

Fill price dựa trên:

- Latest eligible market price.
- Bid/ask nếu có.
- Configured slippage model.
- Data timestamp.
- Liquidity assumptions.

Nếu không có bid/ask hoặc dữ liệu phù hợp, sử dụng conservative fallback model được cấu hình và ghi rõ model version.

### Limit Orders

Không fill chỉ vì candle high/low chạm limit một cách thiếu kiểm chứng.

Fill model phải xác định:

- Price touch condition.
- Execution ordering assumption.
- Partial fill assumption.
- Queue position assumption.
- Volume constraint.

Backtest và paper execution phải dùng fill model có version.

### Fill Accounting

Khi fill:

- Tính fee.
- Ghi immutable fill.
- Cập nhật order.
- Cập nhật position.
- Ghi ledger.
- Cập nhật account state.

Các thay đổi tài chính liên quan phải nằm trong transaction boundary phù hợp.

## 17. Step 15: Position Management

Theo dõi:

- Entry price.
- Quantity.
- Mark price.
- Stop-loss.
- Take-profit.
- Unrealized PnL.
- Realized PnL.
- Fees.
- Funding.
- Position age.
- Invalidation conditions.

Position management phải tiếp tục hoạt động ngay cả khi tạo trade mới đã bị pause.

### Exit Conditions

- Stop-loss.
- Take-profit.
- Strategy exit.
- Regime invalidation.
- Operator close.
- Risk emergency procedure.

Exit phải đi qua paper execution và accounting.

## 18. Step 16: Performance Evaluation

Sau khi position đóng:

- Tạo trade journal.
- Tính net PnL.
- Tính realized R multiple.
- Phân loại strategy.
- Gắn regime tại thời điểm entry.
- Ghi exit reason.
- Ghi slippage và fees.
- Ghi dữ liệu tham chiếu.

Không đánh giá strategy chỉ bằng một giao dịch.

## 19. Idempotency and Duplicate Prevention

Các workflow sau phải có idempotency:

- Candle ingestion.
- Feature generation.
- Regime snapshot generation.
- AI analysis request.
- Trade intent creation.
- Paper order creation.
- Fill processing.
- Ledger mutation.

Use deterministic business keys khi phù hợp.

Ví dụ analysis key:

`exchange + market_type + symbol + timeframe + candle_open_time + workflow_version`

Không dùng timestamp hiện tại làm cách duy nhất để chống duplicate.

## 20. Correlation and Traceability

Một quyết định phải truy vết xuyên suốt bằng correlation ID.

```text
Market Event
    |
    v
Analysis Run
    |
    v
AI Run
    |
    v
AI Decision
    |
    v
Trade Intent
    |
    v
Risk Check
    |
    v
Paper Order
    |
    v
Paper Fill
    |
    v
Position
    |
    v
Trade Journal
```

Mỗi bước cần ghi trạng thái và lỗi tương ứng.

## 21. Workflow Pause Behavior

Khi trading bị pause:

- Không tạo trade intent mới cho execution.
- Không tạo paper order mở mới.
- Vẫn thu thập dữ liệu.
- Vẫn phân tích nếu cấu hình cho phép.
- Vẫn theo dõi vị thế đang mở.
- Vẫn xử lý stop-loss/take-profit trong paper simulation.
- Vẫn ghi audit và performance.

Pause không đồng nghĩa đóng toàn bộ positions.

## 22. Recovery

Sau khi service restart:

1. Load account state từ PostgreSQL.
2. Kiểm tra order và fill consistency.
3. Reconcile positions với ledger.
4. Kiểm tra pending outbox events.
5. Kiểm tra data freshness.
6. Kiểm tra worker heartbeat.
7. Chỉ resume workflows khi dependencies healthy.

Không tự động resume trading sau một lỗi nghiêm trọng nếu chưa đạt điều kiện an toàn.

## 23. Workflow Acceptance Tests

Tối thiểu cần kiểm thử:

- Valid market data tạo feature snapshot.
- Stale data không tạo trade intent.
- UNKNOWN regime tạo NO_TRADE.
- DISLOCATED regime tạo NO_TRADE.
- Không có eligible strategy thì không gọi execution.
- Invalid AI JSON bị reject.
- AI provider timeout không tạo trade.
- Risk rejection không tạo paper order.
- Risk acceptance cho phép paper order.
- Duplicate event không tạo duplicate fill.
- Duplicate fill không cập nhật ledger hai lần.
- Pause chặn order mới.
- Pause không ngăn quản lý vị thế hiện có.
- Restart không làm mất accounting state.
