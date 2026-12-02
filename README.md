# Local Crypto Analyst

Ứng dụng chạy **100% local** để theo dõi thị trường **Binance USDⓈ-M Futures**, phân tích đa khung thời gian (`1D`, `4H`, `1H`, `15m`), lọc chế độ thị trường (Market Regime) bằng động cơ xác định (Python Core) và phản biện quyết định giao dịch (`LONG`, `SHORT`, `NO TRADE`) bằng **Ollama LLM**.

> **Lưu ý:** Ứng dụng chỉ dùng API thị trường công khai của Binance, tích hợp **Paper Trader** mô phỏng nội bộ và cảnh báo Telegram — **không tự động gửi lệnh tiền thật lên sàn**.

---

## Điểm nổi bật của kiến trúc hiện tại (v0.4.0)

1. **Python Core giữ toàn quyền kiểm soát số học & rủi ro:**
   - Tự tính toàn bộ chỉ báo kỹ thuật (`EMA`, `RSI`, `MACD`, `ATR`, `Support/Resistance`), cấu trúc thị trường (`Swing`, `BOS`, `CHoCH`, `Sweep`), dữ liệu Futures (`Funding`, `OI`, `Taker Buy`, `Order Book`) và lọc chế độ thị trường (`TRENDING_UP`, `TRENDING_DOWN`, `RANGE`, `HIGH_VOLATILITY`, `DISLOCATED`) trong [lca/regime.py](lca/regime.py).
   - Mọi mức **Entry / SL / TP / R:R** đều do [lca/decision.py](lca/decision.py) tính toán xác định (`breakout`, `retest`, `pullback`) — **LLM tuyệt đối không được tự bịa giá hay vượt qua Decision Gate**.
   - **Bộ lọc tối ưu đã kiểm chứng out-of-sample (70/30):** chặn hoàn toàn `pullback` trong `RANGE`, chặn `pullback` ngược xu hướng `4H` trong `HIGH_VOLATILITY`, yêu cầu đồng thuận xu hướng `1H` + lọc chống mua/bán đuổi theo `RSI15m`, và đặt SL chống nhiễu `1.5×ATR14(1H)` (R/R ≥ 2.0).
2. **Hội đồng LLM 3 vai chạy tuần tự (100% Tiếng Anh cho hiệu suất tối đa):**
   - `Analyst` → `Critic (Reviewer)` → `Synthesizer` dùng prompt `agents-2.0.0-en` trong [lca/agents.py](lca/agents.py) với Pydantic schema nghiêm ngặt (`extra="forbid"`).
   - Mặc định `ollama_think=False` (`Thinking OFF`) cho tốc độ ổn định và vừa chu kỳ Monitor 4 phút.
   - Tự động fallback + retry 1 lượt kèm thông báo lỗi Pydantic nếu bản Ollama trả `HTTP 501 (structured output is unavailable)`.
3. **Siêu gọn nhẹ — không phụ thuộc PyTorch/CUDA:**
   - Bộ cài chính chỉ gồm 6 thư viện nhẹ (`fastapi`, `uvicorn`, `httpx`, `psutil`, `python-dotenv`, `websockets`).
   - Nghiên cứu đối chứng Time-Series Foundation Models (`Chronos-2`, `Timestral-209M`) được tách hoàn toàn tại [research/tsfm_bench/](research/tsfm_bench/README.md) và đã chốt **NO-GO** cho vai trò lọc hướng giao dịch ở giai đoạn hiện tại.

---

## Kết quả kiểm chứng thực tế (Historical Decision Replay · 4H)

Mô phỏng trên dữ liệu lịch sử thật Binance Futures (`data/calibration-2026-12-01`), khớp lệnh bảo thủ trên nến 15m (SL ưu tiên trước TP nếu chạm cùng nến), trừ đủ phí taker 2 chiều (`8 bps`), slippage (`4 bps`) và funding thật. Mỗi mã được đánh giá tại 200 mốc 4H. Replay và Paper Trader dùng cùng sàn R/R khi chọn TP và kiểm tra lại tại giá khớp. Ngưỡng sàn là 1,5 ở điều kiện thông thường và 1,8 trong `HIGH_VOLATILITY`. Cấu hình R/R cao hơn được ưu tiên. Replay dùng giá khớp sau trượt giá, còn Paper Trader dùng mark price quan sát được.

**Giả định riêng của replay:** nếu chưa chạm SL hoặc TP sau 48 nến 15 phút (12 giờ), mô phỏng đóng vị thế ở giá đóng nến cuối có tính trượt giá. Paper Trader tiếp tục theo dõi SL/TP cho đến khi vị thế đóng, kể cả sau 12 giờ.

| Symbol | Số lệnh | Win Rate | Net PnL (sau phí + funding) | Profit Factor | Max Drawdown |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **BTCUSDT** | 26 | 50.0% | **+7.96%** | `1.757` | 2.84% |
| **ETHUSDT** | 30 | 60.0% | **+14.51%** | `2.042` | 5.20% |
| **SOLUSDT** | 28 | 46.4% | **+8.21%** | `1.467` | 3.65% |
| **BNBUSDT** | 30 | 43.3% | **+3.39%** | `1.209` | 4.33% |

*(Chi tiết benchmark TSFM & Replay xem tại [research/tsfm_bench/README.md](research/tsfm_bench/README.md).)*

---

## Khuyến nghị cấu hình GPU & Model Ollama

| Phần cứng | Model Ollama khuyến nghị | Cấu hình | Ghi chú thực tế |
| :--- | :--- | :--- | :--- |
| **RTX 3060 12GB** | `qwen3.5:9b` | `Q4_K_M`, `num_ctx=8192`, `think=OFF` | Phù hợp chạy đầy đủ 3 vai `Analyst → Critic → Synthesizer`. |
| **RTX 4060 8GB** | `qwen3.5:4b` | `Q4_K_M`, `num_ctx=8192`, `think=OFF` | ~4.7–4.9 GiB VRAM thực tế, ổn định và nhanh cho Monitor. |
| **MacBook Apple Silicon 16GB** | `qwen3.5:4b` (Monitor) / `qwen3.5:9b` (thủ công) | `Q4_K_M`, `think=OFF` | Đo thực tế trên M3 16GB: p50 `15.3s`/lượt, `4.88 GiB` VRAM. |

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
