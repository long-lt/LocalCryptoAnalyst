# Roadmap và kiểm chứng

| Phase | Phạm vi đã triển khai | Kiểm tra thực tế |
| --- | --- | --- |
| 1 | FastAPI, SQLite, cấu hình, Binance public, health/system và script Windows | Khởi động API, kiểm tra health và SQLite trên macOS |
| 2 | Kiểm tra nến, EMA, RSI, MACD, ATR, volume, hỗ trợ/kháng cự và đa khung | Kiểm thử nến và chỉ báo với dữ liệu BTC/ETH thật |
| 3 | Thư viện Skill (`v2.0.0` 100% Tiếng Anh, tương thích ngược Tiếng Việt), quản lý phiên bản, Analyst, Critic, Synthesizer, gate và audit | Kiểm thử bằng chứng, REVISE, REJECT, dữ liệu cũ và quản lý Skill |
| 4 | Ollama Chat có JSON schema, fallback + retry kèm lỗi Pydantic cho HTTP 501, cờ `ollama_think=False`, prompt `agents-2.0.0-en` 100% Tiếng Anh | Benchmark 3 vai trên `qwen3.5:4b` (Apple M3 16 GB): p50 `15.3s`, VRAM `4.88 GiB`, Analyst 100% (3/3) |
| 5 | Scanner, Monitor và Paper Trader với quy tắc tối ưu v0.4.0 (chặn `RANGE pullback`, lọc đồng thuận `1H/RSI15m`, SL chống nhiễu `1.5×ATR14(1H)`) | Historical Decision Replay `4h` trên dữ liệu thật dương 4/4 mã (`BTC +3.90% PF 1.271`, `ETH +14.39% PF 1.627`, `SOL +10.85% PF 1.592`, `BNB +1.71% PF 1.091`) |
| 6 | Dashboard thị trường với Binance WebSocket, biểu đồ nến đóng, phân tích, Scan, Skill, lịch sử, Backtest và cài đặt | Kiểm tra báo giá live, đổi khung, đọc Skill và 93/93 unit tests pass |
| 7 | Telegram gửi phân tích, kết quả scan và cảnh báo Paper Trader | Xác nhận kết nối `@ShinobiAgentBot` và gửi tin nhắn kiểm chứng thành công vào chat Telegram thật |
| 8 | Funding, OI, taker, sổ lệnh, swing, BOS, CHoCH và sweep | Kiểm tra live snapshot BTCUSDT & ETHUSDT trực tiếp từ Binance USD-M Futures |
| 9 | Backtest EMA/ATR + nghiên cứu độc lập TSFM (`research/tsfm_bench/`): `ewma_t`, `Chronos-2`, `Timestral-209M` và `Historical Decision Replay` (kèm chế độ `--with-llm`) | Chốt Go/No-Go: **NO-GO** tích hợp TSFM vào app chính; giữ app gọn nhẹ không cần PyTorch/CUDA |
| 10 | Dọn sạch mã nguồn, giấy phép **GNU AGPL-3.0** (+ Commercial Dual-License), cập nhật `README.md` và `pyproject.toml` v0.4.0 | 93/93 unit tests pass sau dọn dẹp |

## Các bước còn cần xác minh trên phần cứng Windows đích

- Chạy `install.bat`, `start.bat` và bộ test `.venv\Scripts\python.exe -m pytest -q` trên Windows 11.
- Chạy benchmark thực tế cho `qwen3.5:9b` (RTX 3060 12GB) và `qwen3.5:4b` (RTX 4060 8GB) bằng `python -m lca.analyst_benchmark --models qwen3.5:4b qwen3.5:9b --think off` để đo VRAM thực tế (`nvidia-smi` + `ollama ps`) và kiểm tra hỗ trợ native `format: schema_json` trên Ollama Windows/CUDA.
- Theo dõi vận hành live **Monitor + Paper Trader** trong 2–4 tuần để đánh giá độ trượt giá và hiệu suất ngoài mẫu thực tế.
