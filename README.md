# Local Crypto Analyst

Ứng dụng chạy **100% local** để theo dõi thị trường **Binance USDⓈ-M Futures**, phân tích đa khung thời gian (`1D`, `4H`, `1H`, `15m`), lọc chế độ thị trường (Market Regime) bằng động cơ xác định (Python Core) và phản biện quyết định giao dịch (`LONG`, `SHORT`, `NO TRADE`) bằng **Ollama LLM**.

> **Lưu ý:** Ứng dụng chỉ dùng API thị trường công khai của Binance, tích hợp **Paper Trader** mô phỏng nội bộ và cảnh báo Telegram — **không tự động gửi lệnh tiền thật lên sàn**.

---

## Điểm nổi bật của kiến trúc hiện tại (v0.4.0)

1. **Python Core giữ toàn quyền kiểm soát số học & rủi ro:**
   - Tự tính toàn bộ chỉ báo kỹ thuật (`EMA`, `RSI`, `MACD`, `ATR`, `Support/Resistance`), cấu trúc thị trường (`Swing`, `BOS`, `CHoCH`, `Sweep`), dữ liệu Futures (`Funding`, `OI`, `Taker Buy`, `Order Book`) và lọc chế độ thị trường (`TRENDING_UP`, `TRENDING_DOWN`, `RANGE`, `HIGH_VOLATILITY`, `DISLOCATED`) trong [lca/regime.py](lca/regime.py).
   - Mọi mức **Entry / SL / TP / R:R** đều do [lca/decision.py](lca/decision.py) tính toán xác định (`breakout`, `retest`, `pullback`) — **LLM tuyệt đối không được tự bịa giá hay vượt qua Decision Gate**.
   - **Bộ lọc theo chế độ thị trường (Python Core):** chặn hoàn toàn `pullback` trong `RANGE`, chặn `pullback` ngược xu hướng `4H` trong `HIGH_VOLATILITY`, yêu cầu đồng thuận xu hướng `1H` + lọc chống mua/bán đuổi theo `RSI15m`, và đặt SL chống nhiễu `1.5×ATR14(1H)` (R/R ≥ 2.0).
2. **Hội đồng LLM 3 vai chạy tuần tự (100% Tiếng Anh cho hiệu suất tối đa):**
   - `Analyst` → `Critic (Reviewer)` → `Synthesizer` dùng prompt `agents-2.0.0-en` trong [lca/agents.py](lca/agents.py) với Pydantic schema nghiêm ngặt (`extra="forbid"`).
   - Mặc định `ollama_think=False` (`Thinking OFF`) cho tốc độ ổn định và vừa chu kỳ Monitor 4 phút.
   - Tự động fallback + retry 1 lượt kèm thông báo lỗi Pydantic nếu bản Ollama trả `HTTP 501 (structured output is unavailable)`.
3. **Siêu gọn nhẹ — không phụ thuộc PyTorch/CUDA:**
   - Bộ cài chính chỉ gồm 6 thư viện nhẹ (`fastapi`, `uvicorn`, `httpx`, `psutil`, `python-dotenv`, `websockets`).
   - Nghiên cứu đối chứng Time-Series Foundation Models (`Chronos-2`, `Timestral-209M`) được tách hoàn toàn tại [research/tsfm_bench/](research/tsfm_bench/README.md) và đã chốt **NO-GO** cho vai trò lọc hướng giao dịch ở giai đoạn hiện tại.

---

## Kết quả mô phỏng lịch sử (Historical Decision Replay · 4H)

Mô phỏng trên dữ liệu lịch sử thật Binance Futures (`data/calibration-2026-12-01`, Python Core chỉ dùng dữ liệu đã đóng, chưa gồm lớp LLM), khớp lệnh bảo thủ trên nến 15m (SL ưu tiên trước TP nếu chạm cùng nến), trừ đủ phí taker 2 chiều (`8 bps`), slippage (`4 bps`) và funding thật. Replay và Paper Trader dùng chung quy tắc xác nhận nến 15m, cùng chuẩn `bias` từ `structure.py`, và cùng sàn R/R tại giá khớp (`1,5` ở điều kiện thường, `1,8` trong `HIGH_VOLATILITY`).

**Giả định riêng & giới hạn cần lưu ý:**
- Nếu chưa chạm SL hoặc TP sau 48 nến 15 phút (12 giờ), mô phỏng đóng vị thế ở giá đóng nến cuối có tính trượt giá (`TO`). Paper Trader tiếp tục theo dõi SL/TP cho đến khi vị thế đóng.
- Kết quả dưới đây là mô phỏng trên tập lịch sử cố định (chưa có chia walk-forward out-of-sample tự động trên toàn bộ bộ luật hiện tại) và **chưa chứng minh lợi ích định lượng của lớp LLM**.

### Toàn bộ lịch sử có sẵn (1.268 mốc 4H · 211,2 ngày · 553 lệnh)

| Symbol | Số lệnh | Win Rate (Wilson CI 95%) | Expectancy (Bootstrap CI 95%) | SizedNet (1% risk) | SizedDD | Profit Factor | Payoff | Thoát lệnh (TP / SL / TO) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **BTCUSDT** | 134 | 39.6% *(31.7–48.0%)* | `-0.155R` *(-0.350..+0.045)* | **-18.54%** | 29.23% | `0.970` | `1.482` | 21 / 64 / 49 |
| **ETHUSDT** | 155 | 42.6% *(35.1–50.4%)* | `+0.019R` *(-0.185..+0.215)* | **-0.72%** | 15.21% | `1.119` | `1.509` | 24 / 67 / 64 |
| **SOLUSDT** | 123 | 40.6% *(32.4–49.5%)* | `-0.017R` *(-0.228..+0.196)* | **-4.86%** | 13.49% | `1.117` | `1.630` | 19 / 54 / 50 |
| **BNBUSDT** | 141 | 34.0% *(26.7–42.2%)* | `-0.195R` *(-0.401..+0.010)* | **-20.43%** | 25.21% | `0.804` | `1.558` | 22 / 77 / 42 |

### Cửa sổ gần nhất (200 mốc 4H · 33,2 ngày · 120 lệnh — mẫu nhỏ, CI rộng)

| Symbol | Số lệnh | Win Rate (Wilson CI 95%) | Expectancy (Bootstrap CI 95%) | SizedNet (1% risk) | SizedDD | Profit Factor | Payoff | Thoát lệnh (TP / SL / TO) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **BTCUSDT** | 27 | 51.8% *(34.0–69.3%)* | `+0.110R` *(-0.265..+0.481)* | **+2.26%** | 3.68% | `1.735` | `1.611` | 5 / 7 / 15 |
| **ETHUSDT** | 32 | 62.5% *(45.2–77.1%)* | `+0.272R` *(-0.098..+0.686)* | **+9.06%** | 2.42% | `1.766` | `1.060` | 6 / 8 / 18 |
| **SOLUSDT** | 30 | 43.3% *(27.4–60.8%)* | `+0.087R` *(-0.333..+0.516)* | **+1.93%** | 3.92% | `1.255` | `1.642` | 5 / 11 / 14 |
| **BNBUSDT** | 31 | 45.2% *(29.2–62.2%)* | `+0.028R` *(-0.403..+0.474)* | **+1.92%** | 4.12% | `1.244` | `1.511` | 7 / 15 / 9 |

*(Chi tiết benchmark TSFM & Replay xem tại [research/tsfm_bench/README.md](research/tsfm_bench/README.md). Chạy lại toàn bộ lịch sử bằng `--max-evals 0`.)*

---

## Khuyến nghị cấu hình GPU & Model Ollama

| Phần cứng | Model Ollama khuyến nghị | Cấu hình | Trạng thái & ghi chú |
| :--- | :--- | :--- | :--- |
| **RTX 3060 12GB** | `qwen3.5:9b` | `Q4_K_M`, `num_ctx=8192`, `think=OFF` | *Ước lượng — chưa đo thực tế trên Windows.* |
| **RTX 4060 8GB** | `qwen3.5:4b` | `Q4_K_M`, `num_ctx=8192`, `think=OFF` | *Ước lượng (~4.7–4.9 GiB VRAM) — chưa đo thực tế trên Windows.* |
| **MacBook Apple Silicon 16GB** | `qwen3.5:4b` (Monitor) / `qwen3.5:9b` (thủ công) | `Q4_K_M`, `think=OFF` | **Đã đo thực tế** trên M3 16GB: p50 `15.3s`/lượt, `4.88 GiB` VRAM. |

---

## Cài đặt và Khởi chạy

### Windows 11
1. Cài [Python 3.12](https://www.python.org/downloads/) và [Ollama](https://ollama.com/download/windows).
2. Sao chép `.env.example` thành `.env`, sau đó chạy `install.bat`.
3. Khởi động Ollama và tải model phù hợp (ví dụ `ollama pull qwen3.5:4b` hoặc `ollama pull qwen3.5:9b`).
4. Chạy `start.bat` (hoặc `start.ps1`), mở dashboard tại [http://127.0.0.1:8000/](http://127.0.0.1:8000/) hoặc Swagger API tại [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs).

### macOS / Linux
```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -e '.[test]'
cp .env.example .env
.venv/bin/python -m uvicorn lca.api:app --host 127.0.0.1 --port 8000
```

---

## Kiểm thử & Benchmark

```bash
# Chạy toàn bộ bài kiểm thử
.venv/bin/python -m pytest -q

# Benchmark 3 vai LLM (Analyst, Critic, Synthesizer) + đo VRAM thực tế
.venv/bin/python -m lca.analyst_benchmark --models qwen3.5:4b --think off

# (Tùy chọn) Chạy lại Historical Decision Replay trên dữ liệu lịch sử local
PYTHONPATH=. .venv/bin/python -m research.tsfm_bench.decision_replay --symbols BTCUSDT ETHUSDT SOLUSDT BNBUSDT --timeframe 4h
```

---

## Funding Paper Trader, kho nến và replay Futures

Monitor tự đối soát funding theo các kỳ Binance có thời điểm sau lúc mở và đến hết lúc đóng vị thế. Funding dương trừ tiền của LONG và cộng tiền cho SHORT. Cột **Funding ròng** hiển thị số USDT đã cộng hoặc trừ. Monitor chờ 5 phút để sàn công bố dữ liệu, nên lãi/lỗ của lệnh vừa đóng có thể cập nhật ở vòng sau. Khi thiếu mark price tại kỳ thanh toán, ứng dụng dùng giá vào lệnh và tăng bộ đếm `funding_fallbacks`. Vị thế đã đóng trước khi nâng cấp giữ nguyên kết quả cũ.

Snapshot thị trường dùng lại nến đã đóng trong SQLite và tải bù các đoạn thiếu của cửa sổ phân tích. Snapshot lưu cả lịch sử funding và OI nhận được. Monitor bổ sung mark price 15 phút. Để kiểm tra hoặc nạp một giai đoạn cụ thể, mở Swagger tại `/docs`. Các mốc thời gian là mili giây UTC.

| Thao tác | API và khoảng thời gian |
| --- | --- |
| Kiểm tra khoảng trống | `GET /api/archive/{symbol}/audit` với `interval`, `start`, `end`. Hai đầu là giờ mở nến, tính cả hai đầu. |
| Tải bù nến đã đóng | `POST /api/archive/{symbol}/repair` với cùng tham số. Kết quả trả số nến và các khoảng vẫn còn thiếu. |
| Nạp lịch sử Futures | `POST /api/archive/{symbol}/futures/{source}` với `start`, `end`. Nguồn gồm `funding` theo giờ thanh toán, `oi` theo giờ quan sát và `mark` theo giờ đóng nến 15 phút. Số dòng nhận được phụ thuộc lịch sử sàn cung cấp. |

Chạy replay với kho SQLite:

```bash
.venv/bin/python -m research.tsfm_bench.decision_replay --archive-db data/analyst.sqlite3 --symbols BTCUSDT --timeframe 4h --out /tmp/btc-replay.json
```

Replay ưu tiên nến trong `--data-dir` cho từng khung và đọc khung còn thiếu từ SQLite. Để dùng toàn bộ nến trong kho, trỏ `--data-dir` tới một thư mục trống. Cần tối thiểu 200 nến đã đóng liên tục ở mỗi khung để đánh giá một snapshot. Replay hợp nhất funding trong tệp và SQLite theo thời điểm, ưu tiên bản ghi SQLite khi trùng. OI dùng số lượng hợp đồng. Mark price phải khớp đúng nến 15 phút. Mỗi báo cáo có `futures_coverage` ghi số snapshot sử dụng được theo nguồn trên tổng số snapshot hợp lệ. Khoảng thiếu lịch sử có thể làm chi phí funding mô phỏng bị đánh giá thấp.

---

## Cấu trúc dự án

```text
LocalCryptoAnalyst/
├── lca/                          # Lõi ứng dụng FastAPI, Indicators, Regime, Decision, Agents, Paper Trader, Web UI
│   ├── agents.py                 # Ollama / Agy CLI client, Pydantic schemas, prompt agents-2.0.0-en
│   ├── decision.py               # Sinh kế hoạch xác định (breakout/retest/pullback) & Decision Gate
│   ├── regime.py                 # Market Regime Engine & Adaptive Strategy Selector
│   ├── pipeline.py               # Luồng phân tích đa khung & kiểm toán
│   ├── model_setup.py            # Quét phần cứng, khuyến nghị model Ollama & đo VRAM /api/ps
│   ├── analyst_benchmark.py      # Bộ benchmark 3 vai LLM (JSON schema, English, Critic anti-sycophancy)
│   ├── trader.py / monitor.py    # Paper Trader & Monitor nền tự động
│   └── web/                      # Dashboard giao diện web local
├── research/tsfm_bench/          # Môi trường nghiên cứu độc lập: Dataset Manifest, EWMA-t, Chronos-2, Timestral, Replay
├── skills/                       # Thư viện Skill tùy chỉnh (SKILL.md)
├── tests/                        # Bộ kiểm thử tự động (pytest)
├── docs/                         # Roadmap, phương pháp và tài liệu hệ thống
├── LICENSE                       # Giấy phép GNU AGPL-3.0
└── pyproject.toml                # Cấu hình đóng gói nhẹ
```

---

## Cấu hình & Sao lưu

- `.env` chứa cấu hình khởi động; thay đổi trên Dashboard được lưu trong SQLite (`data/analyst.sqlite3`) và ưu tiên hơn `.env`.
- Để sao lưu an toàn (SQLite dùng chế độ WAL): dừng máy chủ trước rồi sao lưu `data/`, `skills/` và `.env`.

---

## Giấy phép (License)

Dự án được phát hành theo giấy phép **GNU Affero General Public License v3.0 (AGPL-3.0)** — xem toàn văn tại [LICENSE](LICENSE).

- **Sử dụng cá nhân / nghiên cứu / mã nguồn mở:** Miễn phí theo đúng điều khoản AGPL-3.0. Bất kỳ tổ chức/cá nhân nào chỉnh sửa và vận hành phần mềm này dưới dạng dịch vụ mạng (web/API/SaaS) **bắt buộc phải công khai toàn bộ mã nguồn sửa đổi** dưới cùng giấy phép AGPL-3.0.
- **Giấy phép thương mại (Commercial License):** Nếu bạn muốn tích hợp mã nguồn vào sản phẩm đóng hoặc dịch vụ SaaS thương mại mà không công khai mã nguồn theo AGPL-3.0, vui lòng liên hệ trực tiếp chủ sở hữu bản quyền để cấp phép thương mại riêng.

---

## Miễn trừ trách nhiệm

Phần mềm này chỉ phục vụ mục đích nghiên cứu định lượng, theo dõi thị trường và mô phỏng (paper trading), **không phải lời khuyên đầu tư tài chính**. Giao dịch hợp đồng tương lai tiền mã hóa có rủi ro mất vốn rất cao; tác giả không chịu trách nhiệm cho bất kỳ tổn thất tài chính nào phát sinh từ việc sử dụng mã nguồn này.
