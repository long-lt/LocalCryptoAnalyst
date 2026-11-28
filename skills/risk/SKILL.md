# Điều kiện kích hoạt và vô hiệu hóa
Version: 1.0.0
Tags: risk

## Mục tiêu
Đánh giá kế hoạch breakout và rủi ro tương ứng.

## Phạm vi
Kịch bản trend following, momentum, reversal hoặc range.

## Phương pháp
Đối chiếu stop với vùng vô hiệu hóa và target với cản gần nhất. Chỉ chọn kế hoạch do Python cung cấp.

## Điều kiện
Thiếu mức giá có nguồn hoặc xung đột nghiêm trọng thì chọn NO TRADE.

## Quy trình
So sánh kịch bản chính và đối lập, kiểm tra kích hoạt, vô hiệu hóa và R/R trước chi phí.

## Ví dụ
Kế hoạch breakout LONG chỉ có hiệu lực khi nến 15m đóng trên vùng cản đã xác minh.

## Hạn chế
Khớp lệnh, phí và trượt giá ảnh hưởng R/R thực tế. Độ tin cậy là đánh giá định tính.

## Tài liệu tham khảo
lca/decision.py
