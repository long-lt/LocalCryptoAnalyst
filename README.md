# LocalCryptoAnalyst (`v0.5.0`)

Hệ thống phân tích & giao dịch **Binance USDⓈ-M Futures** chạy cục bộ theo kiến trúc **Deterministic Core + Quản trị vốn đa tầng (4 Sleeves) + AI Agent Council tùy chọn**. Mọi dữ liệu giá, nến, Funding Rate, Open Interest, Order Book và số dư ví đều lấy trực tiếp từ Binance — **không dùng dữ liệu giả lập (Zero Mock Data)** và mặc định kết nối **Binance Demo (`testnet`)**.

---

## Tính năng nổi bật

- **Phân bổ vốn đa tầng (`lca/sleeves.py`)**: Cô lập ngân sách, đòn bẩy, giới hạn rủi ro, R/R tối thiểu và trần lỗ ngày cho 4 rổ vốn riêng biệt:

| Rổ vốn | Tỷ trọng mặc định | Bộ công cụ phân tích cốt lõi | Mục tiêu & Chốt lời |
|---|---:|---|---|
| **Coin Top (`long_term`)** | 40% | Xu hướng `1D`/`4H` + **VPVR (POC/VAH/VAL)** + **Fibonacci Golden Pocket (0.5–0.618)** + Funding | Đánh xu hướng khung lớn, đòn bẩy thấp, TP1 `1.0R`. |
| **Coin Trend (`trend`)** | 35% | Xu hướng `4H`/`1H` + **VPVR** + **SMC FVG** + **Phân kỳ RSI14** + **Volume Spike** + **SWEEP** + Dòng tiền `ETH/BTC` | Bắt sóng trung hạn theo dòng tiền luân chuyển, TP1 `1.0R`. |
| **Coin Rác / Meme (`alt_meme`)** | 15% | **Bỏ hoàn toàn Fibonacci** · Tập trung **Volume Spike + Quét thanh khoản (SWEEP) + CVD/Volume Delta** (khung `1H`/`15m`) | Đánh nhanh rút gọn, chốt gốc sớm TP1 `0.75R`, cảnh báo rút lãi **Profit Sweep** khi ROI $\ge 15\%$. |
| **Mạo hiểm (`high_risk`)** | 10% | **Bỏ Fibonacci** · **Volume Spike + SWEEP + FVG ngắn (`1H`/`15m`) + CVD** | Đánh nhịp biến động mạnh trong trần lỗ ngày riêng, TP1 `0.8R`. |

- **Dòng tiền luân chuyển liên thị trường (`lca/market.py`)**: Phân loại 5 pha (`BTC_LEAD`, `ALT_ROTATION`, `EUPHORIA`, `RISK_OFF`, `NEUTRAL`) từ `BTCUSDT`, `ETH/BTC`, độ rộng thị trường và Funding trung bình toàn sàn, hiển thị trực tiếp trên Cockpit và điều chỉnh điểm `Signal Quality`.
- **Quản trị rủi ro danh mục (`lca/risk.py`, `lca/portfolio_risk.py`)**: Tính cỡ lệnh bằng `Decimal` khớp `tickSize`/`stepSize`, kiểm tra Turbulence & giới hạn tương quan danh mục (FinRL-inspired), Circuit Breaker và **Gate 0 Emergency Kill Switch**.
- **Thực thi an toàn (`lca/execution.py`, `lca/trader.py`, `lca/user_stream.py`)**:
  - Mặc định chạy trên **Binance Demo (`testnet`)** với ví thật tại `https://demo-fapi.binance.com` (nhập/kiểm tra API Key và bật/tắt quyền mở lệnh mới ngay trong tab **Cài đặt**, không cần sửa tay `.env`). Hỗ trợ `paper` và `live` (**lệnh vào mới ở `live` hiện đang bị chặn hoàn toàn**; chỉ cho phép quản lý/đóng vị thế đang mở khi `LIVE_TRADING_ARMED=true`) trên Binance USDⓈ-M One-way Mode.
  - Đặt `STOP_MARKET` / `TAKE_PROFIT_MARKET` qua Binance Algo Service (`/fapi/v1/algoOrder`), xác minh khớp lệnh thực tế qua `userTrades`, rollback `reduceOnly` nếu đặt SL lỗi, đối soát REST + Private User Data Stream.
- **Màn hình Kiểm tra & Cài đặt Môi trường 1-Click (`lca/preflight.py`, `lca/web/preflight.js`)**: Tự động quét 1 lượt các thành phần trên máy trước khi vào Dashboard (`.env`/`data/`, `cloudflared`, `pywebview`, kết nối Binance Demo, API Key & One-way Mode), tick sẵn các mục còn thiếu để cài đặt đầy đủ chỉ với 1 nút bấm.
- **Xem từ xa an toàn (Read-Only) qua Cloudflare Tunnel (`lca/remote_tunnel.py`)**: Khi chạy `.exe` hoặc Desktop App, tự mở thêm cổng phụ Read-Only (`8080`, chặn toàn bộ thao tác ghi/đặt lệnh/Kill Switch) và tự tạo link `https://...trycloudflare.com` (hoặc domain cố định qua `CLOUDFLARE_TUNNEL_TOKEN`) để theo dõi từ điện thoại.
- **Hội đồng AI Agent tùy chọn (`lca/agents.py`, `lca/cockpit_desktop.py`, `lca/chatgpt_web.py`)**: Hỗ trợ **Ollama local**, **OpenAI**, **Gemini**, và **Tab ChatGPT tích hợp (`chatgpt_web`)** chạy trong ứng dụng Desktop 2 tab (đăng nhập tài khoản ChatGPT 1 lần, mỗi mã dùng 1 session riêng biệt, không dùng Playwright/ẩn danh) trên danh sách kịch bản đã được Python lọc & khóa cứng Entry/SL/TP; tự động fallback về Deterministic khi AI lỗi.
- **Strategy Replay Backtester (`lca/backtest.py`)**: Backtest nhân quả không lookahead trên dữ liệu lịch sử thật, hỗ trợ chia In-Sample / Out-of-Sample và stress-test `2x` phí/trượt giá.
- **Giao diện Web Cockpit 6 tab (`lca/web/`) & Thông báo Telegram (`lca/notifications.py`)**: Bot Trader (chọn danh mục coin & vị thế realtime), Thị trường (tab `Theo dõi` + Market Movers + Rotation Bar), Phân tích đa khung, **Trợ lý AI (Tab ChatGPT tích hợp lưu phiên tại `data/webview_storage`)**, Backtest, và Cài đặt / đa người nhận Telegram.

---

## Cài đặt & Chạy nhanh trên Windows

### Cách 1: Dùng file `.exe` độc lập — tải về click đúp là chạy (Không cần cài Python)

1. **Tải file phát hành mới nhất** tại [GitHub Releases](https://github.com/long-lt/LocalCryptoAnalyst/releases/latest):
   - Tải **`LocalCryptoAnalyst.exe`** (và tùy chọn đối chiếu mã băm SHA-256 trong **`SHA256SUMS.txt`**).
2. **Đặt vào một thư mục riêng** (ví dụ `C:\LocalCryptoAnalyst\LocalCryptoAnalyst.exe`) để file cấu hình `.env` và cơ sở dữ liệu `data/` được lưu gọn cùng chỗ.
3. **Click đúp `LocalCryptoAnalyst.exe`**:
   - Lần đầu chạy, app tự tạo file `.env` mặc định cho **Binance Demo** (`EXECUTION_MODE=testnet`, `ALLOW_TESTNET_ENTRIES=true`) và thư mục `data/`.
   - Tự khởi chạy máy chủ cục bộ tại `http://127.0.0.1:8000/`, mở cổng xem từ xa Read-Only tại `http://127.0.0.1:8080/` và tự mở trình duyệt.
4. **Kiểm tra môi trường lần đầu (Preflight Wizard)**:
   - Ngay khi trình duyệt mở, màn hình **Kiểm tra Môi trường Hệ thống** sẽ quét 1 lượt các thành phần cần thiết (bao gồm `cloudflared` để xem từ xa).
   - Các mục còn thiếu sẽ được **tích sẵn** → bấm **1 nút `Cài đặt tất cả mục đã chọn`**, sau đó bấm **`Vào hệ thống →`**.
5. **Kết nối tài khoản Binance Demo (chỉ làm 1 lần)**:
   - Đăng nhập [demo.binance.com](https://demo.binance.com) → vào **API Management** tạo cặp **API Key & API Secret** (bật quyền **Enable Futures**) và đặt Futures ở chế độ **One-way Mode**.
   - Trong app, mở tab **Cài đặt → Kết nối Tài khoản Binance Demo**, dán API Key & API Secret → bấm **`Kiểm tra kết nối`** rồi **`Lưu & Kết nối Demo`**.
   - Số dư ví thật Binance Demo sẽ đồng bộ ngay sang tab **Bot Trader**; giữ công tắc **`AUTO TRADING: ON`** để bot tự động quét và vào lệnh.
6. **Xem từ xa trên điện thoại (tùy chọn)**:
   - Sau khi đã cài `cloudflared` (tự động ở bước 4 hoặc đặt `cloudflared.exe` cạnh `LocalCryptoAnalyst.exe`), link xem từ xa `https://...trycloudflare.com` sẽ hiện ngay trên cửa sổ console và trong tab **Cài đặt → Xem từ xa (Cloudflare Tunnel)** kèm nút **Copy link**.
   - Cổng từ xa hoạt động ở chế độ **Read-Only** (chỉ xem số dư/vị thế/tín hiệu, chặn 100% thao tác ghi & đặt lệnh). Có thể đặt thêm mật khẩu truy cập bằng biến `REMOTE_ACCESS_TOKEN` trong `.env`.
7. **Tùy chọn dòng lệnh nâng cao** *(khi chạy từ PowerShell/CMD)*:
   ```powershell
   .\LocalCryptoAnalyst.exe --port 8000 --remote-port 8080
   .\LocalCryptoAnalyst.exe --no-remote     # Tắt cổng xem từ xa & Cloudflare Tunnel
   .\LocalCryptoAnalyst.exe --no-browser    # Không tự mở trình duyệt khi khởi động
   ```
8. Khi muốn tắt, nhấn `Ctrl + C` hoặc đóng cửa sổ console (cả bot lẫn Cloudflare Tunnel sẽ tự dừng sạch sẽ).

> **Lưu ý khi gửi app cho người khác:** Chỉ gửi file `LocalCryptoAnalyst.exe` (không gửi kèm `.env` hoặc thư mục `data/` của bạn nếu không muốn chia sẻ API Key và lịch sử cá nhân).
>
> **Tự build `.exe` ngay trên máy Windows (yêu cầu cài sẵn Python 3.12):**
> ```powershell
> .\packaging\build_windows_exe.ps1
> # Kết quả: dist\LocalCryptoAnalyst.exe
> ```

### Cách 2: Chạy từ mã nguồn trên Windows

Yêu cầu cài sẵn Python 3.12 (`py -3.12`).

```bat
install.bat
start.bat
```

### Cách 3: Chạy trên macOS / Linux

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[test]"
cp .env.example .env
uvicorn lca.api:app --host 127.0.0.1 --port 8000
```

> **Chạy ứng dụng Desktop 2 tab tích hợp (`LocalCryptoAnalyst Cockpit` + `ChatGPT`):**
> - Không dùng Playwright hay chế độ ẩn danh — bạn đăng nhập tài khoản ChatGPT **1 lần duy nhất** trên Tab 2 (`data/webview_storage`), mỗi mã coin tự động có 1 cuộc trò chuyện ChatGPT riêng biệt:
>   ```bash
>   pip install -e ".[test,desktop]"
>   python -m lca.cockpit_desktop
>   ```

Mở trình duyệt tại `http://127.0.0.1:8000/`.

---

## Cấu hình `.env` & Nguyên tắc an toàn

Mọi thiết lập mặc định đều **Fail-Closed**:

| Biến môi trường | Mặc định | Ý nghĩa |
|---|---|---|
| `EXECUTION_MODE` | `testnet` | Chế độ thực thi mặc định là Binance Demo (`testnet`): `testnet` \| `paper` \| `live` |
| `LIVE_TRADING_ARMED` | `false` | Bắt buộc `true` mới cho phép quản lý/đóng vị thế `live` |
| `ALLOW_TESTNET_ENTRIES` | `true` | Cho phép mở lệnh mới trên Binance Demo (`testnet`); có thể bật/tắt ngay trong tab **Cài đặt** |
| `WATCHLIST_SYMBOLS` | `BTCUSDT,ETHUSDT,BNBUSDT` | Danh sách mã theo dõi (tối đa 12 hợp đồng USDT Perp) |
| `MIN_RR` | `1.5` | Tỷ lệ R/R tối thiểu |
| `TRADING_STYLE` | `intraday` | `intraday` \| `pullback` \| `retest` (tự động override theo từng rổ vốn) |
| `DETERMINISTIC_STRICT` | `true` | Chặn breakout & đứng ngoài trong trạng thái `RANGE` |
| `MONITOR_INTERVAL_SECONDS` | `600` | Chu kỳ quét nền tự động (giây, mặc định 10 phút) |
| `BINANCE_API_KEY` / `BINANCE_API_SECRET` | *(trống)* | API Key Binance Futures (và `BINANCE_TESTNET_API_KEY` / `BINANCE_TESTNET_API_SECRET` cho Testnet) |
| `TELEGRAM_TOKEN` / `TELEGRAM_CHAT_ID` | *(trống)* | Token & Chat ID nhận thông báo Telegram |
| `AI_PROVIDER` | `off` | `off` \| `ollama` \| `openai` \| `gemini` \| `chatgpt_web` (dùng Tab ChatGPT tích hợp trong Desktop App) |
| `REMOTE_VIEW_ENABLED` | `true` | Tự mở cổng xem từ xa (Read-Only) & Cloudflare Tunnel khi chạy `.exe` / Desktop App |
| `REMOTE_PORT` | `8080` | Cổng cục bộ của máy chủ xem từ xa Read-Only |
| `REMOTE_ACCESS_TOKEN` | *(trống)* | Mật khẩu tùy chọn để khóa trang xem từ xa qua Cloudflare |
| `CLOUDFLARE_TUNNEL_TOKEN` | *(trống)* | Token Named Tunnel cố định của Cloudflare (để trống sẽ dùng Quick Tunnel miễn phí `trycloudflare.com`) |
| `CLOUDFLARE_PUBLIC_URL` | *(trống)* | Domain hiển thị khi dùng Named Tunnel cố định |
| `CLOUDFLARED_PATH` | *(trống)* | Đường dẫn tùy chọn tới file thực thi `cloudflared` / `cloudflared.exe` |

---

## Kiểm thử

```bash
pytest -q
```

---

## Kết quả Replay thực nghiệm (Strict Mode, 211.2 ngày, khung `4h`)

Chạy bằng `python -m research.tsfm_bench.decision_replay --symbols BTCUSDT ETHUSDT SOLUSDT BNBUSDT --timeframe 4h --max-evals 0 --strict --holdout-ratio 0.3 --stress-friction`:

| Mã | Base Trades | Win Rate | Base ExpR | Base SizedNet | Max DD | Profit Factor | 2x Friction ExpR / Net | OOS (30%) ExpR / Net |
|---|---:|---:|---:|---:|---:|---:|---|---|
| `BTCUSDT` | 94 | 46.8% | `+0.030R` | `+0.60%` | `12.58%` | `1.273` | `-0.077R` / `-7.28%` | `+0.053R` / `+1.66%` (`n=32`) |
| `ETHUSDT` | 125 | 42.4% | `+0.028R` | `+0.08%` | `14.95%` | `1.099` | `-0.088R` / `-12.52%` | `+0.161R` / `+7.33%` (`n=41`) |
| `SOLUSDT` | 89 | 44.9% | `+0.150R` | `+9.63%` | `5.89%` | `1.366` | `+0.068R` / `+2.65%` | `+0.044R` / `+0.32%` (`n=32`) |
| `BNBUSDT` | 100 | 32.0% | `-0.236R` | `-16.71%` | `20.86%` | `0.781` | `-0.364R` / `-24.58%` | `+0.024R` / `+2.54%` (`n=34`) |

> **Lưu ý vận hành:** Luôn chạy thử nghiệm ở chế độ `paper` hoặc `testnet` để đánh giá thực tế trước khi cân nhắc giao dịch bằng vốn thật.

---

## Cấu trúc thư mục

```text
lca/
├── api.py              # FastAPI REST & WebSocket server (hỗ trợ PyInstaller _MEIPASS)
├── desktop.py          # Standalone Windows .exe launcher (tự tạo .env, mở trình duyệt & Cloudflare Tunnel)
├── cockpit_desktop.py  # Native Desktop App 2 tab (Cockpit + ChatGPT lưu phiên cục bộ)
├── preflight.py        # Kiểm tra môi trường hệ thống & bộ cài tự động 1-click
├── remote_tunnel.py    # Cổng xem từ xa Read-Only & quản lý cloudflared Tunnel
├── sleeves.py          # 4 rổ vốn đa tầng, SLEEVE_PROFILES & Profit Sweep Alert
├── technicals.py       # VPVR (POC/VAH/VAL), Fibonacci, FVG, RSI Divergence, Mẫu nến & CVD
├── market.py           # Snapshot 4 khung, Market Movers & Cross-Market Rotation
├── structure.py        # Cấu trúc giá BOS / CHOCH / SWEEP
├── regime.py           # Phân loại trạng thái thị trường (ADX, ATR, BB, Hurst)
├── decision.py         # Động cơ quyết định Deterministic, TP1/TP2 & Signal Quality
├── portfolio_risk.py   # FinRL-inspired Turbulence, giới hạn tương quan & Quant metrics
├── risk.py             # Sizing Decimal, Circuit Breaker & Gate 0 Kill Switch
├── execution.py        # PaperBroker & BinanceFuturesBroker (Algo SL/TP, reduceOnly rollback)
├── trader.py           # Quản lý vòng đời vị thế, đối soát sàn & _exec_lock
├── monitor.py          # Vòng quét tự động nền & watcher giá 1s
├── user_stream.py      # Binance Private User Data Stream
├── funding.py          # Đối soát phí funding thực tế
├── agents.py           # Multi-provider AI Council (Ollama / OpenAI / Gemini / ChatGPT Web)
├── chatgpt_auto.py     # Trình điều phối tác vụ nền cho Tab ChatGPT tích hợp (Desktop App)
├── chatgpt_web.py      # Cầu nối ChatGPT Web (prompt builder, schema locker; phiên lưu tại data/webview_storage)
├── backtest.py         # Strategy Replay Backtester
├── store.py            # SQLite WAL & idempotent migrations
├── notifications.py    # Telegram Bot đa người nhận
└── web/                # Giao diện Cockpit 6 tab (HTML/CSS/JS thuần, 0 XSS)
packaging/
├── LocalCryptoAnalyst.spec   # Cấu hình đóng gói PyInstaller (--onefile)
└── build_windows_exe.ps1     # Script build .exe cục bộ trên Windows
```
