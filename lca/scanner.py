import asyncio
from math import isfinite

from .binance import ANALYSIS_SYMBOLS, DataError

METHOD_VERSION = "scanner-1.1.0"


def rank(snapshot):
    frames = snapshot["timeframes"]
    data = frames["15m"]["indicators"]
    trend = abs(sum({"BULLISH": 1, "BEARISH": -1, "MIXED": 0}[
        frame["indicators"]["trend"]] for frame in frames.values()))
    momentum = abs(data["rsi14"] - 50) / 10
    breakout = data["close"] > data["resistance"] or data["close"] < data["support"]
    volume = min(data["volume_ratio"] or 0, 5)
    volatility = min(100 * data["atr14"] / data["close"], 5)
    structure = frames["15m"]["structure"]
    event = next((event for event in reversed(structure["events"])
                  if event["time"] == frames["15m"]["last_closed_at"]), None)
    futures = snapshot["futures"]
    taker = futures["taker"]["buy_share"]
    imbalance = abs(taker - 0.5) * 2 if taker is not None else 0
    oi_change = (futures.get("oi_context") or {}).get("oi_change")
    oi_activity = min(abs(oi_change or 0) * 20, 1)
    funding_unusual = bool((futures.get("funding") or {}).get("unusual"))
    return {"score": trend + momentum + 2 * breakout + volume + volatility + bool(event) + imbalance + oi_activity,
            "trend_alignment": trend, "momentum": momentum, "breakout": breakout,
            "volume_ratio": volume, "volatility_pct": volatility, "structure_event": event, "taker_share": taker,
            "oi_change": oi_change, "oi_activity": oi_activity, "funding_unusual": funding_unusual,
            "futures_issues": futures["issues"]}


class Scanner:
    def __init__(self, market, pipeline, telegram, store):
        self.market, self.pipeline, self.telegram, self.store = market, pipeline, telegram, store
        self.running = asyncio.Lock()

    async def scan(self, settings, notify=False):
        async with self.running:
            universe = await self.market.universe()
            excluded = [{"symbol": symbol, "reason": "Không có hợp đồng perpetual đang giao dịch"}
                        for symbol in ANALYSIS_SYMBOLS if symbol not in universe]
            available = [symbol for symbol in ANALYSIS_SYMBOLS if symbol in universe]
            tickers = await asyncio.gather(*(
                self.market.client.get("/fapi/v1/ticker/24hr", ttl=30, symbol=symbol)
                for symbol in available
            ), return_exceptions=True)
            volumes = {}
            for symbol, item in zip(available, tickers):
                if isinstance(item, DataError):
                    excluded.append({"symbol": symbol, "reason": str(item)})
                    continue
                try:
                    if item["symbol"] != symbol:
                        raise ValueError
                    value = float(item["quoteVolume"])
                    if not isfinite(value) or value < 0:
                        raise ValueError
                except (ValueError, TypeError, KeyError):
                    excluded.append({"symbol": symbol, "reason": "Dữ liệu thanh khoản không hợp lệ"})
                    continue
                if value >= settings.scan_min_quote_volume:
                    volumes[symbol] = value
            candidates = sorted(volumes, key=lambda s: (-volumes[s], s))[:settings.scan_max_symbols]
            outcomes = await asyncio.gather(*(self.market.snapshot(s, universe=universe) for s in candidates),
                                            return_exceptions=True)
            ranked = []
            for symbol, snapshot in zip(candidates, outcomes):
                if isinstance(snapshot, Exception):
                    excluded.append({"symbol": symbol, "reason": str(snapshot) if isinstance(snapshot, DataError)
                                     else "Dữ liệu không hợp lệ"})
                    continue
                ranked.append({"symbol": symbol, "as_of": snapshot["as_of"], "quote_volume": volumes[symbol],
                               **rank(snapshot), "signal": "PENDING", "analysis_id": None})
            ranked.sort(key=lambda x: (-x["score"], x["symbol"]))
            for item in ranked[:settings.scan_ai_limit]:
                result = await self.pipeline.analyze(item["symbol"], settings, universe)
                review = result["attempts"][-1]["reviewer"] if result["attempts"] else None
                item.update(signal=result["decision"]["direction"], analysis_id=result["id"],
                            verdict=review["verdict"] if review else None)
            result = {"method": METHOD_VERSION, "ranking": ranked, "excluded": excluded, "eligible": len(volumes),
                      "filters": {"quote_volume": settings.scan_min_quote_volume,
                                  "max_symbols": settings.scan_max_symbols, "ai_limit": settings.scan_ai_limit,
                                  "symbols": ANALYSIS_SYMBOLS}}
            top_sym = ranked[0]["symbol"] if ranked else ""
            summary_sym = f"{len(ranked)} cặp" + (f" · Top {top_sym}" if top_sym else "")
            result["id"] = self.store.save("scan", summary_sym, result)
            if notify:
                lines = [f"{i}. {x['symbol']} | {x['score']:.1f} | {x['signal']} | {x.get('verdict') or '—'}"
                         for i, x in enumerate(ranked, 1) if settings.telegram_notify_no_trade or x["signal"] != "NO TRADE"]
                result["notification"] = await self.telegram.publish(
                    settings, "", result["id"], "Scanner Binance USDⓈ-M\n" + ("\n".join(lines) or "Không có kết quả đủ điều kiện."))
            return result
