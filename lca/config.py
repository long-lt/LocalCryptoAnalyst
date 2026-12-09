import os
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .binance import ANALYSIS_SYMBOLS, analysis_symbol

LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _validate_base_url(value: str, *, allow_remote_http: bool, label: str) -> str:
    raw = (value or "").strip().rstrip("/")
    parsed = urlsplit(raw)
    allowed_schemes = {"http", "https"} if allow_remote_http else {"https"}
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in allowed_schemes:
        if parsed.scheme == "http" and host in LOCAL_HOSTS:
            pass
        else:
            raise ValueError(f"{label} phải dùng HTTPS (hoặc HTTP với localhost)")
    if not host:
        raise ValueError(f"{label} thiếu hostname hợp lệ")
    if parsed.username or parsed.password:
        raise ValueError(f"{label} không được chứa thông tin xác thực trong URL")
    if parsed.query or parsed.fragment:
        raise ValueError(f"{label} không được chứa query hoặc fragment")
    return raw


def _validate_model_name(value: str, *, label: str) -> str:
    name = (value or "").strip()
    if not name or len(name) > 120 or any(ch.isspace() for ch in name):
        raise ValueError(f"{label} không hợp lệ (1–120 ký tự, không chứa khoảng trắng)")
    return name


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
    execution_mode: Literal["paper", "testnet", "live"] = "testnet"
    live_trading_armed: bool = False
    allow_testnet_entries: bool = True
    binance_api_key: str = Field(default="", repr=False)
    binance_api_secret: str = Field(default="", repr=False)
    binance_testnet_api_key: str = Field(default="", repr=False)
    binance_testnet_api_secret: str = Field(default="", repr=False)
    trading_style: Literal["intraday", "pullback", "retest"] = "intraday"
    deterministic_strict: bool = True
    futures_oi_mark_filter: bool = False
    min_rr: float = Field(default=1.5, ge=1.0, le=10.0)
    paper_slippage_bps: float = Field(default=2.0, ge=0.0, le=50.0)
    monitor_interval_seconds: int = Field(default=600, ge=30, le=3600)
    auto_manage_open_positions: bool = True
    telegram_token: str = Field(default="", repr=False)
    telegram_chat_id: str = Field(default="", repr=False)
    telegram_notify_no_trade: bool = False
    ai_provider: Literal["off", "ollama", "openai", "gemini", "chatgpt_web"] = "off"
    ai_periodic_scope: Literal["eligible", "candidates", "all"] = "eligible"
    ai_fallback_to_deterministic: bool = True
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen3.5:4b"
    ollama_think: bool = False
    openai_base_url: str = "https://api.openai.com/v1"
    openai_api_key: str = Field(default="", repr=False)
    openai_model: str = "gpt-4o-mini"
    gemini_api_key: str = Field(default="", repr=False)
    gemini_model: str = "gemini-2.5-flash"
    ai_timeout: float = Field(default=60.0, ge=5.0, le=300.0)
    ai_max_revisions: int = Field(default=1, ge=0, le=2)
    remote_view_enabled: bool = True
    remote_port: int = Field(default=8080, ge=1024, le=65535)
    remote_access_token: str = Field(default="", repr=False)
    cloudflare_tunnel_token: str = Field(default="", repr=False)
    cloudflare_public_url: str = ""
    cloudflared_path: str = ""

    @field_validator("watchlist_symbols")
    @classmethod
    def valid_watchlist(cls, value: str) -> str:
        return ",".join(parse_watchlist(value))

    @field_validator("ollama_url")
    @classmethod
    def valid_ollama_url(cls, value: str) -> str:
        return _validate_base_url(value, allow_remote_http=True, label="OLLAMA_URL")

    @field_validator("openai_base_url")
    @classmethod
    def valid_openai_base_url(cls, value: str) -> str:
        return _validate_base_url(value, allow_remote_http=False, label="OPENAI_BASE_URL")

    @field_validator("ollama_model", "openai_model", "gemini_model")
    @classmethod
    def valid_model_name(cls, value: str) -> str:
        return _validate_model_name(value, label="Tên model AI")

    def watchlist(self) -> tuple[str, ...]:
        return parse_watchlist(self.watchlist_symbols)

    def active_ai_model(self) -> str:
        if self.ai_provider == "ollama":
            return f"ollama:{self.ollama_model}"
        if self.ai_provider == "openai":
            return f"openai:{self.openai_model}"
        if self.ai_provider == "gemini":
            return f"gemini:{self.gemini_model}"
        if self.ai_provider == "chatgpt_web":
            return "chatgpt-web:desktop"
        return "Deterministic Core"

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
        if "AI_TIMEOUT" not in values and "OLLAMA_TIMEOUT" in values:
            values["AI_TIMEOUT"] = values["OLLAMA_TIMEOUT"]
        keys = {"db": "LCA_DB"}
        return cls(**{
            field: values[key]
            for field in cls.model_fields
            if (key := keys.get(field, field.upper())) in values and values[key] is not None
        })


def mask_api_key(value: str) -> str:
    """Return a non-sensitive masked preview of an API key (never used for secrets)."""
    raw = (value or "").strip()
    if not raw:
        return ""
    if len(raw) <= 8:
        return "••••"
    return f"{raw[:4]}••••{raw[-4:]}"


def persist_env_updates(updates: dict[str, str], env_path: Path | str = Path(".env")) -> Path:
    """Safely upsert KEY=VALUE entries in a .env file while preserving comments and other keys."""
    path = Path(env_path)
    clean_updates: dict[str, str] = {}
    for key, val in updates.items():
        k = str(key).strip()
        if not k or any(ch in k for ch in ("=", "\n", "\r", " ")):
            raise ValueError(f"Tên biến môi trường không hợp lệ: {key!r}")
        v = str(val if val is not None else "").strip()
        if "\n" in v or "\r" in v:
            raise ValueError(f"Giá trị biến {k} không được chứa ký tự xuống dòng")
        clean_updates[k] = v

    existing_lines: list[str] = []
    if path.exists():
        existing_lines = path.read_text(encoding="utf-8").splitlines()

    seen: set[str] = set()
    output_lines: list[str] = []
    for line in existing_lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            k, _ = stripped.split("=", 1)
            k_clean = k.strip()
            if k_clean in clean_updates:
                if k_clean not in seen:
                    output_lines.append(f"{k_clean}={clean_updates[k_clean]}")
                    seen.add(k_clean)
                continue
        output_lines.append(line)

    for k, v in clean_updates.items():
        if k not in seen:
            output_lines.append(f"{k}={v}")

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.tmp")
    tmp_path.write_text("\n".join(output_lines) + "\n", encoding="utf-8")
    tmp_path.replace(path)
    return path
