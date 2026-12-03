from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from dotenv import dotenv_values
from pydantic import BaseModel, Field, field_validator
import os

from .binance import ANALYSIS_SYMBOLS


ALLOWED_AGY_NAMES = frozenset({"agy", "agy.exe", "agy.cmd"})


def validate_agy_bin_value(value: str) -> str:
    candidate = (value or "").strip()
    if not candidate or len(candidate) > 240:
        raise ValueError("agy_bin phải từ 1 đến 240 ký tự")
    if any(ch in candidate for ch in ("\x00", "\n", "\r", ";", "&", "|", "`", "$")):
        raise ValueError("agy_bin chứa ký tự không hợp lệ")
    if candidate.endswith(("/", "\\")):
        raise ValueError("agy_bin không được kết thúc bằng dấu phân cách thư mục")
    # Support both POSIX and Windows separators when checking basename and traversal
    parts = [p for p in candidate.replace("\\", "/").split("/") if p]
    if not parts or any(p == ".." for p in parts):
        raise ValueError("agy_bin không được chứa đường dẫn tương đối '..'")
    if parts[-1].lower() not in ALLOWED_AGY_NAMES:
        raise ValueError("agy_bin chỉ được trỏ tới tệp thực thi 'agy' (agy, agy.exe, agy.cmd)")
    return candidate


class Settings(BaseModel):
    db: Path = Path("data/analyst.sqlite3")
    skills: Path = Path("skills")
    live_log_dir: Path = Path("data/live_logs")
    live_depth_symbols: str = "BTCUSDT,ETHUSDT,BNBUSDT"
    live_csv_enabled: bool = True
    live_latency_window: int = Field(default=5000, ge=100, le=50000)
    ai_provider: Literal["ollama", "agy"] = "ollama"
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_model: str = Field(default="qwen3:8b", pattern=r"^[A-Za-z0-9_./:-]{1,120}$")
    ollama_think: bool = False
    ollama_timeout: int = Field(default=180, ge=5, le=600)
    agy_bin: str = Field(default="agy", min_length=1, max_length=240)
    agy_model: str = Field(default="gemini-3.8-flash-medium", pattern=r"^[A-Za-z0-9_./:-]{1,120}$")
    agy_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    agy_timeout: int = Field(default=180, ge=15, le=600)
    scan_min_quote_volume: float = Field(default=10_000_000, ge=0, allow_inf_nan=False)
    scan_max_symbols: int = Field(default=len(ANALYSIS_SYMBOLS), ge=1, le=50)
    scan_ai_limit: int = Field(default=len(ANALYSIS_SYMBOLS), ge=0, le=5)
    min_rr: float = Field(default=1.5, ge=1, le=10)
    monitor_skip_no_setup: bool = True
    telegram_token: str = Field(default="", repr=False)
    telegram_chat_id: str = Field(default="", repr=False)
    telegram_notify_no_trade: bool = True

    @field_validator("scan_max_symbols", "scan_ai_limit")
    @classmethod
    def cap_scan_limits(cls, value: int) -> int:
        return min(value, len(ANALYSIS_SYMBOLS))

    @field_validator("agy_bin")
    @classmethod
    def safe_agy_bin(cls, value: str) -> str:
        return validate_agy_bin_value(value)

    @field_validator("ollama_url")
    @classmethod
    def local_ollama(cls, value: str) -> str:
        url = urlsplit(value)
        if (url.scheme not in {"http", "https"} or url.hostname not in {"127.0.0.1", "localhost", "::1"}
            or url.username or url.password or url.query or url.fragment or url.path not in {"", "/"}):
            raise ValueError("Ollama URL must point to the local machine")
        return value.rstrip("/")

    @classmethod
    def load(cls) -> "Settings":
        env_file = {k: v for k, v in dotenv_values(".env").items() if v is not None}
        env_os = {k: v for k, v in os.environ.items() if v not in (None, "")}
        values = {**env_file, **env_os}
        keys = {"db": "LCA_DB", "skills": "LCA_SKILLS"}
        return cls(**{
            field: values[key]
            for field in cls.model_fields
            if (key := keys.get(field, field.upper())) in values and values[key] is not None
        })
