import asyncio
import math
from statistics import median

from .binance import DataError, OI_CURRENT_ROUTE, OI_HISTORY_ROUTE

METHOD_VERSION = "futures-1.0.0"


def number(raw, minimum=None):
    result = float(raw)
    if not math.isfinite(result) or (minimum is not None and result < minimum):
        raise DataError("Giá trị Futures không hợp lệ")
    return result


def timestamp(raw, as_of, maximum_age):
    if type(raw) is not int or not as_of - maximum_age <= raw <= as_of:
        raise DataError("Timestamp Futures không hợp lệ hoặc đã cũ")
    return raw


async def futures_snapshot(client, symbol, as_of, candles):
    specs = {
        "funding": ("/fapi/v1/premiumIndex", {}),
        "funding_history": ("/fapi/v1/fundingRate", {"limit": 12, "endTime": as_of}),
        "open_interest": (OI_CURRENT_ROUTE, {}),
        "oi_history": (OI_HISTORY_ROUTE, {"period": "15m", "limit": 8, "endTime": as_of}),
        "order_book": ("/fapi/v1/depth", {"limit": 20}),
    }
    results = await asyncio.gather(*(client.get(route, **params, symbol=symbol)
                                     for route, params in specs.values()), return_exceptions=True)
    observed_at = max(as_of, await client.clock())
    previous, latest = candles[-2:]
    buy = latest.taker_buy
    sell = latest.volume - buy
    now_buy = latest.taker_buy / latest.volume if latest.volume else None
    then_buy = previous.taker_buy / previous.volume if previous.volume else None
    snapshot = {
        "method": METHOD_VERSION, "observed_at": observed_at,
        "taker": {"at": latest.end + 1, "buy_volume": buy, "sell_volume": sell,
                  "buy_share": now_buy,
                  "buy_share_change": now_buy - then_buy if None not in (now_buy, then_buy) else None},
        "issues": {},
    }
    for name, result in zip(specs, results):
        try:
            if isinstance(result, Exception):
                raise result
            if name == "funding":
                rate = number(result["lastFundingRate"])
                value = {"rate": rate, "direction": "POSITIVE" if rate > 0 else "NEGATIVE" if rate < 0 else "FLAT",
                         "mark_price": number(result["markPrice"], 0),
                         "at": timestamp(result["time"], observed_at, 120_000),
                         "next_funding": result["nextFundingTime"]}
            elif name == "funding_history":
                value = [{"rate": number(row["fundingRate"]), "at": row["fundingTime"]}
                         for row in result if type(row["fundingTime"]) is int and 0 < row["fundingTime"] <= as_of]
            elif name == "open_interest":
                if result.get("symbol", symbol) != symbol:
                    raise DataError("Sai symbol trong OI hiện tại")
                value = {"network": "mainnet", "quantity": number(result["openInterest"], 0),
                         "at": timestamp(result["time"], observed_at, 120_000)}
            elif name == "oi_history":
                value = sorted([{"quantity": number(row["sumOpenInterest"], 0),
                                 "at": row["timestamp"]}
                                for row in result if type(row["timestamp"]) is int and row["timestamp"] <= as_of],
                               key=lambda row: row["at"])
                if any(row.get("symbol", symbol) != symbol for row in result):
                    raise DataError("Sai symbol trong lịch sử OI")
                if not value or value[-1]["at"] < as_of - 45 * 60_000:
                    raise DataError("Lịch sử OI đã cũ")
                snapshot["oi_history_network"] = "mainnet"
            else:
                bids, asks = ([[number(price, 0), number(qty, 0)] for price, qty in result[side]]
                              for side in ("bids", "asks"))
                if not bids or not asks or min(p for p, _ in asks) <= max(p for p, _ in bids):
                    raise DataError("Sổ lệnh rỗng hoặc crossed")
                bid_depth, ask_depth = (sum(p * q for p, q in side) for side in (bids, asks))
                total = bid_depth + ask_depth
                value = {"at": timestamp(result["T"], observed_at, 120_000), "bid_depth_quote": bid_depth,
                         "ask_depth_quote": ask_depth, "imbalance": (bid_depth - ask_depth) / total if total else None,
                         "largest_bid": max(bids, key=lambda row: row[0] * row[1]),
                         "largest_ask": max(asks, key=lambda row: row[0] * row[1]),
                         "bids": bids, "asks": asks, "snapshot_only": True}
            snapshot[name] = value
        except (ValueError, KeyError, TypeError, IndexError, OverflowError) as exc:
            snapshot["issues"][name] = str(exc) if isinstance(exc, DataError) else "Định dạng dữ liệu không hợp lệ"
    if snapshot.get("funding") and snapshot.get("funding_history"):
        baseline = median(abs(p["rate"]) for p in snapshot["funding_history"])
        funding = snapshot["funding"]
        funding["unusual"] = abs(funding["rate"]) >= max(0.0005, 3 * baseline)
        funding["crowding_proxy"] = funding["direction"] if funding["unusual"] else None
    history = snapshot.get("oi_history") or []
    if len(history) > 1 and history[-2]["quantity"] > 0 and history[-1]["at"] - history[-2]["at"] == 900_000:
        a, b = history[-2:]
        price_by_time = {c.end + 1: c for c in candles}
        price_a, price_b = price_by_time.get(a["at"]), price_by_time.get(b["at"])
        snapshot["oi_context"] = {
            "oi_history_network": snapshot["oi_history_network"],
            "oi_change": b["quantity"] / a["quantity"] - 1, "from": a["at"], "to": b["at"],
            "price_change": price_b.close / price_a.close - 1 if price_a and price_b else None,
            "volume": price_b.volume if price_b else None,
            "funding_rate_at_snapshot": (snapshot.get("funding") or {}).get("rate"),
        }
    return snapshot
