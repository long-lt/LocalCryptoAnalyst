"""Capital Allocation Sleeves (Dài hạn / Theo xu hướng / Coin rác / Mạo hiểm).

Each sleeve isolates its own capital budget, symbol universe, risk limits,
and daily circuit breaker so speculative buckets cannot drain core capital.
"""
from __future__ import annotations

import time
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from .binance import DataError, analysis_symbol

SLEEVE_ORDER = ("long_term", "trend", "alt_meme", "high_risk")
VALID_STYLES = ("intraday", "pullback", "retest")
VALID_REGIMES = ("TRENDING_UP", "TRENDING_DOWN", "RANGE", "HIGH_VOLATILITY")
DAY_MS = 86_400_000

DEFAULT_SLEEVES: dict[str, dict] = {
    "long_term": {
        "key": "long_term",
        "label": "Dài hạn (Swing)",
        "description": "Đánh xu hướng khung lớn trên coin top thanh khoản cao, đòn bẩy thấp, R/R cao.",
        "enabled": True,
        "allocation_pct": 40.0,
        "symbols": ["BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT"],
        "trading_style": "pullback",
        "max_risk_pct": 1.0,
        "max_leverage": 2.0,
        "min_rr": 2.5,
        "max_open_positions": 2,
        "daily_loss_limit_pct": 2.0,
        "allowed_regimes": ["TRENDING_UP", "TRENDING_DOWN"],
    },
    "trend": {
        "key": "trend",
        "label": "Theo xu hướng",
        "description": "Bám sóng xu hướng chính trên các altcoin vốn hóa lớn/trung bình.",
        "enabled": True,
        "allocation_pct": 35.0,
        "symbols": ["XRPUSDT", "LINKUSDT", "AVAXUSDT"],
        "trading_style": "intraday",
        "max_risk_pct": 1.5,
        "max_leverage": 3.0,
        "min_rr": 2.0,
        "max_open_positions": 2,
        "daily_loss_limit_pct": 3.0,
        "allowed_regimes": ["TRENDING_UP", "TRENDING_DOWN"],
    },
    "alt_meme": {
        "key": "alt_meme",
        "label": "Coin rác / Meme",
        "description": "Săn biên độ lớn trên meme/altcoin biến động mạnh, cô lập hoàn toàn trong ngân sách rổ.",
        "enabled": True,
        "allocation_pct": 15.0,
        "symbols": ["DOGEUSDT", "1000PEPEUSDT", "WIFUSDT"],
        "trading_style": "retest",
        "max_risk_pct": 1.25,
        "max_leverage": 3.0,
        "min_rr": 2.0,
        "max_open_positions": 1,
        "daily_loss_limit_pct": 4.0,
        "allowed_regimes": ["TRENDING_UP", "TRENDING_DOWN", "HIGH_VOLATILITY"],
    },
    "high_risk": {
        "key": "high_risk",
        "label": "Mạo hiểm",
        "description": "Đánh nhịp mạnh hơn với đòn bẩy và % rủi ro cao hơn trong trần lỗ ngày riêng của rổ.",
        "enabled": True,
        "allocation_pct": 10.0,
        "symbols": ["SUIUSDT", "WLDUSDT"],
        "trading_style": "intraday",
        "max_risk_pct": 2.5,
        "max_leverage": 5.0,
        "min_rr": 1.8,
        "max_open_positions": 1,
        "daily_loss_limit_pct": 5.0,
        "allowed_regimes": ["TRENDING_UP", "TRENDING_DOWN", "HIGH_VOLATILITY"],
    },
}

DEFAULT_ANALYSIS_PROFILE: dict = {
    "key": None,
    "label": "Mặc định (Đa khung)",
    "use_fibonacci": True,
    "fibo_timeframes": ("1h", "4h"),
    "fibo_weight": 1.0,
    "use_vpvr": False,
    "vpvr_timeframes": (),
    "vpvr_weight": 0.0,
    "use_fvg": False,
    "fvg_timeframes": (),
    "fvg_weight": 0.0,
    "use_rsi_div": False,
    "rsi_div_timeframes": (),
    "rsi_div_weight": 0.0,
    "use_volume_spike": False,
    "volume_spike_ratio": 1.8,
    "volume_spike_weight": 0.0,
    "use_sweep": False,
    "sweep_weight": 0.0,
    "cvd_weight": 1.0,
    "candle_weight": 1.0,
    "require_4h_trend": True,
    "tp1_r_multiple": 1.0,
    "tf_weights": {"4h": (20, 8), "1h": (15, 6), "1d": (10, 4), "15m": (5, 2)},
}

SLEEVE_PROFILES: dict[str, dict] = {
    "long_term": {
        "key": "long_term",
        "label": "Coin Top (Dài hạn · D1/4H · VPVR & Fibo)",
        "use_fibonacci": True,
        "fibo_timeframes": ("4h", "1d"),
        "fibo_weight": 1.2,
        "use_vpvr": True,
        "vpvr_timeframes": ("1d", "4h"),
        "vpvr_weight": 1.2,
        "use_fvg": False,
        "fvg_timeframes": (),
        "fvg_weight": 0.0,
        "use_rsi_div": False,
        "rsi_div_timeframes": (),
        "rsi_div_weight": 0.0,
        "use_volume_spike": False,
        "volume_spike_ratio": 2.0,
        "volume_spike_weight": 0.0,
        "use_sweep": True,
        "sweep_weight": 0.8,
        "cvd_weight": 1.0,
        "candle_weight": 1.0,
        "require_4h_trend": True,
        "tp1_r_multiple": 1.0,
        "tf_weights": {"1d": (18, 7), "4h": (20, 8), "1h": (10, 4), "15m": (2, 1)},
    },
    "trend": {
        "key": "trend",
        "label": "Coin Trend (Sóng 4H/1H · FVG, RSI Div & Dòng tiền)",
        "use_fibonacci": True,
        "fibo_timeframes": ("1h", "4h"),
        "fibo_weight": 1.0,
        "use_vpvr": True,
        "vpvr_timeframes": ("4h", "1h"),
        "vpvr_weight": 1.0,
        "use_fvg": True,
        "fvg_timeframes": ("4h", "1h"),
        "fvg_weight": 1.0,
        "use_rsi_div": True,
        "rsi_div_timeframes": ("4h", "1h"),
        "rsi_div_weight": 1.0,
        "use_volume_spike": True,
        "volume_spike_ratio": 1.8,
        "volume_spike_weight": 1.0,
        "use_sweep": True,
        "sweep_weight": 1.0,
        "cvd_weight": 1.0,
        "candle_weight": 1.0,
        "require_4h_trend": True,
        "tp1_r_multiple": 1.0,
        "tf_weights": {"4h": (20, 8), "1h": (16, 6), "1d": (9, 4), "15m": (5, 2)},
    },
    "alt_meme": {
        "key": "alt_meme",
        "label": "Coin Rác / Meme (Bỏ Fibo · Volume Spike, Sweep & CVD)",
        "use_fibonacci": False,
        "fibo_timeframes": (),
        "fibo_weight": 0.0,
        "use_vpvr": False,
        "vpvr_timeframes": (),
        "vpvr_weight": 0.0,
        "use_fvg": False,
        "fvg_timeframes": (),
        "fvg_weight": 0.0,
        "use_rsi_div": False,
        "rsi_div_timeframes": (),
        "rsi_div_weight": 0.0,
        "use_volume_spike": True,
        "volume_spike_ratio": 1.8,
        "volume_spike_weight": 1.5,
        "use_sweep": True,
        "sweep_weight": 1.5,
        "cvd_weight": 1.5,
        "candle_weight": 1.0,
        "require_4h_trend": False,
        "tp1_r_multiple": 0.75,
        "tf_weights": {"1h": (20, 8), "15m": (16, 6), "4h": (10, 4), "1d": (4, 2)},
    },
    "high_risk": {
        "key": "high_risk",
        "label": "Mạo hiểm (Bỏ Fibo · Volume Spike, Sweep, FVG ngắn)",
        "use_fibonacci": False,
        "fibo_timeframes": (),
        "fibo_weight": 0.0,
        "use_vpvr": False,
        "vpvr_timeframes": (),
        "vpvr_weight": 0.0,
        "use_fvg": True,
        "fvg_timeframes": ("1h", "15m"),
        "fvg_weight": 1.0,
        "use_rsi_div": False,
        "rsi_div_timeframes": (),
        "rsi_div_weight": 0.0,
        "use_volume_spike": True,
        "volume_spike_ratio": 1.7,
        "volume_spike_weight": 1.4,
        "use_sweep": True,
        "sweep_weight": 1.4,
        "cvd_weight": 1.4,
        "candle_weight": 1.0,
        "require_4h_trend": False,
        "tp1_r_multiple": 0.8,
        "tf_weights": {"1h": (18, 7), "15m": (14, 6), "4h": (13, 5), "1d": (5, 2)},
    },
}


def sleeve_profile(sleeve_key: str | None) -> dict:
    """Return the indicator/scoring profile for a capital sleeve (or default if None/unknown)."""
    if sleeve_key and sleeve_key in SLEEVE_PROFILES:
        return SLEEVE_PROFILES[sleeve_key]
    return DEFAULT_ANALYSIS_PROFILE


def _dec(value, default: str = "0") -> Decimal:
    if value is None:
        return Decimal(default)
    try:
        d = Decimal(str(value))
        return d if d.is_finite() else Decimal(default)
    except (InvalidOperation, ValueError, TypeError):
        return Decimal(default)


def _q2(value: Decimal) -> Decimal:
    try:
        return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except InvalidOperation as exc:
        raise ValueError("Giá trị số vượt quá phạm vi xử lý") from exc


def _parse_symbols(raw) -> list[str]:
    if raw is None:
        return []
    items = raw.split(",") if isinstance(raw, str) else list(raw)
    seen: list[str] = []
    for item in items:
        token = str(item or "").strip()
        if not token:
            continue
        try:
            sym = analysis_symbol(token)
        except DataError as exc:
            raise ValueError(f"Mã coin không hợp lệ trong rổ vốn: {token}") from exc
        if sym not in seen:
            seen.append(sym)
    return seen


def default_sleeves() -> dict[str, dict]:
    return {
        key: {
            **cfg,
            "symbols": list(cfg["symbols"]),
            "allowed_regimes": list(cfg["allowed_regimes"]),
        }
        for key, cfg in DEFAULT_SLEEVES.items()
    }


def validate_sleeves(raw: dict | None) -> dict[str, dict]:
    """Validate and normalize the 4 capital sleeves, rejecting overlaps and >100% allocation."""
    base = default_sleeves()
    if raw is None:
        return base
    if not isinstance(raw, dict):
        raise ValueError("Cấu hình phân bổ vốn phải là đối tượng JSON")
    unknown = set(raw) - set(SLEEVE_ORDER)
    if unknown:
        raise ValueError(f"Rổ vốn không hợp lệ: {', '.join(sorted(unknown))}")

    normalized: dict[str, dict] = {}
    total_enabled_pct = Decimal("0")
    active_symbol_owner: dict[str, str] = {}

    for key in SLEEVE_ORDER:
        defaults = base[key]
        incoming = raw.get(key)
        if incoming is None:
            merged = dict(defaults)
        else:
            if not isinstance(incoming, dict):
                raise ValueError(f"Cấu hình rổ '{key}' phải là đối tượng JSON")
            merged = {**defaults, **incoming}

        enabled = bool(merged.get("enabled", True))
        alloc = _q2(_dec(merged.get("allocation_pct"), "-1"))
        if alloc < Decimal("0") or alloc > Decimal("100"):
            raise ValueError(f"Tỷ lệ phân bổ rổ '{defaults['label']}' phải nằm trong 0–100%")
        if enabled and alloc <= Decimal("0"):
            raise ValueError(f"Rổ '{defaults['label']}' đang bật nên cần tỷ lệ phân bổ > 0%")

        max_risk = _q2(_dec(merged.get("max_risk_pct"), "-1"))
        if max_risk < Decimal("0.25") or max_risk > Decimal("5.0"):
            raise ValueError(f"Rủi ro/lệnh rổ '{defaults['label']}' phải nằm trong 0.25–5.0%")

        max_lev = _q2(_dec(merged.get("max_leverage"), "-1"))
        if max_lev < Decimal("1.0") or max_lev > Decimal("10.0"):
            raise ValueError(f"Đòn bẩy tối đa rổ '{defaults['label']}' phải nằm trong 1–10x")

        min_rr = _q2(_dec(merged.get("min_rr"), "-1"))
        if min_rr < Decimal("1.2") or min_rr > Decimal("10.0"):
            raise ValueError(f"R/R tối thiểu rổ '{defaults['label']}' phải nằm trong 1.2–10.0")

        try:
            max_open = int(merged.get("max_open_positions", defaults["max_open_positions"]))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Số lệnh mở tối đa rổ '{defaults['label']}' không hợp lệ") from exc
        if not 1 <= max_open <= 3:
            raise ValueError(f"Số lệnh mở tối đa rổ '{defaults['label']}' phải từ 1 đến 3")

        daily_limit = _q2(_dec(merged.get("daily_loss_limit_pct"), "-1"))
        if daily_limit < Decimal("1.0") or daily_limit > Decimal("15.0"):
            raise ValueError(f"Trần lỗ ngày rổ '{defaults['label']}' phải nằm trong 1.0–15.0%")

        style = str(merged.get("trading_style") or defaults["trading_style"]).strip().lower()
        if style not in VALID_STYLES:
            raise ValueError(f"Phong cách giao dịch không hợp lệ cho rổ '{defaults['label']}': {style}")

        symbols = _parse_symbols(merged.get("symbols"))
        regimes_raw = merged.get("allowed_regimes")
        if regimes_raw is None:
            regimes = list(defaults["allowed_regimes"])
        else:
            regimes = []
            for r in regimes_raw:
                name = str(r or "").strip().upper()
                if name not in VALID_REGIMES:
                    raise ValueError(f"Regime không hợp lệ trong rổ '{defaults['label']}': {r}")
                if name not in regimes:
                    regimes.append(name)
            if not regimes:
                raise ValueError(f"Rổ '{defaults['label']}' cần ít nhất 1 regime được phép")

        if enabled:
            total_enabled_pct += alloc
            for sym in symbols:
                prev_owner = active_symbol_owner.get(sym)
                if prev_owner is not None:
                    raise ValueError(
                        f"Mã {sym} bị trùng giữa rổ '{base[prev_owner]['label']}' và '{defaults['label']}' "
                        "(mỗi mã chỉ thuộc 1 rổ đang bật để tránh xung đột vị thế trên Binance)"
                    )
                active_symbol_owner[sym] = key

        normalized[key] = {
            "key": key,
            "label": defaults["label"],
            "description": defaults["description"],
            "enabled": enabled,
            "allocation_pct": float(_q2(alloc)),
            "symbols": symbols,
            "trading_style": style,
            "max_risk_pct": float(_q2(max_risk)),
            "max_leverage": float(_q2(max_lev)),
            "min_rr": float(_q2(min_rr)),
            "max_open_positions": max_open,
            "daily_loss_limit_pct": float(_q2(daily_limit)),
            "allowed_regimes": regimes,
        }

    if total_enabled_pct > Decimal("100.00"):
        raise ValueError(f"Tổng tỷ lệ phân bổ các rổ đang bật là {float(_q2(total_enabled_pct)):g}% (vượt quá 100%)")
    if len(active_symbol_owner) > 12:
        raise ValueError(f"Tổng số mã trong các rổ đang bật là {len(active_symbol_owner)} (tối đa 12 mã)")
    return normalized


def normalize_sleeves(raw: dict | None) -> dict[str, dict]:
    """Return validated sleeves, falling back to defaults if stored config is corrupt."""
    try:
        return validate_sleeves(raw)
    except ValueError:
        return default_sleeves()


def sleeve_for_symbol(sleeves: dict[str, dict] | None, symbol: str) -> tuple[str | None, dict | None]:
    """Find the sleeve owning `symbol`, preferring enabled sleeves over disabled ones."""
    if not sleeves or not symbol:
        return None, None
    sym = symbol.strip().upper()
    disabled_match: tuple[str, dict] | None = None
    for key in SLEEVE_ORDER:
        cfg = sleeves.get(key)
        if cfg and sym in (cfg.get("symbols") or ()):
            if cfg.get("enabled"):
                return key, cfg
            if disabled_match is None:
                disabled_match = (key, cfg)
    return disabled_match if disabled_match is not None else (None, None)


def active_sleeve_symbols(sleeves: dict[str, dict] | None) -> tuple[str, ...]:
    """Ordered deduplicated tuple of symbols across all enabled sleeves."""
    if not sleeves:
        return ()
    seen: list[str] = []
    for key in SLEEVE_ORDER:
        cfg = sleeves.get(key)
        if not cfg or not cfg.get("enabled"):
            continue
        for sym in cfg.get("symbols") or ():
            if sym not in seen:
                seen.append(sym)
    return tuple(seen)


def compute_sleeve_metrics(
    sleeves: dict[str, dict] | None,
    account: dict | None,
    open_positions: list[dict] | None = None,
    closed_positions: list[dict] | None = None,
    *,
    closed_agg: list[dict] | None = None,
    now_ms: int | None = None,
) -> dict:
    """Compute per-sleeve Decimal capital allocation, utilization, PnL, and circuit breakers."""
    cfg_map = normalize_sleeves(sleeves)
    open_positions = list(open_positions or [])
    closed_positions = list(closed_positions or [])
    now = int(now_ms if now_ms is not None else time.time_ns() // 1_000_000)
    day_start = (now // DAY_MS) * DAY_MS

    cash = _dec((account or {}).get("cash"), "0")
    used_margin_total = sum((_dec(p.get("margin")) for p in open_positions), Decimal("0"))
    price_pnl_total = sum(
        (_dec(p.get("price_pnl", p.get("unrealized_pnl"))) for p in open_positions),
        Decimal("0"),
    )
    total_equity = max(Decimal("0"), cash + used_margin_total + price_pnl_total)
    global_kill = bool((account or {}).get("kill_switch"))

    agg_by_sleeve: dict[str, dict] | None = None
    if closed_agg is not None:
        agg_by_sleeve = {
            k: {
                "realized_today": Decimal("0"),
                "total_realized": Decimal("0"),
                "closed_count": 0,
                "wins": 0,
            }
            for k in SLEEVE_ORDER
        }
        for row in closed_agg:
            owner = row.get("sleeve")
            if owner not in agg_by_sleeve:
                owner = sleeve_for_symbol(cfg_map, row.get("symbol", ""))[0]
            if owner in agg_by_sleeve:
                bucket = agg_by_sleeve[owner]
                bucket["realized_today"] += _dec(row.get("realized_today"))
                bucket["total_realized"] += _dec(row.get("total_realized"))
                bucket["closed_count"] += int(row.get("closed_count") or 0)
                bucket["wins"] += int(row.get("wins") or 0)

    items: dict[str, dict] = {}
    total_allocated_pct = Decimal("0")

    for key in SLEEVE_ORDER:
        cfg = cfg_map[key]
        enabled = bool(cfg["enabled"])
        alloc_pct = _dec(cfg["allocation_pct"]) if enabled else Decimal("0")
        total_allocated_pct += alloc_pct
        allocated_capital = _q2(total_equity * alloc_pct / Decimal("100"))

        s_open = [
            p for p in open_positions
            if (p.get("sleeve") or sleeve_for_symbol(cfg_map, p.get("symbol", ""))[0]) == key
        ]
        used_margin = sum((_dec(p.get("margin")) for p in s_open), Decimal("0"))
        unrealized = sum((_dec(p.get("unrealized_pnl")) for p in s_open), Decimal("0"))
        open_risk = sum(
            (_dec(p.get("risk_amount")) or (abs(_dec(p.get("entry")) - _dec(p.get("stop"))) * _dec(p.get("quantity")))
             for p in s_open),
            Decimal("0"),
        )
        if agg_by_sleeve is not None:
            bucket = agg_by_sleeve[key]
            realized_today = bucket["realized_today"]
            total_realized = bucket["total_realized"]
            closed_count = bucket["closed_count"]
            wins = bucket["wins"]
        else:
            s_closed = [
                p for p in closed_positions
                if (p.get("sleeve") or sleeve_for_symbol(cfg_map, p.get("symbol", ""))[0]) == key
            ]
            realized_today = sum(
                (_dec(p.get("realized_pnl")) for p in s_closed if (p.get("closed_at") or 0) >= day_start),
                Decimal("0"),
            )
            total_realized = sum((_dec(p.get("realized_pnl")) for p in s_closed), Decimal("0"))
            closed_count = len(s_closed)
            wins = sum(1 for p in s_closed if _dec(p.get("realized_pnl")) > 0)
        win_rate = round((wins / closed_count) * 100.0, 1) if closed_count else None

        daily_pnl = realized_today + min(Decimal("0"), unrealized)
        daily_loss_pct = (
            (max(Decimal("0"), -daily_pnl) / allocated_capital) * Decimal("100")
            if allocated_capital > 0 else Decimal("0")
        )
        open_risk_pct = (
            (open_risk / allocated_capital) * Decimal("100")
            if allocated_capital > 0 else Decimal("0")
        )
        available_capital = max(Decimal("0"), allocated_capital - used_margin)
        daily_limit = _dec(cfg["daily_loss_limit_pct"])

        blocked_reasons: list[str] = []
        state = "ACTIVE"
        if not enabled:
            state = "OFF"
            blocked_reasons.append(f"Rổ '{cfg['label']}' đang tắt")
        elif global_kill:
            state = "KILL_SWITCH"
            blocked_reasons.append("Kill Switch tổng đang kích hoạt")
        else:
            if allocated_capital <= 0:
                state = "PAUSED"
                blocked_reasons.append(f"Rổ '{cfg['label']}' không có vốn phân bổ")
            if len(s_open) >= int(cfg["max_open_positions"]):
                state = "FULL"
                blocked_reasons.append(
                    f"Rổ '{cfg['label']}' đã đạt tối đa {cfg['max_open_positions']} vị thế mở"
                )
            if allocated_capital > 0 and daily_loss_pct >= daily_limit:
                state = "PAUSED"
                blocked_reasons.append(
                    f"Rổ '{cfg['label']}' chạm trần lỗ ngày {float(_q2(daily_loss_pct)):g}% ≥ {float(daily_limit):g}%"
                )

        open_tp1_realized = sum((_dec(p.get("tp1_realized_pnl")) for p in s_open), Decimal("0"))
        effective_realized = total_realized + open_tp1_realized
        realized_roi_pct = (
            float(_q2((effective_realized / allocated_capital) * Decimal("100")))
            if allocated_capital > 0 else 0.0
        )
        profit_sweep = None
        if key in ("alt_meme", "high_risk") and allocated_capital > 0 and realized_roi_pct >= 15.0:
            suggested_sweep = float(_q2(effective_realized * Decimal("0.5")))
            profit_sweep = {
                "recommended": True,
                "realized_roi_pct": realized_roi_pct,
                "suggested_sweep_usdt": suggested_sweep,
                "target_sleeve": "long_term",
                "message": (
                    f"Rổ '{cfg['label']}' đã đạt lãi thực hiện +{realized_roi_pct:g}% "
                    f"— nên rút ~{suggested_sweep:g} USDT (50% lãi) về Coin Top (Dài hạn) hoặc USDT."
                ),
            }

        items[key] = {
            **cfg,
            "profile": sleeve_profile(key)["label"],
            "state": state,
            "allowed": len(blocked_reasons) == 0,
            "blocked_reasons": blocked_reasons,
            "allocated_capital": float(allocated_capital),
            "used_margin": float(_q2(used_margin)),
            "available_capital": float(_q2(available_capital)),
            "open_count": len(s_open),
            "open_symbols": [p["symbol"] for p in s_open],
            "open_risk_amount": float(_q2(open_risk)),
            "open_risk_pct": float(_q2(open_risk_pct)),
            "unrealized_pnl": float(_q2(unrealized)),
            "realized_pnl_today": float(_q2(realized_today)),
            "daily_pnl": float(_q2(daily_pnl)),
            "daily_loss_pct": float(_q2(daily_loss_pct)),
            "total_realized_pnl": float(_q2(total_realized)),
            "realized_roi_pct": realized_roi_pct,
            "profit_sweep": profit_sweep,
            "closed_count": closed_count,
            "win_rate": win_rate,
        }

    reserve_pct = max(Decimal("0"), Decimal("100") - total_allocated_pct)
    reserve_capital = _q2(total_equity * reserve_pct / Decimal("100"))
    return {
        "order": list(SLEEVE_ORDER),
        "total_equity": float(_q2(total_equity)),
        "allocated_pct": float(_q2(total_allocated_pct)),
        "reserve_pct": float(_q2(reserve_pct)),
        "reserve_capital": float(reserve_capital),
        "items": items,
    }
