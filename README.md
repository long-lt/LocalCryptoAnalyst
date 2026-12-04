# Local Crypto Trading Bot (`v0.5.0`)

Bot giao dịch **Binance USDⓈ-M Futures** chạy cục bộ, thuần **deterministic** (không phụ thuộc LLM), tập trung vào tính gọn nhẹ, kỷ luật rủi ro và kiểm chứng thực nghiệm trước khi đưa vào vận hành.

## Tổng quan kiến trúc

1. **Dữ liệu, Stream Live & Market Movers (`binance.py`, `live.py`, `market.py`, `futures.py`, `archive.py`, `futures_archive.py`)**
   - Kết nối trực tiếp Binance USDⓈ-M Futures REST & WebSocket (`@markPrice@1s` dùng CA bundle `certifi`, kèm cơ chế tự động fallback sang REST `/fapi/v1/premiumIndex` khi WS tạm gián đoạn và luôn giữ cả mã đang có vị thế mở trong feed giá live).
   - Đồng bộ clock offset, lấy `symbol_filters()` (`tickSize`, `stepSize`, `minQty`, `minNotional`) và lưu trữ lịch sử nến/Futures cục bộ bằng SQLite (`archive.py`, `futures_archive.py`).
   - Tổng hợp bảng xếp hạng toàn thị trường Binance USDT Perpetual qua `GET /api/market/movers` (`Market.movers()`, `build_market_movers()`): **Đang Trend**, **Top Tăng**, **Top Giảm**, **Top Volume**, **Funding**, thống kê độ rộng thị trường (`market_breadth`), thanh biên độ giá 24h và chuyển nhanh biểu đồ / Watchlist.
   - Watchlist cấu hình động qua `WATCHLIST_SYMBOLS` (mặc định: `BTCUSDT,ETHUSDT,BNBUSDT`, tối đa 12 hợp đồng).

2. **Động cơ phân tích 4 khung thời gian (`indicators.py`, `structure.py`, `regime.py`, `decision.py`, `funding.py`, `pipeline.py`)**
   - Phân tích đồng thời `1d`, `4h`, `1h`, `15m`: EMA 20/50/200, RSI 14, MACD, ATR 14, cấu trúc giá (`BOS`, `CHOCH`, `SWEEP` trong `structure.py`), phân loại `MarketRegime` (`TRENDING_UP`, `TRENDING_DOWN`, `RANGING`, `HIGH_VOLATILITY`), và bộ lọc Futures (`Funding`, `OI`, `Mark/Index`).
   - Áp dụng cổng R/R tối thiểu (`MIN_RR`), chế độ `DETERMINISTIC_STRICT` và xác nhận nến `15m` trước khi mở lệnh.

3. **Thực thi lệnh & Quản trị rủi ro (`execution.py`, `risk.py`, `trader.py`, `monitor.py`, `store.py`, `trader_backup.py`)**
   - **Execution Modes (`execution.py`):**
     - `paper` (mặc định): Mô phỏng trượt giá (`PAPER_SLIPPAGE_BPS`), làm tròn tick/lot theo `SymbolRules` của sàn.
     - `testnet` / `live` (`BinanceFuturesBroker`): Ký HMAC-SHA256 (`Binance.signed()`), thiết lập isolated margin & đòn bẩy, đặt lệnh `MARKET`, gắn native `STOP_MARKET` (tự động emergency rollback `reduceOnly` nếu gắn SL thất bại) và `TAKE_PROFIT_MARKET`, hỗ trợ dời SL về hòa vốn (`move_stop`) và đối chiếu vị thế sàn (`POST /api/trader/reconcile`).
   - **Fail-closed mặc định:** `EXECUTION_MODE=paper` và `LIVE_TRADING_ARMED=false`. Muốn đặt lệnh thật phải cấu hình API key, bật `EXECUTION_MODE=live` và chủ động xác nhận `LIVE_TRADING_ARMED=true`.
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
- `LIVE_TRADING_ARMED`: `false` (mặc định; chỉ đặt `true` khi chủ động giao dịch tiền thật)
- `WATCHLIST_SYMBOLS`: danh sách mã theo dõi, mặc định `BTCUSDT,ETHUSDT,BNBUSDT`
- `MIN_RR`, `TRADING_STYLE`, `DETERMINISTIC_STRICT`, `FUTURES_OI_MARK_FILTER`, `AUTO_MANAGE_OPEN_POSITIONS`
- `PAPER_SLIPPAGE_BPS`: độ trượt giá giả lập cho chế độ `paper` (mặc định `2.0`)
- `MONITOR_INTERVAL_SECONDS`: chu kỳ quét nền mặc định `120` giây
- `BINANCE_API_KEY` / `BINANCE_API_SECRET` (và `BINANCE_TESTNET_API_KEY` / `BINANCE_TESTNET_API_SECRET` cho Testnet)
- `TELEGRAM_TOKEN`, `TELEGRAM_CHAT_ID`, `TELEGRAM_NOTIFY_NO_TRADE`: cấu hình thông báo Telegram

## Cấu trúc thư mục `lca/`

```text
lca/
├── __init__.py            # Package metadata & version (0.5.0)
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
├── trader_backup.py       # Wallet & trade backup export/restore helpers
└── web/                   # Cockpit UI 5 tab (HTML/CSS/JS thuần)
```

## Kiểm thử

```bash
.venv/bin/python -m pytest -q
for f in lca/web/*.js; do node --check "$f"; done
```

Bộ kiểm thử hiện tại xác nhận **117 passed** (`pytest`) và toàn bộ 6 tệp JS trong `lca/web/` đều hợp lệ cú pháp (`node --check`).
