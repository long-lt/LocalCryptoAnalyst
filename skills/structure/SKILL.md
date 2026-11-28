# Swing, phá vỡ và quét thanh khoản
Version: 1.0.0
Tags: structure

## Mục tiêu
Diễn giải swing đã xác nhận, BOS, CHoCH, vùng đi ngang và quét.

## Phạm vi
Dữ liệu OHLC đóng ở cả bốn khung.

## Phương pháp
Pivot cần hai nến đóng mỗi bên. Giá đóng vượt pivot đã biết là phá vỡ; râu vượt nhưng đóng lại là quét.

## Điều kiện
Pivot tạm thời chỉ cung cấp bối cảnh. Dùng timestamp xác nhận khi kiểm tra lịch sử.

## Quy trình
So sánh swing cao/thấp với swing cùng loại trước đó. Kiểm tra hướng phá trước khi gắn nhãn CHoCH.

## Ví dụ
Râu vượt swing high rồi đóng bên dưới chỉ cho thấy giá bị từ chối trong kỳ đó.

## Hạn chế
Quan sát OHLC không xác định vị thế, ý định hoặc lệnh thanh lý.

## Tài liệu tham khảo
lca/structure.py
