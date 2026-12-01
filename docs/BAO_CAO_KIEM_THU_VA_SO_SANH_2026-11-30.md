# Kiểm thử Local Crypto Analyst và so sánh hai dự án

Ngày 30/11/2026 · macOS · Python 3.12. Đối tượng chính là thư mục `local_crypto_analyst_final_v1_2_audited/`. “Hiện tại” chỉ ứng dụng `lca/` ở thư mục gốc, phiên bản 0.3.0 trong pyproject.toml. Bản mang tên v1.2 audited tự báo 0.7.0 qua API sức khỏe.

## Bốn chức năng bổ sung trên bản chính lca · 01/12/2026

| Chức năng | Nơi sử dụng | Kiểm chứng |
|---|---|---|
| Giải thích điểm perpetual | Mở tên hợp đồng trong kết quả Scanner hoặc lịch sử quét mới để xem đóng góp từng khung, thành phần và chỉ báo tại thời điểm quét. Bản ghi cũ vẫn xem được bảng xếp hạng. | Tổng điểm thành phần khớp điểm khung. Tổng đóng góp bốn khung khớp điểm có dấu. Dữ liệu đọc lại từ lịch sử khớp kết quả khi quét. |
| Backtest chốt lời từng phần | Chọn 1R/2R/3R, khối lượng lần lượt 33%/33%/phần còn lại. Mục tiêu đơn do người dùng chọn làm đối chứng trong và ngoài mẫu. | Kiểm tra cả LONG và SHORT, hết ba mục tiêu hoặc TP1 rồi dừng lỗ. Đối soát từng phí thoát, funding trên phần đang mở, số lượng còn lại và vốn cuối kỳ. |
| Theo dõi sweep lặp | Sự kiện SWEEP mang số lần theo từng pivot và từng phía đỉnh/đáy; dashboard hiển thị số lần. | Kiểm tra chuỗi sweep lần 1, lần 2 rồi BOS trên cùng mức. |
| Phiên bản prompt | Nhật ký Agent hiển thị SHA-256 của nội dung hướng dẫn và cho lọc theo mã đầy đủ. Khi mở DB cũ, lca tính mã từ hướng dẫn trong transcript đã lưu. | Kiểm tra chuyển đổi DB cũ, ghi lượt mới với nội dung khác, đọc mã và lọc qua API. |

Sau khi tích hợp đủ bốn phần, **83/83 test của lca đạt**, còn một cảnh báo thư viện TestClient. JavaScript qua kiểm tra cú pháp. Bộ test chạy bằng dữ liệu riêng và vô hiệu hóa việc tìm chương trình Agy. Chế độ nhiều mục tiêu thuộc backtest; mặc định vẫn là một mục tiêu. Các phép kiểm tra xác nhận cách tính và ghi nhận giao dịch, chưa đánh giá chiến lược chốt lời nào sinh lời cao hơn trên thị trường.

## Xếp hạng cùng chiều trong ngày trên 18 hợp đồng · kỳ giữ 1 ngày · 01/12/2026

**Trong mẫu 18 hợp đồng, mã LONG điểm cao có lợi thế tương đối rõ hơn mã SHORT điểm cao.** Với LONG, mã cao nhất lỗ trung bình 0,118% sau chi phí, so với mức lỗ 0,407% của mã thấp nhất cùng ngày. Chênh lệch +0,289 điểm phần trăm dương ở 7/9 kỳ. Với SHORT, chênh lệch chỉ +0,072 điểm phần trăm, dương ở 5/9 kỳ và mã điểm cao có tỷ lệ thắng thấp hơn. Khoảng ước lượng 95% của chênh lệch lợi nhuận bao gồm 0 ở cả hai chiều. Mẫu này gợi ý điểm có thể giúp lọc bớt mã LONG yếu, nhưng chưa xác nhận được lợi thế xếp hạng ổn định hoặc lợi nhuận dương khi chọn mã đứng đầu.

| Chiều | Ngày so được / 548 | Lãi ròng mã cao | Lãi ròng mã thấp | Cao trừ thấp (điểm %) | Khoảng 95% (điểm %) | Kỳ chênh dương |
|---|---:|---:|---:|---:|---:|---:|
| LONG | 335 | -0,118% | -0,407% | +0,289 | -0,213 đến +0,805 | 7/9 |
| SHORT | 401 | -0,009% | -0,081% | +0,072 | -0,190 đến +0,337 | 5/9 |

| Chiều | Tỷ lệ thắng mã cao | Tỷ lệ thắng mã thấp | Chênh tỷ lệ thắng (điểm %) | Khoảng 95% (điểm %) | Tỷ lệ ngày mã cao lãi hơn mã thấp | Trung vị chênh lãi (điểm %) |
|---|---:|---:|---:|---:|---:|---:|
| LONG | 45,21% | 42,06% | +3,14 | -2,737 đến +8,964 | 48,96% | -0,066 |
| SHORT | 46,66% | 48,95% | -2,29 | -6,792 đến +2,088 | 49,63% | -0,018 |

**Chín kỳ kiểm định ngoài mẫu.** Mỗi ô là trung bình lợi nhuận ròng của mã điểm cao nhất trừ mã điểm thấp nhất trong các ngày so được của kỳ đó. Kết quả gộp bên trên cho mỗi ngày trọng số bằng nhau.

| Kỳ UTC | Ngày LONG | Chênh LONG (điểm %) | Ngày SHORT | Chênh SHORT (điểm %) |
|---|---:|---:|---:|---:|
| 06/2025–07/2025 | 49 | +0,726 | 31 | -0,762 |
| 08/2025–09/2025 | 48 | +0,329 | 37 | -0,344 |
| 10/2025–11/2025 | 20 | -1,777 | 51 | +0,101 |
| 12/2025–01/2026 | 32 | +0,213 | 46 | +0,740 |
| 02/2026–03/2026 | 28 | +0,246 | 51 | +0,293 |
| 04/2026–05/2026 | 49 | +0,411 | 45 | +0,326 |
| 06/2026–07/2026 | 33 | +1,904 | 51 | -0,200 |
| 08/2026–09/2026 | 56 | +0,797 | 34 | -0,236 |
| 10/2026–11/2026 | 20 | -3,021 | 55 | +0,266 |

**Độ nhạy với phạm vi quét.** Cả ba cách chọn đều dùng thanh khoản ngày trước, sau đó mới chia LONG/SHORT. Số ngày đủ mã để ghép cặp có thể khác nhau giữa các cách chọn.

| Phạm vi | Ngày LONG | Chênh LONG (điểm %) | Ngày SHORT | Chênh SHORT (điểm %) |
|---|---:|---:|---:|---:|
| Toàn bộ mã đủ thanh khoản trong 18 mã | 335 | +0,289 | 401 | +0,072 |
| Tối đa 12 mã thanh khoản nhất trong 18 mã | 297 | +0,220 | 355 | +0,043 |
| Tối đa 4 mã thanh khoản nhất trong 6 mã ban đầu | 175 | +0,149 | 248 | +0,015 |

**Cách chọn hợp đồng và nhãn.** Sáu mã cũ là BTC, ETH, BNB, SOL, XRP, DOGE. Bổ sung ADA, AVAX, LINK, LTC, BCH, TRX, DOT, ATOM, ETC, NEAR, FIL và UNI. Đây là danh sách cố định gồm perpetual USDT có lịch sử dài, chưa đại diện cho mọi hợp đồng Binance hay các mã đã hủy niêm yết. Mỗi ngày 00:00 UTC dùng quote volume 24 giờ vừa kết thúc, ngưỡng 10 triệu USDT và chính hàm quét kỹ thuật của lca trên 220 nến đóng mỗi khung. Bỏ mã trung tính. Trong từng chiều, so hai đầu của điểm tuyệt đối: SHORT điểm cao là thiên hướng giảm mạnh. Nếu đồng điểm tại một đầu, chia đều trọng số giữa các mã đó. Ngày không có ít nhất hai mức điểm khác nhau trong cùng chiều được bỏ riêng cho chiều đó. Một ngày có thể có cả so sánh LONG và SHORT.

**Chia thời gian.** Tái dựng điểm từ 01/12/2024 đến 30/11/2026. Sáu tháng đầu làm lịch sử ban đầu; đánh giá chín kỳ hai tháng từ 01/06/2025. Trước mỗi kỳ chỉ thống kê các giao dịch quá khứ đã kết thúc. Quy tắc chọn hai đầu và ngưỡng điểm có hướng 25 cố định, không tối ưu bằng nhãn tương lai. Chỉ xét kỳ giữ một ngày nên có thể dùng cả ngày cuối mỗi kỳ. Vào ở giá mở ngày, thoát ở giá đóng ngày; mỗi chiều tính 0,04% phí và 0,02% trượt giá bất lợi. Funding dùng rate, mark price thực tế và quy ước biên giờ của nghiên cứu trước. Lợi nhuận tính trên danh nghĩa vào lệnh, chưa phản ánh thanh khoản khớp thực tế hay tác động quy mô vốn.

**Kiểm tra và bất định.** Đối chiếu lại điểm và nhãn có hướng của lượt quét cũ; kiểm tra giá vào/ra và quote volume trên nến 15 phút. Tính lại độc lập các cặp cùng chiều từ bảng tín hiệu, bao gồm trường hợp đồng điểm. Khoảng 95% dùng 5.000 lần lấy mẫu lại theo khối tròn 7 ngày trong từng kỳ, giữ hai vế so sánh cùng ngày, rồi gộp theo số ngày so được. Các khoảng là ước lượng riêng cho từng chiều, chưa điều chỉnh cho nhiều phép so sánh. Phép thử hồi cứu này không đo khả năng khớp lệnh trực tiếp. Chỉ dùng lca và dữ liệu Binance công khai; không gọi Agy.

[Bảng tổng hợp](ranking-side-1d/summary.json) · [Số liệu chín kỳ](ranking-side-1d/folds.csv) · [Mã điểm cao và thấp theo ngày](ranking-side-1d/daily.csv) · [Điểm quét và kết quả sau chi phí](ranking-side-1d/scans.csv) · [Mã tính toán](ranking-side-1d/evaluate.py)

## Điểm quét có xếp hạng được hợp đồng? · 01/12/2026

**Kỳ giữ một ngày cho thấy dấu hiệu rõ nhất khi gộp theo nhóm điểm:** lợi nhuận ròng trung bình mỗi lệnh tăng từ −0,225% lên −0,045% rồi +0,315%. Nhưng khi so trực tiếp các hợp đồng cùng ngày, mã điểm cao nhất chỉ hơn mã điểm thấp nhất 0,115 điểm phần trăm, và chỉ hơn ở 5/9 kỳ xét theo chênh lệch trung bình của kỳ. Khoảng bất định bao gồm cả trường hợp thứ hạng bị đảo. Chưa đủ bằng chứng để dùng điểm làm tiêu chí chọn mã độc lập ở bất kỳ kỳ giữ nào đã thử.

### Kết quả ngoài mẫu theo nhóm điểm

Cùng 1.530 tín hiệu có hướng được đối chiếu ở cả ba kỳ giữ. Tỷ lệ thắng là tỷ lệ có lợi nhuận ròng dương. Lợi nhuận là trung bình số học từng giao dịch mô phỏng, trên giá trị danh nghĩa lúc vào lệnh, đã trừ phí, trượt giá và funding.

| Nhóm điểm | Số tín hiệu | 4 giờ · thắng | 4 giờ · lãi ròng | 1 ngày · thắng | 1 ngày · lãi ròng | 3 ngày · thắng | 3 ngày · lãi ròng |
|---|---:|---:|---:|---:|---:|---:|---:|
| 25–49 | 538 | 39,03% | -0,166% | 48,14% | -0,225% | 49,81% | +0,044% |
| 50–74 | 663 | 38,76% | -0,175% | 47,21% | -0,045% | 46,15% | -0,106% |
| 75–100 | 329 | 42,86% | -0,094% | 51,06% | +0,315% | 46,20% | +0,168% |

Ở 4 giờ, cả ba nhóm đều lỗ sau chi phí. Ở 3 ngày, nhóm điểm cao có lợi nhuận trung bình lớn nhất nhưng tỷ lệ thắng thấp hơn nhóm 25–49. Vì vậy cần đọc riêng hai chỉ tiêu: chọn mã sinh lời trung bình cao hơn và chọn mã có xác suất thắng cao hơn là hai mục tiêu khác nhau.

### So trực tiếp điểm cao nhất với thấp nhất cùng ngày

Có 427 ngày mà ít nhất hai hợp đồng có hướng và khác điểm. Mỗi ngày lấy kết quả mã cao nhất trừ mã thấp nhất, theo chiều LONG/SHORT riêng của từng mã. Nếu đồng điểm ở một đầu, lấy trung bình các mã tại đầu đó. Mỗi ngày có trọng số bằng nhau. Điều này giúp giảm ảnh hưởng của việc các nhóm điểm thường xuất hiện ở những ngày thị trường khác nhau. Các chênh lệch dưới đây tính bằng **điểm phần trăm**.

| Kỳ giữ | Chênh tỷ lệ thắng | Khoảng 95% | Chênh lợi nhuận ròng | Khoảng 95% | Số kỳ chênh lợi nhuận dương |
|---|---:|---:|---:|---:|---:|
| 4 giờ | +3,12 | -1,190 đến +7,394 | +0,055 | -0,040 đến +0,148 | 6/9 |
| 1 ngày | +0,62 | -3,691 đến +4,968 | +0,115 | -0,084 đến +0,327 | 5/9 |
| 3 ngày | +2,50 | -1,813 đến +6,847 | +0,169 | -0,239 đến +0,597 | 6/9 |

| Kỳ kiểm định (tháng bắt đầu, 2 tháng/kỳ) | 4 giờ · chênh lãi ròng | 1 ngày · chênh lãi ròng | 3 ngày · chênh lãi ròng |
|---|---:|---:|---:|
| 2025-06 | -0,023 | +0,459 | +0,369 |
| 2025-08 | +0,210 | +0,317 | +0,426 |
| 2025-10 | +0,021 | -0,260 | -0,781 |
| 2025-12 | +0,091 | -0,002 | +0,351 |
| 2026-02 | +0,121 | +0,085 | +0,089 |
| 2026-04 | +0,152 | -0,052 | -0,144 |
| 2026-06 | -0,089 | -0,163 | -0,103 |
| 2026-08 | -0,210 | +0,295 | +0,906 |
| 2026-10 | +0,232 | +0,294 | +0,312 |

**Thiết kế cuốn chiếu.** Tái sử dụng điểm tính tại 00:00 UTC của bộ quét lca trên sáu perpetual USDT, mỗi ngày chọn bốn hợp đồng theo thanh khoản đã biết. Loại thiên hướng trung tính. Nhóm điểm cố định là [25,50), [50,75) và [75,100]; không chọn ngưỡng theo lợi nhuận kiểm định. Từ 12/2024 đến 05/2025 là lịch sử ban đầu. Chín kỳ ngoài mẫu liên tiếp kéo dài từ 06/2025 đến 11/2026. Tại mỗi mốc, thống kê quá khứ chỉ dùng mẫu có đủ cả 72 giờ đã kết thúc. Trong kỳ kiểm định cũng bỏ hai ngày vào lệnh cuối kỳ cho cả ba kỳ giữ để mọi nhãn kết thúc trong kỳ và có cùng tập so sánh. Vì vậy có 1.530 tín hiệu thay vì 1.580 ở phép kiểm định Brier trước. Quy tắc xếp hạng bằng điểm có sẵn, không cần khớp mô hình mới.

**Giá và chi phí.** Vào tại giá mở đầu ngày, thoát tại giá đóng cuối kỳ 4, 24 hoặc 72 giờ. Phí 0,04% và trượt giá bất lợi 0,02% cho mỗi chiều. Funding tính theo rate và mark price thực tế tại các kỳ nằm giữa hai thời điểm; dùng cùng quy ước biên giờ của nghiên cứu trước. Không đòn bẩy, không stop hay target. Toàn bộ kết quả 24 giờ được đối chiếu với nhãn cũ. Giá biên và nhãn ngoài mẫu của ba kỳ giữ được kiểm tra lại bằng nến 15 phút.

**Độ bất định.** Khoảng 95% dùng 5.000 lần lấy mẫu lại theo khối tròn 7 ngày trong từng kỳ, giữ các hợp đồng cùng ngày đi cùng nhau và cho phép nhãn 3 ngày chồng lấn. Đây là khoảng ước lượng riêng cho từng phép so sánh. Các ngày có lệnh chồng nhau không tạo thành đường lợi nhuận danh mục. Kết quả chỉ áp dụng cho nhóm hợp đồng, kỳ giữ, quy tắc vào/ra và mức chi phí đã thử. Không sử dụng Agy.

[Tổng hợp ba kỳ giữ](ranking-walkforward/summary.json) · [Nhóm điểm theo từng kỳ, gồm cả lịch sử huấn luyện](ranking-walkforward/fold-bands.csv) · [Chênh lệch cùng ngày](ranking-walkforward/daily-spreads.csv) · [Từng giao dịch mô phỏng ngoài mẫu](ranking-walkforward/observations.csv) · [Mã tái lập phép đo](ranking-walkforward/evaluate.py)

## Kiểm định cuốn chiếu trên hai năm lịch sử Binance · 01/12/2026

**Tỷ lệ thắng cố định cho dự báo tốt hơn trong 8/9 kỳ.** Trên 1.580 mẫu ngoài huấn luyện, Brier của lca là **0,25288**, so với **0,25058** của đường cơ sở. Brier càng thấp càng tốt. Chênh lệch gộp **+0,00230** cho thấy việc chia theo điểm quét chưa giúp ước lượng xác suất thắng tốt hơn cho chiến lược giữ một ngày này.

**Dữ liệu và thiết kế.** Mở rộng từ 214 lên 730 ngày, từ 01/12/2024 đến hết 30/11/2026 UTC. Đã tải thêm nến và funding Binance cho 516 ngày trước giai đoạn cũ, chạy lại bộ quét kỹ thuật rồi ghép với 214 ngày đã quét. Giữ nguyên sáu hợp đồng, cách chọn bốn mã theo thanh khoản ngày trước, ngưỡng 10 triệu USDT, bốn khung nến, kỳ giữ một ngày và giả định chi phí ở phần phương pháp bên dưới. Có 2.920 lượt xếp hạng, 2.091 lượt có nhãn và 829 lượt trung tính. Sáu tháng đầu cung cấp 511 mẫu huấn luyện ban đầu. [Nguồn nến Binance USDⓈ-M](https://fapi.binance.com/fapi/v1/klines) · [Lịch sử funding Binance](https://fapi.binance.com/fapi/v1/fundingRate)

Mỗi kỳ kiểm định kéo dài hai tháng. Trước ngày đầu kỳ, lca khớp lại mô hình trên toàn bộ nhãn đã kết thúc từ 01/12/2024. Đường cơ sở dùng tỷ lệ thắng của đúng tập huấn luyện đó và giữ cố định suốt kỳ. Cả hai dùng chung từng quan sát kiểm định. lca giữ khoảng điểm rộng 10 và tối thiểu 30 mẫu huấn luyện mỗi khoảng. Cả 1.580 mẫu có hướng trong chín kỳ đều đủ điều kiện. Mỗi mẫu xuất hiện đúng một lần ở vai trò kiểm định. Chỉ chạy tính toán kỹ thuật cục bộ, không gọi Agy.

| Kỳ kiểm định (UTC) | Mẫu huấn luyện | Mẫu kiểm định | Tỷ lệ cố định | Brier lca | Brier cố định | Chênh lệch lca − cố định |
|---|---:|---:|---:|---:|---:|---:|
| 06/2025–07/2025 | 511 | 181 | 43,44% | 0,25971 | 0,25683 | +0,00288 |
| 08/2025–09/2025 | 692 | 175 | 45,66% | 0,24891 | 0,24420 | +0,00471 |
| 10/2025–11/2025 | 867 | 167 | 44,75% | 0,25607 | 0,25370 | +0,00238 |
| 12/2025–01/2026 | 1034 | 172 | 45,74% | 0,25101 | 0,25033 | +0,00068 |
| 02/2026–03/2026 | 1206 | 173 | 46,10% | 0,25723 | 0,25490 | +0,00233 |
| 04/2026–05/2026 | 1379 | 178 | 47,14% | 0,25892 | 0,25018 | +0,00874 |
| 06/2026–07/2026 | 1557 | 179 | 47,33% | 0,25065 | 0,24937 | +0,00128 |
| 08/2026–09/2026 | 1736 | 169 | 47,35% | 0,24728 | 0,24710 | +0,00018 |
| 10/2026–11/2026 | 1905 | 186 | 46,98% | 0,24623 | 0,24864 | -0,00240 |

**Độ bất định.** Kết quả gộp tính theo số mẫu thực tế của từng kỳ. Khoảng 95% ước lượng cho chênh lệch Brier là **+0,00038 đến +0,00428**, với 4.000 lần lấy mẫu lại theo khối tròn 7 ngày trong từng kỳ, giữ mọi hợp đồng cùng ngày đi cùng nhau. Dùng khối 14 ngày cho khoảng **+0,00052 đến +0,00414**. Đây là độ bất định trên các dự báo ngoài mẫu đã ghi nhận; phép lấy mẫu lại không ước lượng biến động do huấn luyện lại trên một lịch sử khác.

**Vì sao tháng 10–11/2026 khác báo cáo cũ?** Đây là kỳ duy nhất lca tốt hơn: 0,24623 so với 0,24864. Tập huấn luyện tăng từ 446 lên 1.905 mẫu, nên kỳ này chấm được đủ 186 mẫu thay vì 158. Ngay trên đúng 158 mẫu cũ, mô hình mở rộng cũng đạt 0,24817 so với 0,24976. Kết quả đổi chiều ở kỳ cuối không lặp lại trong tám kỳ trước. Đây vẫn là kiểm định hồi cứu trên sáu hợp đồng đã chọn; tháng 10–11/2026 đã được xem ở báo cáo trước. Kết luận áp dụng cho việc chuyển điểm thành xác suất thắng theo nhãn đã định, chưa trả lời liệu bảng xếp hạng có ích cho kỳ giữ hoặc mục tiêu khác.

Đã đối chiếu độc lập danh sách bốn hợp đồng mỗi ngày với quote volume lịch sử, dựng lại từng xác suất chỉ từ dữ liệu quá khứ và tính lại cả hai Brier cho chín kỳ. [Bảng chín kỳ](calibration-walkforward/folds.csv) · [1.580 dự báo ngoài mẫu](calibration-walkforward/predictions.csv) · [2.920 lượt quét và nhãn](calibration-walkforward/scans.csv) · [Kết quả và mô hình từng kỳ](calibration-walkforward/results.json)

## Kiểm định lịch sử Binance ngày 01/12/2026

**Hiệu chuẩn theo khoảng điểm chưa cải thiện dự báo thắng/thua trong hai tháng kiểm định.** Brier score của lca là **0,25219**. Dự báo cố định 47,31% cho mọi mẫu, lấy từ tỷ lệ thắng của tập huấn luyện, đạt **0,24970** trên đúng cùng 158 quan sát. Brier càng thấp càng tốt. Chênh lệch 0,00249 nghiêng về dự báo cố định. Chừng đó chưa đủ để dùng điểm quét làm xác suất thắng cho giao dịch mới.

| Giai đoạn (UTC, gồm cả hai đầu) | Ngày quét | Lượt hợp đồng | Trung tính | LONG / SHORT có nhãn | Thắng / thua sau chi phí | Tỷ lệ thắng |
|---|---:|---:|---:|---:|---:|---:|
| Huấn luyện 01/05–30/09/2026 | 153 | 612 | 166 | 223 / 223 | 211 / 235 | 47,31% |
| Kiểm định 01/10–30/11/2026 | 61 | 244 | 58 | 25 / 161 | 86 / 100 | 46,24% |

**Cách tạo mẫu.** Tải 168.348 nến ở bốn khung thời gian và 3.852 bản ghi funding cho sáu perpetual BTCUSDT, ETHUSDT, BNBUSDT, SOLUSDT, XRPUSDT và DOGEUSDT. Mỗi ngày lúc 00:00 UTC (07:00 Việt Nam), chạy lại chính hàm `scan_contracts` của lca với đồng hồ lịch sử. Thanh khoản lấy từ quote volume của ngày vừa đóng, đặt ngưỡng 10 triệu USDT và lấy tối đa bốn mã thanh khoản nhất trong sáu mã. Mỗi khung chỉ nhận 220 nến đã đóng trước thời điểm quét, kể cả ở ngày quét đầu tiên. Có đúng 4 mã được xếp hạng mỗi ngày. Đã kiểm tra lại volume ngày trước và giá biên dùng gắn nhãn bằng nến 15 phút. [Nguồn nến Binance USDⓈ-M](https://fapi.binance.com/fapi/v1/klines) · [Nguồn funding Binance](https://fapi.binance.com/fapi/v1/fundingRate)

**Định nghĩa thắng.** Với thiên hướng LONG hoặc SHORT, mô phỏng vào theo giá mở đầu ngày quét, thoát theo giá đóng cuối cùng của ngày UTC đó. Áp dụng trượt giá bất lợi 0,02% và phí 0,04% mỗi chiều. Funding dùng rate và mark price của từng kỳ nằm trong thời gian giữ; kỳ lệch tối đa một giây so với giờ tròn được quy về giờ tròn, giả định vào sau kỳ funding đầu ngày. Lợi nhuận ròng dương nhận nhãn 1, còn lại nhận nhãn 0. Giữ dòng trung tính trong CSV để đối soát và bỏ khỏi phép hiệu chuẩn. Mô phỏng giữ trọn ngày, không có stop, target hoặc đòn bẩy. Giá mở cửa giả định có thể khác giá khớp sau khi quét thật.

**Tách thời gian.** Nhãn huấn luyện cuối cùng kết thúc trước 00:00 UTC ngày 01/10. Từ mốc đó, API chỉ dùng nhãn để đánh giá. Giữ tham số mặc định của lca: khoảng 10 điểm, tối thiểu 30 mẫu huấn luyện mỗi khoảng. Không điều chỉnh tham số theo kết quả tháng 10–11. Tập kiểm định có 158/186 mẫu được chấm Brier (84,95%). Có 28 mẫu thuộc hai khoảng thiếu dữ liệu huấn luyện.

| Khoảng điểm | Mẫu huấn luyện | Tỷ lệ thắng huấn luyện | Thắng / mẫu kiểm định | Tỷ lệ thắng kiểm định | Dùng chấm Brier |
|---|---:|---:|---:|---:|---|
| [20, 30) | 19 | 57,9% | 7/15 | 46,7% | Không |
| [30, 40) | 64 | 46,9% | 14/26 | 53,8% | Có |
| [40, 50) | 88 | 47,7% | 13/31 | 41,9% | Có |
| [50, 60) | 82 | 46,3% | 16/41 | 39,0% | Có |
| [60, 70) | 63 | 47,6% | 10/21 | 47,6% | Có |
| [70, 80) | 61 | 45,9% | 11/24 | 45,8% | Có |
| [80, 90) | 44 | 43,2% | 12/15 | 80,0% | Có |
| [90, 100] | 25 | 52,0% | 3/13 | 23,1% | Không |

**Giới hạn diễn giải.** Kết quả áp dụng cho nhóm sáu hợp đồng chọn trước và kỳ giữ một ngày. Nhiều quan sát cùng ngày chịu chung biến động thị trường. Tỷ trọng SHORT tăng từ 50% khi huấn luyện lên 86,6% khi kiểm định. Khoảng 80–89 thắng 12/15 lần ở tập kiểm định, nhưng chỉ có 15 quan sát và khoảng 90–100 chỉ thắng 3/13. Chưa có bằng chứng ổn định rằng điểm càng cao thì khả năng thắng càng lớn.

**Tệp kết quả.** CSV ghi cả điểm có dấu, xếp hạng, giá khớp giả định, funding, lợi nhuận ròng, nhãn và dự báo ngoài mẫu cho những nhóm đủ điều kiện. Tệp đầu vào có thể nạp trực tiếp ở **Scanner → Hiệu chuẩn điểm quét** để tái lập kết quả API. [Nhật ký 856 lượt quét](calibration-2026-12-01/scans.csv) · [Mẫu huấn luyện và kiểm định](calibration-2026-12-01/input.json) · [Kết quả hiệu chuẩn và đường cơ sở](calibration-2026-12-01/results.json)

## Kết quả sau khi tích hợp vào lca

**Đã tích hợp hai chức năng vào dashboard và API của dự án hiện tại.** Chế độ quét mặc định tiếp tục dùng danh sách BTC, ETH, BNB. Chế độ **Perpetual USDT** lọc thanh khoản trên toàn bộ hợp đồng USDT perpetual đang giao dịch, xét tối đa 100 mã mỗi lượt và lưu bảng xếp hạng vào lịch sử. Chế độ mở rộng chạy kỹ thuật; AI, Telegram và Trader không được kích hoạt từ lượt quét này.

| Kiểm chứng sau tích hợp | Kết quả |
|---|---|
| Bộ test của lca | 76/76 đạt. Tăng 5 trường hợp so với mốc 71, gồm lọc hợp đồng, loại khung bị cũ, kiểm tra biên của khoảng điểm, mẫu thưa và dữ liệu sai |
| Bộ test gốc audited | 45/45 đạt. Cả hai bộ còn một cảnh báo thư viện TestClient như lần chạy ban đầu |
| Binance thật qua tác vụ nền | 110 mã qua ngưỡng thanh khoản tại thời điểm đo. Chọn 8 mã thanh khoản cao nhất, xếp hạng đủ 8 mã, đọc lại kết quả từ lịch sử qua HTTP 200 |
| Chrome và dashboard | Chọn Perpetual USDT, quét 1 mã, nhận kết quả BTCUSDT. Nạp tệp JSON qua ô chọn tệp và hiển thị bảng hiệu chuẩn cùng Brier 1,0000 cho ca mẫu dự báo 1, kết quả 0 |
| Kiểm định số học | Hai mẫu huấn luyện trong khoảng cuối cho tỷ lệ thắng 0,5. Hai trong ba mẫu kiểm định đủ điều kiện, Brier 0,25. Điểm 100 được tính vào khoảng cuối |

**Cách đọc điểm.** Với mỗi khung, bộ quét xét EMA, RSI, MACD và khối lượng. Bốn khung 15m, 1h, 4h và 1d có trọng số lần lượt 1, 2, 3 và 4. Mã thiếu, cũ hoặc hổng dữ liệu ở một khung bị loại và có lý do trong kết quả. Bảng xếp hạng dùng trị tuyệt đối của điểm có dấu, trên thang 0–100. Điểm từ +25 mang thiên hướng LONG, từ −25 trở xuống mang thiên hướng SHORT. Chọn phương pháp `usdt-perpetual-bias-v1` khi tổng hợp dữ liệu của chế độ này.

**Hiệu chuẩn.** Người dùng cung cấp điểm và nhãn thắng/thua cùng định nghĩa. Dashboard và API trả số mẫu, tỷ lệ thắng từng khoảng và Brier score cho phần tập kiểm định rơi vào nhóm đủ mẫu. Mặc định cần 30 mẫu huấn luyện mỗi khoảng 10 điểm. Nhóm cuối bao gồm 100. Các con số Brier trong bảng là kết quả kiểm tra phép tính bằng dữ liệu giả lập. Kết quả kiểm định với nhãn từ dữ liệu thị trường thực tế được cập nhật ở phần ngày 01/12 phía trên.

Phần dưới ghi lại kết quả rà soát **trước khi tích hợp**, gồm số đường dẫn và chức năng của từng phiên bản tại mốc ban đầu.

**Kết luận.** Nên tiếp tục dùng dự án hiện tại làm nền cho quy trình phân tích và giao dịch mô phỏng. Bằng chứng mạnh nhất là cách xử lý nến vào lệnh, kiểm tra tín hiệu hết hạn và đối soát số dư sau khi khớp. Bản audited đáng tham khảo cho bộ quét nhiều hợp đồng và chức năng hiệu chuẩn điểm theo kết quả đã gắn nhãn. Cần sửa các lỗi bên dưới trước khi lấy số liệu backtest hoặc luồng cảnh báo của bản này làm căn cứ vận hành.

## Kết quả chạy

| Phép thử | Audited | Hiện tại |
|---|---|---|
| Toàn bộ pytest đi kèm | 45/45 đạt trong 1,67 giây | 71/71 đạt trong 2,62 giây |
| Các đường dẫn HTTP do ứng dụng khai báo | Gọi 37/37, tất cả trả 200 trong kịch bản có dữ liệu mô phỏng | Bộ test đi qua 37/54. Gọi bổ sung 17 đường dẫn còn lại, gồm cả nhánh từ chối đầu vào |
| WebSocket | Nhận được mark BTCUSDT thật, bộ nhớ đệm có 4 mục | Nhận được gói dữ liệu trên cả hai đường WebSocket của dashboard |
| Giao diện | Tải HTML qua HTTP và kiểm tra cú pháp JavaScript | Kiểm thử HTTP và kiểm tra cú pháp JavaScript |
| Dịch vụ giám sát độc lập | Worker chạy thành tiến trình riêng, hoàn thành một lượt quét, ghi lịch sử và dừng qua API trên macOS | Chạy thêm ứng dụng phụ binance_futures_live_monitor. Monitor kết nối nguồn thật, thấy 914 mã ở thời điểm đo, mở WebSocket và tải được CSV |

Hai bộ test cùng có một cảnh báo về thư viện TestClient. Mỗi bộ chạy từ bản sao riêng ở thư mục tạm, với dữ liệu SQLite riêng và không sao chép .env đang dùng. Số đường dẫn đếm theo cặp phương thức và mẫu URL, bỏ các trang tài liệu tự sinh. Đây là độ phủ điểm vào, không phải tỷ lệ bao phủ dòng mã hay mọi tình huống nghiệp vụ.

### Những gì đã chạy ở bản audited

- **Luồng có thể lặp lại.** Máy chủ HTTP nội bộ cung cấp nến, dữ liệu futures và câu trả lời AI cố định. Ứng dụng thật thực hiện tính chỉ báo, cấu trúc thị trường, tổng hợp bốn khung thời gian, ba bước phân tích AI, ghi và đọc lịch sử. Đã nạp nội dung của cả 11 skill. Đây là tài liệu Markdown dùng trong prompt.
- **Scanner, tín hiệu và paper.** Scanner xếp hạng một mã. Kế hoạch được lưu, chấm 75 điểm, mở thành vị thế paper rồi nhận sự kiện TP3. Backtest với dữ liệu mô phỏng ghi 7 giao dịch đóng. Đã gọi thêm chức năng hiệu chuẩn, làm mới paper, xem lịch sử cảnh báo và chạy đủ vòng đời worker.
- **Nguồn thật.** Binance trả mark price dương cho BTCUSDT. Snapshot futures trả đủ các nhóm dữ liệu, scanner giới hạn một mã hoàn tất, backtest 250 nến ghi một giao dịch đóng. Endpoint tạo kế hoạch trả trạng thái validated. Các kết quả này kiểm chứng đường truyền và luồng xử lý. Mẫu một mã không đủ để đánh giá hiệu quả chiến lược.
- **AI thật.** Ollama phản hồi truy vấn danh sách và có đúng model qwen3:8b. Khi gọi toàn bộ phân tích BTCUSDT với cấu hình mặc định, API trả HTTP 503 sau 181,2 giây, với chi tiết “Ollama request failed”. Thời gian phù hợp với ngưỡng chờ 180 giây. Thông báo không cho biết bước AI nào gặp lỗi. Luồng ba bước chỉ hoàn tất với đầu ra model mô phỏng trong lần kiểm tra này.
- **Telegram.** Đã gọi hai API gửi cảnh báo với bộ gửi mô phỏng và kiểm tra số lần gửi. Chưa xác minh giao tin tới người nhận thật.
- **Phạm vi nền tảng.** Đã chạy ứng dụng Python và worker trên macOS. Hai tệp install.bat và start.bat dành cho Windows chỉ được đối chiếu nội dung. Chưa kiểm thử thao tác giao diện bằng trình duyệt hoặc độ ổn định khi chạy liên tục nhiều ngày.

## Các lỗi của bản audited

| Mức | Vị trí trong bản audited | Điều kiện và hậu quả | Bằng chứng |
|---|---|---|---|
| P1 | app/backtest/engine.py, dòng 25–57 | Xét biên độ nến trước khi mở vị thế tại giá mở cửa của chính nến đó. Vị thế mới bỏ qua SL/TP của nến vào. Nếu vị thế cũ thoát giữa nến, vị thế thay thế còn có thể nhận giá mở cửa đã qua. | Ca thử long vào 100, SL 97, đáy nến 96 vẫn cho open_at_end. |
| P1 | app/services/scanner_supervisor.py, dòng 12 | Đọc trạng thái dùng os.kill(pid, 0). Trên Windows thao tác này có thể kết thúc worker. Tệp PID cũ còn có thể trỏ tới tiến trình khác. | Đối chiếu mã với [hành vi Windows trong tài liệu Python](https://docs.python.org/3/library/os.html#os.kill). Chưa chạy trực tiếp trên Windows. |
| P1 | app/alerts/telegram.py, dòng 21–24 và app/main.py, dòng 250, 268 | Khi Telegram trả lỗi HTTP, chuỗi ngoại lệ có thể mang URL chứa token. Hai API đưa chuỗi này vào nội dung phản hồi 502. | Lần theo đường đi của ngoại lệ trong mã. Cần chuyển thành thông báo lỗi đã bỏ URL. |
| P2 | app/main.py, dòng 43–49, 325–329 | Bật AUTO_SCAN_ENABLED theo README làm API báo đã bật, trong khi startup chỉ xét SCANNER_WORKER_AUTOSTART. | Khởi động với cờ đầu bật và cờ sau tắt. API báo bật, worker báo dừng, số lượt gọi scanner bằng 0. |
| P2 | app/main.py, dòng 388, 430–435 | Làm mới giá đóng bản ghi tín hiệu nhưng dữ liệu kế hoạch vẫn là validated. API mở vị thế chỉ kiểm tra kế hoạch đã lưu. | Đưa giá qua stop, xác nhận SQLite ghi closed, gọi mở lại vẫn nhận HTTP 200. |
| P2 | app/paper/engine.py, dòng 33–34 | Hàm chấp nhận một hoặc hai mục tiêu nhưng dùng tỷ trọng dành cho ba mục tiêu. | Sau khi chạm tất cả mục tiêu, còn 67% với một mục tiêu, 34% với hai. Ca đối chứng ba mục tiêu đóng hết. |
| P2 | app/main.py, dòng 297–306 và app/analysis/scanner.py, dòng 45–62 | Thiếu ba khung, điểm của khung 4h còn lại được quy đổi thành điểm tổng hợp và có thể tạo tín hiệu. | Cho 15m, 1h, 1d rỗng. API vẫn lưu kế hoạch LONG, điểm 80. |
| P2 | app/signals/engine.py, dòng 40–55 | Không kiểm tra mọi mức giá sau khi tính mục tiêu. Kế hoạch SHORT có thể có mục tiêu âm, khiến vị thế không thể chạm mục tiêu cuối bằng giá hợp lệ. | Giá vào 100, ATR 2, hệ số 20 cho TP3 bằng −20 và trạng thái validated. |
| P2 | app/config.py, dòng 17 và app/main.py, dòng 265–270 | Có cấu hình thời gian chờ Telegram nhưng gửi lại cùng một lượt quét vẫn tạo thêm lần gửi. | Gọi cùng endpoint hai lần liên tiếp với cấu hình mặc định 60 phút. Bộ gửi mô phỏng nhận đủ hai lần. |

P1 cần xử lý trước khi dùng chức năng bị ảnh hưởng. P2 gây sai lệch trạng thái, tín hiệu hoặc hành vi khi gặp điều kiện tương ứng. Kết quả 45/45 cùng tồn tại với các lỗi này vì bộ test đi kèm chưa bắt những ca trên.

## So sánh theo tác vụ

| Tác vụ | Audited | Hiện tại |
|---|---|---|
| Lọc thị trường | Lọc hợp đồng perpetual USDT theo thanh khoản, cho phép xét tới 100 mã, trả tới 30 kết quả | Luồng phân tích và monitor tập trung BTC, ETH, BNB. Có phân loại chế độ thị trường và lọc kế hoạch theo chế độ |
| Tạo quyết định | Luồng phân tích AI có cổng kiểm tra. API tạo kế hoạch riêng suy hướng từ điểm scanner và có thể thông qua dữ liệu thiếu | Các ca test bao gồm dữ liệu cũ, phản biện, bằng chứng và xác nhận kế hoạch. Có lịch sử trao đổi với model và hỗ trợ Ollama/Agy |
| Backtest | Hỗ trợ nhiều mục tiêu, funding và ước lượng thanh lý. Lỗi thứ tự nến làm sai giá trị đánh giá | Mở tại nến sau tín hiệu, sau đó kiểm tra stop/target ngay trên nến vào. Có xử lý khoảng trống giá, phí và chia mẫu theo thời gian. Cùng ca long vào 100, stop 97, đáy 96 và không tính phí/trượt giá, bản hiện tại đóng tại 97 ngay trên nến vào. Hai bên dùng chiến lược khác nhau nên không so lợi nhuận trực tiếp |
| Vị thế paper | Theo dõi tín hiệu và vị thế ở hai nơi. Hai trạng thái có thể lệch nhau | Bộ test bao gồm ví, phí vào lệnh, stop khi giá nhảy, tín hiệu hết hạn, dữ liệu giá cũ, khôi phục bản sao và chặn vào lệnh theo ngân sách rủi ro |
| Tự động hóa | Có thể khởi chạy worker tách tiến trình. Cần sửa kiểm tra PID trên Windows và thống nhất cờ bật scanner | Kiểm thử vòng đời worker qua ứng dụng, quyền sở hữu một vòng chạy và phát thông báo theo lần khớp paper |
| Dữ liệu live | Cache mark và kline qua WebSocket, REST cho snapshot futures | Dashboard có monitor, thống kê độ trễ, luồng giá liên tục, CSV và WebSocket ví paper. Tải CSV mới nhất và tải theo đúng tên đều trả 200 khi có tệp hợp lệ |
| Hiệu chuẩn | Có API chia nhóm điểm có nhãn và tính Brier score trên mẫu kiểm định phù hợp | Chưa thấy API tương đương trong 54 đường HTTP đã kiểm kê. Đây là phần có thể đánh giá để dùng lại |
| Tính tương thích | API chính dùng tiền tố /api/v1, lưu bảng riêng bằng SQLAlchemy | Có các tuyến tương thích Phase 2 cùng các API nghiệp vụ riêng. Thay thư mục hoặc dùng chung tệp SQLite cần bước kiểm tra và chuyển đổi dữ liệu |

**Ưu tiên sau kiểm thử.** Giữ logic xử lý nến và ví paper của dự án hiện tại. Nếu nhập scanner hoặc hiệu chuẩn từ audited, nên giữ các ca thiếu khung thời gian, giá mục tiêu âm và mở lại tín hiệu đã đóng làm kiểm thử hồi quy. Số lượng test và phản hồi HTTP 200 không đo được độ chính xác dự báo.

## Phụ lục kiểm chứng

Hai bộ test chạy bằng `python -m pytest -q tests` tại thư mục gốc tương ứng, với các phụ thuộc từ pyproject.toml và requirements.txt. Ca mở vị thế dùng bản ghi do API tạo trước đó. Ca worker dùng một tiến trình Python thật và dịch vụ dữ liệu nội bộ. Dưới đây là nhật ký rút gọn của lượt gọi 37 đường dẫn audited.

| Phương thức | Đường dẫn | HTTP | Kết quả quan sát |
|---|---|---:|---|
| GET | `/` | 200 | Phản hồi thành công |
| GET | `/health` | 200 | status=ok |
| GET | `/api/v1/system` | 200 | Phản hồi thành công |
| GET | `/api/v1/ai/status` | 200 | available=True |
| GET | `/api/v1/skills` | 200 | Phản hồi thành công |
| GET | `/api/v1/market/price/{symbol}` | 200 | Phản hồi thành công |
| GET | `/api/v1/market/klines/{symbol}` | 200 | Phản hồi thành công |
| GET | `/api/v1/market/futures/{symbol}` | 200 | status=ok |
| GET | `/api/v1/analysis/indicators/{symbol}` | 200 | status=ok |
| GET | `/api/v1/analysis/multi-timeframe/{symbol}` | 200 | Phản hồi thành công |
| GET | `/api/v1/analysis/structure/{symbol}` | 200 | Phản hồi thành công |
| POST | `/api/v1/analysis/complete/{symbol}` | 200 | decision=LONG |
| GET | `/api/v1/analysis/history` | 200 | Phản hồi thành công |
| GET | `/api/v1/analysis/history/{run_id}` | 200 | decision=LONG |
| POST | `/api/v1/scanner/run` | 200 | status=ok, scanned_count=1 |
| GET | `/api/v1/scanner/history` | 200 | Phản hồi thành công |
| GET | `/api/v1/scanner/history/{scan_run_id}` | 200 | status=ok |
| GET | `/api/v1/alerts/telegram/status` | 200 | Phản hồi thành công |
| POST | `/api/v1/alerts/telegram/test` | 200 | status=sent, bộ gửi mô phỏng |
| POST | `/api/v1/alerts/telegram/scanner/{scan_run_id}` | 200 | status=sent, symbols_in_message=1, bộ gửi mô phỏng |
| GET | `/api/v1/alerts/history` | 200 | Phản hồi thành công |
| POST | `/api/v1/signals/plan/{symbol}` | 200 | status=validated, decision=LONG, signal_id=1 |
| GET | `/api/v1/signals/history` | 200 | Phản hồi thành công |
| GET | `/api/v1/system/automation` | 200 | Phản hồi thành công |
| POST | `/api/v1/backtest/{symbol}` | 200 | status=ok, closed_trades=7 |
| POST | `/api/v1/signals/score/{signal_id}` | 200 | score=75 |
| POST | `/api/v1/paper/refresh` | 200 | Phản hồi thành công |
| GET | `/api/v1/paper/summary` | 200 | Phản hồi thành công |
| GET | `/api/v1/market/ws/status` | 200 | connected=False, cache cục bộ, luồng thật kiểm riêng |
| GET | `/api/v1/market/ws/{symbol}` | 200 | cache cục bộ, luồng thật kiểm riêng |
| GET | `/api/v1/automation/worker/status` | 200 | running=False |
| POST | `/api/v1/automation/worker/start` | 200 | running=True |
| POST | `/api/v1/automation/worker/stop` | 200 | running=False, stopped=True |
| POST | `/api/v1/calibration/fit` | 200 | Phản hồi thành công |
| POST | `/api/v1/paper/positions/open/{signal_id}` | 200 | position_id=1 |
| POST | `/api/v1/paper/positions/{position_id}/mark` | 200 | event=TP3 |
| GET | `/api/v1/paper/positions` | 200 | Phản hồi thành công |

Ở dự án hiện tại, các ca bổ sung cố ý yêu cầu model Agy ngoài danh sách và ID phân tích/vị thế không tồn tại. Cả ba trả 422. CSV sai định dạng tên trả 404, sau đó cùng API trả đúng nội dung với tên hợp lệ market_20261130.csv. Phép thử hai WebSocket yêu cầu nhận được gói dữ liệu đầu tiên. Phần so sánh Agy dựa trên danh sách model, nhánh từ chối và test có mô phỏng. Chưa đo benchmark suy luận Agy trực tiếp.
