import asyncio
from dataclasses import asdict
from datetime import datetime
from math import isfinite
from statistics import fmean, stdev
from typing import Literal

from pydantic import BaseModel, Field

from .binance import DataError, INTERVALS, VENUE, normalize_symbol
from .indicators import exponential, normalize

METHOD_VERSION = "backtest-1.1.0"


class BacktestSpec(BaseModel):
    symbol: str = Field(default="BTCUSDT", max_length=24)
    interval: Literal["15m", "1h", "4h", "1d"] = "1h"
    start: datetime
    end: datetime
    initial_equity: float = Field(default=10_000, gt=0, le=1e12)
    risk_fraction: float = Field(default=0.01, gt=0, le=0.1)
    fee_bps: float = Field(default=5, ge=0, le=100)
    slippage_bps: float = Field(default=3, ge=0, le=100)
    atr_multiple: float = Field(default=2, ge=0.5, le=5)
    target_r: float = Field(default=2, ge=1, le=8)
    exit_mode: Literal["single", "staged"] = "single"
    leverage: float = Field(default=1.0, ge=1.0, le=20.0)
    maintenance_margin_rate: float = Field(default=0.005, ge=0.0, le=0.05)
    funding: bool = False


def range_ms(spec):
    values = []
    step = INTERVALS[spec.interval]
    for point in (spec.start, spec.end):
        if point.tzinfo is None:
            raise DataError("Thời gian backtest cần múi giờ")
        ms = int(point.timestamp() * 1000)
        if point.microsecond or ms % step:
            raise DataError("Mốc thời gian cần khớp kỳ mở nến UTC")
        values.append(ms)
    start, end = values
    if start < 0 or not 300 <= (end - start) // step <= 5000:
        raise DataError("Backtest cần 300–5.000 nến")
    return start, end


def signals(candles):
    closes = [c.close for c in candles]
    fast = exponential(closes, 20)
    slow = exponential(closes, 50)
    ranges = [max(b.high - b.low, abs(b.high - a.close), abs(b.low - a.close))
              for a, b in zip(candles, candles[1:])]
    atr = exponential(ranges, 14, 1 / 14)
    output = {}
    for i in range(50, len(candles)):
        prior = fast[i - 20] - slow[i - 50]
        current = fast[i - 19] - slow[i - 49]
        sign = 1 if prior <= 0 < current else (-1 if prior >= 0 > current else 0)
        if sign and atr[i - 14] > 0:
            output[i] = (sign, atr[i - 14])
    return output


def simulate(candles, spec, funding, start, end, friction=1):
    step = INTERVALS[spec.interval]
    fee_rate = spec.fee_bps * friction / 10_000
    slippage = spec.slippage_bps * friction / 10_000
    cash = spec.initial_equity
    position = None
    trades = []
    curve = [{"at": candles[start].start, "equity": cash}]
    setup = signals(candles)
    funding_index = 0

    def exit_trade(price, reason, at, quantity=None):
        nonlocal cash, position
        sign = position["sign"]
        filled = price * (1 - sign * slippage)
        remaining = position["remaining"]
        quantity = remaining if quantity is None else min(quantity, remaining)
        fee = filled * quantity * fee_rate
        gross = sign * (filled - position["entry"]) * quantity
        cash += gross - fee
        position["remaining"] = remaining - quantity
        position["fills"].append({"price": filled, "at": at, "reason": reason,
                                  "quantity": quantity, "fee": fee, "gross": gross})
        if position["remaining"] > 0:
            return
        fees = position["entry_fee"] + sum(fill["fee"] for fill in position["fills"])
        net = sum(fill["gross"] for fill in position["fills"]) - fees + position["funding"]
        trades.append({**position, "exit_at": at, "exit": filled, "reason": reason,
                       "net": net, "fees": fees, "r": net / position["risk_amount"]})
        position = None

    def hit_targets(observed, reason, at):
        while position:
            index = len(position["fills"])
            level = position["targets"][index]
            if position["sign"] * (observed - level) < 0:
                break
            last = index == len(position["targets"]) - 1
            quantity = None if last else position["quantity"] * 0.33
            exit_trade(level, reason, at, quantity)

    for i in range(start, end):
        candle = candles[i]
        while funding_index < len(funding) and funding[funding_index]["time"] <= candle.start:
            event = funding[funding_index]
            if position and event["time"] > position["entry_at"]:
                payment = -position["sign"] * position["remaining"] * event["mark"] * event["rate"]
                cash += payment
                position["funding"] += payment
            funding_index += 1

        if position and i - 1 in setup and setup[i - 1][0] != position["sign"]:
            exit_trade(candle.open, "opposite_cross", candle.start)

        if not position and i > start and i - 1 in setup and cash > 0:
            sign, atr = setup[i - 1]
            entry = candle.open * (1 + sign * slippage)
            distance = atr * spec.atr_multiple
            stop = entry - sign * distance
            ratios = (1, 2, 3) if spec.exit_mode == "staged" else (spec.target_r,)
            targets = [entry + sign * distance * ratio for ratio in ratios]
            target = targets[-1]
            if stop > 0 and target > 0:
                max_qty = (cash * spec.leverage) / (entry * (1 + fee_rate * spec.leverage))
                qty = min(cash * spec.risk_fraction / distance, max_qty)
                entry_fee = entry * qty * fee_rate
                liq = (
                    entry * (1 - sign * (1 / spec.leverage - spec.maintenance_margin_rate))
                    if spec.leverage > 1.0 else None
                )
                if liq is not None and liq <= 0:
                    liq = None
                position = {"entry_at": candle.start, "signal_at": candles[i - 1].end + 1,
                            "side": "LONG" if sign > 0 else "SHORT", "sign": sign, "entry": entry,
                            "stop": stop, "target": target, "liquidation_price": liq,
                            "leverage": spec.leverage, "quantity": qty, "entry_fee": entry_fee,
                            "risk_amount": distance * qty, "funding": 0.0, "remaining": qty,
                            "targets": targets, "fills": []}
                cash -= entry_fee

        if position:
            sign = position["sign"]
            stop = position["stop"]
            liq = position["liquidation_price"]
            liq_gap = liq is not None and (candle.open <= liq if sign > 0 else candle.open >= liq)
            liq_hit = liq is not None and (candle.low <= liq if sign > 0 else candle.high >= liq)
            stop_hit = candle.low <= stop if sign > 0 else candle.high >= stop
            stop_gap = candle.open <= stop if sign > 0 else candle.open >= stop
            if liq_gap:
                exit_trade(candle.open, "liquidation_gap", candle.start)
            elif stop_gap:
                exit_trade(candle.open, "stop_gap", candle.start)
            else:
                hit_targets(candle.open, "target_gap", candle.start)
                if position and (liq_hit or stop_hit):
                    # When price moves adversely, the closer adverse level triggers first; ties favor liquidation.
                    liq_first = liq_hit and (not stop_hit or sign * (liq - stop) >= 0)
                    if liq_first:
                        exit_trade(liq, "liquidation", candle.end + 1)
                    else:
                        exit_trade(stop, "stop", candle.end + 1)
                elif position:
                    hit_targets(candle.high if sign > 0 else candle.low, "target", candle.end + 1)
                if position and i == end - 1:
                    exit_trade(candle.close, "period_end", candle.end + 1)
        unrealized = (position["sign"] * position["remaining"] * (candle.close - position["entry"])
                      if position else 0)
        curve.append({"at": candle.end + 1, "equity": cash + unrealized})
    return {"trades": trades, "equity_curve": curve,
            "metrics": metrics(trades, curve, step, spec.initial_equity)}


def metrics(trades, curve, step, equity):
    wins = [trade["net"] for trade in trades if trade["net"] > 0]
    losses = [-trade["net"] for trade in trades if trade["net"] < 0]
    peak = equity
    drawdown = 0.0
    levels = [point["equity"] for point in curve]
    for level in levels:
        peak = max(peak, level)
        if peak > 0:
            drawdown = max(drawdown, min(1.0, (peak - level) / peak))
    returns = [b / a - 1 for a, b in zip(levels, levels[1:]) if a > 0]
    sigma = stdev(returns) if len(returns) > 1 else 0
    return {
        "total_return": levels[-1] / equity - 1, "max_drawdown": drawdown,
        "count": len(trades), "win_rate": len(wins) / len(trades) if trades else None,
        "profit_factor": sum(wins) / sum(losses) if losses else None,
        "sharpe": fmean(returns) / sigma * (365 * 86_400_000 / step) ** 0.5 if sigma else None,
        "average_r": fmean(t["r"] for t in trades) if trades else None,
        "fees": sum(t["fees"] for t in trades), "funding": sum(t["funding"] for t in trades),
        "liquidations": sum(t["reason"] in ("liquidation", "liquidation_gap") for t in trades),
        "sides": {side: {"count": sum(t["side"] == side for t in trades),
                         "net": sum(t["net"] for t in trades if t["side"] == side)}
                  for side in ("LONG", "SHORT")},
    }


class Backtester:
    def __init__(self, client, store):
        self.client = client
        self.store = store

    async def run(self, spec):
        symbol = normalize_symbol(spec.symbol)
        start, end = range_ms(spec)
        clock = await self.client.clock()
        step = INTERVALS[spec.interval]
        if end > clock // step * step:
            raise DataError("Khoảng backtest bao gồm nến chưa đóng")
        cursor = max(0, start - 200 * step)
        rows = []
        while cursor < end:
            batch = await self.client.candles(symbol, spec.interval, limit=1000, startTime=cursor, endTime=end - 1)
            if batch == []:
                break
            candles, _ = normalize(batch, spec.interval, end, live=False)
            if candles[-1].start < cursor or candles[-1].start >= end:
                raise DataError("Phân trang dữ liệu lịch sử không hợp lệ")
            rows.extend(batch)
            cursor = candles[-1].start + step
        candles, _ = normalize(rows, spec.interval, end, minimum=(end - start) // step + 50)
        sample_start = next((i for i, c in enumerate(candles) if c.start == start), -1)
        if sample_start < 50:
            raise DataError("Cần ít nhất 50 nến trước kỳ đánh giá")
        funding = await self.funding(symbol, start, end, step) if spec.funding else []
        split = sample_start + int((len(candles) - sample_start) * 0.7)
        evaluation = await asyncio.to_thread(self.evaluate, candles, spec, funding, sample_start, split)
        report = {"symbol": symbol, "venue": VENUE, "method": METHOD_VERSION,
                  "config": spec.model_dump(mode="json"), "split_at": candles[split].start,
                  "data": {"candles": [asdict(c) for c in candles], "funding": funding},
                  "assumptions": ["EMA20/50 crossover, entry at next open", "70/30 chronological split",
                                  "Opposite crossover closes open position and may reverse on the same open",
                                  "Stop first for unresolved intrabar order", "Target gap fills at target",
                                  (f"Isolated leverage {spec.leverage:g}x (MMR {spec.maintenance_margin_rate * 100:.2f}%); "
                                   "liquidation triggers before stop/target when closer"
                                   if spec.leverage > 1.0 else "No leverage (1x), tick size, liquidation or partial fills"),
                                  "Funding uses historical mark price; settlements within 1s of a candle boundary are assigned to that boundary",
                                  "Open positions close at the end of each test window"],
                  **evaluation}
        report["id"] = self.store.save("backtest", symbol, report)
        return report

    @staticmethod
    def evaluate(candles, spec, funding, start, split):
        result = {}
        for name, a, b in (("in_sample", start, split), ("out_of_sample", split, len(candles))):
            result[name] = simulate(candles, spec, funding, a, b)
        result["robustness"] = {
            "double_friction": simulate(candles, spec, funding, split, len(candles), 2)["metrics"],
            "wider_stop": simulate(candles, spec.model_copy(update={"atr_multiple": spec.atr_multiple * 1.25}),
                                   funding, split, len(candles))["metrics"],
        }
        if spec.exit_mode == "staged":
            baseline = spec.model_copy(update={"exit_mode": "single"})
            result["single_target_comparison"] = {
                "target_r": spec.target_r,
                "in_sample": simulate(candles, baseline, funding, start, split)["metrics"],
                "out_of_sample": simulate(candles, baseline, funding, split, len(candles))["metrics"],
            }
        return result

    async def funding(self, symbol, start, end, step):
        cursor = max(0, start - 1000)
        last_raw = end + 1000
        events = []
        while cursor < last_raw:
            page = await self.client.get("/fapi/v1/fundingRate", symbol=symbol, startTime=cursor,
                                         endTime=last_raw - 1, limit=1000)
            if not isinstance(page, list):
                raise DataError("Dữ liệu funding lịch sử sai định dạng")
            if not page:
                break
            for row in page:
                try:
                    at = row["fundingTime"]
                    rate, mark = float(row["fundingRate"]), float(row["markPrice"])
                except (KeyError, TypeError, ValueError, OverflowError) as exc:
                    raise DataError("Dữ liệu funding lịch sử sai định dạng") from exc
                if type(at) is not int or not cursor <= at < last_raw or not isfinite(rate) or not isfinite(mark) or mark <= 0:
                    raise DataError("Dữ liệu funding lịch sử không hợp lệ")
                cursor = at + 1
                boundary = (at + step // 2) // step * step
                if abs(at - boundary) > 1000:
                    raise DataError("Funding rơi trong kỳ nến. Chọn khung nhỏ hơn để xác định thứ tự khớp lệnh.")
                if start <= boundary < end:
                    if events and boundary <= events[-1]["time"]:
                        raise DataError("Mốc funding trùng lặp")
                    events.append({"time": boundary, "source_time": at, "rate": rate, "mark": mark})
            if len(page) < 1000:
                break
        checkpoints = [start, *(event["time"] for event in events), end]
        if any(b - a > 8 * 3_600_000 for a, b in zip(checkpoints, checkpoints[1:])):
            raise DataError("Không xác minh được độ phủ funding lịch sử")
        return events
