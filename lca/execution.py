"""Broker execution abstraction: realistic PaperBroker and signed BinanceFuturesBroker."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_DOWN, ROUND_HALF_UP
import hashlib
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

    def __init__(self, binance, *, mode: Literal["testnet", "live"], live_trading_armed: bool = False,
                 entries_enabled: bool = True):
        if mode not in ("testnet", "live"):
            raise ValueError("BinanceFuturesBroker chỉ hỗ trợ mode 'testnet' hoặc 'live'")
        self.binance = binance
        self.mode = mode
        self.live_trading_armed = bool(live_trading_armed)
        self.entries_enabled = bool(entries_enabled)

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
        actual_fee = sum(abs(float(trade.get("commission") or 0.0)) for trade in matched)
        actual_qty = sum(float(trade.get("qty") or 0.0) for trade in matched)
        if actual_qty <= 0:
            return None
        if actual_qty > float(pos["quantity"]) + 1e-8:
            raise ExecutionError(
                f"Khối lượng TP1 khớp ({actual_qty:g}) lớn hơn vị thế nội bộ ({float(pos['quantity']):g})"
            )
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

    async def _submit_entry(self, symbol: str, side: str, quantity: Decimal, client_order_id: str) -> dict:
        """Send the MARKET entry exactly once; resolve unclear outcomes by client order ID."""
        try:
            order = await self.binance.signed(
                "POST", "/fapi/v1/order", symbol=symbol, side=side, type="MARKET",
                quantity=_fmt_dec(quantity), newClientOrderId=client_order_id,
                newOrderRespType="RESULT",
            )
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
        order = await self._submit_entry(sym, entry_side, q_qty, cid)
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
            try:
                await self.binance.signed(
                    "POST",
                    "/fapi/v1/order",
                    symbol=sym,
                    side=exit_side,
                    type="MARKET",
                    quantity=_fmt_dec(rules.quantize_qty(exec_qty)),
                    reduceOnly="true",
                    newOrderRespType="RESULT",
                )
            except Exception as close_exc:
                raise ExecutionUnknown(
                    f"NGUY HIỂM: Lỗi đặt Algo SL {sym} ({exc}) VÀ đóng khẩn thất bại ({close_exc})"
                ) from close_exc
            if cleanup_error is not None:
                raise ExecutionError(
                    f"Đã đóng khẩn {sym} sau lỗi SL nhưng không xác minh/hủy được Algo theo client ID: {cleanup_error}"
                ) from cleanup_error
            raise ExecutionError(
                f"Không đặt/xác minh được Algo SL trên sàn ({exc}); đã gửi đóng khẩn vị thế {sym}"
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
        raw_amt = 0.0
        for row in risk_rows if isinstance(risk_rows, list) else []:
            if row.get("symbol") == sym:
                raw_amt = float(row.get("positionAmt") or 0.0)
                break
        expected_sign = 1 if pos["direction"] == "LONG" else -1
        if raw_amt and raw_amt * expected_sign <= 0:
            raise ExecutionError(
                f"Chiều vị thế Binance {sym} không khớp với vị thế bot; giữ nguyên lệnh bảo vệ để đối soát thủ công"
            )

        amt = abs(raw_amt)
        if amt <= 0:
            # The exchange may already have closed the position. Clean up only this bot's known order IDs.
            for key in ("sl_order_id", "tp_order_id", "tp1_order_id"):
                order_id = pos.get(key)
                if not order_id:
                    continue
                try:
                    await self._cancel_algo_or_legacy_order(sym, str(order_id))
                except ExecutionError as exc:
                    cleanup_warnings.append(str(exc))
            trades = await self.binance.signed("GET", "/fapi/v1/userTrades", symbol=sym, limit=5)
            last_trade = trades[-1] if isinstance(trades, list) and trades else None
            exit_price = float(last_trade["price"]) if last_trade else float(mark_price)
            exit_fee = abs(float(last_trade.get("commission") or 0.0)) if last_trade else (
                exit_price * float(pos["quantity"]) * (float(fee_bps) / 10_000.0)
            )
            return {
                "exit_price": exit_price,
                "exit_fee": exit_fee,
                "exchange_order_id": None,
                "warnings": cleanup_warnings,
            }

        rules = SymbolRules.from_exchange_info(await self.binance.symbol_filters(sym))
        expected_qty = float(pos["quantity"])
        tolerance = max(float(rules.step_size), expected_qty * 1e-6)
        if abs(amt - expected_qty) > tolerance:
            raise ExecutionError(
                f"Khối lượng Binance {amt:g} {sym} lệch vị thế bot {expected_qty:g}; "
                "không tự đóng để tránh tác động vị thế ngoài bot"
            )

        q_qty = rules.quantize_qty(amt)
        exit_side = "SELL" if pos["direction"] == "LONG" else "BUY"
        # Keep exchange protection in place until the reduce-only market exit is fully confirmed.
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
        exit_price = float(order.get("avgPrice") or 0.0)
        exec_qty = float(order.get("executedQty") or 0.0)
        if exec_qty <= 0 or exit_price <= 0:
            raise ExecutionError(
                f"Lệnh đóng {sym} chưa có khớp lệnh xác nhận; giữ nguyên SL/TP bảo vệ"
            )
        if abs(exec_qty - float(q_qty)) > tolerance:
            raise ExecutionError(
                f"Lệnh đóng {sym} chỉ khớp {exec_qty:g}/{float(q_qty):g}; "
                "vị thế chưa được đánh dấu đóng và SL/TP vẫn được giữ"
            )

        for key in ("sl_order_id", "tp_order_id", "tp1_order_id"):
            order_id = pos.get(key)
            if not order_id:
                continue
            try:
                await self._cancel_algo_or_legacy_order(sym, str(order_id))
            except ExecutionError as exc:
                cleanup_warnings.append(str(exc))

        exit_fee = exit_price * exec_qty * (float(fee_bps) / 10_000.0)
        return {
            "exit_price": exit_price,
            "exit_fee": exit_fee,
            "exchange_order_id": str(order.get("orderId") or "") or None,
            "warnings": cleanup_warnings,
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
