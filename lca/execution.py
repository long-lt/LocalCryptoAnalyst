"""Broker execution abstraction: realistic PaperBroker and signed BinanceFuturesBroker."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_DOWN, ROUND_HALF_UP
from math import isfinite
from typing import Literal

from .binance import DataError, normalize_symbol


class ExecutionError(DataError):
    pass


def _d(value, default: str = "0") -> Decimal:
    if isinstance(value, Decimal):
        return value
    if value is None or (isinstance(value, float) and not isfinite(value)):
        return Decimal(default)
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return Decimal(default)


def _fmt_dec(value: Decimal) -> str:
    text = format(value.normalize(), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


@dataclass(frozen=True)
class SymbolRules:
    symbol: str
    tick_size: Decimal
    step_size: Decimal
    min_qty: Decimal
    max_qty: Decimal | None
    min_notional: Decimal

    @classmethod
    def from_exchange_info(cls, filters: dict) -> "SymbolRules":
        tick = _d(filters.get("tick_size"), "0.00000001")
        step = _d(filters.get("step_size"), "0.00000001")
        min_qty = _d(filters.get("min_qty"), "0.00000001")
        max_qty = _d(filters["max_qty"]) if filters.get("max_qty") is not None else None
        min_notional = _d(filters.get("min_notional"), "0")
        return cls(
            symbol=str(filters.get("symbol") or ""),
            tick_size=tick if tick > 0 else Decimal("0.00000001"),
            step_size=step if step > 0 else Decimal("0.00000001"),
            min_qty=min_qty if min_qty > 0 else Decimal("0.00000001"),
            max_qty=max_qty if (max_qty is not None and max_qty > 0) else None,
            min_notional=max(Decimal("0"), min_notional),
        )

    @classmethod
    def default(cls, symbol: str) -> "SymbolRules":
        return cls(
            symbol=symbol,
            tick_size=Decimal("0.00000001"),
            step_size=Decimal("0.00000001"),
            min_qty=Decimal("0.00000001"),
            max_qty=None,
            min_notional=Decimal("0"),
        )

    def quantize_price(self, value: float | Decimal, *, rounding=ROUND_HALF_UP) -> Decimal:
        val = _d(value)
        steps = (val / self.tick_size).to_integral_value(rounding=rounding)
        return (steps * self.tick_size).quantize(self.tick_size)

    def quantize_qty(self, value: float | Decimal) -> Decimal:
        val = _d(value)
        steps = (val / self.step_size).to_integral_value(rounding=ROUND_DOWN)
        qty = (steps * self.step_size).quantize(self.step_size)
        if self.max_qty is not None and qty > self.max_qty:
            qty = self.max_qty
        return qty

    def validate_order(self, price: float | Decimal, qty: float | Decimal) -> tuple[Decimal, Decimal]:
        q_price = self.quantize_price(price)
        q_qty = self.quantize_qty(qty)
        if q_qty < self.min_qty or q_qty <= 0:
            raise ExecutionError(
                f"Khối lượng {self.symbol} ({_fmt_dec(q_qty)}) nhỏ hơn mức tối thiểu {_fmt_dec(self.min_qty)}"
            )
        if self.min_notional > 0 and (q_price * q_qty) < self.min_notional:
            raise ExecutionError(
                f"Giá trị lệnh {self.symbol} ({float(q_price * q_qty):.2f} USDT) nhỏ hơn minNotional {_fmt_dec(self.min_notional)}"
            )
        return q_price, q_qty


class PaperBroker:
    """Realistic paper execution engine with adverse slippage and exchange lot/tick quantization."""

    mode = "paper"

    def __init__(self, binance=None, *, slippage_bps: float = 2.0, fee_bps: float = 5.0):
        self.binance = binance
        self.default_slippage_bps = max(0.0, float(slippage_bps))
        self.default_fee_bps = max(0.0, float(fee_bps))

    async def _rules(self, symbol: str) -> SymbolRules:
        if self.binance is not None and hasattr(self.binance, "symbol_filters"):
            try:
                return SymbolRules.from_exchange_info(await self.binance.symbol_filters(symbol))
            except DataError:
                pass
        return SymbolRules.default(symbol)

    async def open_position(
        self,
        symbol: str,
        direction: str,
        *,
        mark_price: float,
        quantity: float,
        leverage: float,
        stop: float,
        target: float,
        tp1: float | None = None,
        fee_bps: float | None = None,
        slippage_bps: float | None = None,
        client_id: str = "",
    ) -> dict:
        _ = client_id
        sym = normalize_symbol(symbol)
        rules = await self._rules(sym)
        sign = 1 if direction == "LONG" else -1
        eff_slip = self.default_slippage_bps if slippage_bps is None else max(0.0, float(slippage_bps))
        eff_fee = self.default_fee_bps if fee_bps is None else max(0.0, float(fee_bps))
        raw_fill = float(mark_price) * (1.0 + sign * eff_slip / 10_000.0)
        q_fill, q_qty = rules.validate_order(raw_fill, quantity)
        q_stop = rules.quantize_price(stop, rounding=ROUND_DOWN if sign > 0 else ROUND_HALF_UP)
        q_target = rules.quantize_price(target, rounding=ROUND_HALF_UP)
        q_tp1 = rules.quantize_price(tp1, rounding=ROUND_HALF_UP) if tp1 else None
        fill_f = float(q_fill)
        qty_f = float(q_qty)
        notional = fill_f * qty_f
        margin = round(notional / float(leverage), 2)
        entry_fee = round(notional * (eff_fee / 10_000.0), 2)
        return {
            "execution_mode": "paper",
            "fill_price": fill_f,
            "quantity": qty_f,
            "margin": margin,
            "entry_fee": entry_fee,
            "stop": float(q_stop),
            "target": float(q_target),
            "tp1": float(q_tp1) if q_tp1 is not None else None,
            "slippage_bps": eff_slip,
            "exchange_order_id": None,
            "sl_order_id": None,
            "tp_order_id": None,
            "tp1_order_id": None,
        }

    async def partial_close_tp1(self, pos: dict, *, tp1_price: float, close_qty: float, fee_bps: float) -> dict:
        qty_f = round(float(close_qty), 8)
        exit_fee = float(tp1_price) * qty_f * (float(fee_bps) / 10_000.0)
        return {"fill_price": float(tp1_price), "closed_qty": qty_f, "exit_fee": exit_fee}

    async def move_stop(self, pos: dict, new_stop: float) -> dict:
        return {"stop": float(new_stop), "sl_order_id": pos.get("sl_order_id")}

    async def close_position(
        self,
        pos: dict,
        *,
        mark_price: float,
        reason: str,
        fee_bps: float,
        slippage_bps: float | None = None,
    ) -> dict:
        sign = 1 if pos["direction"] == "LONG" else -1
        if reason == "TP":
            fill = float(mark_price)
        else:
            eff_slip = self.default_slippage_bps if slippage_bps is None else max(0.0, float(slippage_bps))
            fill = float(mark_price) * (1.0 - sign * eff_slip / 10_000.0)
        exit_fee = fill * float(pos["quantity"]) * (float(fee_bps) / 10_000.0)
        return {"exit_price": fill, "exit_fee": exit_fee, "exchange_order_id": None}

    async def reconcile(self, open_positions: list[dict]) -> dict:
        _ = open_positions
        return {"mode": "paper", "synced": True, "exchange_closed": [], "balance": None}


class BinanceFuturesBroker:
    """Real Binance USD-M Futures execution adapter (Testnet or Mainnet Live)."""

    def __init__(self, binance, *, mode: Literal["testnet", "live"], live_trading_armed: bool = False):
        if mode not in ("testnet", "live"):
            raise ValueError("BinanceFuturesBroker chỉ hỗ trợ mode 'testnet' hoặc 'live'")
        self.binance = binance
        self.mode = mode
        self.live_trading_armed = bool(live_trading_armed)

    def _assert_armed(self) -> None:
        if self.mode == "live" and not self.live_trading_armed:
            raise ExecutionError("Live trading chưa được mở khóa (cần LIVE_TRADING_ARMED=true trong .env)")
        if not self.binance.has_credentials():
            raise ExecutionError(f"Chưa cấu hình API Key/Secret cho chế độ {self.mode}")

    async def _set_margin_and_leverage(self, symbol: str, leverage: int) -> None:
        try:
            await self.binance.signed("POST", "/fapi/v1/marginType", symbol=symbol, marginType="ISOLATED")
        except DataError as exc:
            # -4046 = No need to change margin type (already ISOLATED)
            if "-4046" not in str(exc):
                raise ExecutionError(f"Không đặt được Isolated margin cho {symbol}: {exc}") from exc
        await self.binance.signed("POST", "/fapi/v1/leverage", symbol=symbol, leverage=max(1, int(round(leverage))))

    async def open_position(
        self,
        symbol: str,
        direction: str,
        *,
        mark_price: float,
        quantity: float,
        leverage: float,
        stop: float,
        target: float,
        tp1: float | None = None,
        fee_bps: float | None = None,
        slippage_bps: float | None = None,
        client_id: str = "",
    ) -> dict:
        _ = slippage_bps
        self._assert_armed()
        sym = normalize_symbol(symbol)
        rules = SymbolRules.from_exchange_info(await self.binance.symbol_filters(sym))
        sign = 1 if direction == "LONG" else -1
        _, q_qty = rules.validate_order(mark_price, quantity)
        q_stop = rules.quantize_price(stop, rounding=ROUND_DOWN if sign > 0 else ROUND_HALF_UP)
        q_target = rules.quantize_price(target, rounding=ROUND_HALF_UP)
        q_tp1 = rules.quantize_price(tp1, rounding=ROUND_HALF_UP) if tp1 else None

        lev_int = max(1, int(round(float(leverage))))
        await self._set_margin_and_leverage(sym, lev_int)

        entry_side = "BUY" if direction == "LONG" else "SELL"
        exit_side = "SELL" if direction == "LONG" else "BUY"
        cid = f"lca_{client_id[:20]}" if client_id else None
        order = await self.binance.signed(
            "POST",
            "/fapi/v1/order",
            symbol=sym,
            side=entry_side,
            type="MARKET",
            quantity=_fmt_dec(q_qty),
            newClientOrderId=cid,
            newOrderRespType="RESULT",
        )
        exec_qty = float(order.get("executedQty") or 0.0)
        avg_price = float(order.get("avgPrice") or mark_price)
        if exec_qty <= 0 or avg_price <= 0:
            raise ExecutionError(f"Lệnh MARKET {sym} không khớp được khối lượng")

        sl_order_id = None
        tp_order_id = None
        tp1_order_id = None
        try:
            sl_resp = await self.binance.signed(
                "POST",
                "/fapi/v1/order",
                symbol=sym,
                side=exit_side,
                type="STOP_MARKET",
                stopPrice=_fmt_dec(q_stop),
                closePosition="true",
                workingType="MARK_PRICE",
                priceProtect="TRUE",
            )
            sl_order_id = str(sl_resp.get("orderId") or "") or None
        except Exception as exc:
            # Fail-safe: never leave a naked live position without protective stop-loss!
            try:
                await self.binance.signed(
                    "POST",
                    "/fapi/v1/order",
                    symbol=sym,
                    side=exit_side,
                    type="MARKET",
                    quantity=_fmt_dec(rules.quantize_qty(exec_qty)),
                    reduceOnly="true",
                )
            except Exception as close_exc:
                raise ExecutionError(
                    f"NGUY HIỂM: Lỗi đặt SL {sym} ({exc}) VÀ đóng khẩn thất bại ({close_exc})"
                ) from close_exc
            raise ExecutionError(f"Không đặt được lệnh SL trên sàn ({exc}); đã đóng khẩn vị thế {sym}") from exc

        try:
            tp_resp = await self.binance.signed(
                "POST",
                "/fapi/v1/order",
                symbol=sym,
                side=exit_side,
                type="TAKE_PROFIT_MARKET",
                stopPrice=_fmt_dec(q_target),
                closePosition="true",
                workingType="MARK_PRICE",
                priceProtect="TRUE",
            )
            tp_order_id = str(tp_resp.get("orderId") or "") or None
        except DataError:
            pass

        if q_tp1 is not None:
            tp1_qty = rules.quantize_qty(Decimal(str(exec_qty)) * Decimal("0.5"))
            if tp1_qty >= rules.min_qty and (tp1_qty * q_tp1) >= rules.min_notional:
                try:
                    tp1_resp = await self.binance.signed(
                        "POST",
                        "/fapi/v1/order",
                        symbol=sym,
                        side=exit_side,
                        type="TAKE_PROFIT_MARKET",
                        stopPrice=_fmt_dec(q_tp1),
                        quantity=_fmt_dec(tp1_qty),
                        reduceOnly="true",
                        workingType="MARK_PRICE",
                    )
                    tp1_order_id = str(tp1_resp.get("orderId") or "") or None
                except DataError:
                    pass

        eff_fee = 5.0 if fee_bps is None else float(fee_bps)
        notional = avg_price * exec_qty
        return {
            "execution_mode": self.mode,
            "fill_price": avg_price,
            "quantity": exec_qty,
            "margin": round(notional / lev_int, 2),
            "entry_fee": round(notional * (eff_fee / 10_000.0), 2),
            "stop": float(q_stop),
            "target": float(q_target),
            "tp1": float(q_tp1) if q_tp1 is not None else None,
            "slippage_bps": 0.0,
            "exchange_order_id": str(order.get("orderId") or "") or None,
            "sl_order_id": sl_order_id,
            "tp_order_id": tp_order_id,
            "tp1_order_id": tp1_order_id,
        }

    async def partial_close_tp1(self, pos: dict, *, tp1_price: float, close_qty: float, fee_bps: float) -> dict:
        qty_f = round(float(close_qty), 8)
        exit_fee = float(tp1_price) * qty_f * (float(fee_bps) / 10_000.0)
        return {"fill_price": float(tp1_price), "closed_qty": qty_f, "exit_fee": exit_fee}

    async def move_stop(self, pos: dict, new_stop: float) -> dict:
        self._assert_armed()
        sym = normalize_symbol(pos["symbol"])
        rules = SymbolRules.from_exchange_info(await self.binance.symbol_filters(sym))
        sign = 1 if pos["direction"] == "LONG" else -1
        q_stop = rules.quantize_price(new_stop, rounding=ROUND_DOWN if sign > 0 else ROUND_HALF_UP)
        old_sl_id = pos.get("sl_order_id")
        if old_sl_id:
            try:
                await self.binance.signed("DELETE", "/fapi/v1/order", symbol=sym, orderId=old_sl_id)
            except DataError as exc:
                if "-2011" not in str(exc):
                    raise ExecutionError(f"Không hủy được SL cũ {old_sl_id}: {exc}") from exc
        exit_side = "SELL" if pos["direction"] == "LONG" else "BUY"
        sl_resp = await self.binance.signed(
            "POST",
            "/fapi/v1/order",
            symbol=sym,
            side=exit_side,
            type="STOP_MARKET",
            stopPrice=_fmt_dec(q_stop),
            closePosition="true",
            workingType="MARK_PRICE",
            priceProtect="TRUE",
        )
        return {"stop": float(q_stop), "sl_order_id": str(sl_resp.get("orderId") or "") or None}

    async def close_position(
        self,
        pos: dict,
        *,
        mark_price: float,
        reason: str,
        fee_bps: float,
        slippage_bps: float | None = None,
    ) -> dict:
        _ = reason, slippage_bps
        self._assert_armed()
        sym = normalize_symbol(pos["symbol"])
        await self.binance.signed("DELETE", "/fapi/v1/allOpenOrders", symbol=sym)
        risk_rows = await self.binance.signed("GET", "/fapi/v2/positionRisk", symbol=sym)
        amt = 0.0
        for row in risk_rows if isinstance(risk_rows, list) else []:
            if row.get("symbol") == sym:
                amt = abs(float(row.get("positionAmt") or 0.0))
                break
        if amt <= 0:
            trades = await self.binance.signed("GET", "/fapi/v1/userTrades", symbol=sym, limit=5)
            last_trade = trades[-1] if isinstance(trades, list) and trades else None
            exit_price = float(last_trade["price"]) if last_trade else float(mark_price)
            exit_fee = abs(float(last_trade.get("commission") or 0.0)) if last_trade else (
                exit_price * float(pos["quantity"]) * (float(fee_bps) / 10_000.0)
            )
            return {"exit_price": exit_price, "exit_fee": exit_fee, "exchange_order_id": None}

        rules = SymbolRules.from_exchange_info(await self.binance.symbol_filters(sym))
        q_qty = rules.quantize_qty(amt)
        exit_side = "SELL" if pos["direction"] == "LONG" else "BUY"
        order = await self.binance.signed(
            "POST",
            "/fapi/v1/order",
            symbol=sym,
            side=exit_side,
            type="MARKET",
            quantity=_fmt_dec(q_qty),
            reduceOnly="true",
            newOrderRespType="RESULT",
        )
        exit_price = float(order.get("avgPrice") or mark_price)
        exec_qty = float(order.get("executedQty") or amt)
        exit_fee = exit_price * exec_qty * (float(fee_bps) / 10_000.0)
        return {
            "exit_price": exit_price,
            "exit_fee": exit_fee,
            "exchange_order_id": str(order.get("orderId") or "") or None,
        }

    async def reconcile(self, open_positions: list[dict]) -> dict:
        self._assert_armed()
        risk_rows = await self.binance.signed("GET", "/fapi/v2/positionRisk")
        balances = await self.binance.signed("GET", "/fapi/v2/balance")
        by_symbol = {
            row["symbol"]: row
            for row in (risk_rows if isinstance(risk_rows, list) else [])
            if isinstance(row, dict) and row.get("symbol")
        }
        usdt_bal = next(
            (b for b in (balances if isinstance(balances, list) else []) if b.get("asset") == "USDT"),
            None,
        )
        balance_summary = {
            "wallet": float(usdt_bal.get("balance") or 0.0),
            "available": float(usdt_bal.get("availableBalance") or 0.0),
        } if usdt_bal else None

        exchange_closed = []
        for pos in open_positions:
            sym = pos["symbol"]
            row = by_symbol.get(sym) or {}
            amt = abs(float(row.get("positionAmt") or 0.0))
            if amt == 0.0:
                trades = await self.binance.signed("GET", "/fapi/v1/userTrades", symbol=sym, limit=5)
                last_trade = trades[-1] if isinstance(trades, list) and trades else None
                exit_price = float(last_trade["price"]) if last_trade else float(pos["entry"])
                exchange_closed.append({"pos_id": pos["id"], "symbol": sym, "exit_price": exit_price})

        active_exchange = [
            {
                "symbol": row["symbol"],
                "positionAmt": float(row["positionAmt"]),
                "entryPrice": float(row.get("entryPrice") or 0.0),
                "unrealizedProfit": float(row.get("unRealizedProfit") or 0.0),
            }
            for row in by_symbol.values()
            if abs(float(row.get("positionAmt") or 0.0)) > 0
        ]
        return {
            "mode": self.mode,
            "synced": True,
            "exchange_closed": exchange_closed,
            "balance": balance_summary,
            "exchange_positions": active_exchange,
        }
