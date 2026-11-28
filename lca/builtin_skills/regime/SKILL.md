# Market Regime và chọn chiến lược
Version: 1.0.0
Tags: regime

## Mục tiêu
Đọc trạng thái thị trường đã được hệ thống tính sẵn và chọn kế hoạch phù hợp với trạng thái đó.

## Phạm vi
Sáu trạng thái: TRENDING_UP, TRENDING_DOWN, RANGE, HIGH_VOLATILITY, DISLOCATED, UNKNOWN trên dữ liệu 1D, 4H, 1H và 15m đã đóng.

## Phương pháp
Regime do Python tính: ADX14 với +DI/-DI trên 1H, ATR14 theo tỷ lệ giá và phân vị ATR 100 kỳ, phân vị độ rộng Bollinger 20 kỳ, Hurst trên log-return và điểm đồng thuận EMA đa khung. Adaptive Strategy Selector đã loại kế hoạch ngược xu hướng hoặc không hợp regime trước khi tới AI.

## Điều kiện
DISLOCATED và UNKNOWN luôn là NO TRADE. HIGH_VOLATILITY yêu cầu R/R cao hơn và ngân sách rủi ro giảm một nửa. Chỉ chọn plan_id còn trong plans; không tự dựng lại kế hoạch đã bị Selector loại.

## Quy trình
Đọc regime và reasons trước. Đối chiếu với xu hướng và cấu trúc từng khung. Nếu khung nhỏ mâu thuẫn regime đa khung, ghi xung đột trong counter_thesis thay vì đảo chiều giao dịch.

## Ví dụ
Regime TRENDING_DOWN với ADX1H trên 25 và -DI lớn hơn +DI: ưu tiên short-pullback hoặc short-breakout; cấu trúc 1H UPTREND ngắn hạn chỉ là rủi ro cần nêu.

## Hạn chế
Regime dựa trên chỉ báo trễ và có thể đổi nhanh khi có tin tức. Hurst trên mẫu ngắn có sai số lớn. Độ tin cậy regime là điểm nội bộ, không phải xác suất.

## Tài liệu tham khảo
lca/regime.py; https://github.com/agiprolabs/claude-trading-skills (regime-detection); https://github.com/tradermonty/claude-trading-skills (crypto-regime-analyzer)
