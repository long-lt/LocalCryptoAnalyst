# Local Crypto Analyst

Ứng dụng local để theo dõi Binance USDⓈ-M Futures, phân tích đa khung thời gian và phản biện bằng Ollama. Kết quả chính của mỗi lần phân tích là một trong ba trạng thái `LONG`, `SHORT`, `NO TRADE`. Dashboard và Telegram phục vụ nghiên cứu và cảnh báo. Ứng dụng dùng các API thị trường công khai của Binance và không có chức năng truyền lệnh giao dịch.

## Bắt đầu trên Windows 11

1. Cài [Python 3.12](https://www.python.org/downloads/) kèm Python Launcher và [Ollama cho Windows](https://ollama.com/download/windows).
2. Giải nén mã nguồn. Trong thư mục dự án, chạy `install.bat` và sao chép `.env.example` thành `.env`.
3. Khởi động Ollama nếu dùng AI local.
4. Chạy `start.bat`. Mở [dashboard local](http://127.0.0.1:8000/) hoặc [tài liệu API](http://127.0.0.1:8000/docs).
5. Trong **Cài đặt**, chọn **Ollama (Local)** để xem cấu hình máy, model đã cài và lệnh tải model gợi ý. Sau khi tải, bấm **Quét lại**, chọn model, bấm **Thử model đã chọn** rồi **Lưu cài đặt**. Bài thử dùng một snapshot mẫu có dữ liệu cũ và kiểm tra quyết định NO TRADE. Với **Agy CLI (Online)**, chọn model từ danh sách CLI trả về rồi lưu.

Trang **Thị trường**, phần kỹ thuật của Scanner và Backtest dùng dữ liệu Binance mà không cần Ollama. Nếu model thiếu hoặc không phản hồi đúng cấu trúc, lần phân tích trả về `NO TRADE` và lưu lý do. Có thể chọn model local khác trong **Cài đặt**. Reviewer và Analyst chạy lượt gọi riêng trên cùng model đã cấu hình.

### Chạy trên macOS hoặc Linux

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install '.[test]'
cp .env.example .env
.venv/bin/python -m uvicorn lca.api:app --host 127.0.0.1 --port 8000
```

## Sử dụng

- **Thị trường** và **Phân tích AI** hỗ trợ BTCUSDT, ETHUSDT và BNBUSDT. Trang Thị trường tự cập nhật mark price theo luồng Binance WebSocket mỗi giây và hiển thị thời điểm báo giá. Ứng dụng cung cấp báo giá mới nhất qua `GET /api/market/live`. Biểu đồ và chỉ báo dùng nến đã đóng 15m, 1h, 4h và 1D và tự tải lại sau mốc đóng nến 15m.
- **Phân tích AI** lưu dữ liệu nến, chỉ báo, cấu trúc, dữ liệu Futures, lượt Analyst/Reviewer, phiên bản prompt và nội dung Skill đã dùng. Reviewer có thể yêu cầu một lượt sửa hoặc bác bỏ. Với kế hoạch breakout, ngưỡng entry, stop, target và R/R được tính bằng Python từ mức giá quan sát được. Xác nhận cần đến từ nến 15m kế tiếp. Tín hiệu hết hạn sau thêm một kỳ nến.
- Lượt thử BTCUSDT trên MacBook Air M3 16 GB với `qwen3:8b` và prompt `agents-1.1.0` mất khoảng 4 phút 30 giây từ lúc máy chủ nhận yêu cầu đến lúc lưu kết quả. Thời gian thay đổi theo dữ liệu, tải máy và số lượt phản biện.
- **Scanner** lọc BTCUSDT, ETHUSDT và BNBUSDT theo volume 24h, xếp hạng bằng đặc trưng kỹ thuật/Futures và gửi các cặp đầu bảng vào Analyst–Reviewer theo giới hạn đã đặt. Hạ giới hạn symbol và AI khi muốn quét nhanh hơn. Giới hạn AI bằng 0 chạy phần kỹ thuật riêng.
- Trong **Scanner → Phạm vi → Perpetual USDT**, chọn từ 1 đến 100 hợp đồng (mặc định 20). Ứng dụng lọc các hợp đồng đang giao dịch theo ngưỡng volume 24h trong Cài đặt, lấy các mã thanh khoản cao nhất và xếp hạng theo độ mạnh của thiên hướng. Mỗi mã cần đủ ít nhất 200 nến đóng liên tục và còn mới trên cả 15m, 1h, 4h và 1d. Điểm 0–100 là độ lớn của điểm có dấu. Kết quả kỹ thuật được lưu ở Lịch sử. API đồng bộ và tác vụ nền lần lượt là `POST /api/scanner` và `POST /api/jobs/scanner`, ví dụ với `{"scope":"perpetual","contract_limit":20}`.
- Trong **Scanner → Hiệu chuẩn điểm quét**, nạp JSON chứa `samples` và tùy chọn `validation_samples`. Mỗi dòng mẫu có `score` (0–100) và `outcome` (thua 0, thắng 1). Dùng các quan sát cùng phương pháp chấm điểm và cùng định nghĩa thắng/thua. Mặc định mỗi khoảng 10 điểm cần 30 mẫu huấn luyện. API `POST /api/calibration/fit` trả tỷ lệ thắng theo khoảng, số mẫu kiểm định được chấm và Brier score. Hãy dành một giai đoạn sau tập huấn luyện để kiểm định.
- **Monitor tự động** khởi động cùng API, quét BTCUSDT, ETHUSDT và BNBUSDT kể cả khi đóng tab trình duyệt. Mỗi vòng dùng model và ngưỡng đang cấu hình. Mục tiêu là 4 phút/vòng; nếu AI xử lý lâu, vòng kế tiếp bắt đầu sau khi vòng hiện tại xong. Khi chưa có setup hoặc điều kiện thị trường không phù hợp, hệ thống có thể trả NO TRADE trước khi gọi AI. Xem trạng thái và thời điểm kiểm tra ví gần nhất tại `GET /api/automation`. Giữ máy thức và ứng dụng chạy. Nếu chỉ cần dữ liệu hiện tại và lịch sử quyết định, có thể đặt `LIVE_CSV_ENABLED=false` để tắt lưu CSV toàn thị trường.
- **Trader paper** tự kiểm tra tín hiệu và vị thế khoảng mỗi 2 giây, độc lập với vòng phân tích. Sau xác nhận nến 15m, Trader kiểm tra độ mới của mark price, R/R và giới hạn ví trước khi mở lệnh. Trong cấu hình ví, bỏ chọn **Tự mở lệnh paper mới** để tạm dừng vào lệnh; vị thế đang mở vẫn được theo dõi SL/TP. Khởi động lại sẽ dùng tiếp số dư và vị thế trong SQLite.
- **Backtest** dùng EMA20/50 giao cắt, ATR để đặt stop, mục tiêu theo R, và khớp từ kỳ mở tiếp theo. Chọn một khoảng 300–5.000 nến theo mốc UTC. Xem bộ mẫu 70/30 theo thời gian, đường vốn, phí và hai kịch bản độ bền. Bật funding dùng mark price lịch sử. Với các khung mà funding rơi giữa nến, phép mô phỏng yêu cầu một khung nhỏ hơn.
- **Skill** hỗ trợ sửa bản tùy chỉnh, bật/tắt và xóa bản local. Lưu một bản chuẩn dưới `skills/<tên>/SKILL.md`. Dùng mẫu trong dashboard, ghi `Version` và `Tags`, và tăng phiên bản khi sửa phương pháp. Lịch sử ghi SHA-256 của nội dung được chọn.
- **Telegram** gửi kết quả của từng lượt phân tích nền tới người nhận bật kênh phân tích. Bật **Gửi NO TRADE** để nhận cả quyết định đứng ngoài. Người nhận bật kênh Trader sẽ nhận giá khớp, SL/TP và báo cáo đóng lệnh kèm lãi/lỗ ròng. Cấu hình bot bằng `TELEGRAM_TOKEN` trong `.env`; người dùng nhắn `/start` cho bot hoặc dùng người nhận mặc định `TELEGRAM_CHAT_ID`. Xem kết quả gửi trong **Lịch sử → Cảnh báo**.
- **Lịch sử** có bản phân tích, scan, backtest và cảnh báo. Chọn hai bản phân tích để đối chiếu quyết định.

## Kiểm tra

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

Trên macOS hoặc Linux, chạy `.venv/bin/python -m pytest -q`. Bộ test dùng mô phỏng phản hồi mạng cho các luồng tự động. Xem [roadmap và trạng thái kiểm chứng](docs/ROADMAP.md) để phân biệt các tích hợp đã được kiểm tra với các bước còn cần chạy trên máy Windows đích.

## Cấu hình và phục hồi

- `.env` chứa cấu hình khởi động. Các thay đổi có thể thực hiện qua dashboard được ghi trong SQLite và ưu tiên hơn giá trị mặc định trong `.env`.
- `LCA_DB` và `LCA_SKILLS` chọn vị trí dữ liệu. Để sao lưu, dừng máy chủ rồi sao chép thư mục `data/` và `skills/`, cùng tệp `.env` nếu cần phục hồi cấu hình riêng. SQLite dùng WAL nên không sao chép riêng tệp chính trong lúc máy chủ ghi.
- API dành cho máy cá nhân, lắng nghe trên loopback. Các địa chỉ của Binance và Telegram cố định trong ứng dụng. Ollama URL có thể đổi sang một địa chỉ loopback khác.
- Khi Binance giới hạn tốc độ, chờ hết khoảng dừng theo phản hồi Binance. Sau đó chạy lại. Khi Binance hoặc Ollama lỗi, xem thông báo và bản ghi phân tích thay vì dùng kết quả từ lần khác.
- Các endpoint công khai trong gói Phase 2 vẫn có mặt. Endpoint chỉ báo dùng bốn khung của đặc tả và tính trên nến đã đóng. Endpoint `/api/v1/market/klines/{symbol}` vẫn trả dữ liệu thô, có thể gồm nến đang hình thành. Bộ công thức có phiên bản mới và dùng khởi tạo bằng SMA cho EMA/Wilder. DB mặc định của bản này nằm ở `data/analyst.sqlite3`.

## Giới hạn phương pháp

Bản phát hành hiện dùng kế hoạch breakout theo vùng 15m và một chiến lược backtest cố định để có thể kiểm tra thời điểm và giả định. Backtest đánh giá quy tắc EMA/ATR, không phát lại các nhận định do LLM viết. Hai lượt model dùng ngữ cảnh tách riêng nhưng có thể mắc lỗi tương quan. Độ tin cậy là định tính. Kết quả mô phỏng chưa tính thanh lý, tick size, thanh khoản khớp lệnh, đòn bẩy hay khớp từng phần. Sổ lệnh là ảnh chụp một thời điểm. Dữ liệu Futures tùy chọn có thể thiếu và được đánh dấu trong kết quả. Dữ liệu liquidation không có trong bản này.

[Roadmap](docs/ROADMAP.md) · [Nghiên cứu nguồn mở](docs/OPEN_SOURCE_RESEARCH.md) · [Quy tắc và nguồn dữ liệu](docs/METHODS.md)
