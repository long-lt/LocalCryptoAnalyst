# Đánh giá backtest và sai lệch thời gian
Version: 1.0.0
Tags: research,backtest

## Mục tiêu
Kiểm tra thiên lệch nhìn trước, rò rỉ dữ liệu và độ bền.

## Phạm vi
Mô phỏng chiến lược theo quy tắc xác định.

## Phương pháp
Đối chiếu mốc sẵn có của tín hiệu với lúc vào lệnh. Chia dữ liệu theo thời gian và thay đổi chi phí.

## Điều kiện
Không chỉnh quy tắc theo kết quả ngoài mẫu. Dùng phí, trượt giá và funding đã biết.

## Quy trình
So sánh chạy toàn bộ với tiền tố để kiểm tra tín hiệu. Đọc kết quả ngoài mẫu và kịch bản chi phí tăng.

## Ví dụ
Nếu stop và target đều chạm cùng nến, mô hình ưu tiên stop.

## Hạn chế
Kết quả chỉ mô tả dữ liệu và giả định đã dùng.

## Tài liệu tham khảo
https://www.freqtrade.io/en/stable/lookahead-analysis/
