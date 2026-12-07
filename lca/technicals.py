"""Deterministic technical enrichment: Fibonacci retracement, candlestick patterns, and CVD/Volume Delta.

All calculations run strictly on verified closed Binance candles and confirmed swing pivots
from `structure.py` (no lookahead, no synthetic values).
"""
from __future__ import annotations

from math import isfinite

METHOD_VERSION = "technicals-1.0.0"
FIBO_RATIOS = (
    ("0.236", 0.236),
    ("0.382", 0.382),
    ("0.5", 0.5),
    ("0.618", 0.618),
    ("0.786", 0.786),
)


def _cval(candle, field: str, default: float = 0.0) -> float:
    raw = getattr(candle, field, None) if not isinstance(candle, dict) else candle.get(field)
    try:
        val = float(raw)
        return val if isfinite(val) else default
    except (TypeError, ValueError):
        return default


def fibonacci_levels(structure_state: dict | None, close: float | None) -> dict | None:
    """Compute Fibonacci retracement levels from the latest confirmed swing high/low impulse."""
    if not isinstance(structure_state, dict) or close is None or not isfinite(close) or close <= 0:
        return None
    highs = structure_state.get("swing_highs") or []
    lows = structure_state.get("swing_lows") or []
    if not highs or not lows:
        return None

    last_high = highs[-1]
    last_low = lows[-1]
    high_price = _cval(last_high, "price", -1.0)
    low_price = _cval(last_low, "price", -1.0)
    if high_price <= 0 or low_price <= 0 or high_price <= low_price:
        return None

    high_time = int(last_high.get("time") or 0)
    low_time = int(last_low.get("time") or 0)
    if high_time == low_time:
        return None
    # Impulse UP: swing low came before swing high (retracing downward from high).
    # Impulse DOWN: swing high came before swing low (retracing upward from low).
    impulse = "UP" if high_time > low_time else "DOWN"
    span = high_price - low_price

    levels: dict[str, float] = {}
    for label, ratio in FIBO_RATIOS:
        lvl = (high_price - span * ratio) if impulse == "UP" else (low_price + span * ratio)
        levels[label] = round(lvl, 8)

    nearest_key, nearest_price = min(
        levels.items(),
        key=lambda item: abs(close - item[1]),
    )
    distance_pct = round(abs(close - nearest_price) / close * 100.0, 3)

    gp_low = min(levels["0.5"], levels["0.618"])
    gp_high = max(levels["0.5"], levels["0.618"])
    pad = span * 0.025
    in_golden_pocket = (gp_low - pad) <= close <= (gp_high + pad)

    return {
        "impulse": impulse,
        "swing_high": round(high_price, 8),
        "swing_low": round(low_price, 8),
        "levels": levels,
        "nearest_level": nearest_key,
        "nearest_price": nearest_price,
        "distance_pct": distance_pct,
        "in_golden_pocket": in_golden_pocket,
    }


def candlestick_patterns(candles, atr14: float | None = None) -> dict:
    """Detect deterministic high-signal price-action candlestick patterns on the last 2 closed bars."""
    if not candles or len(candles) < 2:
        return {"patterns": [], "bias": "NEUTRAL"}

    prev, cur = candles[-2], candles[-1]
    po, ph, pl, pc = _cval(prev, "open"), _cval(prev, "high"), _cval(prev, "low"), _cval(prev, "close")
    co, ch, cl, cc = _cval(cur, "open"), _cval(cur, "high"), _cval(cur, "low"), _cval(cur, "close")
    total_range = ch - cl
    if total_range <= 0:
        return {"patterns": [], "bias": "NEUTRAL"}

    body = abs(cc - co)
    prev_body = abs(pc - po)
    upper_wick = ch - max(co, cc)
    lower_wick = min(co, cc) - cl
    min_meaningful_body = (0.25 * atr14) if (isinstance(atr14, (int, float)) and isfinite(atr14) and atr14 > 0) else 0.0

    found: list[str] = []
    bull_votes = 0
    bear_votes = 0

    # Engulfing (requires reversal of prior candle body + meaningful current body)
    if pc < po and cc > co and co <= pc and cc >= po and body > prev_body and body >= min_meaningful_body:
        found.append("BULLISH_ENGULFING")
        bull_votes += 2
    elif pc > po and cc < co and co >= pc and cc <= po and body > prev_body and body >= min_meaningful_body:
        found.append("BEARISH_ENGULFING")
        bear_votes += 2

    # Pinbar / Rejection wick (long rejection wick >= 2x body and >= 55% of candle range)
    eff_body = max(body, total_range * 0.05)
    if lower_wick >= 2.0 * eff_body and lower_wick >= 0.55 * total_range and upper_wick <= 0.25 * total_range:
        found.append("BULLISH_PINBAR")
        bull_votes += 1
    elif upper_wick >= 2.0 * eff_body and upper_wick >= 0.55 * total_range and lower_wick <= 0.25 * total_range:
        found.append("BEARISH_PINBAR")
        bear_votes += 1

    # Inside Bar (compression before breakout)
    if ch <= ph and cl >= pl and (ph - pl) > 0:
        found.append("INSIDE_BAR")

    bias = "BULLISH" if bull_votes > bear_votes else "BEARISH" if bear_votes > bull_votes else "NEUTRAL"
    return {"patterns": found, "bias": bias}


def volume_delta_analysis(candles, window: int = 20) -> dict | None:
    """Compute Taker Volume Delta, rolling CVD pressure, and simple price-vs-CVD divergence."""
    if not candles or len(candles) < 4:
        return None

    recent = candles[-window:] if len(candles) >= window else candles
    deltas: list[float] = []
    total_vol = 0.0
    for c in recent:
        vol = _cval(c, "volume", 0.0)
        taker_buy = _cval(c, "taker_buy", -1.0)
        if vol <= 0 or taker_buy < 0 or taker_buy > vol * 1.0001:
            deltas.append(0.0)
            continue
        taker_buy = min(taker_buy, vol)
        deltas.append(2.0 * taker_buy - vol)
        total_vol += vol

    if total_vol <= 0:
        return None

    last_vol = _cval(recent[-1], "volume", 0.0)
    last_buy = min(_cval(recent[-1], "taker_buy", 0.0), last_vol) if last_vol > 0 else 0.0
    delta_last = deltas[-1]
    buy_share_last_pct = round((last_buy / last_vol) * 100.0, 1) if last_vol > 0 else None

    cvd_window = sum(deltas)
    cvd_ratio_pct = round((cvd_window / total_vol) * 100.0, 2)
    if cvd_ratio_pct >= 6.0:
        bias = "BULLISH"
    elif cvd_ratio_pct <= -6.0:
        bias = "BEARISH"
    else:
        bias = "NEUTRAL"

    # Divergence check: compare cumulative CVD at midpoint vs end of rolling window
    divergence = "NONE"
    if len(recent) >= 10:
        half = len(recent) // 2
        first_close = _cval(recent[half - 1], "close", 0.0)
        last_close = _cval(recent[-1], "close", 0.0)
        cvd_mid = sum(deltas[:half])
        cvd_end = cvd_mid + sum(deltas[half:])
        if first_close > 0 and last_close > 0:
            price_chg_pct = (last_close - first_close) / first_close * 100.0
            if price_chg_pct >= 0.4 and cvd_end < cvd_mid:
                divergence = "BEARISH_DIV"
            elif price_chg_pct <= -0.4 and cvd_end > cvd_mid:
                divergence = "BULLISH_DIV"

    return {
        "window": len(recent),
        "delta_last": round(delta_last, 4),
        "buy_share_last_pct": buy_share_last_pct,
        "cvd_window": round(cvd_window, 4),
        "cvd_ratio_pct": cvd_ratio_pct,
        "bias": bias,
        "divergence": divergence,
    }


def analyze_frame_technicals(candles, structure_state: dict | None, ind: dict | None) -> dict:
    """Compute Fibonacci, Candlestick Patterns, and CVD/Volume Delta for one timeframe."""
    close = (ind or {}).get("close")
    atr14 = (ind or {}).get("atr14")
    return {
        "method": METHOD_VERSION,
        "fibonacci": fibonacci_levels(structure_state, close),
        "patterns": candlestick_patterns(candles, atr14=atr14),
        "volume_delta": volume_delta_analysis(candles, window=20),
    }


def confluence_for_plan(direction: str, entry: float | None, snapshot: dict | None) -> dict:
    """Score deterministic technical confluence (Fibo + Candlestick Patterns + CVD) for a trade plan."""
    if direction not in ("LONG", "SHORT") or not isinstance(snapshot, dict):
        return {"score_delta": 0, "supporting": [], "warnings": []}

    frames = snapshot.get("timeframes") or {}
    expected = "BULLISH" if direction == "LONG" else "BEARISH"
    opposite = "BEARISH" if direction == "LONG" else "BULLISH"
    score_delta = 0
    supporting: list[str] = []
    warnings: list[str] = []

    # 1. Fibonacci Golden Pocket / key retracement alignment on 1h or 4h
    for tf in ("1h", "4h"):
        fibo = ((frames.get(tf) or {}).get("technicals") or {}).get("fibonacci")
        if not isinstance(fibo, dict):
            continue
        aligned_impulse = (direction == "LONG" and fibo.get("impulse") == "UP") or (
            direction == "SHORT" and fibo.get("impulse") == "DOWN"
        )
        if not aligned_impulse:
            continue
        ref_price = entry if isinstance(entry, (int, float)) and isfinite(entry) and entry > 0 else None
        levels = fibo.get("levels") or {}
        if ref_price and levels:
            nearest_k, nearest_p = min(levels.items(), key=lambda item: abs(ref_price - item[1]))
            dist_pct = abs(ref_price - nearest_p) / ref_price * 100.0
            if nearest_k in ("0.5", "0.618") and dist_pct <= 0.8:
                score_delta += 6
                supporting.append(f"Fibo {tf.upper()} Golden Pocket ({nearest_k} @ {nearest_p:g})")
                break
            if nearest_k in ("0.382", "0.786") and dist_pct <= 0.6:
                score_delta += 3
                supporting.append(f"Hợp lưu Fibo {tf.upper()} {nearest_k} ({nearest_p:g})")
                break

    # 2. Candlestick pattern confirmation on 15m / 1h
    for tf, bonus in (("15m", 4), ("1h", 3)):
        pat = ((frames.get(tf) or {}).get("technicals") or {}).get("patterns")
        if not isinstance(pat, dict) or not pat.get("patterns"):
            continue
        bias = pat.get("bias")
        names = ", ".join(pat["patterns"])
        if bias == expected:
            score_delta += bonus
            supporting.append(f"Mẫu nến {tf.upper()} ủng hộ: {names}")
        elif bias == opposite:
            score_delta -= bonus
            warnings.append(f"Mẫu nến {tf.upper()} ngược chiều: {names}")

    # 3. CVD / Taker Volume Delta confirmation & divergence on 15m / 1h
    for tf in ("15m", "1h"):
        vd = ((frames.get(tf) or {}).get("technicals") or {}).get("volume_delta")
        if not isinstance(vd, dict):
            continue
        bias = vd.get("bias")
        div = vd.get("divergence")
        if bias == expected:
            score_delta += 3
            supporting.append(f"CVD {tf.upper()} đồng thuận ({vd.get('cvd_ratio_pct'):+g}%)")
        elif bias == opposite:
            score_delta -= 2
            warnings.append(f"CVD {tf.upper()} áp lực ngược chiều ({vd.get('cvd_ratio_pct'):+g}%)")
        if (direction == "LONG" and div == "BEARISH_DIV") or (direction == "SHORT" and div == "BULLISH_DIV"):
            score_delta -= 4
            warnings.append(f"Phân kỳ CVD {tf.upper()} ({div})")
        elif (direction == "LONG" and div == "BULLISH_DIV") or (direction == "SHORT" and div == "BEARISH_DIV"):
            score_delta += 3
            supporting.append(f"Phân kỳ CVD {tf.upper()} ủng hộ ({div})")

    return {
        "score_delta": max(-10, min(15, score_delta)),
        "supporting": supporting,
        "warnings": warnings,
    }


def format_technicals_summary(frames: dict | None) -> str:
    """Short human-readable Vietnamese summary for Pipeline trace and UI."""
    if not isinstance(frames, dict):
        return ""
    parts: list[str] = []
    t1h = ((frames.get("1h") or {}).get("technicals")) or {}
    t15 = ((frames.get("15m") or {}).get("technicals")) or {}

    fibo = t1h.get("fibonacci") or t15.get("fibonacci")
    if isinstance(fibo, dict):
        gp = " [Golden Pocket]" if fibo.get("in_golden_pocket") else ""
        parts.append(f"Fibo {fibo['impulse']} gần {fibo['nearest_level']} ({fibo['nearest_price']:g}){gp}")

    pats = (t15.get("patterns") or {}).get("patterns") or (t1h.get("patterns") or {}).get("patterns") or []
    if pats:
        parts.append("Nến: " + ", ".join(pats))

    vd = t15.get("volume_delta") or t1h.get("volume_delta")
    if isinstance(vd, dict):
        div_txt = f" · {vd['divergence']}" if vd.get("divergence") and vd["divergence"] != "NONE" else ""
        parts.append(f"CVD {vd['bias']} ({vd['cvd_ratio_pct']:+g}%){div_txt}")

    return " · ".join(parts) if parts else "Chưa có tín hiệu hợp lưu nổi bật"
