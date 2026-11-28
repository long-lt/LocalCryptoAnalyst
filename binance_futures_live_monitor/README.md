# Binance Futures WebSocket Live Monitor

Dashboard local cho Binance USDⓈ-M Futures, chạy trên macOS.

## Có gì trong bản này

- Nạp danh sách hợp đồng PERPETUAL USDT-M đang TRADING cùng snapshot REST ban đầu; cập nhật realtime qua `!ticker@arr`.
- Mark price, index price và funding rate toàn thị trường qua `!markPrice@arr@1s`.
- Bảng giá tất cả symbol USDT-M đã phát sinh ticker update, tìm kiếm và sắp xếp.
- Thẻ BTCUSDT, ETHUSDT, BNBUSDT.
- Event latency P50/P95/P99 (local receive timestamp trừ Binance event timestamp).
- WebSocket ping/pong RTT.
- Reconnect counter và uptime.
- Depth diff stream 100ms cho BTCUSDT, ETHUSDT, BNBUSDT; kiểm tra continuity qua `pu`/`u`.
- CSV log theo ngày tại `logs/market_YYYYMMDD.csv`.

## Chạy trên macOS

Yêu cầu Python 3.10+.

```bash
cd binance_futures_live_monitor
chmod +x run.sh
./run.sh
```

Mở trình duyệt tại http://127.0.0.1:8000

Dừng bằng `Ctrl+C`.

## Cấu hình

Sao chép `.env.example` thành `.env` (script tự tạo nếu chưa có).

```env
HOST=127.0.0.1
PORT=8000
LOG_DIR=logs
DEPTH_SYMBOLS=BTCUSDT,ETHUSDT,BNBUSDT
LATENCY_WINDOW=5000
```

`DEPTH_SYMBOLS` cho phép thay danh sách symbol theo dõi sequence continuity. Mặc định chỉ theo dõi ba cặp lớn để tránh mở hàng trăm luồng order book. Ticker và mark price vẫn theo dõi toàn bộ thị trường.

## API local

- `GET /api/health` — trạng thái và metrics.
- `GET /api/snapshot` — snapshot symbol + stats.
- `WS /ws` — stream dữ liệu tới dashboard.
- `GET /download/latest` — tải CSV mới nhất.

## Diễn giải metrics

- **Event latency** = thời điểm nhận ở máy local trừ `E` (event time Binance). Đây là độ trễ quan sát end-to-end, không phải network RTT thuần. Hãy bật Automatic date & time trên macOS; lệch đồng hồ sẽ làm metric sai.
- **Ping RTT** đo thời gian từ client gửi WebSocket Ping đến khi nhận Pong.
- **Sequence gaps** chỉ áp dụng cho depth diff streams được cấu hình. Dùng `pu` so với `u` liền trước; khi gap xuất hiện cần coi local depth state là không đáng tin và resync order book nếu dùng để giao dịch. Monitor hiện chỉ báo gap, không xây dựng local order book.
- **Ticker stream `!ticker@arr` chỉ phát symbol thay đổi**. Không có message cho một symbol trong một chu kỳ không đồng nghĩa packet loss.
- **CSV** ghi ticker, mark price và depth events. File chia theo ngày UTC.

## Giới hạn và lưu ý

- Chỉ dùng public market data; không cần API key.
- Không đặt lệnh, không đọc số dư/tài khoản.
- Không cam kết latency/packet-loss thực tế trước khi chạy từ mạng máy của bạn.
- Depth sequence checking mặc định chỉ cho BTC/ETH/BNB, không phải toàn bộ symbol.
- Danh sách symbol được khởi tạo từ REST `exchangeInfo` + ticker snapshot, sau đó cập nhật bằng WebSocket. `!ticker@arr` chỉ phát symbol thay đổi.
- Chạy local mặc định bind `127.0.0.1`, không public dashboard ra Internet.

## Binance docs

- [USDⓈ-M Futures WebSocket Market Streams](https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/websocket-market-streams/Connect)
- [All Market Tickers Stream](https://developers.binance.com/en/docs/derivatives/usds-margined-futures/websocket-market-streams/All-Market-Tickers-Stream)
- [Important WebSocket Change Notice](https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/websocket-market-streams/Important-WebSocket-Change-Notice)
