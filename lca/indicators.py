from dataclasses import dataclass
from math import isfinite
from statistics import fmean

from .binance import DataError, INTERVALS

METHOD_VERSION = "indicators-1.0.0"


@dataclass(frozen=True, slots=True)
class Candle:
    start: int
    end: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    taker_buy: float


def normalize(rows, interval, as_of, minimum=1, live=True):
    step = INTERVALS[interval]
    seen = set()
    closed = []
    forming = None
    if not isinstance(rows, list):
        raise DataError("Klines không đúng định dạng")
    try:
        for row in rows:
            start, end = row[0], row[6]
            if type(start) is not int or type(end) is not int:
                raise ValueError
            if start < 0 or start % step or end != start + step - 1 or start > as_of:
                raise ValueError
            if start in seen:
                raise DataError("Timestamp nến trùng lặp")
            seen.add(start)
            o, h, l, c, volume, taker = (float(row[i]) for i in (1, 2, 3, 4, 5, 9))
            if not all(map(isfinite, (o, h, l, c, volume, taker))):
                raise ValueError
            if not (0 < l <= min(o, c) <= max(o, c) <= h and 0 <= taker <= volume):
                raise ValueError
            candle = Candle(start, end, o, h, l, c, volume, taker)
            if end < as_of:
                closed.append(candle)
            else:
                forming = candle
    except DataError:
        raise
    except (IndexError, TypeError, ValueError, OverflowError, KeyError) as exc:
        raise DataError("Nến có timestamp, giá hoặc volume không hợp lệ") from exc

    closed.sort(key=lambda item: item.start)
    if len(closed) < minimum:
        raise DataError(f"Thiếu dữ liệu {interval}: {len(closed)}/{minimum} nến")
    if any(b.start - a.start != step for a, b in zip(closed, closed[1:])):
        raise DataError(f"Dữ liệu {interval} bị hổng")
    if live and closed[-1].end != as_of // step * step - 1:
        raise DataError(f"Dữ liệu {interval} đã cũ")
    return closed, forming


def exponential(values, period, alpha=None):
    if len(values) < period:
        return []
    alpha = 2 / (period + 1) if alpha is None else alpha
    result = [fmean(values[:period])]
    for value in values[period:]:
        result.append(result[-1] + alpha * (value - result[-1]))
    return result


def latest(values):
    return values[-1] if values else None


def indicators(candles):
    closes = [c.close for c in candles]
    changes = [b - a for a, b in zip(closes, closes[1:])]
    gains = latest(exponential([max(0, n) for n in changes], 14, 1 / 14))
    losses = latest(exponential([max(0, -n) for n in changes], 14, 1 / 14))
    rsi = None if gains is None else (100 * gains / (gains + losses) if gains + losses else 50.0)
    fast, slow = exponential(closes, 12), exponential(closes, 26)
    macd = [a - b for a, b in zip(fast[14:], slow)]
    line = latest(macd)
    signal = latest(exponential(macd, 9))
    ranges = [max(b.high - b.low, abs(b.high - a.close), abs(b.low - a.close))
              for a, b in zip(candles, candles[1:])]
    volume_sma = fmean(c.volume for c in candles[-20:]) if len(candles) >= 20 else None
    current = candles[-1]
    ema = {f"ema{n}": latest(exponential(closes, n)) for n in (20, 50, 200)}
    trend = "MIXED"
    if ema["ema200"] is not None:
        if ema["ema20"] > ema["ema50"] > ema["ema200"]:
            trend = "BULLISH"
        elif ema["ema20"] < ema["ema50"] < ema["ema200"]:
            trend = "BEARISH"
    return {
        **ema, "close": current.close, "trend": trend, "rsi14": rsi,
        "macd": line, "macd_signal": signal, "macd_histogram": line - signal if signal is not None else None,
        "atr14": latest(exponential(ranges, 14, 1 / 14)), "volume": current.volume,
        "volume_sma20": volume_sma, "volume_ratio": current.volume / volume_sma if volume_sma else None,
        "support": min((c.low for c in candles[-21:-1]), default=None),
        "resistance": max((c.high for c in candles[-21:-1]), default=None),
    }
