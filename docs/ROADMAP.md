# Roadmap và kiểm chứng

| Phase | Phạm vi đã triển khai | Kiểm tra |
| --- | --- | --- |
| 1 | FastAPI, SQLite, cấu hình, Binance public, health/system và script Windows | Khởi động API, kiểm tra health và SQLite trên macOS |
| 2 | Kiểm tra nến, EMA, RSI, MACD, ATR, volume, hỗ trợ/kháng cự và đa khung | Kiểm thử nến và chỉ báo. Tải dữ liệu BTC/ETH thật |
| 3 | Thư viện Skill, quản lý phiên bản, Analyst, Reviewer, Synthesizer, gate và audit | Kiểm thử bằng chứng, REVISE, REJECT, dữ liệu cũ và quản lý Skill |
| 4 | Ollama Chat có JSON schema, cấu hình model, lượt gọi riêng và lịch sử | Chạy BTCUSDT với Binance thật và `qwen3:8b` trên MacBook Air M3 16 GB. Reviewer ACCEPT, quyết định NO TRADE, có tóm tắt. Lượt chạy khoảng 4 phút 30 giây |
| 5 | Scanner và Monitor giới hạn ở BTCUSDT, ETHUSDT và BNBUSDT. Monitor kiểm tra lệnh mô phỏng sau nến 15m xác nhận và áp dụng R/R tối thiểu 1,5 tại giá khớp | Kiểm thử nến chưa đóng, xác nhận sai, trượt giá, tín hiệu hết hạn và mở trùng |
| 6 | Dashboard thị trường với Binance WebSocket, biểu đồ nến đóng, phân tích, Scan, Skill, lịch sử, Backtest và cài đặt | Kiểm tra trạng thái báo giá live và thời điểm dữ liệu, đổi khung và đọc Skill |
| 7 | Telegram gửi phân tích và kết quả scan, tùy chọn NO TRADE, nhật ký | Kiểm thử payload và lưu trạng thái bằng phản hồi Bot API mô phỏng |
| 8 | Funding, OI, taker, sổ lệnh, swing, BOS, CHoCH và sweep | Kiểm thử xác nhận swing. Kiểm tra snapshot BTCUSDT với Binance thật |
| 9 | Backtest EMA/ATR, phí, trượt giá, funding, ngoài mẫu, độ bền, nhật ký lệnh và đường vốn | Kiểm thử tín hiệu theo tiền tố. Backtest BTCUSDT 1h với 165 kỳ funding thật |
| 10 | Gói nguồn, cài đặt Windows, hướng dẫn phục hồi, kiểm tra cấu hình và lỗi | Kiểm tra bản cài Python và nội dung gói trên macOS |

## Các bước còn cần xác minh

- Chạy `install.bat`, `start.bat` và bộ test trên Windows 11.
- Đo thời gian, bộ nhớ và chất lượng phản hồi của `qwen3:8b` trên RTX 4060 8 GB với Binance thật. Kết quả hiện có được đo trên Apple M3.
- Xác nhận gửi vào chat Telegram thật sau khi chủ bot cấu hình thông tin người nhận.
- Mở rộng chiến lược và đánh giá trên nhiều giai đoạn, symbol khác nhau khi có phương pháp và tiêu chí được ghi nhận. Bản hiện tại có các kiểm tra theo thời gian và độ nhạy của một chiến lược xác định.
