"""Deterministic technical enrichment: Fibonacci retracement, candlestick patterns, and CVD/Volume Delta.

All calculations run strictly on verified closed Binance candles and confirmed swing pivots
from `structure.py` (no lookahead, no synthetic values).
"""
from __future__ import annotations

from math import isfinite

from .indicators import exponential
from .sleeves import sleeve_profile

METHOD_VERSION = "technicals-1.2.0"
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


def volume_profile_vpvr(candles, bins: int = 24, lookback: int = 120) -> dict | None:
    """Compute deterministic Visible-Range Volume Profile (POC, VAH, VAL) from closed candles."""
    if not candles or len(candles) < 10 or bins < 4:
        return None
    recent = candles[-lookback:] if len(candles) >= lookback else candles
    lows = [_cval(c, "low", 0.0) for c in recent]
    highs = [_cval(c, "high", 0.0) for c in recent]
    min_low = min((v for v in lows if v > 0), default=0.0)
    max_high = max(highs, default=0.0)
    if min_low <= 0 or max_high <= min_low:
        return None

    step = (max_high - min_low) / bins
    if step <= 0:
        return None
    vol_bins = [0.0] * bins
    total_vol = 0.0
    for c in recent:
        lo = _cval(c, "low", 0.0)
        hi = _cval(c, "high", 0.0)
        vol = _cval(c, "volume", 0.0)
        if vol <= 0 or hi < lo or lo <= 0:
            continue
        b_start = max(0, min(bins - 1, int((lo - min_low) / step)))
        b_end = max(0, min(bins - 1, int((hi - min_low) / step)))
        share = vol / (b_end - b_start + 1)
        for idx in range(b_start, b_end + 1):
            vol_bins[idx] += share
        total_vol += vol

    if total_vol <= 0:
        return None

    poc_idx = max(range(bins), key=lambda i: vol_bins[i])
    poc_price = round(min_low + (poc_idx + 0.5) * step, 8)

    # Expand 70% Value Area around POC
    target_vol = total_vol * 0.70
    acc = vol_bins[poc_idx]
    lo_idx = hi_idx = poc_idx
    while acc < target_vol and (lo_idx > 0 or hi_idx < bins - 1):
        left_v = vol_bins[lo_idx - 1] if lo_idx > 0 else -1.0
        right_v = vol_bins[hi_idx + 1] if hi_idx < bins - 1 else -1.0
        if right_v >= left_v and hi_idx < bins - 1:
            hi_idx += 1
            acc += vol_bins[hi_idx]
        elif lo_idx > 0:
            lo_idx -= 1
            acc += vol_bins[lo_idx]
        else:
            break

    val_price = round(min_low + lo_idx * step, 8)
    vah_price = round(min_low + (hi_idx + 1) * step, 8)
    close = _cval(recent[-1], "close", 0.0)
    if close > vah_price:
        position = "ABOVE_VAH"
    elif close < val_price:
        position = "BELOW_VAL"
    else:
        position = "INSIDE_VA"
    dist_poc_pct = round(((close - poc_price) / close) * 100.0, 3) if close > 0 else None

    return {
        "lookback": len(recent),
        "poc": poc_price,
        "vah": vah_price,
        "val": val_price,
        "position": position,
        "distance_to_poc_pct": dist_poc_pct,
    }


def fair_value_gaps(candles, lookback: int = 30, atr14: float | None = None) -> dict:
    """Detect unfilled 3-candle Fair Value Gaps (FVG / SMC imbalance) without lookahead."""
    if not candles or len(candles) < 3:
        return {"unfilled": [], "nearest": None}
    recent = candles[-lookback:] if len(candles) >= lookback else candles
    min_gap = (0.15 * atr14) if (isinstance(atr14, (int, float)) and isfinite(atr14) and atr14 > 0) else 0.0
    unfilled: list[dict] = []

    for i in range(2, len(recent)):
        c1, c3 = recent[i - 2], recent[i]
        h1, l1 = _cval(c1, "high", 0.0), _cval(c1, "low", 0.0)
        h3, l3 = _cval(c3, "high", 0.0), _cval(c3, "low", 0.0)
        if l3 > h1 and (l3 - h1) >= min_gap:
            # Bullish FVG: check if mitigated by subsequent candles
            mitigated = any(_cval(c, "low", 0.0) <= h1 for c in recent[i + 1:])
            if not mitigated:
                unfilled.append({
                    "direction": "BULLISH",
                    "low": round(h1, 8),
                    "high": round(l3, 8),
                    "mid": round((h1 + l3) / 2.0, 8),
                })
        elif h3 < l1 and (l1 - h3) >= min_gap:
            mitigated = any(_cval(c, "high", 0.0) >= l1 for c in recent[i + 1:])
            if not mitigated:
                unfilled.append({
                    "direction": "BEARISH",
                    "low": round(h3, 8),
                    "high": round(l1, 8),
                    "mid": round((h3 + l1) / 2.0, 8),
                })

    close = _cval(recent[-1], "close", 0.0)
    nearest = None
    if unfilled and close > 0:
        nearest = min(unfilled, key=lambda z: abs(close - z["mid"]))
    return {"unfilled": unfilled[-4:], "nearest": nearest}


def rsi_divergence(candles, period: int = 14, lookback: int = 40) -> dict:
    """Detect deterministic RSI(14) regular bullish/bearish divergence on confirmed local pivots."""
    if not candles or len(candles) < period + 10:
        return {"state": "NONE", "rsi_latest": None}
    closes = [_cval(c, "close", 0.0) for c in candles]
    if any(c <= 0 for c in closes):
        return {"state": "NONE", "rsi_latest": None}
    changes = [b - a for a, b in zip(closes, closes[1:])]
    gains = exponential([max(0.0, d) for d in changes], period, 1.0 / period)
    losses = exponential([max(0.0, -d) for d in changes], period, 1.0 / period)
    if not gains or len(gains) != len(losses):
        return {"state": "NONE", "rsi_latest": None}

    rsi_series: list[float] = []
    for g, l in zip(gains, losses):
        rsi_series.append(100.0 * g / (g + l) if (g + l) > 0 else 50.0)

    # Align rsi_series[k] with candles[period + k]
    offset = len(candles) - len(rsi_series)
    start_idx = max(offset + 2, len(candles) - lookback)
    end_idx = len(candles) - 2  # require 2 right-hand bars to confirm local pivot

    swing_highs: list[tuple[int, float, float]] = []
    swing_lows: list[tuple[int, float, float]] = []
    for idx in range(start_idx, end_idx):
        r_idx = idx - offset
        if r_idx < 0 or r_idx >= len(rsi_series):
            continue
        h = _cval(candles[idx], "high", 0.0)
        l = _cval(candles[idx], "low", 0.0)
        win_h = [_cval(candles[j], "high", 0.0) for j in range(idx - 2, idx + 3)]
        win_l = [_cval(candles[j], "low", 0.0) for j in range(idx - 2, idx + 3)]
        if h == max(win_h) and win_h.count(h) == 1:
            swing_highs.append((idx, h, rsi_series[r_idx]))
        if l == min(win_l) and win_l.count(l) == 1:
            swing_lows.append((idx, l, rsi_series[r_idx]))

    latest_rsi = round(rsi_series[-1], 2)
    if len(swing_highs) >= 2:
        _, p1, r1 = swing_highs[-2]
        _, p2, r2 = swing_highs[-1]
        if p2 > p1 * 1.001 and r2 <= r1 - 3.0 and r1 >= 60.0:
            return {"state": "BEARISH_DIV", "rsi_latest": latest_rsi, "pivot_rsi": [round(r1, 1), round(r2, 1)]}

    if len(swing_lows) >= 2:
        _, p1, r1 = swing_lows[-2]
        _, p2, r2 = swing_lows[-1]
        if p2 < p1 * 0.999 and r2 >= r1 + 3.0 and r1 <= 40.0:
            return {"state": "BULLISH_DIV", "rsi_latest": latest_rsi, "pivot_rsi": [round(r1, 1), round(r2, 1)]}

    return {"state": "NONE", "rsi_latest": latest_rsi}


def analyze_frame_technicals(candles, structure_state: dict | None, ind: dict | None) -> dict:
    """Compute Fibonacci, Candlestick Patterns, CVD/Volume Delta, VPVR, FVG, and RSI Divergence."""
    close = (ind or {}).get("close")
    atr14 = (ind or {}).get("atr14")
    return {
        "method": METHOD_VERSION,
        "fibonacci": fibonacci_levels(structure_state, close),
        "patterns": candlestick_patterns(candles, atr14=atr14),
        "volume_delta": volume_delta_analysis(candles, window=20),
        "vpvr": volume_profile_vpvr(candles, bins=24, lookback=120),
        "fvg": fair_value_gaps(candles, lookback=30, atr14=atr14),
        "rsi_divergence": rsi_divergence(candles, period=14, lookback=40),
    }


def confluence_for_plan(
    direction: str,
    entry: float | None,
    snapshot: dict | None,
    *,
    sleeve: str | None = None,
) -> dict:
    """Score deterministic technical confluence tailored to the asset's capital sleeve profile."""
    profile = sleeve_profile(sleeve)
    if direction not in ("LONG", "SHORT") or not isinstance(snapshot, dict):
        return {"score_delta": 0, "supporting": [], "warnings": [], "sleeve": profile["key"], "profile": profile["label"]}

    frames = snapshot.get("timeframes") or {}
    expected = "BULLISH" if direction == "LONG" else "BEARISH"
    opposite = "BEARISH" if direction == "LONG" else "BULLISH"
    score_delta = 0.0
    supporting: list[str] = []
    warnings: list[str] = []

    # 1. Fibonacci Golden Pocket / key retracement alignment (disabled for alt_meme / high_risk)
    if profile["use_fibonacci"] and profile["fibo_weight"] > 0:
        fibo_w = float(profile["fibo_weight"])
        for tf in profile["fibo_timeframes"]:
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
                    score_delta += 6.0 * fibo_w
                    supporting.append(f"Fibo {tf.upper()} Golden Pocket ({nearest_k} @ {nearest_p:g})")
                    break
                if nearest_k in ("0.382", "0.786") and dist_pct <= 0.6:
                    score_delta += 3.0 * fibo_w
                    supporting.append(f"Hợp lưu Fibo {tf.upper()} {nearest_k} ({nearest_p:g})")
                    break

    # 2. Candlestick pattern confirmation on 15m / 1h
    candle_w = float(profile["candle_weight"])
    if candle_w > 0:
        for tf, bonus in (("15m", 4.0), ("1h", 3.0)):
            pat = ((frames.get(tf) or {}).get("technicals") or {}).get("patterns")
            if not isinstance(pat, dict) or not pat.get("patterns"):
                continue
            bias = pat.get("bias")
            names = ", ".join(pat["patterns"])
            if bias == expected:
                score_delta += bonus * candle_w
                supporting.append(f"Mẫu nến {tf.upper()} ủng hộ: {names}")
            elif bias == opposite:
                score_delta -= bonus * candle_w
                warnings.append(f"Mẫu nến {tf.upper()} ngược chiều: {names}")

    # 3. CVD / Taker Volume Delta confirmation & divergence on 15m / 1h
    cvd_w = float(profile["cvd_weight"])
    if cvd_w > 0:
        for tf in ("15m", "1h"):
            vd = ((frames.get(tf) or {}).get("technicals") or {}).get("volume_delta")
            if not isinstance(vd, dict):
                continue
            bias = vd.get("bias")
            div = vd.get("divergence")
            if bias == expected:
                score_delta += 3.0 * cvd_w
                supporting.append(f"CVD {tf.upper()} đồng thuận ({vd.get('cvd_ratio_pct'):+g}%)")
            elif bias == opposite:
                score_delta -= 2.0 * cvd_w
                warnings.append(f"CVD {tf.upper()} áp lực ngược chiều ({vd.get('cvd_ratio_pct'):+g}%)")
            if (direction == "LONG" and div == "BEARISH_DIV") or (direction == "SHORT" and div == "BULLISH_DIV"):
                score_delta -= 4.0 * cvd_w
                warnings.append(f"Phân kỳ CVD {tf.upper()} ({div})")
            elif (direction == "LONG" and div == "BULLISH_DIV") or (direction == "SHORT" and div == "BEARISH_DIV"):
                score_delta += 3.0 * cvd_w
                supporting.append(f"Phân kỳ CVD {tf.upper()} ủng hộ ({div})")

    # 4. Volume Spike confirmation (key driver for alt_meme / high_risk / trend)
    if profile["use_volume_spike"] and profile["volume_spike_weight"] > 0:
        vol_w = float(profile["volume_spike_weight"])
        vol_thresh = float(profile["volume_spike_ratio"])
        for tf in ("15m", "1h"):
            frame = frames.get(tf) or {}
            ind = frame.get("indicators") or {}
            vol_ratio = ind.get("volume_ratio")
            if not isinstance(vol_ratio, (int, float)) or not isfinite(vol_ratio) or vol_ratio < vol_thresh:
                continue
            vd = (frame.get("technicals") or {}).get("volume_delta") or {}
            buy_share = vd.get("buy_share_last_pct")
            spike_bias = vd.get("bias")
            if spike_bias not in ("BULLISH", "BEARISH") and isinstance(buy_share, (int, float)) and isfinite(buy_share):
                spike_bias = "BULLISH" if buy_share >= 52.0 else "BEARISH" if buy_share <= 48.0 else "NEUTRAL"
            if spike_bias == expected:
                score_delta += 4.0 * vol_w
                supporting.append(f"Volume đột biến {tf.upper()} ({vol_ratio:.2f}× SMA20) đồng thuận {direction}")
                break
            if spike_bias == opposite:
                score_delta -= 3.0 * vol_w
                warnings.append(f"Volume đột biến {tf.upper()} ({vol_ratio:.2f}× SMA20) ngược chiều {direction}")
                break

    # 5. Liquidity Sweep confirmation (structure.events SWEEP)
    if profile["use_sweep"] and profile["sweep_weight"] > 0:
        sweep_w = float(profile["sweep_weight"])
        for tf in ("15m", "1h"):
            events = ((frames.get(tf) or {}).get("structure") or {}).get("events") or []
            recent_sweeps = [e for e in events[-3:] if isinstance(e, dict) and e.get("kind") == "SWEEP"]
            if not recent_sweeps:
                continue
            last_sweep = recent_sweeps[-1]
            s_dir = last_sweep.get("direction")
            s_price = last_sweep.get("price")
            p_txt = f" @ {s_price:g}" if isinstance(s_price, (int, float)) and isfinite(s_price) else ""
            if s_dir == expected:
                score_delta += 4.0 * sweep_w
                supporting.append(f"Quét thanh khoản (SWEEP) {tf.upper()} ủng hộ {direction}{p_txt}")
                break
            if s_dir == opposite:
                score_delta -= 2.0 * sweep_w
                warnings.append(f"Quét thanh khoản (SWEEP) {tf.upper()} ngược chiều{p_txt}")
                break

    # 6. VPVR (Volume Profile POC / VAH / VAL) alignment for long_term / trend
    ref_price = entry if isinstance(entry, (int, float)) and isfinite(entry) and entry > 0 else None
    if profile["use_vpvr"] and profile["vpvr_weight"] > 0 and ref_price:
        vpvr_w = float(profile["vpvr_weight"])
        for tf in profile["vpvr_timeframes"]:
            vpvr = ((frames.get(tf) or {}).get("technicals") or {}).get("vpvr")
            if not isinstance(vpvr, dict):
                continue
            poc = vpvr.get("poc")
            vah = vpvr.get("vah")
            val = vpvr.get("val")
            if not all(isinstance(x, (int, float)) and isfinite(x) and x > 0 for x in (poc, vah, val)):
                continue
            dist_poc = abs(ref_price - poc) / ref_price * 100.0
            dist_val = abs(ref_price - val) / ref_price * 100.0
            dist_vah = abs(ref_price - vah) / ref_price * 100.0
            if direction == "LONG":
                if dist_val <= 1.2 or dist_poc <= 1.0:
                    lvl_name = "VAL" if dist_val <= dist_poc else "POC"
                    lvl_val = val if lvl_name == "VAL" else poc
                    score_delta += 5.0 * vpvr_w
                    supporting.append(f"VPVR {tf.upper()} hỗ trợ mạnh tại {lvl_name} ({lvl_val:g})")
                    break
                if ref_price > vah * 1.015:
                    score_delta -= 2.0 * vpvr_w
                    warnings.append(f"VPVR {tf.upper()}: LONG cao hơn VAH ({vah:g}), cẩn thận đu vùng giá đắt")
                    break
            else:
                if dist_vah <= 1.2 or dist_poc <= 1.0:
                    lvl_name = "VAH" if dist_vah <= dist_poc else "POC"
                    lvl_val = vah if lvl_name == "VAH" else poc
                    score_delta += 5.0 * vpvr_w
                    supporting.append(f"VPVR {tf.upper()} kháng cự mạnh tại {lvl_name} ({lvl_val:g})")
                    break
                if ref_price < val * 0.985:
                    score_delta -= 2.0 * vpvr_w
                    warnings.append(f"VPVR {tf.upper()}: SHORT thấp hơn VAL ({val:g}), cẩn thận bán đáy vùng giá trị")
                    break

    # 7. SMC Fair Value Gap (FVG) alignment for trend / high_risk
    if profile["use_fvg"] and profile["fvg_weight"] > 0 and ref_price:
        fvg_w = float(profile["fvg_weight"])
        for tf in profile["fvg_timeframes"]:
            fvg_data = ((frames.get(tf) or {}).get("technicals") or {}).get("fvg")
            zones = (fvg_data or {}).get("unfilled") if isinstance(fvg_data, dict) else None
            if not zones:
                continue
            matched = None
            for z in reversed(zones):
                if z.get("direction") != expected:
                    continue
                lo, hi = z.get("low"), z.get("high")
                if not (isinstance(lo, (int, float)) and isinstance(hi, (int, float)) and lo > 0 and hi >= lo):
                    continue
                pad = ref_price * 0.005
                if (lo - pad) <= ref_price <= (hi + pad):
                    matched = z
                    break
            if matched:
                score_delta += 4.0 * fvg_w
                supporting.append(f"FVG {tf.upper()} {expected} ({matched['low']:g}–{matched['high']:g}) đỡ giá")
                break

    # 8. RSI(14) Divergence confirmation / warning for trend
    if profile["use_rsi_div"] and profile["rsi_div_weight"] > 0:
        rsi_w = float(profile["rsi_div_weight"])
        for tf in profile["rsi_div_timeframes"]:
            rdiv = ((frames.get(tf) or {}).get("technicals") or {}).get("rsi_divergence")
            if not isinstance(rdiv, dict):
                continue
            state = rdiv.get("state")
            if (direction == "LONG" and state == "BULLISH_DIV") or (direction == "SHORT" and state == "BEARISH_DIV"):
                score_delta += 4.0 * rsi_w
                supporting.append(f"Phân kỳ RSI14 {tf.upper()} ủng hộ ({state})")
                break
            if (direction == "LONG" and state == "BEARISH_DIV") or (direction == "SHORT" and state == "BULLISH_DIV"):
                score_delta -= 5.0 * rsi_w
                warnings.append(f"Cảnh báo phân kỳ RSI14 {tf.upper()} ngược chiều ({state})")
                break

    return {
        "score_delta": max(-15, min(20, int(round(score_delta)))),
        "supporting": supporting,
        "warnings": warnings,
        "sleeve": profile["key"],
        "profile": profile["label"],
    }


def format_technicals_summary(frames: dict | None) -> str:
    """Short human-readable Vietnamese summary for Pipeline trace and UI."""
    if not isinstance(frames, dict):
        return ""
    parts: list[str] = []
    t4h = ((frames.get("4h") or {}).get("technicals")) or {}
    t1h = ((frames.get("1h") or {}).get("technicals")) or {}
    t15 = ((frames.get("15m") or {}).get("technicals")) or {}

    vpvr = t4h.get("vpvr") or t1h.get("vpvr")
    if isinstance(vpvr, dict) and vpvr.get("poc"):
        parts.append(f"VPVR POC {vpvr['poc']:g} ({vpvr.get('position', '—')})")

    fibo = t1h.get("fibonacci") or t15.get("fibonacci")
    if isinstance(fibo, dict):
        gp = " [Golden Pocket]" if fibo.get("in_golden_pocket") else ""
        parts.append(f"Fibo {fibo['impulse']} gần {fibo['nearest_level']} ({fibo['nearest_price']:g}){gp}")

    fvg = (t4h.get("fvg") or {}).get("nearest") or (t1h.get("fvg") or {}).get("nearest")
    if isinstance(fvg, dict):
        parts.append(f"FVG {fvg['direction']} {fvg['low']:g}–{fvg['high']:g}")

    rdiv = next(
        (
            d for d in (t4h.get("rsi_divergence"), t1h.get("rsi_divergence"))
            if isinstance(d, dict) and d.get("state") in ("BULLISH_DIV", "BEARISH_DIV")
        ),
        None,
    )
    if rdiv:
        parts.append(f"RSI {rdiv['state']}")

    pats = (t15.get("patterns") or {}).get("patterns") or (t1h.get("patterns") or {}).get("patterns") or []
    if pats:
        parts.append("Nến: " + ", ".join(pats))

    vd = t15.get("volume_delta") or t1h.get("volume_delta")
    if isinstance(vd, dict):
        div_txt = f" · {vd['divergence']}" if vd.get("divergence") and vd["divergence"] != "NONE" else ""
        parts.append(f"CVD {vd['bias']} ({vd['cvd_ratio_pct']:+g}%){div_txt}")

    return " · ".join(parts) if parts else "Chưa có tín hiệu hợp lưu nổi bật"
