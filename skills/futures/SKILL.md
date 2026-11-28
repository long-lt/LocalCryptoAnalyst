# Funding, open interest và dòng taker
Version: 1.0.0
Tags: futures

## Mục tiêu
Đặt dữ liệu hợp đồng trong bối cảnh biến động giá.

## Phạm vi
Funding, OI, dòng taker và ảnh chụp sổ lệnh Binance.

## Phương pháp
So sánh funding với lịch sử. Đối chiếu thay đổi OI với giá và volume đúng mốc. Dùng tỷ lệ taker buy và độ sâu.

## Điều kiện
Bỏ qua nguồn đã cũ hoặc lỗi. Nêu rõ khoảng quan sát và trường còn thiếu.

## Quy trình
Kiểm tra hướng funding, OI, giá và volume. Xem độ lệch sổ lệnh như ảnh chụp tại một thời điểm.

## Ví dụ
Giá và OI cùng tăng có thể phù hợp với việc mở thêm vị thế; nguồn tổng hợp không xác định phía chủ động.

## Hạn chế
Funding và OI không cho biết chắc vị thế tương lai. Ảnh chụp sổ lệnh thay đổi nhanh.

## Tài liệu tham khảo
https://developers.binance.com/en/docs/catalog
