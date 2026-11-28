# Dữ liệu, quy tắc và kiểm toán

## Thời gian và nguồn

Binance server time quyết định nến nào đã đóng. Ứng dụng kiểm tra timestamp mở/đóng, tính liên tục, dấu mốc mới nhất, trùng lặp, tính hữu hạn và các quan hệ OHLCV trước khi tính chỉ báo. Ảnh chụp Futures có mốc quan sát riêng vì được truy vấn sau tập nến. Các trường đang thiếu hoặc quá cũ được ghi ở `futures.issues`. Funding lịch sử và OI lịch sử giới hạn theo thời điểm thu dữ liệu nến. [Binance USDⓈ-M Futures](https://developers.binance.com/en/docs/catalog)

## Kỹ thuật và cấu trúc

EMA dùng trọng số (2/(N+1)). RSI và ATR dùng Wilder (1/N) với khởi tạo bằng SMA. MACD là EMA12 trừ EMA26, đường tín hiệu là EMA9 của MACD. Volume Ratio chia volume nến mới nhất cho SMA20. Hỗ trợ và kháng cự cuộn tham chiếu 20 nến đóng trước nến cuối để có thể phát hiện breakout ở nến cuối. [Danh mục chỉ báo TA-Lib](https://ta-lib.org/functions/)

Swing là cực trị duy nhất trong cửa sổ hai nến mỗi bên. Pivot được đưa vào cấu trúc từ lúc nến xác nhận đã đóng. Phá vỡ dùng giá đóng vượt pivot đã biết. Lần phá ngược với hướng phá trước đó là CHoCH. Râu vượt nhưng đóng về bên trong được ghi là sweep. Swing đang chờ xác nhận chỉ xuất hiện trong trường `provisional`. Trạng thái đi ngang được dùng khi chuỗi cực trị chưa cho thấy cặp HH/HL hoặc LH/LL nhất quán.

## Futures và Scanner

Funding bất thường dùng ngưỡng giá trị tuyệt đối lớn hơn hoặc bằng mức cao nhất giữa 5 bps và ba lần median tuyệt đối trong dữ liệu funding gần đây. Funding bất thường chỉ gợi ý crowding. OI thay đổi giữa hai mốc 15m liên tục và đối chiếu với đúng nến theo thời gian. Taker volume dùng lượng mua của nến và phần còn lại cho lượng bán. Độ lệch sổ lệnh dùng giá trị danh nghĩa 20 mức mỗi phía.

Scanner lọc volume danh nghĩa 24h trước, sau đó tính điểm từ số khung cùng xu hướng, độ lệch RSI khỏi 50, breakout, volume ratio và ATR/giá có giới hạn, sự kiện cấu trúc trên nến mới, độ lệch taker và mức thay đổi OI. Xếp hạng đo điều kiện phân tích, còn kết quả cuối cùng qua luồng Analyst–Reviewer.

## Quyết định và audit

Analyst đề xuất một mã kế hoạch do Python cung cấp. Reviewer kiểm tra độc lập trong một yêu cầu riêng và nhận bản đề xuất kèm dữ liệu để phản biện. REVISE cho phép thêm một lượt Analyst và Reviewer. Gate yêu cầu ACCEPT không có chặn, mức giá có nguồn và bằng chứng thuộc 15m cùng ít nhất một khung lớn hơn. R/R là tỷ số khoảng giá trước chi phí tại mức kích hoạt, cần tính lại khi giá thực tế thay đổi. Ứng dụng kiểm tra dữ liệu chưa bước sang kỳ xác nhận khi hoàn tất. Synthesizer viết phần tóm tắt riêng, quyết định và mức giá có cấu trúc do ứng dụng quản lý. [Ollama Chat API](https://docs.ollama.com/api/chat)

Đầu vào Ollama dùng các chỉ báo làm tròn đến bảy chữ số có nghĩa, hai swing gần nhất mỗi phía, hai sự kiện cấu trúc gần nhất, các chỉ số Futures tổng hợp và trích đoạn phương pháp, điều kiện, hạn chế từ Skill. Mức giá kế hoạch và dữ liệu kiểm toán lưu nguyên độ chính xác.

Ở vòng định kỳ chưa có setup, Analyst và Reviewer nhận bảng tóm tắt của đủ bốn khung và các chỉ số Futures có giá trị. Kết quả giữ nguyên NO TRADE và dùng luận điểm đã lưu làm tóm tắt. Khi có setup, Monitor dùng luồng kiểm chứng đầy đủ.

SQLite lưu JSON của nến, snapshot, Skill, lượt phản biện và quyết định theo ID. Backtest lưu dữ liệu gốc chuẩn hóa, cấu hình, mốc chia mẫu và giao dịch. Nếu dùng Telegram, bản ghi cảnh báo nối tới ID đã lưu. [Telegram Bot API](https://core.telegram.org/bots/api/#sendmessage)

## Kiểm soát thời gian trong backtest

Crossover tại thời điểm nến đóng chỉ cho phép giao dịch từ giá mở tiếp theo. Gap qua stop dùng giá mở. Gap qua target dùng giá target. Nếu cùng nến chạm cả stop và target nhưng không xác định được thứ tự, mô phỏng dùng stop. Funding lệch biên nến không quá một giây được quy về biên, và thời điểm gốc được lưu. Khoảng trống funding trên tám giờ hoặc funding giữa kỳ nến dẫn tới lỗi kiểm tra. Một bộ giả định áp dụng trước và sau mốc chia mẫu. Độ bền ngoài mẫu được đo với chi phí gấp đôi và stop rộng hơn 25%. [Freqtrade Lookahead Analysis](https://www.freqtrade.io/en/stable/lookahead-analysis/)
