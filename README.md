# Local Crypto Trading Bot (`v0.5.0`)

Bot giao dịch **Binance USDⓈ-M Futures** chạy cục bộ theo kiến trúc **Hybrid An toàn**: kết hợp **Deterministic Core** (lọc kịch bản, tính toán mức giá & quản trị rủi ro bằng `Decimal`) với lớp **AI Agent Council** (`Analyst Selector` + `Critic Reviewer`, hỗ trợ **Ollama local**, **OpenAI-compatible**, **Gemini**, tùy chọn bật/tắt và fallback tự động về Deterministic khi LLM lỗi).

## Tổng quan kiến trúc

1. **Dữ liệu, Stream Live & Market Movers (`binance.py`, `live.py`, `market.py`, `futures.py`, `archive.py`, `futures_archive.py`)**
   - Kết nối trực tiếp Binance USDⓈ-M Futures REST & WebSocket (`@markPrice@1s` dùng CA bundle `certifi`, kèm cơ chế tự động fallback sang REST `/fapi/v1/premiumIndex` khi WS tạm gián đoạn và luôn giữ cả mã đang có vị thế mở trong feed giá live).
   - Đồng bộ clock offset, lấy `symbol_filters()` (`tickSize`, `stepSize`, `minQty`, `minNotional`) và lưu trữ lịch sử nến/Futures cục bộ bằng SQLite (`archive.py`, `futures_archive.py`).
   - Tổng hợp bảng xếp hạng toàn thị trường Binance USDT Perpetual qua `GET /api/market/movers` (`Market.movers()`, `build_market_movers()`): **Đang Trend**, **Top Tăng**, **Top Giảm**, **Top Volume**, **Funding**, thống kê độ rộng thị trường (`market_breadth`), thanh biên độ giá 24h và chuyển nhanh biểu đồ / Watchlist.
   - Watchlist cấu hình động qua `WATCHLIST_SYMBOLS` (mặc định: `BTCUSDT,ETHUSDT,BNBUSDT`, tối đa 12 hợp đồng).

2. **Động cơ phân tích 4 khung & Hội đồng AI Agent (`indicators.py`, `structure.py`, `regime.py`, `decision.py`, `funding.py`, `agents.py`, `pipeline.py`)**
   - Phân tích đồng thời `1d`, `4h`, `1h`, `15m`: EMA 20/50/200, RSI 14, MACD, ATR 14, cấu trúc giá (`BOS`, `CHOCH`, `SWEEP` trong `structure.py`), phân loại `MarketRegime` (`TRENDING_UP`, `TRENDING_DOWN`, `RANGING`, `HIGH_VOLATILITY`), và bộ lọc Futures (`Funding`, `OI`, `Mark/Index`).
   - Áp dụng cổng R/R tối thiểu (`MIN_RR`), chế độ `DETERMINISTIC_STRICT` và xác nhận nến `15m` trước khi mở lệnh.
   - **AI Agent Council (`agents.py`):** Khi bật `AI_PROVIDER` (`ollama` | `openai` | `gemini`), Python lọc trước các kịch bản hợp lệ (`eligible_deterministic_plans`), **AI Analyst** chọn 1 `plan_id` hoặc `NO TRADE`, **AI Critic** phản biện (`ACCEPT` / `REVISE` / `REJECT`). Mọi mức giá `Entry`/`SL`/`TP` đều khóa cứng từ dữ liệu Python và được kiểm tra lại hạn hiệu lực `expires_at` sau khi AI suy luận; khi LLM lỗi/timeout có thể fallback về Deterministic (`AI_FALLBACK_TO_DETERMINISTIC=true`).

3. **Thực thi lệnh & Quản trị rủi ro (`execution.py`, `risk.py`, `trader.py`, `monitor.py`, `store.py`, `trader_backup.py`)**
   - **Execution Modes (`execution.py`):**
     - `paper` (mặc định): Mô phỏng trượt giá (`PAPER_SLIPPAGE_BPS`), làm tròn tick/lot theo `SymbolRules` của sàn.
     - `testnet` / `live` (`BinanceFuturesBroker`): Ký HMAC-SHA256 (`Binance.signed()`), thiết lập isolated margin & đòn bẩy, đặt lệnh vào `MARKET`, và đặt SL/TP/TP1 conditional qua Binance Algo Service (`POST /fapi/v1/algoOrder`). Lệnh mới được đọc lại để xác minh trạng thái `NEW`; TP1 chỉ được ghi nhận sau khi đối soát Algo order, actual order và `userTrades` để lấy khối lượng/giá/phí khớp thực tế.
     - Khi dời SL, bot đặt và xác minh SL mới trước, sau đó mới hủy SL cũ. Nếu hủy SL cũ chưa xác nhận được, bot giữ SL mới đang hoạt động và phát cảnh báo thay vì làm mất lớp bảo vệ.
     - Khi đóng vị thế, bot dùng `newClientOrderId` xác định để truy hồi lệnh MARKET nếu mất phản hồi; chỉ ghi nhận giá/phí thoát sau khi order FILLED và `userTrades` xác nhận đủ khối lượng. Bot chỉ hủy order ID thuộc vị thế mình quản lý, không hủy toàn bộ lệnh thủ công trên symbol.
     - REST reconciliation kiểm tra `positionRisk`, Algo/legacy open orders và SL native; phát hiện vị thế ngoài bot, sai chiều/khối lượng, SL mất/sai giá và Algo mồ côi. Trạng thái không khớp sẽ khóa entry; bot không tự đóng vị thế không rõ chủ sở hữu.
     - Private User Data Stream (`ALGO_UPDATE`, `ACCOUNT_UPDATE`, `ORDER_TRADE_UPDATE`) kích hoạt REST reconciliation sớm. ListenKey được keepalive và reconnect; entry chỉ được mở khóa khi reconciliation sạch và private stream đã kết nối lại.
     - Adapter yêu cầu Binance One-way Mode trước khi vào lệnh, dời SL hoặc đóng lệnh; Hedge Mode hiện bị chặn rõ ràng vì chiến lược chưa truyền `positionSide` cho từng leg.
     - Các vị thế được tạo trước khi chuyển sang Algo Service vẫn có thể hủy order ID cũ thông qua fallback legacy `DELETE /fapi/v1/order`.
   - **Fail-closed mặc định:** `EXECUTION_MODE=paper` và `LIVE_TRADING_ARMED=false`. **Lệnh vào mới ở `live` hiện bị chặn hoàn toàn**; `testnet` chỉ mở khi đặt `ALLOW_TESTNET_ENTRIES=true`. Đóng lệnh và quản lý SL của vị thế đang mở vẫn hoạt động.
   - **Cỡ lệnh trên sàn:** tính trên số nhỏ hơn giữa tiền mặt local và số dư USDT khả dụng của Binance; không đọc được số dư thì không vào lệnh.
   - **Ý định lệnh:** ở `testnet`/`live`, bot ghi vào DB trước khi gửi lệnh `MARKET`, tra theo `clientOrderId` khi mất phản hồi và không gửi lại. Lệnh khớp mà không có vị thế local được đóng `reduceOnly`; nếu khối lượng trên sàn không khớp, mã đó bị chặn để kiểm tra thủ công.
   - **Risk Guard & Kill Switch (`risk.py`):** Kiểm tra giới hạn lỗ ngày, chuỗi thua, exposure, số vị thế mở và **Gate 0 Emergency Kill Switch** (`POST /api/trader/kill-switch`) để đóng vị thế và khóa mở lệnh khẩn cấp.

4. **Strategy Replay Backtester (`backtest.py`)**
   - Mô phỏng nhân quả (`build_snapshot_at` theo từng nến đánh giá `4h` / `1h` kết hợp nến `15m`) dùng đúng logic `regime.py` + `decision.py`, tách partial TP1/BE, thứ tự bảo thủ SL trước TP trong cùng nến, chia `70% In-Sample / 30% Out-of-Sample` và stress-test `2x` phí/trượt giá (`robustness.double_friction`).

5. **Giao diện Cockpit 5 tab (`lca/web/`)**
   - `#trader` (mặc định): Bot Trader — Kill Switch, đối chiếu sàn, Risk Guard, vị thế đang mở (định giá realtime + ROE%), lịch sử đóng lệnh, sao lưu/khôi phục ví.
   - `#market`: Bảng xếp hạng **Xếp hạng thị trường Futures** (5 nhóm: `Đang Trend`, `Top Tăng`, `Top Giảm`, `Top Volume`, `Funding`, tìm kiếm mã, `+ Watchlist`) kết hợp biểu đồ nến đa khung + EMA/S-R + cấu trúc giá + chỉ số Futures.
   - `#analysis`: Quét tín hiệu deterministic và chi tiết 7 tầng quyết định theo mã (`#history` cho lịch sử tín hiệu).
   - `#backtest`: Chạy Strategy Replay chuẩn UTC và theo dõi kết quả OOS / stress-test (`#backtest-history`).
   - `#settings`: Cấu hình bot, trạng thái kết nối, người nhận Telegram (`#users`), log hệ thống (`#logs`) và lịch sử thông báo (`#alert-history`).

## Kết quả Replay thực nghiệm (Strict Mode, 211.2 ngày, khung `4h`, 1268 nến)

Chạy bằng `python -m research.tsfm_bench.decision_replay --symbols BTCUSDT ETHUSDT SOLUSDT BNBUSDT --timeframe 4h --max-evals 0 --strict --holdout-ratio 0.3 --stress-friction`:

| Mã | Base Trades | Win Rate | Base ExpR | Base SizedNet | Max DD | Profit Factor | 2x Friction ExpR / Net | OOS (30%) ExpR / Net |
|---|---:|---:|---:|---:|---:|---:|---|---|
| `BTCUSDT` | 94 | 46.8% | `+0.030R` | `+0.60%` | `12.58%` | `1.273` | `-0.077R` / `-7.28%` | `+0.053R` / `+1.66%` (`n=32`) |
| `ETHUSDT` | 125 | 42.4% | `+0.028R` | `+0.08%` | `14.95%` | `1.099` | `-0.088R` / `-12.52%` | `+0.161R` / `+7.33%` (`n=41`) |
| `SOLUSDT` | 89 | 44.9% | `+0.150R` | `+9.63%` | `5.89%` | `1.366` | `+0.068R` / `+2.65%` | `+0.044R` / `+0.32%` (`n=32`) |
| `BNBUSDT` | 100 | 32.0% | `-0.236R` | `-16.71%` | `20.86%` | `0.781` | `-0.364R` / `-24.58%` | `+0.024R` / `+2.54%` (`n=34`) |

> **Cảnh báo vận hành:** Biên lợi nhuận hiện tại vẫn mỏng khi chịu ma sát gấp đôi (`2x Friction`) và âm trên toàn lịch sử `BNBUSDT`. Chỉ nên chạy `paper` hoặc `testnet` để theo dõi dài hạn trước khi cân nhắc mở `live`.

## Binance USDⓈ-M Conditional / Algo Orders

Các lệnh conditional `STOP_MARKET`, `TAKE_PROFIT_MARKET`, `STOP`, `TAKE_PROFIT` và `TRAILING_STOP_MARKET` được gửi qua Algo Service, không gửi qua `POST /fapi/v1/order`.

- Tạo lệnh: `POST /fapi/v1/algoOrder` với `algoType=CONDITIONAL` và `triggerPrice`.
- Truy vấn lệnh: `GET /fapi/v1/algoOrder` bằng `algoId` hoặc `clientAlgoId`.
- Danh sách lệnh đang mở: `GET /fapi/v1/openAlgoOrders`.
- Hủy lệnh: `DELETE /fapi/v1/algoOrder` bằng `algoId` hoặc `clientAlgoId`.

Mỗi conditional order được cấp `clientAlgoId` xác định. Nếu request tạo lệnh gặp lỗi kết nối, adapter truy vấn lại theo `clientAlgoId` trước khi cân nhắc gửi lại để giảm nguy cơ tạo lệnh trùng. TP1 live không được suy ra từ Mark Price đơn thuần: bot cần xác minh conditional order đã chuyển thành order thực, đọc khối lượng đã khớp và phí từ `userTrades`.

Tài liệu tham chiếu: [Binance USDⓈ-M Futures Trade REST API](https://developers.binance.com/en/docs/derivatives/usds-margined-futures/trade/rest-api).

## Cài đặt & Khởi chạy

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
uvicorn lca.api:app --host 127.0.0.1 --port 8000
```

Mở trình duyệt tại `http://127.0.0.1:8000/`.

### Các biến môi trường chính (`.env`)

- `LCA_DB`: đường dẫn SQLite (mặc định `data/analyst.sqlite3`)
- `EXECUTION_MODE`: `paper` (mặc định) | `testnet` | `live`
- `LIVE_TRADING_ARMED`: `false` (mặc định; cần `true` để đóng/quản lý vị thế `live`)
- `ALLOW_TESTNET_ENTRIES`: `false` (mặc định; đặt `true` để cho phép lệnh vào mới trên `testnet`)
- `WATCHLIST_SYMBOLS`: danh sách mã theo dõi, mặc định `BTCUSDT,ETHUSDT,BNBUSDT`
- `MIN_RR`, `TRADING_STYLE`, `DETERMINISTIC_STRICT`, `FUTURES_OI_MARK_FILTER`, `AUTO_MANAGE_OPEN_POSITIONS`
- `PAPER_SLIPPAGE_BPS`: độ trượt giá giả lập cho chế độ `paper` (mặc định `2.0`)
- `MONITOR_INTERVAL_SECONDS`: chu kỳ quét nền mặc định `120` giây
- `BINANCE_API_KEY` / `BINANCE_API_SECRET` (và `BINANCE_TESTNET_API_KEY` / `BINANCE_TESTNET_API_SECRET` cho Testnet)
- `TELEGRAM_TOKEN`, `TELEGRAM_CHAT_ID`, `TELEGRAM_NOTIFY_NO_TRADE`: cấu hình thông báo Telegram
- `AI_PROVIDER` (`off` | `ollama` | `openai` | `gemini`), `AI_FALLBACK_TO_DETERMINISTIC`, `AI_TIMEOUT`, `AI_MAX_REVISIONS`
- `OLLAMA_URL`, `OLLAMA_MODEL`, `OLLAMA_THINK`, `OPENAI_BASE_URL`, `OPENAI_API_KEY`, `OPENAI_MODEL`, `GEMINI_API_KEY`, `GEMINI_MODEL`

## Cấu trúc thư mục `lca/`

```text
lca/
├── __init__.py            # Package metadata & version (0.5.0)
├── agents.py              # Multi-provider LLM client & Analyst/Critic Council
├── api.py                 # FastAPI app, REST & WebSocket endpoints
├── archive.py             # SQLite local candle archive
├── backtest.py            # Strategy Replay backtester (causal 4h/1h + 15m, OOS, 2x friction)
├── binance.py             # Binance USDⓈ-M Futures client (public + HMAC-SHA256 signed + filters)
├── config.py              # Settings (Pydantic) & watchlist/execution helpers
├── decision.py            # Deterministic decision engine & 15m entry confirmation
├── execution.py           # SymbolRules, PaperBroker, BinanceFuturesBroker
├── funding.py             # Funding settlement & rate helpers
├── futures.py             # Funding rate, Open Interest & mark/index context
├── futures_archive.py     # SQLite local OI & funding archive
├── indicators.py          # EMA, RSI, MACD, ATR, S/R calculation
├── live.py                # Binance WebSocket mark-price feed (certifi SSL + REST fallback)
├── market.py              # Multi-timeframe market snapshot & Market Movers ranking
├── monitor.py             # Background monitor loop (1s price watch + scheduled scans)
├── notifications.py       # Telegram formatting & delivery
├── pipeline.py            # 4-timeframe analysis orchestration
├── regime.py              # Market regime classification & plan filtering
├── risk.py                # Position sizing, circuit breaker & Gate 0 Kill Switch
├── store.py               # SQLite WAL persistence & idempotent migrations
├── structure.py           # BOS, CHOCH, Liquidity Sweep detection
├── trader.py              # Paper/Live position lifecycle, TP1/BE & exchange reconciliation
├── user_stream.py          # Binance USD-M private User Data Stream, listenKey keepalive/reconnect
├── trader_backup.py       # Wallet & trade backup export/restore helpers
└── web/                   # Cockpit UI 5 tab (HTML/CSS/JS thuần)
```

## Kiểm thử

```bash
.venv/bin/python -m pytest -q
for f in lca/web/*.js; do node --check "$f"; done
```

Chạy bộ kiểm thử bằng lệnh trên trước khi đưa thay đổi vào vận hành. Các test mới bao phủ REST reconciliation, xác minh closing fills, native SL, User Data Stream và khóa entry khi mất đồng bộ; CI sẽ là nguồn xác nhận trạng thái sau khi push nhánh.
