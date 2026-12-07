"""Deterministic Risk Engine and Account Drawdown Circuit Breaker.

Enforces the non-negotiable gates from AI_CRYPTO_TRADING_SYSTEM_OVERVIEW.md (§7.9 & §8) and
the sequential gate philosophy from tradermonty (regime -> circuit-breaker -> position-sizer ->
pre-trade-discipline-gate):
  1. Market Regime Gate (blocks DISLOCATED / UNKNOWN)
  2. Drawdown Circuit Breaker (daily loss pause, losing-streak cooldown)
  3. Position & Aggregate Open Risk Gate (max open positions, aggregate open risk cap)
  4. R/R & High-Volatility Gate (halves risk budget under HIGH_VOLATILITY)
  5. Decimal Position Sizing & Liquidation Distance Gate (ROUND_DOWN)
"""
from decimal import Decimal, ROUND_DOWN, InvalidOperation
from math import isfinite
import time

from .decision import minimum_fill_rr

RISK_ENGINE_VERSION = "risk-engine-1.0.0"
DAY_MS = 86_400_000
STREAK_COOLDOWN_MS = 3_600_000  # 60 minutes cooldown after >= 3 consecutive losses
MAX_OPEN_POSITIONS = 3

PROFILE_LIMITS = {
    "safe": {
        "label": "An toàn",
        "max_risk_pct": Decimal("0.75"),
        "max_open_risk_pct": Decimal("1.50"),
        "daily_loss_limit_pct": Decimal("1.50"),
        "max_leverage": Decimal("2.0"),
        "scale": Decimal("0.75"),
    },
    "balanced": {
        "label": "Cân bằng",
        "max_risk_pct": Decimal("1.50"),
        "max_open_risk_pct": Decimal("3.00"),
        "daily_loss_limit_pct": Decimal("3.00"),
        "max_leverage": Decimal("3.0"),
        "scale": Decimal("1.00"),
    },
    "aggressive": {
        "label": "Mạo hiểm",
        "max_risk_pct": Decimal("2.50"),
        "max_open_risk_pct": Decimal("5.00"),
        "daily_loss_limit_pct": Decimal("4.50"),
        "max_leverage": Decimal("5.0"),
        "scale": Decimal("1.40"),
    },
}


def _dec(value, default="0") -> Decimal:
    if isinstance(value, Decimal):
        return value
    if value is None or (isinstance(value, float) and not isfinite(value)):
        return Decimal(default)
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return Decimal(default)


def _q2(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_DOWN)


def _q8(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.00000001"), rounding=ROUND_DOWN)


def evaluate_circuit_breaker(
    account: dict,
    open_positions: list[dict],
    closed_positions: list[dict] | None = None,
    *,
    closed_stats: dict | None = None,
    now_ms: int | None = None,
) -> dict:
    """Evaluate account-level drawdown circuit breaker rules (inspired by tradermonty)."""
    now = int(now_ms if now_ms is not None else time.time_ns() // 1_000_000)
    day_start = (now // DAY_MS) * DAY_MS

    profile_key = (account or {}).get("risk_profile") or "balanced"
    limits = PROFILE_LIMITS.get(profile_key, PROFILE_LIMITS["balanced"])

    if bool((account or {}).get("kill_switch")):
        return {
            "allowed": False,
            "state": "KILL_SWITCH",
            "kill_switch": True,
            "reasons": [(account or {}).get("kill_switch_reason") or "Kill Switch đang kích hoạt — chặn toàn bộ lệnh mới"],
            "valuation_complete": True,
            "equity": float(_q2(_dec((account or {}).get("cash"), "0"))),
            "daily_pnl": 0.0,
            "daily_loss_pct": 0.0,
            "daily_loss_limit_pct": float(limits["daily_loss_limit_pct"]),
            "losing_streak": 0,
            "open_count": len(open_positions),
            "max_open_positions": MAX_OPEN_POSITIONS,
            "open_risk_amount": 0.0,
            "open_risk_pct": 0.0,
            "max_open_risk_pct": float(limits["max_open_risk_pct"]),
            "version": RISK_ENGINE_VERSION,
        }

    cash = _dec((account or {}).get("cash"), "0")
    used_margin = sum((_dec(p.get("margin")) for p in open_positions), Decimal("0"))
    unrealized = sum((_dec(p.get("unrealized_pnl")) for p in open_positions), Decimal("0"))
    price_pnl = sum((_dec(p.get("price_pnl", p.get("unrealized_pnl"))) for p in open_positions), Decimal("0"))
    equity = cash + used_margin + price_pnl
    if equity <= 0:
        return {
            "allowed": False,
            "state": "EMERGENCY_PAUSED",
            "kill_switch": False,
            "reasons": ["Equity tài khoản không dương"],
            "equity": 0.0,
            "daily_pnl": 0.0,
            "daily_loss_pct": 100.0,
            "daily_loss_limit_pct": float(limits["daily_loss_limit_pct"]),
            "losing_streak": 0,
            "open_risk_pct": 0.0,
            "max_open_risk_pct": float(limits["max_open_risk_pct"]),
            "version": RISK_ENGINE_VERSION,
        }

    if closed_stats is not None:
        realized_today = _dec(closed_stats["realized_today"])
        streak = closed_stats["losing_streak"]
        last_loss_at = closed_stats["last_loss_at"]
    else:
        closed_positions = closed_positions or []
        realized_today = sum(
            (_dec(p.get("realized_pnl")) for p in closed_positions if (p.get("closed_at") or 0) >= day_start),
            Decimal("0"),
        )
        ordered_closed = sorted(
            (p for p in closed_positions if p.get("closed_at") is not None),
            key=lambda item: item["closed_at"],
            reverse=True,
        )
        streak = 0
        for pos in ordered_closed:
            if _dec(pos.get("realized_pnl")) < 0:
                streak += 1
            else:
                break
        last_loss_at = ordered_closed[0]["closed_at"] if streak > 0 else None

    daily_pnl = realized_today + min(Decimal("0"), unrealized)
    daily_loss_pct = (max(Decimal("0"), -daily_pnl) / equity) * Decimal("100")

    open_risk_amount = sum(
        (_dec(p.get("risk_amount")) or (abs(_dec(p.get("entry")) - _dec(p.get("stop"))) * _dec(p.get("quantity")))
         for p in open_positions),
        Decimal("0"),
    )
    open_risk_pct = (open_risk_amount / equity) * Decimal("100")

    missing_prices = any(p.get("unrealized_pnl") is None for p in open_positions)
    reasons = []
    state = "ACTIVE"
    if missing_prices:
        state = "PAUSED"
        reasons.append("Thiếu mark price live để đánh giá rủi ro")
    if daily_loss_pct >= limits["daily_loss_limit_pct"]:
        state = "PAUSED"
        reasons.append(
            f"Chạm ngưỡng lỗ ngày {float(_q2(daily_loss_pct)):g}% ≥ {float(limits['daily_loss_limit_pct']):g}% equity"
        )
    if streak >= 3 and last_loss_at is not None and (now - int(last_loss_at)) < STREAK_COOLDOWN_MS:
        state = "PAUSED"
        remain_min = max(1, int((STREAK_COOLDOWN_MS - (now - int(last_loss_at))) // 60_000))
        reasons.append(f"Chuỗi thua {streak} lệnh liên tiếp — tạm nghỉ cooldown còn {remain_min} phút")

    return {
        "allowed": len(reasons) == 0,
        "state": state,
        "kill_switch": False,
        "reasons": reasons,
        "valuation_complete": not missing_prices,
        "equity": None if missing_prices else float(_q2(equity)),
        "daily_pnl": None if missing_prices else float(_q2(daily_pnl)),
        "daily_loss_pct": None if missing_prices else float(_q2(daily_loss_pct)),
        "daily_loss_limit_pct": float(limits["daily_loss_limit_pct"]),
        "losing_streak": streak,
        "open_count": len(open_positions),
        "max_open_positions": MAX_OPEN_POSITIONS,
        "open_risk_amount": float(_q2(open_risk_amount)),
        "open_risk_pct": None if missing_prices else float(_q2(open_risk_pct)),
        "max_open_risk_pct": float(limits["max_open_risk_pct"]),
        "version": RISK_ENGINE_VERSION,
    }


def evaluate_trade_intent(
    payload: dict,
    decision: dict,
    account: dict,
    open_positions: list[dict] | None = None,
    closed_positions: list[dict] | None = None,
    *,
    closed_stats: dict | None = None,
    minimum_rr: float = 1.5,
    now_ms: int | None = None,
    sleeve: dict | None = None,
    sleeve_state: dict | None = None,
    portfolio_risk: dict | None = None,
) -> dict:
    """Run all deterministic Risk Engine checks and return approval + Decimal sizing."""
    open_positions = list(open_positions or [])
    closed_positions = list(closed_positions or [])
    reasons = []
    sleeve_key = sleeve.get("key") if isinstance(sleeve, dict) else None
    sleeve_label = (sleeve.get("label") or sleeve_key or "") if isinstance(sleeve, dict) else ""

    # Gate 1: Regime Gate (fail-closed when regime metadata is missing, DISLOCATED, or UNKNOWN)
    regime_state = (payload or {}).get("regime")
    regime_name = regime_state.get("regime") if isinstance(regime_state, dict) else None
    if not regime_name or regime_name in ("DISLOCATED", "UNKNOWN"):
        regime_name = regime_name or "UNKNOWN"
        reasons.append(f"Regime Gate chặn: thị trường ở trạng thái {regime_name}")
    elif isinstance(sleeve, dict):
        allowed_regimes = sleeve.get("allowed_regimes") or ()
        if allowed_regimes and regime_name not in allowed_regimes:
            reasons.append(f"Rổ '{sleeve_label}' không giao dịch ở trạng thái {regime_name}")

    # Gate 2: Circuit Breaker Gate (global + per-sleeve isolation)
    cb = evaluate_circuit_breaker(account, open_positions, closed_positions, now_ms=now_ms, closed_stats=closed_stats)
    if not cb["allowed"]:
        reasons.extend(cb["reasons"])
    if isinstance(sleeve_state, dict) and not sleeve_state.get("allowed", True):
        for r in sleeve_state.get("blocked_reasons") or ():
            if r not in reasons:
                reasons.append(r)
    if isinstance(portfolio_risk, dict):
        if portfolio_risk.get("block_speculative") and sleeve_key in ("alt_meme", "high_risk"):
            reasons.append("Portfolio Turbulence EXTREME chặn mở lệnh mới cho rổ Coin rác / Mạo hiểm")

    # Gate 3: Open position count
    if len(open_positions) >= MAX_OPEN_POSITIONS:
        reasons.append(f"Đã đạt giới hạn {MAX_OPEN_POSITIONS} vị thế mở đồng thời")

    # Gate 4: Entry / Stop / R:R validation
    entry = _dec(decision.get("entry"))
    stop = _dec(decision.get("stop"))
    target = _dec(decision.get("target"))
    stop_distance = abs(entry - stop)
    reward_distance = abs(target - entry)
    if entry <= 0 or stop <= 0 or stop_distance <= 0:
        return {"approved": False, "reasons": reasons + ["Entry hoặc SL không hợp lệ"], "circuit_breaker": cb, "sleeve": sleeve_key}

    rr = _dec(decision.get("risk_reward")) if decision.get("risk_reward") else (reward_distance / stop_distance)
    min_rr_dec = _dec(minimum_fill_rr(minimum_rr, regime_name))
    if isinstance(sleeve, dict) and sleeve.get("min_rr") is not None:
        min_rr_dec = max(min_rr_dec, _dec(sleeve.get("min_rr"), "1.5"))
    if rr < min_rr_dec:
        reasons.append(f"R/R {float(_q2(rr)):g} thấp hơn ngưỡng tối thiểu {float(min_rr_dec):g}")

    # Gate 5: Decimal Position Sizing
    profile_key = (account or {}).get("risk_profile") or "balanced"
    limits = PROFILE_LIMITS.get(profile_key, PROFILE_LIMITS["balanced"])

    if bool((account or {}).get("kill_switch")):
        return {
            "approved": False,
            "reasons": reasons or [(account or {}).get("kill_switch_reason") or "Kill Switch đang kích hoạt — chặn toàn bộ lệnh mới"],
            "circuit_breaker": cb,
            "sleeve": sleeve_key,
        }
    acct_max_risk_pct = _dec((account or {}).get("max_risk_pct"), str(limits["max_risk_pct"]))
    acct_max_leverage = _dec((account or {}).get("max_leverage"), str(limits["max_leverage"]))
    if isinstance(sleeve, dict):
        max_risk_pct = min(acct_max_risk_pct, _dec(sleeve.get("max_risk_pct"), str(limits["max_risk_pct"])))
        max_leverage = min(acct_max_leverage, _dec(sleeve.get("max_leverage"), str(limits["max_leverage"])))
    else:
        max_risk_pct = acct_max_risk_pct
        max_leverage = acct_max_leverage

    # Deterministic sizing driven solely by R/R, risk profile, regime, and volatility
    # (decoupled from uncalibrated LLM self-reported confidence).
    base_risk = Decimal("1.5") if rr >= Decimal("2.5") else Decimal("1.0")
    base_lev = Decimal("3.0") if rr >= Decimal("2.5") else Decimal("2.0")
    if isinstance(sleeve, dict):
        risk_pct = min(max_risk_pct, _q2(max(base_risk, max_risk_pct)))
        leverage = min(max_leverage, max(base_lev, max_leverage))
    else:
        risk_pct = min(max_risk_pct, _q2(base_risk * limits["scale"]))
        leverage = min(max_leverage, base_lev)

    stop_pct = stop_distance / entry
    f15 = (((payload or {}).get("snapshot") or {}).get("timeframes") or {}).get("15m") or {}
    ind15 = f15.get("indicators") or {}
    atr = _dec(ind15.get("atr14"))
    close15 = _dec(ind15.get("close")) or entry
    atr_pct = (atr / close15) if atr > 0 and close15 > 0 else stop_pct

    # High-volatility rule (§8): halve risk budget when HIGH_VOLATILITY or elevated ATR/SL distance
    regime_mult = _dec(regime_state.get("risk_multiplier"), "1.0") if regime_state else Decimal("1.0")
    if regime_name == "HIGH_VOLATILITY" or regime_mult <= Decimal("0.5"):
        risk_pct = max(Decimal("0.25"), _q2(risk_pct * Decimal("0.50")))
        leverage = max(Decimal("1.0"), min(leverage, Decimal("2.0")))
    elif atr_pct >= Decimal("0.015") or stop_pct >= Decimal("0.025"):
        risk_pct = max(Decimal("0.25"), _q2(risk_pct * Decimal("0.65")))
        leverage = max(Decimal("1.0"), min(leverage, Decimal("2.0")))
    elif regime_mult < Decimal("1.0"):
        risk_pct = max(Decimal("0.25"), _q2(risk_pct * regime_mult))

    if isinstance(portfolio_risk, dict):
        pr_mult = _dec(portfolio_risk.get("risk_multiplier"), "1.0")
        if Decimal("0") < pr_mult < Decimal("1"):
            risk_pct = _q2(risk_pct * pr_mult)
            if risk_pct < Decimal("0.10"):
                reasons.append("Ngân sách rủi ro sau điều chỉnh Turbulence/Tương quan giảm dưới ngưỡng 0.10%")
        turb_state = ((portfolio_risk.get("turbulence") or {}).get("state") or "").upper()
        if turb_state == "EXTREME":
            leverage = max(Decimal("1.0"), min(leverage, Decimal("2.0")))

    if max_leverage < Decimal("1"):
        reasons.append("Đòn bẩy tối đa cấu hình nhỏ hơn 1x")
    # Keep liquidation distance at least 2x stop distance and align to integer exchange leverage
    denom = max(stop_pct, Decimal("0.005"))
    safe_lev_int = int((Decimal("0.5") / denom).to_integral_value(rounding=ROUND_DOWN))
    safe_max_lev = max(Decimal("1.0"), min(max_leverage, Decimal(max(1, safe_lev_int))))
    leverage = max(Decimal("1"), min(leverage, safe_max_lev).to_integral_value(rounding=ROUND_DOWN))

    # Gate 6: Aggregate Open Risk cap
    equity = _dec(cb["equity"], "0")
    open_risk_pct = _dec(cb["open_risk_pct"], "0")
    remaining_risk_pct = limits["max_open_risk_pct"] - open_risk_pct
    if remaining_risk_pct < Decimal("0.25"):
        reasons.append(
            f"Tổng rủi ro đang mở {float(open_risk_pct):g}% đã chạm trần {float(limits['max_open_risk_pct']):g}% equity"
        )
    else:
        risk_pct = min(risk_pct, _q2(remaining_risk_pct))

    cash = _dec((account or {}).get("cash"), "0")
    fee_rate = _dec((account or {}).get("fee_bps"), "5.0") / Decimal("10000")
    if cash <= 0:
        reasons.append("Vốn khả dụng không đủ để mở lệnh mới")
        return {"approved": False, "reasons": reasons, "circuit_breaker": cb, "sleeve": sleeve_key}

    sizing_base = equity if equity > 0 else cash
    sleeve_available = None
    if isinstance(sleeve_state, dict):
        sleeve_allocated = _dec(sleeve_state.get("allocated_capital"), "0")
        sleeve_available = _dec(sleeve_state.get("available_capital"), "0")
        if sleeve_allocated <= 0 or sleeve_available <= 0:
            reasons.append(f"Vốn khả dụng trong rổ '{sleeve_label}' không đủ để mở lệnh mới")
            return {"approved": False, "reasons": reasons, "circuit_breaker": cb, "sleeve": sleeve_key}
        sizing_base = min(sizing_base, sleeve_allocated)

    risk_amount = sizing_base * (risk_pct / Decimal("100"))
    qty_by_risk = risk_amount / stop_distance
    # Giới hạn ký quỹ mỗi vị thế tối đa 33% equity (và không vượt vốn khả dụng của rổ)
    per_pos_margin_cap = min(cash, (equity * Decimal("0.33")) if equity > 0 else cash)
    if sleeve_available is not None:
        per_pos_margin_cap = min(per_pos_margin_cap, sleeve_available)
    max_notional = (per_pos_margin_cap * leverage) / (Decimal("1") + fee_rate * leverage)
    max_qty = max_notional / entry
    quantity = _q8(min(qty_by_risk, max_qty))
    if quantity <= 0:
        reasons.append("Khối lượng tính theo Decimal bằng 0")
        return {"approved": False, "reasons": reasons, "circuit_breaker": cb, "sleeve": sleeve_key}

    actual_risk_amount = _q2(quantity * stop_distance)
    notional = quantity * entry
    margin = _q2(notional / leverage)
    entry_fee = _q2(notional * fee_rate)
    if margin + entry_fee > cash:
        reasons.append("Vốn khả dụng không đủ cho ký quỹ và phí vào lệnh")
    if sleeve_available is not None and margin + entry_fee > sleeve_available:
        reasons.append(f"Ký quỹ và phí vượt vốn khả dụng trong rổ '{sleeve_label}'")

    return {
        "approved": len(reasons) == 0,
        "reasons": reasons,
        "risk_pct": float(risk_pct),
        "leverage": float(leverage),
        "quantity": float(quantity),
        "margin": float(margin),
        "entry_fee": float(entry_fee),
        "risk_amount": float(actual_risk_amount),
        "regime": regime_name,
        "sleeve": sleeve_key,
        "circuit_breaker": cb,
        "version": RISK_ENGINE_VERSION,
    }
