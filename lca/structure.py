METHOD_VERSION = "structure-1.1.0"

BIAS_UPTREND = "UPTREND"
BIAS_DOWNTREND = "DOWNTREND"
BIAS_RANGE = "RANGE"


def structure(candles, width=2):
    """A pivot becomes usable after width right-hand candles have closed."""
    pivots = {"high": [], "low": []}
    consumed = set()
    sweep_counts = {}
    events = []
    direction = None
    for i, candle in enumerate(candles):
        for side, comparison in (("high", max), ("low", min)):
            if pivots[side]:
                pivot = pivots[side][-1]
                price = pivot["price"]
                key = (side, pivot["time"])
                upward = side == "high"
                crossed = candle.close > price if upward else candle.close < price
                swept = candle.high > price if upward else candle.low < price
                if key not in consumed and (crossed or swept):
                    move = "BULLISH" if upward == crossed else "BEARISH"
                    kind = "SWEEP"
                    if crossed:
                        kind = "CHOCH" if direction and direction != move else "BOS"
                        direction = move
                        consumed.add(key)
                    else:
                        sweep_counts[key] = sweep_counts.get(key, 0) + 1
                    events.append({"kind": kind, "side": side, "direction": move, "price": price,
                                   "time": candle.end + 1, "pivot_time": pivot["time"],
                                   **({"sweep_number": sweep_counts[key]} if not crossed else {})})
            if i >= 2 * width:
                window = [getattr(c, side) for c in candles[i - 2 * width:i + 1]]
                price = window[width]
                if price == comparison(window) and window.count(price) == 1:
                    previous = pivots[side][-1]["price"] if pivots[side] else price
                    label = "H" if price > previous else "L" if price < previous else "E"
                    pivots[side].append({"price": price, "time": candles[i - width].start,
                                         "confirmed_at": candle.end + 1, "label": label + side[0].upper()})
    highs, lows = pivots["high"], pivots["low"]
    labels = [items[-1]["label"] for items in (highs, lows) if items]
    bias = BIAS_UPTREND if labels == ["HH", "HL"] else BIAS_DOWNTREND if labels == ["LH", "LL"] else BIAS_RANGE
    temporary = []
    for i in range(max(width, len(candles) - width), len(candles)):
        window = candles[i - width:]
        for side, compare in (("high", max), ("low", min)):
            values = [getattr(c, side) for c in window]
            price = getattr(candles[i], side)
            if price == compare(values) and values.count(price) == 1:
                temporary.append({"side": side, "price": price, "time": candles[i].start})
    return {"bias": bias, "swing_highs": highs[-3:], "swing_lows": lows[-3:],
            "provisional": temporary, "events": events[-5:], "method": METHOD_VERSION}
