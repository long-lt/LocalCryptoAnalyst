
# AI Crypto Trading System

Hệ thống phân tích và paper trading tiền mã hóa sử dụng dữ liệu từ Binance, kết hợp phân tích kỹ thuật, dữ liệu cơ bản và AI để đánh giá cơ hội giao dịch.

## 1. Project Overview

AI Crypto Trading System là một ứng dụng chạy local trên macOS, hỗ trợ:

- Binance Spot.
- Binance USDⓈ-M Futures.
- Thu thập dữ liệu thị trường theo thời gian thực và lịch sử.
- Phân tích kỹ thuật và market structure.
- Phân loại market regime.
- Phân tích dữ liệu fundamental, news, sentiment và on-chain thông qua các provider có thể mở rộng.
- Lựa chọn chiến lược thích nghi theo trạng thái thị trường.
- Sử dụng AI để tổng hợp bằng chứng và đưa ra nhận định giao dịch có cấu trúc.
- Risk management độc lập với AI.
- Paper trading, mô phỏng lệnh, vị thế, phí và PnL.
- Backtesting và đánh giá hiệu quả chiến lược.
- Theo dõi hiệu suất qua API và dashboard.

## 2. Safety Model

Phiên bản đầu tiên chỉ hỗ trợ paper trading.

Các giới hạn bắt buộc:

- Không gửi lệnh giao dịch thật lên Binance.
- Không sử dụng Binance private trading endpoints.
- Không yêu cầu Binance API key có quyền giao dịch.
- Không có live execution adapter.
- Không có chế độ tự động chuyển từ paper sang live.
- AI không được gọi execution adapter.
- AI không được thay đổi risk limits.
- Risk Engine có quyền từ chối mọi trade intent.
- Hệ thống phải fail closed khi dữ liệu hoặc thành phần quan trọng không đáng tin cậy.

Mọi thay đổi cho phép giao dịch thật phải được thiết kế, đánh giá rủi ro và phê duyệt trong một giai đoạn riêng.

## 3. Initial Configuration

| Hạng mục | Cấu hình ban đầu |
|---|---|
| Exchange | Binance |
| Markets | Spot và USDⓈ-M Futures |
| Execution | Paper only |
| Deployment | Local macOS |
| Architecture | Modular monolith |
| Database | PostgreSQL |
| Cache / Queue | Redis |
| Backend | Python |
| API | FastAPI |
| ORM | SQLAlchemy |
| Migrations | Alembic |
| AI integration | Provider abstraction |
| Initial symbols | BTCUSDT, ETHUSDT |
| Main timeframes | 15m, 1h, 4h, 1d |
| Optional timeframe | 5m |

## 4. Initial Risk Defaults

Các giá trị sau chỉ là cấu hình khởi điểm cho môi trường paper trading, không phải khuyến nghị đầu tư.

| Risk parameter | Default |
|---|---:|
| Risk per trade | 0.25% equity |
| Aggregate open risk | 1.00% equity |
| Daily loss pause | 1.50% equity |
| Maximum open positions | 3 |
| Minimum risk/reward | 1.5 |
| Futures paper leverage | 1x |
| Martingale | Disabled |
| Averaging down | Disabled |

Các thông số phải được quản lý tập trung bởi Risk Engine và lưu phiên bản cấu hình.

## 5. Architecture Overview

Hệ thống được tổ chức theo Modular Monolith:

- Domain: entities, value objects và business rules.
- Application: use cases và orchestration.
- Ports: interface cho database, exchange, AI và execution.
- Adapters: Binance public data, AI provider, PostgreSQL, Redis và paper execution.
- API: REST API và WebSocket.
- Workers: market data ingestion, analysis, paper trading và scheduled jobs.

PostgreSQL là nguồn dữ liệu chính thức (source of truth). Redis chỉ dùng cho cache, queue và dữ liệu tạm thời.

## 6. Project Structure

```text
ai-crypto-trading/
├── AGENTS.md
├── README.md
├── pyproject.toml
├── .env.example
├── docker-compose.yml
├── alembic.ini
├── migrations/
├── src/
│   └── app/
│       ├── main.py
│       ├── core/
│       ├── domain/
│       ├── application/
│       ├── ports/
│       ├── adapters/
│       │   ├── binance/
│       │   ├── database/
│       │   ├── cache/
│       │   ├── ai/
│       │   └── execution/
│       ├── modules/
│       │   ├── market_data/
│       │   ├── analysis/
│       │   ├── strategies/
│       │   ├── ai_analyst/
│       │   ├── risk/
│       │   ├── paper_trading/
│       │   ├── backtesting/
│       │   └── performance/
│       ├── api/
│       ├── workers/
│       └── observability/
├── tests/
│   ├── unit/
│   ├── integration/
│   ├── contract/
│   └── e2e/
├── docs/
├── schemas/
├── sql/
└── tasks/
```

## 7. Local Development

Yêu cầu:

- macOS.
- Python 3.12+.
- Docker Desktop.
- Docker Compose.
- Git.

Tạo môi trường:

```bash
git clone <repository-url>
cd ai-crypto-trading

python3 -m venv .venv
source .venv/bin/activate

python -m pip install --upgrade pip
pip install -e ".[dev]"
```

Khởi động infrastructure:

```bash
docker compose up -d postgres redis
```

Tạo file cấu hình:

```bash
cp .env.example .env
```

Chạy database migrations:

```bash
alembic upgrade head
```

Chạy API:

```bash
uvicorn app.main:app --reload
```

Các lệnh trên là quy trình mục tiêu. Chỉ sử dụng sau khi các thành phần tương ứng đã được triển khai.

## 8. Development Principles

1. Safety first.
2. Deterministic risk management.
3. AI is advisory, never an execution authority.
4. Decimal arithmetic for all financial calculations.
5. UTC-aware timestamps.
6. Explicit data freshness validation.
7. Reproducible decisions and audit logs.
8. Test before changing trading behavior.
9. No hidden fallback to live trading.
10. Every strategy and risk configuration must be versioned.

## 9. Documentation

Đọc tài liệu theo thứ tự:

1. `docs/PRD.md`
2. `docs/ARCHITECTURE.md`
3. `docs/DATA_MODEL.md`
4. `docs/API_DESIGN.md`
5. `docs/TRADING_WORKFLOW.md`
6. `docs/RISK_POLICY.md`
7. `docs/AI_CONTRACT.md`
8. `docs/OPERATIONS.md`
9. `docs/TEST_STRATEGY.md`
10. `tasks/IMPLEMENTATION_PLAN.md`
11. `tasks/DECISIONS.md`

## 10. Scope Exclusions

Phiên bản đầu không triển khai:

- Live trading.
- Binance private account hoặc trading endpoints.
- Binance Testnet execution.
- Tự động tối ưu hoặc tự sửa đổi chiến lược.
- Giao dịch trên sàn khác.
- Multi-user SaaS.
- Copy trading.
- Social trading.

Các chức năng này chỉ được xem xét sau khi paper trading đạt tiêu chí đánh giá và có đặc tả riêng.
