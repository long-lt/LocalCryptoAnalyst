# Nghiên cứu nguồn mở

| Nguồn | Giấy phép và bảo trì | Phần tham khảo | Phạm vi tích hợp |
| --- | --- | --- | --- |
| [Freqtrade](https://github.com/freqtrade/freqtrade) | GPL-3.0, có lịch sử commit và bản phát hành công khai. README ghi Windows, macOS và Linux. | Tài liệu chính thức mô tả cách phát hiện thay đổi tín hiệu khi cắt dữ liệu mô phỏng. | Áp dụng ý tưởng so sánh tiền tố trong test nội bộ và ghi vào Skill research. Chạy kiểm tra tính nhân quả thay vì tích hợp bot hoặc các dependency của nó. |
| [TA-Lib](https://github.com/TA-Lib/ta-lib) | BSD 3-Clause, có lịch sử phát hành và quy trình build công khai. README liệt kê cài đặt native qua vcpkg và gói Python. | Danh mục hàm EMA, RSI, MACD và ATR. | Python nội bộ tính chỉ báo để giảm yêu cầu cài đặt Windows. Công thức có phiên bản riêng. |

Các nguồn được dùng làm tài liệu tham khảo phương pháp. Không chạy hoặc đưa mã từ hai repository vào ứng dụng. Quy tắc chống rò rỉ và repainting được kiểm tra trong mã nội bộ bằng đóng nến, xác nhận swing theo thời gian và so sánh tiền tố. Chưa thực hiện đối chiếu số học từng điểm với thư viện TA-Lib, hoặc kiểm tra cài đặt các repository tham khảo trên Windows.
