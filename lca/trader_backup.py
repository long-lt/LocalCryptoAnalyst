from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, model_validator


MAX_BACKUP_BYTES = 16 * 1024 * 1024
Nonnegative = Annotated[FiniteFloat, Field(ge=0)]
Positive = Annotated[FiniteFloat, Field(gt=0)]
Timestamp = Annotated[int, Field(ge=0, le=253402300799999)]
Identifier = Annotated[str, Field(min_length=1, max_length=128)]
RiskProfile = Literal["safe", "balanced", "aggressive"]
ExecutionMode = Literal["paper", "testnet", "live"]


class BackupRow(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class BackupAccount(BackupRow):
    id: Literal[1]
    initial_capital: Positive
    cash: FiniteFloat
    risk_pct: Nonnegative
    leverage: Positive
    fee_bps: Nonnegative
    auto_trade: bool
    updated_at: Timestamp
    risk_profile: RiskProfile
    max_risk_pct: Positive
    max_leverage: Positive
    kill_switch: bool = False
    kill_switch_reason: str | None = None
    kill_switch_at: Timestamp | None = None
    slippage_bps: Nonnegative = 2.0


class BackupPosition(BackupRow):
    id: Identifier
    analysis_id: Identifier
    symbol: Annotated[str, Field(pattern=r"^[A-Z0-9]{5,24}$")]
    direction: Literal["LONG", "SHORT"]
    status: Literal["OPEN", "CLOSED"]
    entry: Positive
    stop: Positive
    target: Positive
    quantity: Positive
    margin: Nonnegative
    leverage: Positive
    entry_fee: Nonnegative
    exit_price: Positive | None = None
    exit_fee: Nonnegative | None = None
    realized_pnl: FiniteFloat | None = None
    funding_checked_at: Timestamp | None = None
    funding_net: FiniteFloat = 0.0
    funding_fallbacks: Annotated[int, Field(ge=0)] = 0
    close_reason: str | None = None
    opened_at: Timestamp
    closed_at: Timestamp | None = None
    confirmation_at: Timestamp | None = None
    confirmation_close: Positive | None = None
    risk_reward: Positive | None = None
    mark_event_at: Timestamp | None = None
    risk_pct: Nonnegative | None = None
    risk_amount: Nonnegative | None = None
    risk_profile: RiskProfile | None = None
    planned_entry: Positive | None = None
    planned_rr: Positive | None = None
    tp1: Positive | None = None
    tp1_hit: Annotated[int, Field(ge=0, le=1)] = 0
    tp1_hit_at: Timestamp | None = None
    tp1_price: Positive | None = None
    tp1_closed_qty: Nonnegative | None = None
    tp1_exit_fee: Nonnegative = 0.0
    tp1_realized_pnl: FiniteFloat = 0.0
    tp1_cash_return: Nonnegative = 0.0
    initial_quantity: Positive | None = None
    initial_stop: Positive | None = None
    initial_margin: Nonnegative | None = None
    initial_risk_amount: Nonnegative | None = None
    strategy: str | None = None
    confidence_score: Annotated[int, Field(ge=0, le=100)] | None = None
    confidence_label: str | None = None
    close_analysis_id: str | None = None
    close_note: str | None = None
    execution_mode: ExecutionMode = "paper"
    exchange_order_id: str | None = None
    sl_order_id: str | None = None
    tp_order_id: str | None = None
    tp1_order_id: str | None = None
    sleeve: Literal["long_term", "trend", "alt_meme", "high_risk"] | None = None


class TraderBackup(BackupRow):
    format: Literal["local-crypto-analyst-trader"]
    version: Literal[1]
    exported_at: Timestamp
    account: BackupAccount
    positions: list[BackupPosition]

    @model_validator(mode="after")
    def check_positions(self):
        if len({position.id for position in self.positions}) != len(self.positions):
            raise ValueError("ID vị thế trùng lặp")
        for position in self.positions:
            if position.status == "CLOSED" and "funding_checked_at" not in position.model_fields_set:
                position.funding_checked_at = position.closed_at
        open_positions = [position for position in self.positions if position.status == "OPEN"]
        if len({position.symbol for position in open_positions}) != len(open_positions):
            raise ValueError("Có nhiều vị thế đang mở cho cùng một mã")
        return self

    def summary(self):
        opened = sum(position.status == "OPEN" for position in self.positions)
        return {
            "exported_at": self.exported_at,
            "initial_capital": self.account.initial_capital,
            "cash": self.account.cash,
            "open_positions": opened,
            "closed_positions": len(self.positions) - opened,
        }
