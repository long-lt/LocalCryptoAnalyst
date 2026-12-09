"""Broker execution abstraction: realistic PaperBroker and signed BinanceFuturesBroker."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_DOWN, ROUND_HALF_UP
import hashlib
import inspect
from math import isfinite
import re
import time
from typing import Literal

from .binance import DataError, normalize_symbol


class ExecutionError(DataError):
    pass


class ExecutionUnknown(ExecutionError):
    """An entry may exist on the exchange; the caller must reconcile before doing anything else."""


INTENT_MISSING_GRACE_MS = 60_000


def entry_client_id(identity: str) -> str:
    return f"lca_{identity[:20]}"


def exit_client_order_id(identity: str) -> str:
    """Stable, Binance-safe ID used to recover a MARKET close after a lost response."""
    digest = hashlib.sha256(f"exit:{identity}".encode("utf-8")).hexdigest()[:24]
    return f"lca_x_{digest}"


def _definitely_rejected(exc: Exception) -> bool:
    """True only when Binance answered with an explicit 4xx rejection of this request."""
    match = re.search(r"HTTP 4\d\d \((-\d+):", str(exc))
    # -1006/-1007: execution status unknown. -4116: this client ID was already used.
    return bool(match) and match.group(1) not in ("-1006", "-1007", "-4116")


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


def _algo_client_id(kind: str, identity: str) -> str:
    """Return a deterministic Binance clientAlgoId within Binance's 36-char limit."""
    digest = hashlib.sha256(f"{kind}:{identity}".encode("utf-8")).hexdigest()[:24]
    return f"lca_{kind}_{digest}"[:36]


def _is_order_not_found(error: Exception) -> bool:
    message = str(error)
    return "-2011" in message or "-2013" in message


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
        before_entry=None,
    ) -> dict:
        _ = client_id, before_entry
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

    async def reconcile(self, open_positions: list[dict], *, fee_bps: float = 5.0) -> dict:
        _ = open_positions, fee_bps
        return {"mode": "paper", "synced": True, "exchange_closed": [], "balance": None}


class BinanceFuturesBroker:
    """Real Binance USD-M Futures execution adapter (Testnet or Mainnet Live)."""

    def __init__(self, binance, *, mode: Literal["testnet", "live"], live_trading_armed: bool = False,
                 entries_enabled: bool = True):
        if mode not in ("testnet", "live"):
            raise ValueError("BinanceFuturesBroker chỉ hỗ trợ mode 'testnet' hoặc 'live'")
        self.binance = binance
        self.mode = mode
        self.live_trading_armed = bool(live_trading_armed)
        self.entries_enabled = bool(entries_enabled)
        self.close_store = None
        self._pending_closes: set[str] = set()

    def _assert_armed(self) -> None:
        if self.mode == "live" and not self.live_trading_armed:
            raise ExecutionError("Live trading chưa được mở khóa (cần LIVE_TRADING_ARMED=true trong .env)")
        if not self.binance.has_credentials():
            raise ExecutionError(f"Chưa cấu hình API Key/Secret cho chế độ {self.mode}")

    async def _assert_one_way_mode(self) -> None:
        """This adapter uses closePosition/reduceOnly without positionSide; reject Hedge Mode."""
        try:
            mode = await self.binance.signed("GET", "/fapi/v1/positionSide/dual")
        except DataError as exc:
            raise ExecutionError(f"Không xác minh được Binance Position Mode: {exc}") from exc
        dual = mode.get("dualSidePosition") if isinstance(mode, dict) else None
        if dual is True or str(dual).strip().lower() == "true":
            raise ExecutionError(
                "LocalCryptoAnalyst hiện chỉ hỗ trợ Binance One-way Mode; "
                "đã chặn thao tác để tránh đóng/mở sai leg trong Hedge Mode"
            )

    async def _set_margin_and_leverage(self, symbol: str, leverage: int) -> None:
        try:
            await self.binance.signed("POST", "/fapi/v1/marginType", symbol=symbol, marginType="ISOLATED")
        except DataError as exc:
            # -4046 = No need to change margin type (already ISOLATED)
            if "-4046" not in str(exc):
                raise ExecutionError(f"Không đặt được Isolated margin cho {symbol}: {exc}") from exc
        await self.binance.signed("POST", "/fapi/v1/leverage", symbol=symbol, leverage=max(1, int(round(leverage))))

    async def _place_algo_order(
        self,
        symbol: str,
        side: str,
        order_type: str,
        trigger_price: Decimal,
        *,
        client_algo_id: str,
        quantity: Decimal | None = None,
        close_position: bool = False,
        reduce_only: bool = False,
    ) -> dict:
        """Place and REST-verify a USD-M conditional order through Algo Service."""
        params = {
            "algoType": "CONDITIONAL",
            "symbol": symbol,
            "side": side,
            "type": order_type,
            "triggerPrice": _fmt_dec(trigger_price),
            "workingType": "MARK_PRICE",
            "priceProtect": "TRUE",
            "clientAlgoId": client_algo_id,
        }
        if quantity is not None:
            params["quantity"] = _fmt_dec(quantity)
        if close_position:
            params["closePosition"] = "true"
        elif reduce_only:
            params["reduceOnly"] = "true"

        try:
            created = await self.binance.signed("POST", "/fapi/v1/algoOrder", **params)
        except DataError as submit_error:
            # A timeout/transport error can happen after Binance accepted the request.
            # Recover by the deterministic clientAlgoId before ever submitting a duplicate.
            try:
                created = await self.binance.signed(
                    "GET", "/fapi/v1/algoOrder", clientAlgoId=client_algo_id
                )
            except DataError:
                raise ExecutionError(
                    f"Không tạo hoặc truy vấn được Algo {order_type} cho {symbol}: {submit_error}"
                ) from submit_error
            if not isinstance(created, dict) or not created.get("algoId"):
                raise ExecutionError(
                    f"Binance không xác nhận Algo {client_algo_id} sau lỗi gửi lệnh: {submit_error}"
                ) from submit_error

        if not isinstance(created, dict) or not created.get("algoId"):
            raise ExecutionError(f"Binance không trả algoId hợp lệ cho {symbol} {order_type}")
        algo_id = str(created["algoId"])
        try:
            verified = await self.binance.signed("GET", "/fapi/v1/algoOrder", algoId=int(algo_id))
        except DataError as first_error:
            try:
                verified = await self.binance.signed(
                    "GET", "/fapi/v1/algoOrder", clientAlgoId=client_algo_id
                )
            except DataError as exc:
                raise ExecutionError(
                    f"Algo {algo_id} đã được gửi nhưng chưa xác minh được trạng thái trên sàn: {exc}"
                ) from first_error
        if not isinstance(verified, dict) or str(verified.get("algoId")) != algo_id:
            raise ExecutionError(f"Không xác minh được Algo {algo_id} trên sàn")
        if verified.get("algoStatus") != "NEW":
            raise ExecutionError(
                f"Algo {algo_id} không ở trạng thái NEW (hiện tại: {verified.get('algoStatus', 'UNKNOWN')})"
            )
        return verified

    async def _cancel_algo_or_legacy_order(self, symbol: str, order_id: str) -> bool:
        """Cancel IDs with an explicit namespace; legacy numeric IDs are plain orderIds."""
        if not order_id:
            return True
        stored_id = str(order_id)
        if stored_id.startswith("algo:"):
            algo_id = stored_id.split(":", 1)[1]
            try:
                await self.binance.signed(
                    "DELETE", "/fapi/v1/algoOrder", algoId=int(algo_id)
                )
                return True
            except DataError as exc:
                if _is_order_not_found(exc):
                    return False
                raise ExecutionError(f"Không hủy được Algo order {algo_id}: {exc}") from exc

        try:
            await self.binance.signed(
                "DELETE", "/fapi/v1/order", symbol=symbol, orderId=stored_id
            )
            return True
        except DataError as exc:
            if _is_order_not_found(exc):
                return False
            raise ExecutionError(f"Không hủy được legacy order {stored_id}: {exc}") from exc

    async def _cancel_algo_client_id(self, client_algo_id: str) -> bool:
        """Best-effort cancellation when a create request was accepted but its response was lost."""
        if not client_algo_id:
            return True
        try:
            await self.binance.signed(
                "DELETE", "/fapi/v1/algoOrder", clientAlgoId=client_algo_id
            )
            return True
        except DataError as exc:
            if _is_order_not_found(exc):
                return False
            raise ExecutionError(
                f"Không hủy được Algo theo clientAlgoId {client_algo_id}: {exc}"
            ) from exc

    async def confirm_tp1_fill(self, pos: dict, *, fee_bps: float) -> dict | None:
        """Return TP1 settlement only after Binance confirms actual execution and commissions."""
        self._assert_armed()
        stored_tp1_id = str(pos.get("tp1_order_id") or "")
        if not stored_tp1_id:
            return None
        symbol = normalize_symbol(pos["symbol"])
        if stored_tp1_id.startswith("algo:"):
            algo_id = stored_tp1_id.split(":", 1)[1]
            try:
                algo = await self.binance.signed(
                    "GET", "/fapi/v1/algoOrder", algoId=int(algo_id)
                )
            except DataError as exc:
                if _is_order_not_found(exc):
                    return None
                raise ExecutionError(f"Không kiểm tra được TP1 Algo {algo_id}: {exc}") from exc
            actual_order_id = str((algo or {}).get("actualOrderId") or "")
            if not actual_order_id:
                return None
        else:
            # Backward compatibility: older bot versions stored a plain conditional orderId.
            actual_order_id = stored_tp1_id
            algo_id = stored_tp1_id
            algo = {}
        try:
            order = await self.binance.signed(
                "GET", "/fapi/v1/order", symbol=symbol, orderId=int(actual_order_id)
            )
        except DataError as exc:
            raise ExecutionError(
                f"TP1 Algo {algo_id} đã kích hoạt nhưng không truy vấn được lệnh khớp {actual_order_id}: {exc}"
            ) from exc

        status = (order or {}).get("status")
        executed_qty = _d((order or {}).get("executedQty"))
        if executed_qty <= 0:
            return None

        # A partially filled market execution is frozen before its actual fills are booked locally.
        if status == "PARTIALLY_FILLED":
            try:
                await self.binance.signed(
                    "DELETE", "/fapi/v1/order", symbol=symbol, orderId=int(actual_order_id)
                )
                order = await self.binance.signed(
                    "GET", "/fapi/v1/order", symbol=symbol, orderId=int(actual_order_id)
                )
                status = (order or {}).get("status")
                executed_qty = _d((order or {}).get("executedQty"))
            except DataError as exc:
                raise ExecutionError(f"Không thể cố định phần khớp TP1 {actual_order_id}: {exc}") from exc

        if executed_qty <= 0 or status not in ("FILLED", "CANCELED", "EXPIRED"):
            return None
        avg_price = _d((order or {}).get("avgPrice"))
        if avg_price <= 0:
            cumulative_quote = _d((order or {}).get("cumQuote"))
            avg_price = cumulative_quote / executed_qty if cumulative_quote > 0 else _d(algo.get("actualPrice"))
        if avg_price <= 0:
            raise ExecutionError(f"Lệnh TP1 {actual_order_id} không có giá khớp hợp lệ")

        try:
            trades = await self.binance.signed(
                "GET", "/fapi/v1/userTrades", symbol=symbol,
                orderId=int(actual_order_id), limit=1000,
            )
        except DataError as exc:
            raise ExecutionError(f"Không lấy được phí thực tế của TP1 {actual_order_id}: {exc}") from exc
        if not isinstance(trades, list) or not trades:
            # Do not book the partial exit until exchange fills (including commission) are observable.
            return None
        matched = [
            trade for trade in trades
            if str(trade.get("orderId")) == str(actual_order_id)
        ]
        if not matched:
            return None
        actual_qty_dec = sum((_d(trade.get("qty")) for trade in matched), Decimal("0"))
        if actual_qty_dec <= 0:
            return None
        rules = SymbolRules.from_exchange_info(await self.binance.symbol_filters(symbol))
        qty_tol = min(rules.step_size * Decimal("0.01"), executed_qty * Decimal("0.00000001"))
        if abs(actual_qty_dec - executed_qty) > qty_tol:
            return None
        actual_qty = float(actual_qty_dec)
        if actual_qty > float(pos["quantity"]) + float(qty_tol):
            raise ExecutionError(
                f"Khối lượng TP1 khớp ({actual_qty:g}) lớn hơn vị thế nội bộ ({float(pos['quantity']):g})"
            )
        all_usdt_fee = all(
            str(trade.get("commissionAsset") or "USDT").upper() == "USDT"
            for trade in matched
        )
        if all_usdt_fee:
            actual_fee = sum(abs(float(trade.get("commission") or 0.0)) for trade in matched)
        else:
            actual_fee = float(avg_price) * actual_qty * (float(fee_bps) / 10_000.0)
        return {
            "fill_price": float(avg_price),
            "closed_qty": min(actual_qty, float(pos["quantity"])),
            "exit_fee": actual_fee,
            "exchange_order_id": actual_order_id,
        }

    async def _lookup_order(self, symbol: str, client_order_id: str) -> dict:
        return await self.binance.signed(
            "GET", "/fapi/v1/order", symbol=symbol, origClientOrderId=client_order_id
        )

    async def _submit_entry(
        self, symbol: str, side: str, quantity: Decimal, client_order_id: str, *, before_entry=None
    ) -> dict:
        """Send the MARKET entry exactly once; resolve unclear outcomes by client order ID."""
        try:
            signed_kwargs: dict[str, object] = {
                "symbol": symbol,
                "side": side,
                "type": "MARKET",
                "quantity": _fmt_dec(quantity),
                "newClientOrderId": client_order_id,
                "newOrderRespType": "RESULT",
            }
            if before_entry is not None:
                try:
                    sig = inspect.signature(self.binance.signed)
                    if "before_send" in sig.parameters:
                        signed_kwargs["before_send"] = before_entry
                    else:
                        before_entry()
                except (TypeError, ValueError):
                    before_entry()
            order = await self.binance.signed("POST", "/fapi/v1/order", **signed_kwargs)
            if (_d(order.get("executedQty")) > 0
                    and order.get("status") not in ("NEW", "PARTIALLY_FILLED")):
                return order
            submit_error: Exception = ExecutionError("phản hồi chưa xác nhận khớp lệnh")
        except DataError as exc:
            if _definitely_rejected(exc):
                raise ExecutionError(f"Binance từ chối lệnh MARKET {symbol}: {exc}") from exc
            submit_error = exc
        try:
            order = await self._lookup_order(symbol, client_order_id)
        except DataError as exc:
            raise ExecutionUnknown(
                f"Chưa rõ lệnh MARKET {symbol} ({client_order_id}) đã tới sàn hay chưa: {submit_error}"
            ) from exc
        if order.get("status") in ("FILLED", "CANCELED", "EXPIRED", "REJECTED"):
            if _d(order.get("executedQty")) > 0:
                return order
            raise ExecutionError(f"Lệnh MARKET {symbol} không khớp được khối lượng")
        raise ExecutionUnknown(f"Lệnh MARKET {symbol} ({client_order_id}) chưa kết thúc trên sàn")

    async def recover_entry(self, intent: dict, *, now_ms: int) -> str:
        """Resolve an entry that has no local position. Never re-sends an entry.

        Returns "empty" (nothing filled), "flat" (filled, already gone), "flattened"
        (filled and closed here), "pending" (ask again later) or "manual".
        """
        self._assert_armed()
        symbol = normalize_symbol(intent["symbol"])
        try:
            order = await self._lookup_order(symbol, intent["client_order_id"])
        except DataError as exc:
            if not _is_order_not_found(exc) or now_ms - intent["created_at"] < INTENT_MISSING_GRACE_MS:
                return "pending"
            order = None
        if order is not None and order.get("status") not in ("FILLED", "CANCELED", "EXPIRED", "REJECTED"):
            return "pending"
        filled = _d((order or {}).get("executedQty"))
        rows = await self.binance.signed("GET", "/fapi/v2/positionRisk", symbol=symbol)
        amount = next((_d(r.get("positionAmt")) for r in rows if r.get("symbol") == symbol), Decimal("0"))
        if filled <= 0:
            if order is None and amount != 0:
                return "manual"
            return "empty"
        sign = 1 if intent["direction"] == "LONG" else -1
        outcome = "flat"
        if amount != 0:
            if amount != sign * filled:
                return "manual"
            await self._assert_one_way_mode()
            closed = await self.binance.signed(
                "POST", "/fapi/v1/order", symbol=symbol, side="SELL" if sign > 0 else "BUY",
                type="MARKET", quantity=_fmt_dec(filled), reduceOnly="true", newOrderRespType="RESULT",
            )
            if _d(closed.get("executedQty")) < filled:
                return "pending"
            outcome = "flattened"
        for prefix in ("sl", "tp", "tp1"):
            await self._cancel_algo_client_id(_algo_client_id(prefix, intent["analysis_id"]))
        return outcome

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
        before_entry=None,
    ) -> dict:
        _ = slippage_bps
        if not self.entries_enabled:
            raise ExecutionError(f"Lệnh vào mới ở chế độ {self.mode} đang bị chặn")
        self._assert_armed()
        await self._assert_one_way_mode()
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
        cid = entry_client_id(client_id or str(time.time_ns()))
        order = await self._submit_entry(sym, entry_side, q_qty, cid, before_entry=before_entry)
        exec_qty = float(order.get("executedQty") or 0.0)
        avg_price = float(order.get("avgPrice") or mark_price)
        if exec_qty <= 0 or avg_price <= 0:
            raise ExecutionUnknown(f"Lệnh MARKET {sym} thiếu giá hoặc khối lượng khớp")

        sl_order_id = None
        tp_order_id = None
        tp1_order_id = None
        warnings: list[str] = []
        entry_identity = client_id or f"{sym}:{time.time_ns()}"
        sl_client_id = _algo_client_id("sl", entry_identity)
        try:
            sl_resp = await self._place_algo_order(
                sym, exit_side, "STOP_MARKET", q_stop,
                client_algo_id=sl_client_id,
                close_position=True,
            )
            sl_order_id = f"algo:{sl_resp['algoId']}"
        except Exception as exc:
            # A response timeout may hide an accepted Algo. Cancel it by client ID before rollback.
            cleanup_error = None
            try:
                await self._cancel_algo_client_id(sl_client_id)
            except ExecutionError as cancel_exc:
                cleanup_error = cancel_exc
            # Fail-safe: never leave a naked live position without a protective stop-loss.
            expected_close_qty = rules.quantize_qty(exec_qty)
            try:
                close_resp = await self.binance.signed(
                    "POST",
                    "/fapi/v1/order",
                    symbol=sym,
                    side=exit_side,
                    type="MARKET",
                    quantity=_fmt_dec(expected_close_qty),
                    reduceOnly="true",
                    newOrderRespType="RESULT",
                )
            except Exception as close_exc:
                raise ExecutionUnknown(
                    f"NGUY HIỂM: Lỗi đặt Algo SL {sym} ({exc}) VÀ đóng khẩn thất bại ({close_exc})"
                ) from close_exc
            closed_qty = _d((close_resp or {}).get("executedQty")) if isinstance(close_resp, dict) else Decimal("0")
            close_status = str((close_resp or {}).get("status") or "").upper() if isinstance(close_resp, dict) else ""
            bad_status = bool(close_status) and close_status != "FILLED"
            if closed_qty < expected_close_qty or bad_status:
                raise ExecutionUnknown(
                    f"NGUY HIỂM: Lỗi đặt Algo SL {sym} ({exc}); lệnh đóng khẩn chưa khớp đủ "
                    f"(status={close_status or 'UNKNOWN'}, filled={_fmt_dec(closed_qty)}/{_fmt_dec(expected_close_qty)})"
                ) from exc
            if cleanup_error is not None:
                raise ExecutionError(
                    f"Đã đóng khẩn {sym} sau lỗi SL nhưng không xác minh/hủy được Algo theo client ID: {cleanup_error}"
                ) from cleanup_error
            raise ExecutionError(
                f"Không đặt/xác minh được Algo SL trên sàn ({exc}); đã đóng khẩn vị thế {sym}"
            ) from exc

        tp_client_id = _algo_client_id("tp", entry_identity)
        try:
            tp_resp = await self._place_algo_order(
                sym, exit_side, "TAKE_PROFIT_MARKET", q_target,
                client_algo_id=tp_client_id,
                close_position=True,
            )
            tp_order_id = f"algo:{tp_resp['algoId']}"
        except Exception as exc:
            try:
                await self._cancel_algo_client_id(tp_client_id)
            except ExecutionError as cancel_exc:
                warnings.append(f"Không xác minh/hủy được TP2 Algo theo client ID: {cancel_exc}")
            # The hard stop remains active. Local position monitoring can still execute the target.
            warnings.append(f"Không đặt được TP2 Algo trên sàn; chỉ còn SL native và giám sát local: {exc}")

        if q_tp1 is not None:
            tp1_qty = rules.quantize_qty(Decimal(str(exec_qty)) * Decimal("0.5"))
            if tp1_qty >= rules.min_qty and (tp1_qty * q_tp1) >= rules.min_notional:
                tp1_client_id = _algo_client_id("tp1", entry_identity)
                try:
                    tp1_resp = await self._place_algo_order(
                        sym, exit_side, "TAKE_PROFIT_MARKET", q_tp1,
                        client_algo_id=tp1_client_id,
                        quantity=tp1_qty,
                        reduce_only=True,
                    )
                    tp1_order_id = f"algo:{tp1_resp['algoId']}"
                except Exception as exc:
                    try:
                        await self._cancel_algo_client_id(tp1_client_id)
                    except ExecutionError as cancel_exc:
                        warnings.append(f"Không xác minh/hủy được TP1 Algo theo client ID: {cancel_exc}")
                    # Do not expose tp1 to Trader: never assume a partial fill without a verified order.
                    q_tp1 = None
                    warnings.append(f"Không đặt được TP1 Algo; tắt TP1 cho vị thế này: {exc}")
            else:
                q_tp1 = None
                warnings.append("Khối lượng TP1 sau làm tròn nhỏ hơn minQty/minNotional; tắt TP1 cho vị thế này")

        eff_fee = 5.0 if fee_bps is None else float(fee_bps)
        entry_fee = avg_price * exec_qty * eff_fee / 10_000
        for delay in (0, 0.25, 0.5):
            if delay:
                await asyncio.sleep(delay)
            try:
                fills = await self._order_fills(sym, entry_side, order, exec_qty, eff_fee)
            except DataError:
                fills = None
            if fills is not None:
                avg_price, entry_fee, estimated, _ = fills
                if estimated:
                    warnings.append("Phí vào ước lượng do commission không phải USDT")
                break
        else:
            warnings.append("Chưa có đủ userTrades để xác minh phí vào; dùng phí ước lượng")
        notional = avg_price * exec_qty
        return {
            "execution_mode": self.mode,
            "fill_price": avg_price,
            "quantity": exec_qty,
            "margin": round(notional / lev_int, 2),
            "entry_fee": entry_fee,
            "stop": float(q_stop),
            "target": float(q_target),
            "tp1": float(q_tp1) if q_tp1 is not None else None,
            "slippage_bps": 0.0,
            "exchange_order_id": str(order.get("orderId") or "") or None,
            "sl_order_id": sl_order_id,
            "tp_order_id": tp_order_id,
            "tp1_order_id": tp1_order_id,
            "warnings": warnings,
        }

    async def partial_close_tp1(self, pos: dict, *, tp1_price: float, close_qty: float, fee_bps: float) -> dict:
        raise ExecutionError("TP1 live phải được đối soát từ Algo Order và userTrades; không được giả lập fill")

    async def move_stop(self, pos: dict, new_stop: float) -> dict:
        self._assert_armed()
        await self._assert_one_way_mode()
        sym = normalize_symbol(pos["symbol"])
        rules = SymbolRules.from_exchange_info(await self.binance.symbol_filters(sym))
        sign = 1 if pos["direction"] == "LONG" else -1
        q_stop = rules.quantize_price(new_stop, rounding=ROUND_DOWN if sign > 0 else ROUND_HALF_UP)
        exit_side = "SELL" if pos["direction"] == "LONG" else "BUY"

        # Place and verify the replacement first. The current protective stop is not removed
        # unless Binance has confirmed the new Algo order as NEW.
        identity = f"{pos.get('id', sym)}:{_fmt_dec(q_stop)}"
        sl_resp = await self._place_algo_order(
            sym, exit_side, "STOP_MARKET", q_stop,
            client_algo_id=_algo_client_id("slm", identity),
            close_position=True,
        )
        new_sl_id = f"algo:{sl_resp['algoId']}"
        warnings: list[str] = []
        old_sl_id = pos.get("sl_order_id")
        if old_sl_id and str(old_sl_id) != new_sl_id:
            try:
                cancelled = await self._cancel_algo_or_legacy_order(sym, str(old_sl_id))
                if not cancelled:
                    warnings.append(
                        f"SL mới {new_sl_id} đã xác minh; SL cũ {old_sl_id} không còn truy vấn được để xác nhận hủy"
                    )
            except ExecutionError as exc:
                # Keep the new confirmed stop and surface the duplicate-order warning.
                warnings.append(f"SL mới {new_sl_id} đã hoạt động nhưng chưa hủy được SL cũ {old_sl_id}: {exc}")
        return {"stop": float(q_stop), "sl_order_id": new_sl_id, "warnings": warnings}

    async def _summarize_close_order(
        self, pos: dict, order: dict, expected_qty: float, fee_bps: float
    ) -> dict | None:
        """Confirm a close from the exact order's fills, not the account's latest arbitrary trade."""
        symbol = normalize_symbol(pos["symbol"])
        closing_side = "SELL" if pos["direction"] == "LONG" else "BUY"
        order_id = order.get("orderId")
        if order_id is None:
            return None
        if order.get("symbol") not in (None, symbol):
            return None
        if order.get("side") not in (None, closing_side):
            return None
        if str(order.get("status") or "").upper() != "FILLED":
            return None

        fills = await self._order_fills(symbol, closing_side, order, expected_qty, fee_bps)
        if fills is None:
            return None
        price, fee, estimated, gross = fills
        result = {"exit_price": price, "exit_fee": fee, "fee_estimated": estimated,
                  "exchange_order_id": str(order_id)}
        if gross is not None:
            result["gross_pnl"] = gross
        return result

    async def _order_fills(self, symbol, side, order, expected_qty, fee_bps):
        order_id = order.get("orderId")
        if order_id is None:
            return None
        # Local quantities may contain floating-point subtraction residue after TP1.
        # Keep tolerance below one lot, even for minimum-size positions.
        rules = SymbolRules.from_exchange_info(await self.binance.symbol_filters(symbol))
        tolerance = min(float(rules.step_size) * 0.01, float(expected_qty) * 1e-8)
        executed = float(order.get("executedQty") or 0.0)
        if not isfinite(executed) or executed <= 0 or abs(executed - expected_qty) > tolerance:
            return None

        trade_params: dict[str, object] = {
            "symbol": symbol,
            "orderId": int(order_id),
            "limit": 1000,
        }
        raw_ts = order.get("updateTime") or order.get("time")
        has_time_window = False
        if isinstance(raw_ts, int) and not isinstance(raw_ts, bool) and raw_ts > 0:
            # Keep startTime/endTime within Binance's 7-day window without fromId,
            # and never push endTime past current exchange time (avoids HTTP 400 -4165).
            half_window_ms = 3 * 86_400_000
            end_ms = raw_ts + half_window_ms
            if hasattr(self.binance, "clock"):
                try:
                    now_ms = int(await self.binance.clock())
                    if now_ms >= raw_ts:
                        end_ms = min(end_ms, now_ms)
                except Exception:
                    pass
            start_ms = max(0, min(raw_ts - half_window_ms, end_ms - 60_000))
            if end_ms > start_ms:
                trade_params["startTime"] = start_ms
                trade_params["endTime"] = end_ms
                has_time_window = True
        try:
            trades = await self.binance.signed("GET", "/fapi/v1/userTrades", **trade_params)
        except DataError as exc:
            if has_time_window and "-4165" in str(exc):
                trades = await self.binance.signed(
                    "GET", "/fapi/v1/userTrades",
                    symbol=symbol, orderId=int(order_id), limit=1000,
                )
            else:
                raise
        rows = [
            row for row in (trades if isinstance(trades, list) else [])
            if isinstance(row, dict)
            and str(row.get("orderId")) == str(order_id)
            and row.get("side") in (None, side)
            and _d(row.get("qty")) > 0
            and _d(row.get("price")) > 0
        ]
        if not rows or any(row.get("commission") is None for row in rows):
            return None
        total_qty = sum((_d(row.get("qty")) for row in rows), Decimal("0"))
        if abs(float(total_qty) - float(expected_qty)) > tolerance:
            return None
        quote = sum(
            (_d(row.get("qty")) * _d(row.get("price")) for row in rows),
            Decimal("0"),
        )
        exit_price = float(quote / total_qty)
        all_usdt_fee = all(
            str(row.get("commissionAsset") or "USDT").upper() == "USDT"
            for row in rows
        )
        if all_usdt_fee:
            exit_fee = float(sum(
                (_d(row.get("commission")) for row in rows), Decimal("0")
            ))
            fee_estimated = False
        else:
            # BNB-discounted commissions need an asset conversion; use configured bps
            # explicitly as an estimate instead of misreading BNB as USDT.
            exit_fee = exit_price * float(expected_qty) * (float(fee_bps) / 10_000.0)
            fee_estimated = True
        gross = None
        if all(row.get("realizedPnl") is not None for row in rows):
            gross = float(sum(_d(row["realizedPnl"]) for row in rows))
        return exit_price, exit_fee, fee_estimated, gross

    async def _confirmed_close_execution(self, pos: dict, expected_qty: float, fee_bps: float) -> dict | None:
        """Prove the close using our deterministic MARKET ID or this position's own SL/TP."""
        symbol = normalize_symbol(pos["symbol"])
        seen: set[str] = set()
        lookup_error: ExecutionError | None = None

        async def _try_confirm(order: dict | None) -> dict | None:
            if not isinstance(order, dict):
                return None
            oid = str(order.get("orderId") or "")
            if not oid or oid in seen:
                return None
            seen.add(oid)
            return await self._summarize_close_order(pos, order, expected_qty, fee_bps)

        # Our own MARKET close remains recoverable if the response or SQLite write was lost.
        # Confirm immediately so transient errors on SL/TP lookups cannot block a proven MARKET close.
        close_cid = exit_client_order_id(str(pos["id"]))
        try:
            order = await self.binance.signed(
                "GET", "/fapi/v1/order", symbol=symbol, origClientOrderId=close_cid
            )
            summary = await _try_confirm(order)
            if summary is not None:
                return summary
        except DataError as exc:
            if not _is_order_not_found(exc):
                lookup_error = ExecutionError(f"Không truy vấn được lệnh đóng {symbol} theo client ID: {exc}")

        # A server-side SL/TP can close the position while the bot is offline.
        for key in ("sl_order_id", "tp_order_id"):
            stored_id = str(pos.get(key) or "")
            if not stored_id:
                continue
            actual_order_id = stored_id
            if stored_id.startswith("algo:"):
                algo_id = stored_id.split(":", 1)[1]
                try:
                    algo = await self.binance.signed(
                        "GET", "/fapi/v1/algoOrder", algoId=int(algo_id)
                    )
                except DataError as exc:
                    if _is_order_not_found(exc):
                        continue
                    lookup_error = ExecutionError(f"Không đọc được Algo {algo_id} khi xác minh đóng lệnh: {exc}")
                    continue
                actual_order_id = str((algo or {}).get("actualOrderId") or "")
                if not actual_order_id:
                    continue
            try:
                order = await self.binance.signed(
                    "GET", "/fapi/v1/order", symbol=symbol, orderId=int(actual_order_id)
                )
                summary = await _try_confirm(order)
                if summary is not None:
                    return summary
            except DataError as exc:
                if not _is_order_not_found(exc):
                    lookup_error = ExecutionError(f"Không truy vấn được order {actual_order_id}: {exc}")

        if lookup_error is not None:
            raise lookup_error
        return None

    async def _verify_position_stop(
        self,
        pos: dict,
        algo_by_id: dict[str, dict],
        plain_by_key: dict[tuple[str, str], dict],
    ) -> tuple[str, str | None]:
        """Return (state, detail) for the position's native protective stop."""
        symbol = normalize_symbol(pos["symbol"])
        stored_id = str(pos.get("sl_order_id") or "")
        if not stored_id:
            return "missing", f"{symbol}: thiếu sl_order_id trong SQLite"
        expected_side = "SELL" if pos["direction"] == "LONG" else "BUY"
        expected_qty = _d(pos.get("quantity"))

        if stored_id.startswith("algo:"):
            algo_id = stored_id.split(":", 1)[1]
            row = algo_by_id.get(algo_id)
            if row is None:
                try:
                    row = await self.binance.signed(
                        "GET", "/fapi/v1/algoOrder", algoId=int(algo_id)
                    )
                except DataError as exc:
                    if _is_order_not_found(exc):
                        return "missing", f"{symbol}: không tìm thấy SL Algo {algo_id} trên sàn"
                    return "unknown", f"{symbol}: không xác minh được SL Algo {algo_id}: {exc}"
            status = str(row.get("algoStatus") or "UNKNOWN").upper()
            if row.get("symbol") not in (None, symbol) or row.get("side") not in (None, expected_side):
                return "invalid", f"{symbol}: SL Algo {algo_id} sai symbol/side"
            order_type = str(row.get("orderType") or row.get("type") or "").upper()
            if order_type and order_type != "STOP_MARKET":
                return "invalid", f"{symbol}: Algo {algo_id} không phải STOP_MARKET ({order_type})"
            if status != "NEW":
                return "inactive", f"{symbol}: SL Algo {algo_id} ở trạng thái {status}"
            rules = SymbolRules.from_exchange_info(await self.binance.symbol_filters(symbol))
            close_position = row.get("closePosition") is True or str(row.get("closePosition")).lower() == "true"
            reduce_only = row.get("reduceOnly") is True or str(row.get("reduceOnly")).lower() == "true"
            if not (close_position or reduce_only):
                return "invalid", f"{symbol}: SL Algo {algo_id} không có closePosition/reduceOnly"
            if not close_position:
                stop_qty = _d(row.get("quantity") if row.get("quantity") is not None else row.get("origQty"))
                qty_tol = min(rules.step_size * Decimal("0.01"), expected_qty * Decimal("0.00000001"))
                if stop_qty <= 0 or stop_qty + qty_tol < expected_qty:
                    return (
                        "invalid",
                        f"{symbol}: SL Algo {algo_id} không đủ khối lượng bảo vệ ({stop_qty} < {expected_qty})",
                    )
            trigger = _d(row.get("triggerPrice"))
            expected_stop = _d(pos.get("stop"))
            if trigger <= 0 or expected_stop <= 0:
                return "invalid", f"{symbol}: thiếu triggerPrice hoặc SL local để xác minh Algo {algo_id}"
            if abs(trigger - expected_stop) > rules.tick_size:
                return "invalid", f"{symbol}: trigger SL Algo {algo_id} ({trigger}) lệch SL local ({expected_stop})"
            return "active", None

        row = plain_by_key.get((symbol, stored_id))
        if row is None:
            try:
                row = await self.binance.signed(
                    "GET", "/fapi/v1/order", symbol=symbol, orderId=int(stored_id)
                )
            except DataError as exc:
                if _is_order_not_found(exc):
                    return "missing", f"{symbol}: không tìm thấy SL legacy {stored_id} trên sàn"
                return "unknown", f"{symbol}: không xác minh được SL legacy {stored_id}: {exc}"
        status = str(row.get("status") or "UNKNOWN").upper()
        if status != "NEW":
            return "inactive", f"{symbol}: SL legacy {stored_id} ở trạng thái {status}"
        if row.get("symbol") not in (None, symbol) or row.get("side") not in (None, expected_side):
            return "invalid", f"{symbol}: SL legacy {stored_id} sai symbol/side"
        order_type = str(row.get("type") or "").upper()
        if order_type and order_type != "STOP_MARKET":
            return "invalid", f"{symbol}: legacy order {stored_id} không phải STOP_MARKET ({order_type})"
        rules = SymbolRules.from_exchange_info(await self.binance.symbol_filters(symbol))
        close_position = row.get("closePosition") is True or str(row.get("closePosition")).lower() == "true"
        reduce_only = row.get("reduceOnly") is True or str(row.get("reduceOnly")).lower() == "true"
        if not (close_position or reduce_only):
            return "invalid", f"{symbol}: SL legacy {stored_id} không có closePosition/reduceOnly"
        if not close_position:
            stop_qty = _d(row.get("origQty") if row.get("origQty") is not None else row.get("quantity"))
            qty_tol = min(rules.step_size * Decimal("0.01"), expected_qty * Decimal("0.00000001"))
            if stop_qty <= 0 or stop_qty + qty_tol < expected_qty:
                return (
                    "invalid",
                    f"{symbol}: SL legacy {stored_id} không đủ khối lượng bảo vệ ({stop_qty} < {expected_qty})",
                )
        stop_price = _d(row.get("stopPrice"))
        expected_stop = _d(pos.get("stop"))
        if stop_price <= 0 or expected_stop <= 0:
            return "invalid", f"{symbol}: thiếu stopPrice hoặc SL local để xác minh legacy stop {stored_id}"
        if abs(stop_price - expected_stop) > rules.tick_size:
            return "invalid", f"{symbol}: stopPrice legacy {stored_id} lệch SL local"
        return "active", None

    async def _cancel_position_orders_detailed(self, pos: dict) -> tuple[list[str], list[dict]]:
        """Cancel bot-owned orders for a position and return (warnings, failed_order_refs)."""
        warnings: list[str] = []
        pending_cleanups: list[dict] = []
        symbol = normalize_symbol(pos["symbol"])
        for key in ("sl_order_id", "tp_order_id", "tp1_order_id"):
            order_id = pos.get(key)
            if not order_id:
                continue
            try:
                await self._cancel_algo_or_legacy_order(symbol, str(order_id))
            except ExecutionError as exc:
                warnings.append(str(exc))
                pending_cleanups.append({"symbol": symbol, "order_id": str(order_id)})
        return warnings, pending_cleanups

    async def _cancel_position_orders(self, pos: dict) -> list[str]:
        """Cancel only the Algo/legacy order IDs persisted for this bot-owned position."""
        warnings, _ = await self._cancel_position_orders_detailed(pos)
        return warnings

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
        await self._assert_one_way_mode()
        sym = normalize_symbol(pos["symbol"])
        cleanup_warnings: list[str] = []
        risk_rows = await self.binance.signed("GET", "/fapi/v2/positionRisk", symbol=sym)
        row = next((r for r in risk_rows if isinstance(r, dict) and r.get("symbol") == sym), {})
        amount = _d(row.get("positionAmt"), "NaN")
        if not amount.is_finite():
            raise ExecutionUnknown(f"Thiếu số lượng vị thế {sym} trên sàn; giữ nguyên lệnh bảo vệ")
        raw_amt = float(amount)
        expected_sign = 1 if pos["direction"] == "LONG" else -1
        if raw_amt and raw_amt * expected_sign <= 0:
            raise ExecutionError(
                f"Chiều vị thế Binance {sym} không khớp với vị thế bot; giữ nguyên lệnh bảo vệ để đối soát thủ công"
            )

        amt = abs(raw_amt)
        expected_qty = float(pos["quantity"])
        if amt <= 0:
            confirmed = await self._confirmed_close_execution(pos, expected_qty, fee_bps)
            cleanup_warnings.extend(await self._cancel_position_orders(pos))
            if confirmed is None:
                raise ExecutionUnknown(
                    f"{sym} đã flat trên Binance nhưng không xác minh được fill đóng của vị thế {pos['id']}; "
                    "đã hủy best-effort các lệnh bảo vệ thuộc bot, không ghi nhận PnL và không giả định giá thoát"
                    + (f" · {'; '.join(cleanup_warnings)}" if cleanup_warnings else "")
                )
            if confirmed.get("fee_estimated"):
                cleanup_warnings.append(
                    "Phí thoát dùng ước lượng theo fee_bps vì commission được thu bằng tài sản không phải USDT"
                )
            return {**confirmed, "warnings": cleanup_warnings}

        rules = SymbolRules.from_exchange_info(await self.binance.symbol_filters(sym))
        q_qty = rules.quantize_qty(amt)
        tolerance = min(float(rules.step_size) * 0.01, expected_qty * 1e-8)
        close_cid = exit_client_order_id(str(pos["id"]))
        exit_side = "SELL" if pos["direction"] == "LONG" else "BUY"
        order = None
        if self.close_store is not None or close_cid in self._pending_closes:
            # Also recover closes submitted by a previous version, before intent tracking.
            try:
                order = await self._lookup_order(sym, close_cid)
            except DataError as exc:
                if not _is_order_not_found(exc):
                    raise ExecutionUnknown(f"Không thể kiểm tra mã lệnh đóng {sym}: {exc}") from exc
        if order is None and (q_qty <= 0 or abs(float(q_qty) - expected_qty) > tolerance
                              or abs(amt - expected_qty) > tolerance):
            raise ExecutionError(
                f"Khối lượng Binance {amt:g} {sym} (làm tròn {_fmt_dec(q_qty)}) lệch vị thế bot {expected_qty:g}; "
                "không tự đóng để tránh tác động vị thế ngoài bot"
            )
        # Claim before the POST. Other workers and restarts only query this client ID.
        if self.close_store is not None:
            first_attempt = self.close_store.claim_close(close_cid)
        else:
            first_attempt = close_cid not in self._pending_closes
            self._pending_closes.add(close_cid)
        if first_attempt and order is None:
            try:
                order = await self.binance.signed(
                    "POST", "/fapi/v1/order", symbol=sym, side=exit_side, type="MARKET",
                    quantity=_fmt_dec(q_qty), reduceOnly="true", newClientOrderId=close_cid,
                    newOrderRespType="RESULT",
                )
            except DataError as exc:
                if _definitely_rejected(exc):
                    if self.close_store is not None:
                        self.close_store.release_close(close_cid)
                    self._pending_closes.discard(close_cid)
                    raise

        confirmed = await self._wait_for_close(pos, expected_qty, fee_bps, close_cid, order)

        cleanup_warnings.extend(await self._cancel_position_orders(pos))
        if confirmed.get("fee_estimated"):
            cleanup_warnings.append(
                "Phí thoát dùng ước lượng theo fee_bps vì commission được thu bằng tài sản không phải USDT"
            )
        return {**confirmed, "warnings": cleanup_warnings}

    async def _wait_for_close(self, pos, expected_qty, fee_bps, close_cid, order):
        sym = normalize_symbol(pos["symbol"])
        confirmed = None
        for delay in (0, 0.25, 0.5, 1):
            if delay:
                await asyncio.sleep(delay)
            try:
                if not order or order.get("status") != "FILLED":
                    order = await self._lookup_order(sym, close_cid)
                if order.get("clientOrderId", close_cid) != close_cid:
                    raise ExecutionUnknown("Binance trả sai mã lệnh đóng")
                confirmed = await self._summarize_close_order(pos, order, expected_qty, fee_bps)
                if confirmed is not None:
                    break
            except DataError:
                pass
            order = None
        if confirmed is None:
            raise ExecutionUnknown(
                f"Không rõ trạng thái lệnh đóng {sym} ({close_cid}); "
                "chờ đối soát lệnh và phí, giữ nguyên bảo vệ"
            )

        return confirmed

    async def available_balance(self) -> float:
        """USDT the exchange will currently accept as margin. Raises rather than guessing."""
        self._assert_armed()
        rows = await self.binance.signed("GET", "/fapi/v2/balance")
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict) and row.get("asset") == "USDT":
                value = _d(row.get("availableBalance"), "-1")
                if value.is_finite() and value >= 0:
                    return float(value)
        raise ExecutionError("Binance không trả số dư USDT khả dụng")

    async def reconcile(self, open_positions: list[dict], *, fee_bps: float = 5.0) -> dict:
        """Reconcile local positions, closing fills and native Binance protection."""
        self._assert_armed()
        await self._assert_one_way_mode()
        risk_rows = await self.binance.signed("GET", "/fapi/v2/positionRisk")
        balances = await self.binance.signed("GET", "/fapi/v2/balance")
        open_algos = await self.binance.signed("GET", "/fapi/v1/openAlgoOrders")
        open_orders = await self.binance.signed("GET", "/fapi/v1/openOrders")

        if not isinstance(risk_rows, list) or any(not isinstance(row, dict) for row in risk_rows):
            raise ExecutionError("Phản hồi positionRisk của Binance không đúng định dạng danh sách")
        if not isinstance(open_algos, list) or any(not isinstance(row, dict) for row in open_algos):
            raise ExecutionError("Phản hồi openAlgoOrders của Binance không đúng định dạng danh sách")
        if not isinstance(open_orders, list) or any(not isinstance(row, dict) for row in open_orders):
            raise ExecutionError("Phản hồi openOrders của Binance không đúng định dạng danh sách")
        by_symbol = {
            row["symbol"]: row for row in risk_rows
            if row.get("symbol")
        }
        algo_by_id = {
            str(row.get("algoId")): row for row in open_algos
            if row.get("algoId") is not None
        }
        plain_by_id = {
            (normalize_symbol(row["symbol"]), str(row.get("orderId"))): row
            for row in open_orders
            if row.get("symbol") and row.get("orderId") is not None
        }
        usdt_bal = next(
            (b for b in (balances if isinstance(balances, list) else []) if b.get("asset") == "USDT"),
            None,
        )
        balance_summary = None
        if usdt_bal:
            wallet = _d(usdt_bal.get("balance"), "NaN")
            available = _d(usdt_bal.get("availableBalance"), "NaN")
            if not wallet.is_finite() or not available.is_finite():
                raise ExecutionError("Số dư USDT Binance không hợp lệ")
            balance_summary = {"wallet": float(wallet), "available": float(available)}

        managed = [
            pos for pos in open_positions
            if pos.get("execution_mode", self.mode) == self.mode
        ]
        local_by_symbol: dict[str, list[dict]] = {}
        for pos in managed:
            local_by_symbol.setdefault(normalize_symbol(pos["symbol"]), []).append(pos)

        issues: list[str] = []
        position_mismatches: list[dict] = []
        unprotected_positions: list[dict] = []
        unverified_closes: list[dict] = []
        exchange_closed = []
        pending_order_cleanups: list[dict] = []
        for symbol, local_rows in local_by_symbol.items():
            if len(local_rows) > 1:
                detail = f"{symbol}: có {len(local_rows)} vị thế local cùng một hợp đồng"
                issues.append(detail)
                position_mismatches.append({"symbol": symbol, "reason": "duplicate_local_positions"})
                continue

            pos = local_rows[0]
            exchange = by_symbol.get(symbol) or {}
            raw_amt_val = exchange.get("positionAmt")
            amount = _d(raw_amt_val, "NaN") if raw_amt_val is not None else Decimal("NaN")
            if not amount.is_finite():
                issues.append(f"{symbol}: thiếu số lượng vị thế trên sàn; giữ nguyên lệnh bảo vệ")
                position_mismatches.append({"symbol": symbol, "reason": "missing_position_amount"})
                continue
            signed_amount = float(amount)
            expected_sign = 1 if pos["direction"] == "LONG" else -1
            if abs(signed_amount) <= 0.0:
                confirmed = await self._confirmed_close_execution(pos, float(pos["quantity"]), fee_bps)
                cleanup_warnings, failed_cleanups = await self._cancel_position_orders_detailed(pos)
                pending_order_cleanups.extend(failed_cleanups)
                if confirmed is None:
                    detail = (
                        f"{symbol}: sàn đang flat nhưng không tìm được lệnh thoát và đủ closing fills "
                        "thuộc vị thế bot; đã hủy best-effort lệnh bảo vệ bot và cần đối soát thủ công"
                    )
                    issues.append(detail)
                    issues.extend(cleanup_warnings)
                    unverified_closes.append({
                        "pos_id": pos["id"], "symbol": symbol,
                        "reason": detail, "warnings": cleanup_warnings,
                    })
                else:
                    if confirmed.get("fee_estimated"):
                        confirmed.setdefault("warnings", []).append(
                            "Phí thoát dùng ước lượng theo fee_bps do commission không phải USDT"
                        )
                    confirmed.setdefault("warnings", []).extend(cleanup_warnings)
                    issues.extend(cleanup_warnings)
                    exchange_closed.append({"pos_id": pos["id"], "symbol": symbol, **confirmed})
                continue

            rules = SymbolRules.from_exchange_info(await self.binance.symbol_filters(symbol))
            expected_qty = float(pos["quantity"])
            actual_qty = abs(signed_amount)
            tolerance = min(float(rules.step_size) * 0.01, expected_qty * 1e-8)
            reason = None
            if signed_amount * expected_sign <= 0:
                reason = "position_side_mismatch"
            elif abs(actual_qty - expected_qty) > tolerance:
                reason = "position_quantity_mismatch"
            if reason:
                detail = (
                    f"{symbol}: Binance positionAmt={signed_amount:g}, local={expected_sign * expected_qty:g}; "
                    "không tự đóng vì có thể gồm vị thế/lệnh ngoài bot"
                )
                issues.append(detail)
                position_mismatches.append({
                    "symbol": symbol, "reason": reason,
                    "exchange_position_amt": signed_amount, "local_quantity": expected_sign * expected_qty,
                })
                continue

            stop_state, stop_detail = await self._verify_position_stop(pos, algo_by_id, plain_by_id)
            if stop_state != "active":
                detail = stop_detail or f"{symbol}: không xác minh được Stop Loss native đang hoạt động"
                issues.append(detail)
                unprotected_positions.append({
                    "pos_id": pos["id"], "symbol": symbol, "stop_state": stop_state, "detail": detail,
                })

        tracked_symbols = set(local_by_symbol)
        untracked_exchange_positions = []
        active_exchange = []
        for symbol, row in by_symbol.items():
            raw_amt_val = row.get("positionAmt")
            amt_dec = _d(raw_amt_val, "NaN") if raw_amt_val is not None else Decimal("NaN")
            if not amt_dec.is_finite():
                issues.append(f"{symbol}: thiếu hoặc sai định dạng positionAmt trên Binance")
                position_mismatches.append({"symbol": symbol, "reason": "invalid_position_amount"})
                continue
            amount = float(amt_dec)
            if abs(amount) > 0:
                item = {
                    "symbol": symbol,
                    "positionAmt": amount,
                    "entryPrice": float(row.get("entryPrice") or 0.0),
                    "unrealizedProfit": float(row.get("unRealizedProfit") or 0.0),
                }
                active_exchange.append(item)
                if symbol not in tracked_symbols:
                    untracked_exchange_positions.append(item)
                    issues.append(
                        f"{symbol}: phát hiện vị thế Binance không được quản lý trong SQLite; không tự can thiệp"
                    )

        saved_algo_ids = {
            str(pos.get(key) or "").split(":", 1)[1]
            for pos in managed for key in ("sl_order_id", "tp_order_id", "tp1_order_id")
            if str(pos.get(key) or "").startswith("algo:")
        }
        orphan_algo_orders = []
        for algo_id, row in algo_by_id.items():
            client_id = str(row.get("clientAlgoId") or "")
            if client_id.startswith("lca_") and algo_id not in saved_algo_ids:
                orphan_algo_orders.append({
                    "algo_id": algo_id, "symbol": row.get("symbol"),
                    "client_algo_id": client_id, "status": row.get("algoStatus"),
                })
                issues.append(
                    f"Algo order {algo_id} ({row.get('symbol', 'unknown')}) mang clientAlgoId của bot "
                    "nhưng không thuộc vị thế local đang mở"
                )

        return {
            "mode": self.mode,
            "synced": not issues,
            "entries_blocked": bool(issues),
            "issues": issues,
            "exchange_closed": exchange_closed,
            "pending_order_cleanups": pending_order_cleanups,
            "unverified_closes": unverified_closes,
            "position_mismatches": position_mismatches,
            "unprotected_positions": unprotected_positions,
            "untracked_exchange_positions": untracked_exchange_positions,
            "orphan_algo_orders": orphan_algo_orders,
            "balance": balance_summary,
            "exchange_positions": active_exchange,
            "open_algo_orders": len(algo_by_id),
            "open_legacy_orders": len(plain_by_id),
            "managed_local_positions": len(managed),
        }
