
# Risk Management Policy

- Version: 1.0
- Scope: Paper trading
- Markets: Binance Spot and USDⓈ-M Futures
- Authority: Deterministic Risk Engine

---

## 1. Purpose

Risk Engine là lớp kiểm soát bắt buộc trước khi bất kỳ trade intent nào được chuyển thành paper order.

Mục tiêu:

- Hạn chế tổn thất mô phỏng.
- Giới hạn exposure.
- Ngăn giao dịch khi dữ liệu không đáng tin cậy.
- Ngăn AI tạo ra quyết định vượt quá phạm vi.
- Kiểm soát rủi ro theo tài khoản và danh mục.
- Bảo đảm mọi quyết định accept/reject có thể giải thích và audit.

Risk Engine không phải LLM.

Risk Engine không được để AI tự thay đổi quy tắc.

## 2. Authority Model

Thứ tự quyền hạn:

1. System safety controls.
2. Risk Engine.
3. Strategy eligibility rules.
4. AI Analyst.
5. Market signal generation.

AI có thể đề xuất một giao dịch.

Strategy Engine xác định candidate có hợp lệ hay không.

Risk Engine quyết định trade intent có được phép đi tiếp hay không.

Paper Execution chỉ xử lý trade intent đã được Risk Engine chấp nhận.

Không module nào được bypass Risk Engine.

## 3. Initial Risk Profile

Các giá trị khởi đầu:

| Parameter | Default |
|---|---:|
| Risk per trade | 0.25% equity |
| Aggregate open risk | 1.00% equity |
| Daily loss pause | 1.50% equity |
| Maximum open positions | 3 |
| Minimum risk/reward | 1.5 |
| Futures leverage | 1x |
| Martingale | Disabled |
| Averaging down | Disabled |

Các giá trị phải được lưu trong versioned risk profile.

Mọi thay đổi phải:

- Có actor.
- Có timestamp.
- Có before/after state.
- Có audit record.
- Có lý do.

Không cho AI sửa các thông số này.

## 4. Risk Evaluation Pipeline

```text
Trade Intent
    |
    v
Validate Schema and Identity
    |
    v
Validate Market Data
    |
    v
Validate Symbol Allowlist
    |
    v
Validate Strategy Eligibility
    |
    v
Validate Entry and Stop Loss
    |
    v
Calculate Position Size
    |
    v
Validate Risk/Reward
    |
    v
Validate Available Balance
    |
    v
Validate Aggregate Exposure
    |
    v
Validate Daily Loss
    |
    v
Validate Position Limits
    |
    v
Final Risk Decision
    |
    +---- REJECTED
    |
    +---- ACCEPTED
```

Mọi bước đều phải pass.

Nếu không thể xác định một điều kiện bắt buộc, kết quả là REJECTED.

## 5. Fail-Closed Conditions

Risk Engine phải reject khi:

- Required market data stale.
- Required market data invalid.
- Required candle chưa đóng.
- Symbol không nằm trong allowlist.
- Market type không được hỗ trợ.
- Strategy không eligible.
- AI output invalid.
- AI action là WAIT hoặc NO_TRADE.
- Entry price không hợp lệ.
- Stop-loss không hợp lệ.
- Quantity không tính được.
- Available balance không đủ.
- Risk vượt giới hạn.
- Daily loss threshold đã chạm.
- Position count vượt giới hạn.
- Database state không nhất quán.
- Account không active.
- Trading đang paused.
- Required dependencies unhealthy.
- Risk profile không tồn tại hoặc không hợp lệ.

Không được tự bỏ qua lỗi để tiếp tục giao dịch.

## 6. Equity Definition

Risk Engine cần một định nghĩa equity thống nhất.

### Spot

Spot equity được tính từ:

- Quote asset balance.
- Base asset holdings quy đổi theo mark/reference prices.
- Các tài sản khác nếu hệ thống hỗ trợ valuation đáng tin cậy.

Phiên bản đầu nên giới hạn account valuation trong tài sản được hỗ trợ và quy đổi về quote asset.

### USDⓈ-M Futures

Futures equity dựa trên:

- Wallet balance.
- Unrealized PnL.
- Funding adjustments.
- Fees và các accounting entries liên quan.

Không cộng Spot balances vào Futures equity.

### Conservative Valuation

Nếu thiếu giá quy đổi cho tài sản cần định giá:

- Mark account valuation as incomplete.
- Block new trades nếu giá trị đó ảnh hưởng tới risk calculation.
- Không giả định giá trị bằng zero hoặc một giá trị tự tạo.

## 7. Position Sizing

### 7.1 Risk Budget

Công thức:

```text
risk_budget = account_equity * risk_per_trade_pct
```

Ví dụ:

```text
equity = 10,000 USDT
risk_per_trade = 0.25%

risk_budget = 25 USDT
```

Đây là ngân sách rủi ro dự kiến nếu stop-loss được thực hiện theo giả định mô phỏng.

Không phải mức lỗ được bảo đảm tối đa.

### 7.2 Spot Long Position

Với:

- `entry_price`
- `stop_price`
- `risk_budget`

Khoảng cách rủi ro trên mỗi đơn vị:

```text
risk_per_unit = entry_price - stop_price
```

Điều kiện:

```text
entry_price > stop_price > 0
```

Quantity:

```text
quantity = risk_budget / risk_per_unit
```

Notional:

```text
notional = quantity * entry_price
```

Sau đó phải kiểm tra:

- Available quote balance.
- Trading fees.
- Tick size.
- Step size.
- Minimum quantity.
- Minimum notional.
- Maximum quantity.
- Aggregate risk.

### 7.3 Futures Long

```text
risk_per_unit = entry_price - stop_price
quantity = risk_budget / risk_per_unit
```

Điều kiện:

```text
entry_price > stop_price > 0
```

### 7.4 Futures Short

```text
risk_per_unit = stop_price - entry_price
quantity = risk_budget / risk_per_unit
```

Điều kiện:

```text
stop_price > entry_price > 0
```

### 7.5 Quantity Normalization

Sau khi tính quantity:

1. Round down theo step size.
2. Validate minimum quantity.
3. Validate maximum quantity.
4. Validate minimum notional.
5. Recalculate risk sau rounding.
6. Reject nếu quantity bằng zero hoặc vượt risk budget.

Không round up quantity để đạt minimum notional.

Nếu minimum notional yêu cầu vượt risk budget, reject.

### 7.6 Additional Cost Allowance

Risk calculation phải tính hoặc dự phòng:

- Entry fee.
- Exit fee.
- Expected slippage.
- Funding costs đối với Futures khi áp dụng.

Nếu không có mô hình chi phí đáng tin cậy, phải dùng conservative configured assumptions hoặc reject.

## 8. Risk/Reward Validation

Với Long:

```text
reward = take_profit - entry
risk = entry - stop_loss
```

Với Short:

```text
reward = entry - take_profit
risk = stop_loss - entry
```

Risk/reward:

```text
rr = reward / risk
```

Yêu cầu mặc định:

```text
rr >= 1.5
```

Nếu có nhiều take-profit levels:

- Dùng weighted expected reward theo exit plan đã xác định.
- Không tự giả định toàn bộ quantity đóng tại target tốt nhất.
- Ghi lại cách tính trong risk check.

Nếu stop-loss hoặc take-profit không hợp lệ, reject.

## 9. Aggregate Open Risk

Tổng open risk phải được tính từ các positions và orders có thể tạo exposure.

```text
aggregate_open_risk =
    sum(open_position_risk)
    + sum(pending_order_worst_case_risk)
```

Giới hạn mặc định:

```text
aggregate_open_risk <= 1.00% account_equity
```

Không chỉ tính positions đã fill.

Các open orders có thể fill phải được tính vào exposure.

### Correlated Exposure

BTCUSDT và ETHUSDT có thể có tương quan thị trường cao.

Phiên bản đầu có thể áp dụng conservative exposure grouping:

- Group crypto directional exposure.
- Limit tổng exposure theo group.
- Không giả định các symbol độc lập.

Correlation model nâng cao có thể bổ sung sau, nhưng không được bỏ qua aggregate exposure trong thời gian chờ.

## 10. Daily Loss Limit

Default:

```text
daily_loss_pause = 1.50% starting_daily_equity
```

Daily PnL cần tính:

- Realized trading PnL.
- Unrealized PnL.
- Fees.
- Funding.
- Các adjustment liên quan.

Phải định nghĩa rõ daily boundary theo UTC.

Khi daily loss chạm hoặc vượt ngưỡng:

1. Pause new trades.
2. Ghi risk event.
3. Ghi audit event.
4. Thông báo dashboard.
5. Tiếp tục quản lý vị thế đang mở.
6. Không tự động resume khi sang ngày mới nếu cần operator review theo policy.

Risk Engine phải tính cả unrealized loss để tránh tình trạng lỗ đang mở bị bỏ qua.

## 11. Maximum Open Positions

Default:

```text
max_open_positions = 3
```

Đếm:

- Positions đang mở.
- Orders đang pending có thể tạo position.
- Orders partially filled có remaining exposure.

Không cho phép tạo nhiều orders đồng thời khiến tổng số positions tiềm năng vượt giới hạn.

## 12. Market Regime Restrictions

| Regime | Risk behavior |
|---|---|
| TRENDING_UP | Normal policy |
| TRENDING_DOWN | Spot long-only restrictions; Futures rules apply |
| RANGE | Strategy-specific eligibility |
| HIGH_VOLATILITY | Restrict or reduce risk |
| DISLOCATED | Reject new trade |
| UNKNOWN | Reject new trade |

High volatility có thể dùng risk multiplier nhỏ hơn 1.

Multiplier phải:

- Deterministic.
- Versioned.
- Bị giới hạn bởi policy.
- Không do AI tự quyết định.

Initial recommendation:

`HIGH_VOLATILITY` không được phép vượt quá 50% risk budget chuẩn.

Nếu volatility vượt ngưỡng cực đoan, reject hoàn toàn.

## 13. Spot-Specific Rules

- Long-only.
- No short.
- No borrowing.
- Không dùng Futures margin.
- Kiểm tra quote balance.
- Kiểm tra base asset availability khi bán.
- Fee phải được ghi đúng asset.
- Không tạo position âm.
- Không cho phép bán vượt holdings khả dụng.

## 14. Futures-Specific Rules

- Initial leverage 1x.
- Long và short paper positions.
- Validate position side.
- Validate margin requirement.
- Track mark price.
- Track unrealized PnL.
- Model funding payments.
- Model liquidation risk conservatively.

### Liquidation Risk

Paper simulation cần một liquidation model rõ ràng.

Nếu thiếu exchange-specific maintenance margin metadata:

- Không giả lập liquidation price chính xác.
- Đánh dấu estimate unavailable hoặc conservative.
- Không sử dụng giá trị ước tính thiếu cơ sở để khẳng định an toàn.

Không được để position vượt quá simulated margin availability.

## 15. Stop-Loss Rules

Mọi executable trade intent phải có stop-loss hợp lệ.

Long:

```text
stop_loss < entry_price
```

Short:

```text
stop_loss > entry_price
```

Stop-loss không được nằm ở giá bằng zero hoặc giá âm.

Nếu stop-loss quá gần khiến quantity hoặc exchange filters không hợp lệ, reject.

Nếu stop-loss quá xa làm risk vượt giới hạn, reject hoặc yêu cầu strategy tạo intent khác.

Không tự ý nới stop-loss sau khi Risk Engine đã accept.

## 16. Position Management Risk

Risk Engine phải theo dõi:

- Current exposure.
- Mark-to-market loss.
- Stop-loss distance.
- Aggregate risk.
- Daily loss.
- Margin utilization.
- Data freshness.
- Position concentration.

Nếu vị thế vi phạm điều kiện an toàn:

- Phát risk event.
- Chặn trade mới.
- Áp dụng paper emergency policy nếu được cấu hình.
- Không giả vờ rằng một lệnh đóng đã fill khi chưa qua paper execution.

## 17. Trading Pause Controls

Các trạng thái:

- `ACTIVE`
- `PAUSED`
- `EMERGENCY_PAUSED`

### ACTIVE

Cho phép trade intent mới đi qua risk validation.

### PAUSED

Không cho phép paper order mới.

Vẫn tiếp tục quản lý positions và exits.

### EMERGENCY_PAUSED

Chặn mọi new exposure.

Cho phép các workflow quản lý hoặc giảm exposure theo emergency policy đã định nghĩa.

Mọi thay đổi trạng thái phải được audit.

## 18. Risk Decision Output

Risk Engine trả về một object có cấu trúc:

```json
{
  "status": "REJECTED",
  "risk_profile_version": "1.0.0",
  "calculated_quantity": null,
  "estimated_risk": null,
  "rejection_codes": [
    "DATA_STALE",
    "DAILY_LOSS_LIMIT_REACHED"
  ],
  "check_details": {
    "data_freshness": "FAILED",
    "daily_loss": "LIMIT_REACHED"
  }
}
```

Các rejection codes phải ổn định để dashboard và tests sử dụng.

Không chỉ trả về một chuỗi message tự do.

## 19. Initial Rejection Codes

- `TRADING_PAUSED`
- `ACCOUNT_INACTIVE`
- `SYMBOL_NOT_ALLOWED`
- `MARKET_TYPE_NOT_SUPPORTED`
- `DATA_STALE`
- `DATA_INVALID`
- `CANDLE_NOT_CLOSED`
- `REGIME_BLOCKED`
- `STRATEGY_NOT_ELIGIBLE`
- `AI_OUTPUT_INVALID`
- `AI_ACTION_NOT_EXECUTABLE`
- `INVALID_ENTRY`
- `INVALID_STOP_LOSS`
- `INVALID_TAKE_PROFIT`
- `INSUFFICIENT_RISK_REWARD`
- `POSITION_SIZE_ZERO`
- `QUANTITY_FILTER_FAILED`
- `NOTIONAL_FILTER_FAILED`
- `INSUFFICIENT_BALANCE`
- `PER_TRADE_RISK_EXCEEDED`
- `AGGREGATE_RISK_EXCEEDED`
- `DAILY_LOSS_LIMIT_REACHED`
- `MAX_OPEN_POSITIONS_REACHED`
- `MARGIN_INSUFFICIENT`
- `ACCOUNTING_STATE_INVALID`
- `DEPENDENCY_UNHEALTHY`
- `RISK_PROFILE_INVALID`

## 20. Risk Engine Determinism

Risk Engine phải cho cùng kết quả khi có cùng:

- Trade intent.
- Market snapshot.
- Account state.
- Open orders.
- Open positions.
- Risk profile version.
- Exchange metadata.
- Evaluation timestamp semantics.

Không gọi LLM trong Risk Engine.

Không dùng random behavior.

Không đọc cấu hình thay đổi giữa chừng trong cùng một evaluation.

## 21. Concurrency and Race Conditions

Hai trade intents có thể được đánh giá đồng thời.

Nếu không khóa hoặc serialize việc cấp risk budget, cả hai có thể cùng vượt qua kiểm tra riêng lẻ nhưng vượt aggregate risk khi cộng lại.

Yêu cầu:

- Sử dụng transaction phù hợp.
- Lock account/risk state khi cấp exposure.
- Hoặc dùng một serialized risk allocation workflow.
- Tạo reservation cho pending orders.
- Release reservation khi order canceled, expired hoặc rejected.
- Revalidate trước paper order creation nếu state đã thay đổi.

PostgreSQL là nơi điều phối trạng thái tài chính.

Không dựa riêng vào Redis lock để bảo vệ accounting correctness.

## 22. Risk Audit

Mỗi evaluation phải lưu:

- Trade intent ID.
- Account ID.
- Risk profile ID/version.
- Input snapshot references.
- Calculated risk.
- Calculated quantity.
- Rejection codes.
- Final status.
- Evaluation timestamp.

Mỗi operator change phải có before/after state.

## 23. Risk Testing Requirements

Unit tests bắt buộc:

1. Valid Spot long accepted.
2. Spot short rejected.
3. Valid Futures long accepted.
4. Valid Futures short accepted.
5. Invalid stop-loss rejected.
6. Risk budget calculated correctly.
7. Quantity rounded down correctly.
8. Minimum quantity failure rejected.
9. Minimum notional failure rejected.
10. Insufficient balance rejected.
11. Minimum R:R failure rejected.
12. Aggregate risk exceeded rejected.
13. Daily loss threshold reached rejected.
14. Maximum position count rejected.
15. Stale data rejected.
16. UNKNOWN regime rejected.
17. DISLOCATED regime rejected.
18. AI WAIT rejected for execution.
19. AI NO_TRADE rejected for execution.
20. Invalid AI output rejected.
21. Duplicate trade intent does not reserve risk twice.
22. Concurrent intents cannot oversubscribe aggregate risk.
23. Pending order risk is reserved.
24. Canceled order releases reservation.
25. Database failure cannot produce accepted execution state.

## 24. Policy Change Requirements

Risk policy changes require:

- New risk profile version.
- Updated documentation.
- Updated tests.
- Explicit review.
- Audit trail.

Không cho phép tự động thay đổi risk policy dựa trên AI recommendation hoặc short-term trading performance.
