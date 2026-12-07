"""Deterministic Market Regime Engine and Adaptive Strategy Selector.

Combines multi-timeframe trend structure with ADX(14), ATR(14) percentile, Bollinger Band width
percentile, Hurst exponent on log returns (adapted from agiprolabs/regime-detection), and
futures funding/orderbook stress to classify market state into the 6 canonical regimes from
AI_CRYPTO_TRADING_SYSTEM_OVERVIEW.md:
    TRENDING_UP, TRENDING_DOWN, RANGE, HIGH_VOLATILITY, DISLOCATED, UNKNOWN
"""
from math import isfinite, log, sqrt
from statistics import fmean, median, pstdev

from .decision import minimum_fill_rr
from .indicators import exponential
from .sleeves import sleeve_profile
from .structure import BIAS_DOWNTREND, BIAS_RANGE, BIAS_UPTREND

REGIME_VERSION = "regime-1.1.0"
REGIMES = ("TRENDING_UP", "TRENDING_DOWN", "RANGE", "HIGH_VOLATILITY", "DISLOCATED", "UNKNOWN")


def normalize_structure_bias(value: str | None) -> str:
    """Map structure.py bias vocabulary (and legacy aliases) to canonical UPTREND/DOWNTREND/RANGE."""
    token = (value or "").strip().upper()
    if token in (BIAS_UPTREND, "BULLISH"):
        return BIAS_UPTREND
    if token in (BIAS_DOWNTREND, "BEARISH"):
        return BIAS_DOWNTREND
    return BIAS_RANGE


def _adx14(candles, period=14):
    if len(candles) < period * 2 + 1:
        return None, None, None
    tr_list, plus_dm, minus_dm = [], [], []
    for prev, cur in zip(candles, candles[1:]):
        up = cur.high - prev.high
        down = prev.low - cur.low
        plus_dm.append(up if (up > down and up > 0) else 0.0)
        minus_dm.append(down if (down > up and down > 0) else 0.0)
        tr_list.append(max(cur.high - cur.low, abs(cur.high - prev.close), abs(cur.low - prev.close)))
    atr = exponential(tr_list, period, 1 / period)
    p_smooth = exponential(plus_dm, period, 1 / period)
    m_smooth = exponential(minus_dm, period, 1 / period)
    dx = []
    plus_di = minus_di = None
    for a, p, m in zip(atr, p_smooth, m_smooth):
        if a <= 0:
            continue
        plus_di = 100.0 * p / a
        minus_di = 100.0 * m / a
        denom = plus_di + minus_di
        dx.append(100.0 * abs(plus_di - minus_di) / denom if denom > 0 else 0.0)
    adx_series = exponential(dx, period, 1 / period)
    if not adx_series:
        return None, None, None
    return round(adx_series[-1], 2), round(plus_di, 2), round(minus_di, 2)


def _atr_series(candles, period=14):
    if len(candles) < period + 2:
        return []
    tr = [max(b.high - b.low, abs(b.high - a.close), abs(b.low - a.close))
          for a, b in zip(candles, candles[1:])]
    atr = exponential(tr, period, 1 / period)
    closes = [c.close for c in candles[period:]]
    return [a / c for a, c in zip(atr, closes) if c > 0]


def _bb_width_series(candles, period=20, mult=2.0):
    closes = [c.close for c in candles]
    if len(closes) < period:
        return []
    widths = []
    for idx in range(period, len(closes) + 1):
        window = closes[idx - period:idx]
        mid = fmean(window)
        if mid <= 0:
            continue
        sd = pstdev(window)
        widths.append((2.0 * mult * sd) / mid)
    return widths


def _percentile_rank(series, lookback=100, current=None):
    if not series:
        return None
    window = series[-lookback:]
    target = window[-1] if current is None else current
    below = sum(1 for item in window if item < target)
    equal = sum(1 for item in window if item == target)
    return round(100.0 * (below + 0.5 * equal) / len(window), 1)


def _hurst_exponent(candles, max_lag=24):
    closes = [c.close for c in candles if c.close > 0]
    if len(closes) < max_lag * 2:
        return None
    log_prices = [log(c) for c in closes[-120:]]
    lags = range(2, min(max_lag, len(log_prices) // 3))
    xs, ys = [], []
    for lag in lags:
        diffs = [log_prices[i] - log_prices[i - lag] for i in range(lag, len(log_prices))]
        if not diffs:
            continue
        sd = pstdev(diffs)
        if sd > 1e-12:
            xs.append(log(lag))
            ys.append(log(sd))
    if len(xs) < 4:
        return None
    mx, my = fmean(xs), fmean(ys)
    denom = sum((x - mx) ** 2 for x in xs)
    if denom <= 1e-12:
        return None
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / denom
    return round(max(0.05, min(0.95, slope)), 3)


def _candle_objs(raw_candles):
    if not raw_candles:
        return []
    first = raw_candles[0]
    if hasattr(first, "close"):
        return raw_candles
    class _Bar:
        __slots__ = ("high", "low", "close")
        def __init__(self, row):
            self.high = float(row["high"])
            self.low = float(row["low"])
            self.close = float(row["close"])
    return [_Bar(row) for row in raw_candles]


def detect_regime(snapshot: dict) -> dict:
    """Classify the market snapshot into a deterministic regime with supporting metrics."""
    try:
        frames = snapshot.get("timeframes") or {}
        if "15m" not in frames:
            return {"regime": "UNKNOWN", "tradable": False, "risk_multiplier": 0.0,
                    "confidence": 0, "reasons": ["Thiếu khung thời gian 15m bắt buộc"], "version": REGIME_VERSION}
        ind_15m = frames["15m"]["indicators"]
        close = float(ind_15m["close"])
        if not isfinite(close) or close <= 0:
            return {"regime": "UNKNOWN", "tradable": False, "risk_multiplier": 0.0,
                    "confidence": 0, "reasons": ["Giá đóng 15m không hợp lệ"], "version": REGIME_VERSION}
    except (KeyError, TypeError, ValueError):
        return {"regime": "UNKNOWN", "tradable": False, "risk_multiplier": 0.0,
                "confidence": 0, "reasons": ["Snapshot thị trường không hợp lệ"], "version": REGIME_VERSION}

    c1h = _candle_objs((frames.get("1h") or {}).get("candles") or [])
    c15 = _candle_objs(frames["15m"].get("candles") or [])
    ind_1h = (frames.get("1h") or frames["15m"]).get("indicators") or {}
    atr15 = float(ind_15m.get("atr14") or 0.0)

    adx_1h, plus_di_1h, minus_di_1h = _adx14(c1h) if c1h else (None, None, None)
    adx_15m, _, _ = _adx14(c15) if c15 else (None, None, None)
    atr_pct_15m = (atr15 / close) if atr15 > 0 else 0.0
    atr_pct_1h = (float(ind_1h.get("atr14") or 0.0) / float(ind_1h["close"])) if ind_1h.get("close") and ind_1h.get("atr14") else atr_pct_15m
    atr_series = _atr_series(c1h or c15)
    atr_current = atr_pct_1h if c1h else atr_pct_15m
    atr_pctile = _percentile_rank(atr_series, current=atr_current) if atr_series else None
    atr_median = median(atr_series[-100:]) if len(atr_series) >= 20 else None
    atr_rel_1h = (atr_current / atr_median) if (atr_median and atr_median > 0) else None
    bb_widths = _bb_width_series(c1h or c15)
    bb_width = round(bb_widths[-1], 4) if bb_widths else None
    bb_pctile = _percentile_rank(bb_widths)
    hurst = _hurst_exponent(c1h or c15)

    trends = {tf: (frames.get(tf) or {}).get("indicators", {}).get("trend", "MIXED") for tf in ("1d", "4h", "1h", "15m")}
    biases = {tf: normalize_structure_bias(((frames.get(tf) or {}).get("structure") or {}).get("bias")) for tf in ("1d", "4h", "1h", "15m")}
    weights = {"1d": 3, "4h": 3, "1h": 2, "15m": 1}
    bull_score = sum(w for tf, w in weights.items() if trends[tf] == "BULLISH") + sum(
        1 for tf in ("4h", "1h") if biases[tf] == BIAS_UPTREND
    )
    bear_score = sum(w for tf, w in weights.items() if trends[tf] == "BEARISH") + sum(
        1 for tf in ("4h", "1h") if biases[tf] == BIAS_DOWNTREND
    )

    futures = snapshot.get("futures") or {}
    funding_rate = ((futures.get("funding") or {}).get("rate"))
    ob_imbalance = ((futures.get("order_book") or {}).get("imbalance"))

    reasons = []
    adx_ref = adx_1h if adx_1h is not None else (adx_15m if adx_15m is not None else 22.0)
    atr_pctile_ref = atr_pctile if atr_pctile is not None else 50.0

    # 1. DISLOCATED: extreme shock or market dislocation -> fail-closed NO_TRADE
    if atr_pctile is not None and atr_rel_1h is not None:
        extreme_vol = (
            atr_pct_15m >= 0.04
            or atr_pct_1h >= 0.06
            or (atr_pctile_ref >= 98.0 and atr_rel_1h >= 2.5 and atr_pct_15m >= 0.025)
        )
        high_vol = (
            (atr_pctile_ref >= 88.0 and ((bb_pctile or 50.0) >= 85.0 or atr_rel_1h >= 1.5))
            or atr_rel_1h >= 2.0
        )
    else:
        extreme_vol = atr_pct_15m >= 0.035 or atr_pct_1h >= 0.055
        high_vol = atr_pct_15m >= 0.016 or atr_pct_1h >= 0.028

    extreme_funding = isinstance(funding_rate, (int, float)) and abs(funding_rate) >= 0.0025
    if extreme_vol or (extreme_funding and atr_pctile_ref >= 90.0):
        if extreme_vol:
            reasons.append(f"Extreme volatility (ATR15m {atr_pct_15m * 100:.2f}%, ATR pctile {atr_pctile_ref:.0f}%)")
        if extreme_funding:
            reasons.append(f"Extreme funding dislocation ({funding_rate * 100:+.3f}%)")
        regime = "DISLOCATED"
        tradable = False
        risk_mult = 0.0
        confidence = 90
    # 2. HIGH_VOLATILITY: elevated volatility -> reduce risk budget by 50%
    elif high_vol:
        reasons.append(f"High volatility (ATR15m {atr_pct_15m * 100:.2f}%, ATR pctile {atr_pctile_ref:.0f}%) — 50% risk budget")
        regime = "HIGH_VOLATILITY"
        tradable = True
        risk_mult = 0.5
        confidence = 80
    # 3. TRENDING_UP
    elif bull_score >= 6 and bear_score <= 2 and adx_ref >= 20.0 and (plus_di_1h is None or plus_di_1h >= (minus_di_1h or 0)):
        reasons.append(f"Multi-timeframe uptrend (bull {bull_score}/11, ADX1H {adx_ref:.1f})")
        regime = "TRENDING_UP"
        tradable = True
        risk_mult = 1.0
        confidence = min(95, 60 + bull_score * 3)
    # 4. TRENDING_DOWN
    elif bear_score >= 6 and bull_score <= 2 and adx_ref >= 20.0 and (minus_di_1h is None or minus_di_1h >= (plus_di_1h or 0)):
        reasons.append(f"Multi-timeframe downtrend (bear {bear_score}/11, ADX1H {adx_ref:.1f})")
        regime = "TRENDING_DOWN"
        tradable = True
        risk_mult = 1.0
        confidence = min(95, 60 + bear_score * 3)
    # 5. RANGE
    else:
        reasons.append(
            f"Range / consolidation (ADX1H {adx_ref:.1f}, Bull {bull_score} vs Bear {bear_score}"
            + (f", Hurst {hurst:.2f}" if hurst is not None else "") + ")"
        )
        regime = "RANGE"
        tradable = True
        risk_mult = 0.85
        confidence = 70

    return {
        "regime": regime,
        "tradable": tradable,
        "risk_multiplier": risk_mult,
        "confidence": confidence,
        "metrics": {
            "adx_1h": adx_1h,
            "plus_di_1h": plus_di_1h,
            "minus_di_1h": minus_di_1h,
            "adx_15m": adx_15m,
            "atr_pct_15m": round(atr_pct_15m * 100, 3),
            "atr_pct_1h": round(atr_pct_1h * 100, 3),
            "atr_percentile_1h": atr_pctile,
            "atr_rel_1h": round(atr_rel_1h, 3) if atr_rel_1h is not None else None,
            "bb_width_1h": bb_width,
            "bb_percentile_1h": bb_pctile,
            "hurst_1h": hurst,
            "bull_score": bull_score,
            "bear_score": bear_score,
            "funding_rate": funding_rate,
            "order_book_imbalance": ob_imbalance,
        },
        "reasons": reasons,
        "version": REGIME_VERSION,
    }


def filter_plans_by_regime(
    proposals: dict,
    regime_state: dict,
    market: dict,
    min_rr: float,
    *,
    sleeve: str | None = None,
) -> tuple[dict, list[str]]:
    """Deterministic Strategy Eligibility Selector (§7.5).

    Filters candidate plans according to the active market regime before the LLM sees them.
    """
    if not proposals:
        return {}, []
    profile = sleeve_profile(sleeve)
    req_4h = bool(profile.get("require_4h_trend", True))
    regime = (regime_state or {}).get("regime") or "UNKNOWN"
    metrics = (regime_state or {}).get("metrics") or {}
    frames = (market or {}).get("timeframes") or {}
    t4h = ((frames.get("4h") or {}).get("indicators") or {}).get("trend")
    t1h = ((frames.get("1h") or {}).get("indicators") or {}).get("trend")
    b4h = normalize_structure_bias(((frames.get("4h") or {}).get("structure") or {}).get("bias"))
    b1h = normalize_structure_bias(((frames.get("1h") or {}).get("structure") or {}).get("bias"))

    if regime in ("DISLOCATED", "UNKNOWN") or not regime_state.get("tradable", False):
        return {}, [f"Regime {regime} blocks new entries"]

    eligible = {}
    notes = []
    for pid, plan in proposals.items():
        direction = plan["direction"]
        kind = plan.get("trigger_kind")
        rr = float(plan.get("risk_reward") or 0.0)

        if regime == "TRENDING_UP" and direction == "SHORT":
            if not (t1h == "BEARISH" and b1h == BIAS_DOWNTREND and (t4h == "BEARISH" or b4h == BIAS_DOWNTREND)):
                notes.append(f"Dropped {pid}: counter-trend in TRENDING_UP without 4H/1H bearish reversal")
                continue
        elif regime == "TRENDING_DOWN" and direction == "LONG":
            if not (t1h == "BULLISH" and b1h == BIAS_UPTREND and (t4h == "BULLISH" or b4h == BIAS_UPTREND)):
                notes.append(f"Dropped {pid}: counter-trend in TRENDING_DOWN without 4H/1H bullish reversal")
                continue
        elif regime == "RANGE" and kind == "pullback":
            notes.append(f"Dropped {pid}: trend-pullback disabled in RANGE regime")
            continue
        elif regime == "RANGE" and kind == "breakout":
            adx = metrics.get("adx_1h")
            hurst = metrics.get("hurst_1h")
            if adx is not None and adx < 16.0 and (hurst is None or hurst < 0.46):
                notes.append(f"Dropped {pid}: low ADX ({adx:.1f}) in RANGE increases fakeout risk")
                continue
        elif regime == "HIGH_VOLATILITY":
            if kind == "pullback":
                if req_4h:
                    if (direction == "LONG" and t4h != "BULLISH") or (direction == "SHORT" and t4h != "BEARISH"):
                        notes.append(f"Dropped {pid}: HIGH_VOLATILITY blocks pullback lacking 4H trend alignment")
                        continue
                else:
                    if (direction == "LONG" and t1h != "BULLISH") or (direction == "SHORT" and t1h != "BEARISH"):
                        notes.append(f"Dropped {pid}: HIGH_VOLATILITY blocks pullback lacking 1H trend alignment")
                        continue
            req_rr = minimum_fill_rr(min_rr, regime)
            if rr < req_rr:
                notes.append(f"Dropped {pid}: HIGH_VOLATILITY requires R/R >= {req_rr:g} (got {rr:.2f})")
                continue

        eligible[pid] = {**plan, "regime": regime, "risk_multiplier": regime_state.get("risk_multiplier", 1.0)}
    return eligible, notes
