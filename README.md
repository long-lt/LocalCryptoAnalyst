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
- **Monitor** phân tích BTCUSDT, ETHUSDT và BNBUSDT qua `qwen3:8b` trên đủ bốn khung, kể cả khi chưa có setup. Mục tiêu là bắt đầu mỗi vòng cách nhau 4 phút. Mỗi vòng chạy tuần tự, nên nếu AI mất hơn 4 phút, vòng sau đợi vòng hiện tại. Auto Trade mô phỏng chỉ nhận quyết định LONG/SHORT có R/R đạt ngưỡng cấu hình, tối thiểu 1,5. Có thể chọn một tập con khi chạy thủ công bằng `--symbols BTC,BNB`.
- **Trader** đợi nến 15m xác nhận đóng đúng điều kiện. Retest cần chạm mức kích hoạt và đóng đúng phía. Sau xác nhận, Trader dùng mark price từ cùng nguồn WebSocket của `GET /api/market/live` làm giá khớp mô phỏng và tính lại R/R với SL/TP của phân tích. Mark phải được phát sau khi nến đóng và mới trong 10 giây. Monitor kiểm tra tín hiệu chờ mỗi 15 giây khi dashboard local đang phục vụ dữ liệu live. Lệnh vào từ dashboard dùng cùng kiểm tra.
- **Backtest** dùng EMA20/50 giao cắt, ATR để đặt stop, mục tiêu theo R, và khớp từ kỳ mở tiếp theo. Chọn một khoảng 300–5.000 nến theo mốc UTC. Xem bộ mẫu 70/30 theo thời gian, đường vốn, phí và hai kịch bản độ bền. Bật funding dùng mark price lịch sử. Với các khung mà funding rơi giữa nến, phép mô phỏng yêu cầu một khung nhỏ hơn.
- **Skill** hỗ trợ sửa bản tùy chỉnh, bật/tắt và xóa bản local. Lưu một bản chuẩn dưới `skills/<tên>/SKILL.md`. Dùng mẫu trong dashboard, ghi `Version` và `Tags`, và tăng phiên bản khi sửa phương pháp. Lịch sử ghi SHA-256 của nội dung được chọn.
- **Telegram** dùng `TELEGRAM_TOKEN` và `TELEGRAM_CHAT_ID` trong `.env`. Người nhận phải có thể nhận tin từ bot. Sau khi khởi động lại, đánh dấu **Gửi qua Telegram** trong lần phân tích hoặc scan cần gửi. **Gửi NO TRADE** có thể bật trong cài đặt. Nhật ký gửi có trong **Lịch sử**. Token và chat ID được giữ ngoài dashboard và audit.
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
