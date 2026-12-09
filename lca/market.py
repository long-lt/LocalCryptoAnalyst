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


def compute_market_rotation(rows: list[dict], market_breadth: dict | None = None) -> dict:
    """Classify cross-market capital rotation using real Binance USDT perpetual tickers (BTC, ETH/BTC, breadth, funding)."""
    by_sym = {r["symbol"]: r for r in rows if isinstance(r, dict) and r.get("symbol")}
    btc = by_sym.get("BTCUSDT")
    eth = by_sym.get("ETHUSDT")
    btc_chg = _finite_float((btc or {}).get("change_pct"))
    eth_chg = _finite_float((eth or {}).get("change_pct"))
    btc_price = _finite_float((btc or {}).get("last_price"))
    eth_price = _finite_float((eth or {}).get("last_price"))
    eth_btc_ratio = round(eth_price / btc_price, 6) if (btc_price and btc_price > 0 and eth_price and eth_price > 0) else None
    eth_vs_btc_pct = round(eth_chg - btc_chg, 2) if (btc_chg is not None and eth_chg is not None) else None

    breadth = market_breadth or {}
    total = int(breadth.get("total_active") or len(rows) or 0)
    gainers = int(breadth.get("gainers_count") or sum(1 for r in rows if (r.get("change_pct") or 0) > 0))
    gainers_ratio = round(gainers / total, 3) if total > 0 else None
    avg_chg = _finite_float(breadth.get("avg_change_pct"))
    if avg_chg is None:
        chg_vals = [v for r in rows if (v := _finite_float(r.get("change_pct"))) is not None]
        avg_chg = round(sum(chg_vals) / len(chg_vals), 2) if chg_vals else 0.0

    liquid = [r for r in rows if (r.get("quote_volume") or 0) >= 10_000_000.0]
    liq_pool = liquid or rows
    hot_alts = sum(1 for r in liq_pool if (r.get("change_pct") or 0) >= 5.0)
    hot_alt_ratio = round(hot_alts / len(liq_pool), 3) if liq_pool else 0.0

    fund_vals = [r["funding_rate"] for r in liq_pool if isinstance(r.get("funding_rate"), (int, float)) and math.isfinite(r["funding_rate"])]
    avg_funding = round(sum(fund_vals) / len(fund_vals), 6) if fund_vals else None

    phase = "NEUTRAL"
    label = "Trung tính (Phân hóa)"
    favored_sleeves = ["long_term", "trend"]
    guidance = "Dòng tiền đang phân hóa, ưu tiên chọn lọc kèo có hợp lưu cao ở Coin Top và Coin Trend."

    if (btc_chg is not None and btc_chg <= -2.5) or (gainers_ratio is not None and gainers_ratio < 0.30 and (avg_chg or 0.0) <= -2.0):
        phase = "RISK_OFF"
        label = "Phòng thủ (Risk-Off)"
        favored_sleeves = ["long_term"]
        guidance = "Dòng tiền rút khỏi tài sản rủi ro; tránh mở LONG ngược xu hướng ở Trend/Meme, ưu tiên phòng thủ hoặc SHORT thuận xu hướng."
    elif (
        gainers_ratio is not None
        and gainers_ratio >= 0.72
        and hot_alt_ratio >= 0.25
        and ((avg_funding is not None and avg_funding >= 0.00025) or (eth_vs_btc_pct is not None and eth_vs_btc_pct >= 2.0))
    ):
        phase = "EUPHORIA"
        label = "Hưng phấn (Sóng Meme / High-Beta)"
        favored_sleeves = ["trend", "alt_meme", "high_risk"]
        guidance = "Dòng tiền đầu cơ hưng phấn; đánh ngắn ở Meme/High-Risk nhưng chốt TP1 sớm và rút lãi quay về Coin Top / USDT."
    elif (
        btc_chg is not None
        and btc_chg >= -1.0
        and eth_vs_btc_pct is not None
        and eth_vs_btc_pct >= 0.8
        and gainers_ratio is not None
        and gainers_ratio >= 0.55
    ):
        phase = "ALT_ROTATION"
        label = "Xoay dòng tiền sang Altcoin (Giữa sóng)"
        favored_sleeves = ["trend", "long_term"]
        guidance = "ETH/BTC mạnh hơn và độ rộng thị trường tích cực — thuận lợi nhất cho rổ Coin Trend."
    elif (
        btc_chg is not None
        and btc_chg >= 1.0
        and ((eth_vs_btc_pct is not None and eth_vs_btc_pct <= -0.5) or (gainers_ratio is not None and gainers_ratio < 0.50))
    ):
        phase = "BTC_LEAD"
        label = "BTC Dẫn Sóng (Đầu sóng)"
        favored_sleeves = ["long_term"]
        guidance = "Dòng tiền tập trung vào BTC/Coin Top; hạn chế fomo Meme/Altcoin yếu hơn BTC."

    return {
        "phase": phase,
        "label": label,
        "favored_sleeves": favored_sleeves,
        "guidance": guidance,
        "btc_change_pct": btc_chg,
        "eth_change_pct": eth_chg,
        "eth_btc_ratio": eth_btc_ratio,
        "eth_vs_btc_pct": eth_vs_btc_pct,
        "gainers_ratio": gainers_ratio,
        "hot_alt_ratio": hot_alt_ratio,
        "avg_funding_rate": avg_funding,
    }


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

    by_symbol = {r["symbol"]: r for r in rows}
    watchlist_items = [by_symbol[sym] for sym in watch_list if sym in by_symbol]
    rotation = compute_market_rotation(rows, market_breadth)
    return {
        "venue": VENUE,
        "as_of": time.time_ns() // 1_000_000,
        "watchlist": list(watch_list),
        "watchlist_items": watchlist_items,
        "market_breadth": market_breadth,
        "rotation": rotation,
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
            if points:
                self.futures_archive.save(symbol, points, network=futures["oi_history_network"])
            funding = [("funding", row["at"], row["rate"]) for row in futures.get("funding_history", [])]
            self.futures_archive.save(symbol, funding)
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

    async def rotation(self) -> dict:
        """Compute live cross-market rotation context from cached Binance 24h tickers and funding premiums."""
        data = await self.movers(limit=5)
        return data["rotation"]
