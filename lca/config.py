import os
from pathlib import Path
from typing import Literal

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .binance import ANALYSIS_SYMBOLS, analysis_symbol


def parse_watchlist(raw: str) -> tuple[str, ...]:
    """Validate and deduplicate comma-separated USDT perpetual symbols."""
    seen: list[str] = []
    for part in (raw or "").split(","):
        token = part.strip()
        if not token:
            continue
        sym = analysis_symbol(token)
        if sym not in seen:
            seen.append(sym)
    if not seen:
        raise ValueError("Danh sách theo dõi cần ít nhất 1 hợp đồng USDT hợp lệ")
    if len(seen) > 12:
        raise ValueError("Danh sách theo dõi hỗ trợ tối đa 12 hợp đồng")
    return tuple(seen)


class Settings(BaseModel):
    model_config = ConfigDict(extra="ignore")

    db: Path = Path("data/analyst.sqlite3")
    watchlist_symbols: str = ",".join(ANALYSIS_SYMBOLS)
    execution_mode: Literal["paper", "testnet", "live"] = "paper"
    live_trading_armed: bool = False
    allow_testnet_entries: bool = False
    binance_api_key: str = Field(default="", repr=False)
    binance_api_secret: str = Field(default="", repr=False)
    binance_testnet_api_key: str = Field(default="", repr=False)
    binance_testnet_api_secret: str = Field(default="", repr=False)
    trading_style: Literal["intraday", "pullback", "retest"] = "intraday"
    deterministic_strict: bool = True
    futures_oi_mark_filter: bool = False
    min_rr: float = Field(default=1.5, ge=1.0, le=10.0)
    paper_slippage_bps: float = Field(default=2.0, ge=0.0, le=50.0)
    monitor_interval_seconds: int = Field(default=120, ge=30, le=3600)
    auto_manage_open_positions: bool = True
    telegram_token: str = Field(default="", repr=False)
    telegram_chat_id: str = Field(default="", repr=False)
    telegram_notify_no_trade: bool = False

    @field_validator("watchlist_symbols")
    @classmethod
    def valid_watchlist(cls, value: str) -> str:
        return ",".join(parse_watchlist(value))

    def watchlist(self) -> tuple[str, ...]:
        return parse_watchlist(self.watchlist_symbols)

    def active_binance_credentials(self) -> tuple[str, str]:
        if self.execution_mode == "testnet":
            key = self.binance_testnet_api_key.strip() or self.binance_api_key.strip()
            secret = self.binance_testnet_api_secret.strip() or self.binance_api_secret.strip()
            return key, secret
        if self.execution_mode == "live":
            return self.binance_api_key.strip(), self.binance_api_secret.strip()
        return "", ""

    @classmethod
    def load(cls) -> "Settings":
        env_file = {k: v for k, v in dotenv_values(".env").items() if v is not None}
        env_os = {k: v for k, v in os.environ.items() if v not in (None, "")}
        values = {**env_file, **env_os}
        keys = {"db": "LCA_DB"}
        return cls(**{
            field: values[key]
            for field in cls.model_fields
            if (key := keys.get(field, field.upper())) in values and values[key] is not None
        })
