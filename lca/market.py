import asyncio
from dataclasses import asdict
import math
import re
import time

from .binance import DataError, INTERVALS, VENUE, analysis_symbol
from .futures_archive import FuturesArchive
from .futures import futures_snapshot
from .indicators import METHOD_VERSION, indicators, normalize
from .structure import structure
from .technicals import analyze_frame_technicals

TIMEFRAMES = ("1d", "4h", "1h", "15m")


def _finite_float(value, default=None):
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    return num if math.isfinite(num) else default


def build_market_movers(tickers, premiums=None, exchange_info=None, watchlist=(), limit=12) -> dict:
    """Rank active Binance USDT perpetual futures by trend, 24h gainers, losers, volume, and funding."""
    active_perps = None
    if isinstance(exchange_info, dict) and isinstance(exchange_info.get("symbols"), list):
        active_perps = {
            row["symbol"]
            for row in exchange_info["symbols"]
            if isinstance(row, dict)
            and row.get("contractType") == "PERPETUAL"
            and row.get("status") == "TRADING"
            and row.get("quoteAsset") == "USDT"
            and isinstance(row.get("symbol"), str)
        }
    prem_map = {
        row["symbol"]: row
        for row in (premiums if isinstance(premiums, list) else [])
        if isinstance(row, dict) and isinstance(row.get("symbol"), str)
    }
    watch_list = tuple(watchlist or ())
    watch_set = set(watch_list)
    rows = []

    for ticker in (tickers if isinstance(tickers, list) else []):
        if not isinstance(ticker, dict):
            continue
        sym = ticker.get("symbol")
        if not isinstance(sym, str):
            continue
        if active_perps is not None:
            if sym not in active_perps:
                continue
        elif not sym.endswith("USDT") or not re.fullmatch(r"[A-Z0-9]{5,24}", sym):
            continue

        last_price = _finite_float(ticker.get("lastPrice"))
        change_pct = _finite_float(ticker.get("priceChangePercent"))
        quote_volume = _finite_float(ticker.get("quoteVolume"))
        if last_price is None or last_price <= 0 or change_pct is None or quote_volume is None or quote_volume < 0:
            continue

        high_24h = _finite_float(ticker.get("highPrice"), default=last_price)
        low_24h = _finite_float(ticker.get("lowPrice"), default=last_price)
        if high_24h < 0 or low_24h < 0:
            high_24h, low_24h = last_price, last_price

        prem = prem_map.get(sym) or {}
        mark_price = _finite_float(prem.get("markPrice"))
        if mark_price is None or mark_price <= 0:
            mark_price = last_price
        funding_rate = _finite_float(prem.get("lastFundingRate"))

        range_pct = ((high_24h - low_24h) / low_24h * 100.0) if (low_24h > 0 and high_24h >= low_24h) else 0.0
        if high_24h > low_24h:
            pos_in_range = max(0.0, min(1.0, (last_price - low_24h) / (high_24h - low_24h)))
        else:
            pos_in_range = 0.5

        trend_score = round(abs(change_pct) * max(1.0, math.log10(max(quote_volume / 1_000_000.0, 10.0))), 2)
        if change_pct >= 5.0 and pos_in_range >= 0.65:
            trend_tag, trend_tone = "Tăng mạnh", "up"
        elif change_pct <= -5.0 and pos_in_range <= 0.35:
            trend_tag, trend_tone = "Giảm mạnh", "down"
        elif change_pct >= 2.0 and pos_in_range >= 0.60:
            trend_tag, trend_tone = "Đang Trend Tăng", "up"
        elif change_pct <= -2.0 and pos_in_range <= 0.40:
            trend_tag, trend_tone = "Đang Trend Giảm", "down"
        elif range_pct >= 8.0:
            trend_tag, trend_tone = "Biến động cao", "warn"
        else:
            trend_tag, trend_tone = "Đi ngang", "neutral"

        rows.append({
            "symbol": sym,
            "last_price": last_price,
            "mark_price": mark_price,
            "change_pct": round(change_pct, 2),
            "quote_volume": quote_volume,
            "high_24h": high_24h,
            "low_24h": low_24h,
            "range_pct": round(range_pct, 2),
            "pos_in_range": round(pos_in_range, 4),
            "funding_rate": funding_rate,
            "trend_score": trend_score,
            "trend_tag": trend_tag,
            "trend_tone": trend_tone,
            "in_watchlist": sym in watch_set,
        })

    total_active = len(rows)
    market_breadth = {
        "total_active": total_active,
        "gainers_count": sum(1 for r in rows if r["change_pct"] > 0),
        "losers_count": sum(1 for r in rows if r["change_pct"] < 0),
        "avg_change_pct": round(sum(r["change_pct"] for r in rows) / total_active, 2) if total_active else 0.0,
        "total_quote_volume": round(sum(r["quote_volume"] for r in rows), 2),
    }

    liquid = [r for r in rows if r["quote_volume"] >= 10_000_000.0]
    pool = liquid if len(liquid) >= min(limit, 5) else rows

    pos_rows = [r for r in pool if r["change_pct"] > 0]
    neg_rows = [r for r in pool if r["change_pct"] < 0]
    fund_rows = [r for r in pool if r["funding_rate"] is not None]

    return {
        "venue": VENUE,
        "as_of": time.time_ns() // 1_000_000,
        "watchlist": list(watch_list),
        "market_breadth": market_breadth,
        "trending": sorted(pool, key=lambda r: (r["trend_score"], r["quote_volume"]), reverse=True)[:limit],
        "gainers": sorted(pos_rows or pool, key=lambda r: (r["change_pct"], r["quote_volume"]), reverse=True)[:limit],
        "losers": sorted(neg_rows or pool, key=lambda r: (r["change_pct"], -r["quote_volume"]))[:limit],
        "volume": sorted(pool, key=lambda r: r["quote_volume"], reverse=True)[:limit],
        "funding": sorted(fund_rows, key=lambda r: (abs(r["funding_rate"]), r["quote_volume"]), reverse=True)[:limit],
    }


class Market:
    def __init__(self, client, archive=None):
        self.archive = archive
        self.futures_archive = FuturesArchive(archive.store, network=archive.network) if archive is not None else None
        self.client = client

    async def universe(self):
        exchange = await self.client.get("/fapi/v1/exchangeInfo", ttl=600)
        try:
            return {row["symbol"]: row for row in exchange["symbols"]
                    if row["status"] == "TRADING" and row["contractType"] == "PERPETUAL"}
        except (KeyError, TypeError) as exc:
            raise DataError("Binance exchangeInfo: định dạng symbol không hợp lệ") from exc

    async def snapshot(self, symbol, include_futures=True, universe=None, interval=None, on_frames=None):
        symbol = analysis_symbol(symbol)
        if symbol not in (await self.universe() if universe is None else universe):
            raise DataError("Symbol không có trong danh sách Binance USDⓈ-M perpetual đang giao dịch")
        as_of = await self.client.clock()
        frames = {}
        all_candles = {}
        intervals = (interval,) if interval else TIMEFRAMES
        if self.archive is None:
            requests = (self.client.candles(symbol, tf, limit=350,
                        endTime=as_of // INTERVALS[tf] * INTERVALS[tf] - 1) for tf in intervals)
        else:
            requests = (self.archive.recent(self.client, symbol, tf, as_of, 350) for tf in intervals)
        rows = await asyncio.gather(*requests)
        for tf, raw in zip(intervals, rows):
            candles, _ = normalize(raw, tf, as_of, minimum=200)
            all_candles[tf] = candles
            ind = indicators(candles)
            struct = structure(candles)
            frames[tf] = {
                "last_closed_at": candles[-1].end + 1, "age_ms": as_of - candles[-1].end - 1,
                "forming_since": as_of // INTERVALS[tf] * INTERVALS[tf],
                "indicators": ind, "structure": struct,
                "technicals": analyze_frame_technicals(candles, struct, ind),
                "candles": [asdict(c) for c in candles],
            }
        if on_frames:
            on_frames(frames)
        futures = await futures_snapshot(self.client, symbol, as_of, all_candles["15m"]) if include_futures else None
        if futures is not None and self.futures_archive is not None:
            points = [("oi", row["at"], row["quantity"]) for row in futures.get("oi_history", []) if row["quantity"] > 0]
            points.extend(("funding", row["at"], row["rate"]) for row in futures.get("funding_history", []))
            self.futures_archive.save(symbol, points)
        return {"symbol": symbol, "venue": VENUE, "as_of": as_of, "timeframes": frames,
                "indicator_method": METHOD_VERSION, "futures": futures}

    async def movers(self, watchlist=(), limit=12) -> dict:
        tickers = await self.client.get("/fapi/v1/ticker/24hr", ttl=20)
        try:
            premiums = await self.client.get("/fapi/v1/premiumIndex", ttl=20)
        except DataError:
            premiums = None
        try:
            exchange_info = await self.client.get("/fapi/v1/exchangeInfo", ttl=3600)
        except DataError:
            exchange_info = None
        return build_market_movers(tickers, premiums=premiums, exchange_info=exchange_info, watchlist=watchlist, limit=limit)
