"""Liquidity-filtered ranking of active USDT perpetual contracts."""
import asyncio
from math import isfinite

from .binance import DataError, INTERVALS
from .indicators import indicators, normalize

WEIGHTS = {"15m": 1, "1h": 2, "4h": 3, "1d": 4}


def frame_components(data):
    price = data["close"]
    trend = 0
    if price > data["ema20"] > data["ema50"]:
        trend = 2
    elif price < data["ema20"] < data["ema50"]:
        trend = -2
    ema_context = 0.5 * ((price > data["ema200"]) - (price < data["ema200"]))
    rsi = data["rsi14"]
    momentum = int(rsi >= 55) - int(rsi <= 45)
    histogram = data["macd_histogram"]
    macd = int(histogram > 0) - int(histogram < 0)
    volume = trend / 4 if (data["volume_ratio"] or 0) >= 1.3 else 0
    return {"trend": trend, "ema200": ema_context, "rsi": momentum, "macd": macd, "volume": volume}


def frame_score(data):
    return sum(frame_components(data).values())


async def scan_contracts(market, store, min_volume, limit):
    universe = await market.universe()
    tickers = await market.client.get("/fapi/v1/ticker/24hr", ttl=30)
    if not isinstance(tickers, list):
        raise DataError("Binance ticker/24hr: cần danh sách hợp đồng")
    volumes = {}
    excluded = []
    for item in tickers:
        symbol = item.get("symbol") if isinstance(item, dict) else None
        if universe.get(symbol, {}).get("quoteAsset") != "USDT":
            continue
        try:
            volume = float(item["quoteVolume"])
            if not isfinite(volume) or volume < 0:
                raise ValueError
        except (KeyError, ValueError, TypeError):
            excluded.append({"symbol": symbol, "reason": "Thanh khoản không hợp lệ"})
            continue
        if volume >= min_volume:
            volumes[symbol] = volume
    candidates = sorted(volumes, key=lambda s: (-volumes[s], s))[:limit]
    as_of = await market.client.clock()
    semaphore = asyncio.Semaphore(3)

    async def score(symbol):
        frames = {}
        breakdown = {}
        async with semaphore:
            for tf in WEIGHTS:
                end = as_of // INTERVALS[tf] * INTERVALS[tf] - 1
                raw = await market.client.candles(symbol, tf, endTime=end, limit=220)
                candles, _ = normalize(raw, tf, as_of, minimum=200)
                values = indicators(candles)
                components = frame_components(values)
                frames[tf] = sum(components.values())
                breakdown[tf] = {
                    "components": components, "weight": WEIGHTS[tf],
                    "weighted_points": 20 * frames[tf] * WEIGHTS[tf] / sum(WEIGHTS.values()),
                    "closed_at": candles[-1].end + 1,
                    "indicators": {k: values[k] for k in ("close", "ema20", "ema50", "ema200",
                                                           "rsi14", "macd_histogram", "volume_ratio")},
                }
        signed = round(20 * sum(frames[t] * w for t, w in WEIGHTS.items()) / sum(WEIGHTS.values()), 1)
        return {"symbol": symbol, "score": abs(signed), "signed_score": signed, "timeframe_scores": frames,
                "breakdown": breakdown, "bias": "LONG BIAS" if signed >= 25 else "SHORT BIAS" if signed <= -25 else "NEUTRAL",
                "quote_volume": volumes[symbol], "as_of": as_of, "signal": "PENDING", "analysis_id": None}

    async def checked(symbol):
        try:
            return await score(symbol)
        except DataError as exc:
            excluded.append({"symbol": symbol, "reason": str(exc)})
            return None

    ranking = [item for item in await asyncio.gather(*(checked(s) for s in candidates)) if item]
    ranking.sort(key=lambda x: (-x["score"], -x["quote_volume"], x["symbol"]))
    result = {"method": "usdt-perpetual-bias-v1", "ranking": ranking, "excluded": excluded,
              "eligible": len(volumes), "as_of": as_of,
              "filters": {"scope": "perpetual", "quote_volume": min_volume, "max_symbols": limit}}
    result["id"] = store.save("scan", f"{len(ranking)} hợp đồng", result)
    return result
