# Xu hướng và động lượng
Version: 1.0.0
Tags: trend,momentum

## Mục tiêu
Đánh giá xu hướng, động lượng, biến động và mức tham gia.

## Phạm vi
Khung 1D, 4H, 1H và 15m với nến đã đóng.

## Phương pháp
Đọc thứ tự EMA20/50/200. Dùng RSI14, MACD histogram, ATR14 theo tỷ lệ giá và volume ratio để bổ sung.

## Điều kiện
Chỉ diễn giải chỉ báo có giá trị và gắn thời điểm quan sát.

## Quy trình
Đọc khung lớn trước. Dùng 1h và 15m để mô tả điều kiện xác nhận. Ghi xung đột giữa các khung.

## Ví dụ
EMA xếp tăng trên 4H và histogram 15m âm cho thấy động lượng ngắn hạn đi ngược xu hướng 4H.

## Hạn chế
EMA và ATR có độ trễ. RSI cao tự nó không xác nhận đảo chiều.

## Tài liệu tham khảo
https://ta-lib.org/functions/
