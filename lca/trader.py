import asyncio
from collections import deque
import inspect
from math import isclose, isfinite
import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .binance import ANALYSIS_SYMBOLS, INTERVALS, DataError
from .decision import MIN_AUTO_TRADE_RR, checked_fill_rr, evaluate_confirmation_candle, signal_quality
from .execution import BinanceFuturesBroker, ExecutionError, ExecutionUnknown, PaperBroker, entry_client_id
from .indicators import normalize
from .live import STALE_MS
from .portfolio_risk import btc_baseline_return, compute_quant_metrics, evaluate_portfolio_risk
from .risk import evaluate_circuit_breaker, evaluate_trade_intent
from .sleeves import active_sleeve_symbols, compute_sleeve_metrics, sleeve_for_symbol

ENTRY_INTERVAL_MS = INTERVALS["15m"]
DISLOCATED_MAX_AGE_MS = 2 * ENTRY_INTERVAL_MS
TP1_CLOSE_RATIO = 0.5
TP1_PROFIT_LOCK_RATIO = 0.4
TP2_HALFWAY_RATIO = 0.5
EXCHANGE_RECHECK_SECONDS = 5.0


def tp1_profit_lock_stop(pos: dict, *, mark: float | None = None) -> float:
    """Compute Stage-1 post-TP1 stop: lock 40% of Entry->TP1 gain, falling back to Entry if mark pulled back."""
    entry = float(pos["entry"])
    tp1 = pos.get("tp1")
    sign = 1 if pos["direction"] == "LONG" else -1
    if isinstance(tp1, (int, float)) and not isinstance(tp1, bool) and isfinite(tp1):
        tp1_f = float(tp1)
        if sign * (tp1_f - entry) > 0:
            locked = round(entry + TP1_PROFIT_LOCK_RATIO * (tp1_f - entry), 8)
            if mark is None or sign * (float(mark) - locked) > 0:
                return locked
    return entry
RISK_PROFILES = {
    "safe": {"label": "An toàn", "max_risk_pct": 0.75, "max_leverage": 2.0, "scale": 0.75},
    "balanced": {"label": "Cân bằng", "max_risk_pct": 1.5, "max_leverage": 3.0, "scale": 1.0},
    "aggressive": {"label": "Mạo hiểm", "max_risk_pct": 2.5, "max_leverage": 5.0, "scale": 1.4},
}


class EntryBlocked(ValueError):
    def __init__(self, message, *, terminal=False):
        super().__init__(message)
        self.terminal = terminal


class TraderConfigRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    initial_capital: float = Field(gt=0, le=1e12)
    auto_trade: bool = True
    reset_wallet: bool = False
    risk_profile: Literal["safe", "balanced", "aggressive"] | None = None
    max_risk_pct: float | None = Field(default=None, ge=0.25, le=5.0)
    max_leverage: float | None = Field(default=None, ge=1.0, le=10.0)
    slippage_bps: float | None = Field(default=None, ge=0.0, le=50.0)


def decide_sizing(payload: dict, decision: dict, account: dict | None = None) -> tuple[float, float]:
    """Tự quyết định % rủi ro và đòn bẩy bằng Deterministic Risk Engine (Decimal)."""
    probe_account = {"cash": 1000.0, "fee_bps": 5.0, **(account or {})}
    verdict = evaluate_trade_intent(payload or {}, decision, probe_account)
    return verdict["risk_pct"], verdict["leverage"]


class Trader:
    def __init__(
        self, binance, store, telegram=None, *, live_quotes, broker=None, archive=None,
        require_initial_reconcile: bool = False,
    ):
        self.binance = binance
        self.store = store
        self.telegram = telegram
        self.live_quotes = live_quotes
        self.broker = broker if broker is not None else PaperBroker(binance, slippage_bps=0.0)
        if isinstance(self.broker, BinanceFuturesBroker):
            self.broker.close_store = store
        self.archive = archive
        self._entry_checks = {}
        self._exit_checks = {}
        self._exchange_wallet = None
        self._exchange_checks = {}
        self._reported_errors = {}
        self._exchange_entries_blocked = bool(
            require_initial_reconcile and getattr(self.broker, "mode", "paper") != "paper"
        )
        self._exchange_stream_required = False
        self._exchange_stream_connected = True
        self._exchange_reconcile_requested = asyncio.Event()
        self._exchange_reconcile_seq = 0
        self._pending_order_cleanups: set[tuple[str, str]] = set()
        self._exchange_events = deque(maxlen=128)
        self._exec_lock = asyncio.Lock()
        self._state_lock = asyncio.Lock()
        self._cached_state = None
        self._cached_at = 0.0

    def invalidate_cache(self):
        self._cached_state = None
        self._cached_at = 0.0

    def request_exchange_reconcile(self):
        """Block entries until private exchange state has been checked again via REST."""
        self._exchange_reconcile_seq += 1
        if self.broker.mode != "paper":
            self._exchange_entries_blocked = True
        self._exchange_reconcile_requested.set()

    def enable_user_stream_gate(self):
        if self.broker.mode == "paper":
            return
        self._exchange_stream_required = True
        self._exchange_stream_connected = False
        self.request_exchange_reconcile()

    def user_stream_connected(self):
        self._exchange_stream_connected = True
        self.request_exchange_reconcile()

    def user_stream_disconnected(self):
        self._exchange_stream_connected = False
        self.request_exchange_reconcile()

    async def consume_exchange_reconcile_request(self) -> bool:
        if not self._exchange_reconcile_requested.is_set():
            return False
        self._exchange_reconcile_requested.clear()
        return True

    async def handle_exchange_event(self, event: dict):
        """Treat private WebSocket events as hints; REST reconciliation remains authoritative."""
        if not isinstance(event, dict):
            return
        event_type = event.get("e")
        if event_type not in {
            "ALGO_UPDATE", "ACCOUNT_UPDATE", "ORDER_TRADE_UPDATE",
            "MARGIN_CALL", "CONDITIONAL_ORDER_TRIGGER_REJECT",
            "listenKeyExpired",
        }:
            return
        self._exchange_events.append(event)
        self.request_exchange_reconcile()
        nested = event.get("o") or event.get("ao") or {}
        if not isinstance(nested, dict):
            nested = {}
        symbol = str(nested.get("s") or nested.get("symbol") or "SYSTEM").upper()
        algo_id = nested.get("aid", nested.get("algoId"))
        client_id = nested.get("caid") or nested.get("clientAlgoId") or ""
        status = str(nested.get("X") or nested.get("algoStatus") or nested.get("status") or "").upper()
        if event_type == "MARGIN_CALL":
            self._exchange_entries_blocked = True
            self.store.add_log(
                symbol, "RISK",
                "Binance phát MARGIN_CALL; khóa mở lệnh mới và yêu cầu đối soát ngay",
                level="ERROR",
            )
        elif event_type in ("ALGO_UPDATE", "CONDITIONAL_ORDER_TRIGGER_REJECT") and (
            status in ("REJECTED", "EXPIRED") or event_type == "CONDITIONAL_ORDER_TRIGGER_REJECT"
        ):
            self.store.add_log(
                symbol, "EXECUTION",
                f"Binance Algo event {event_type} · algo={algo_id or '?'} · client={client_id or '?'} · status={status or 'UNKNOWN'}",
                level="WARN",
            )

    async def configure(self, req: TraderConfigRequest, settings=None):
        async with self._exec_lock:
            defaults = RISK_PROFILES.get(req.risk_profile, {})
            updated = self.store.configure_trader_account(
                req.initial_capital, req.auto_trade, req.reset_wallet, req.risk_profile,
                req.max_risk_pct or defaults.get("max_risk_pct"),
                req.max_leverage or defaults.get("max_leverage"),
                slippage_bps=req.slippage_bps,
            )
            if req.slippage_bps is not None and getattr(self.broker, "mode", "paper") == "paper":
                self.broker.default_slippage_bps = float(updated["slippage_bps"])
            self.invalidate_cache()
            profile_def = RISK_PROFILES[updated["risk_profile"]]
            self.store.add_log(
                "SYSTEM", "TRADER",
                f"{'Reset ví' if req.reset_wallet else 'Cập nhật cấu hình'} · Vốn {updated['initial_capital']:g} USDT · "
                f"Rủi ro: {profile_def['label']} (≤{updated['max_risk_pct']:g}%/lệnh · đòn bẩy ≤{updated['max_leverage']:g}x)",
            )
            if self.telegram and settings:
                action = "🔄 <b>TRADER ĐÃ RESET VÍ</b>" if req.reset_wallet else "💼 <b>TRADER CẬP NHẬT CẤU HÌNH</b>"
                auto_text = "🟢 Bật" if req.auto_trade else "⚪ Tắt"
                msg = (
                    f"{action}\n"
                    f"<blockquote>"
                    f"💵 Vốn thiết lập: <code>{updated['initial_capital']:,.2f} USDT</code>\n"
                    f"💳 Vốn khả dụng: <code>{updated['cash']:,.2f} USDT</code>\n"
                    f"🛡 Rủi ro: <code>{profile_def['label']}</code> (≤<code>{updated['max_risk_pct']:g}%</code>/lệnh · ≤<code>{updated['max_leverage']:g}x</code>)\n"
                    f"🤖 Tự động vào lệnh: {auto_text}"
                    f"</blockquote>"
                )
                await self.telegram.publish(settings, "TRADER", f"config-{int(time.time())}", msg, parse_mode="HTML", channel="trader")
            return updated

    async def set_kill_switch(
        self,
        active: bool,
        *,
        close_positions: bool = True,
        reason: str = "Manual Kill Switch",
        settings=None,
    ):
        async with self._exec_lock:
            account = self.store.set_kill_switch(active, reason=reason if active else None)
            closed_events = []
            failures = {}
            if active and close_positions:
                try:
                    await self._resolve_pending_intents(force=True)
                except Exception as exc:
                    self.store.add_log("SYSTEM", "RISK", f"Kill Switch: đối soát lệnh chờ lỗi: {exc}", level="ERROR")
                remaining = self.store.list_positions(status="OPEN")
                for _attempt in range(2):
                    failed = []
                    for pos in remaining:
                        try:
                            try:
                                mark = await self.mark_price(pos["symbol"])
                            except DataError:
                                mark = float(pos["entry"])
                            closed_events.append(await self._close_position(
                                pos["id"], mark, "KILL_SWITCH", settings=settings, trigger_note=reason,
                            ))
                            failures.pop(pos["symbol"], None)
                        except Exception as exc:
                            failures[pos["symbol"]] = str(exc)
                            failed.append(pos)
                    remaining = failed
                for intent in self.store.pending_intents():
                    failures.setdefault(intent["symbol"], "lệnh vào chưa đối soát được với sàn")
                for symbol, error in failures.items():
                    self.store.add_log(
                        symbol, "RISK", f"NGUY HIỂM: Kill Switch chưa đóng được {symbol}: {error}", level="ERROR",
                    )
            self.invalidate_cache()
            self.store.add_log(
                "SYSTEM",
                "RISK",
                f"KILL SWITCH {'KÍCH HOẠT' if active else 'ĐÃ TẮT'} · {reason}"
                + (f" · Đóng {len(closed_events)} vị thế mở" if closed_events else ""),
                level="WARN" if active else "INFO",
            )
            if self.telegram and settings:
                badge = "🛑 <b>KILL SWITCH KÍCH HOẠT</b>" if active else "✅ <b>KILL SWITCH ĐÃ TẮT</b>"
                msg = (
                    f"{badge}\n"
                    f"<blockquote>"
                    f"📝 Lý do: <code>{reason}</code>\n"
                    f"🔒 Auto trade: <code>{'TẮT' if not account['auto_trade'] else 'BẬT'}</code>\n"
                    f"📉 Vị thế đã đóng khẩn: <code>{len(closed_events)}</code>"
                    + (f"\n⚠️ CHƯA ĐÓNG ĐƯỢC: <code>{', '.join(failures)}</code>" if failures else "") +
                    f"</blockquote>"
                )
                await self.telegram.publish(settings, "TRADER", f"killswitch-{int(time.time())}", msg, parse_mode="HTML", channel="trader")
            open_positions = await self.value_open_positions()
            state = await self._build_state(open_positions, closed_now=closed_events)
            return {**state, "kill_switch_failures": failures}

    def _due(self, key) -> bool:
        """Rate-limit repeated exchange queries made from the one-second watcher."""
        now = time.monotonic()
        if now - self._exchange_checks.get(key, float("-inf")) < EXCHANGE_RECHECK_SECONDS:
            return False
        self._exchange_checks[key] = now
        return True

    def _report_once(self, key, symbol, message):
        if self._reported_errors.get(key) != message:
            self._reported_errors[key] = message
            self.store.add_log(symbol, "RISK", message, level="ERROR")

    async def _resolve_pending_intents(self, *, force=False):
        recover = getattr(self.broker, "recover_entry", None)
        if self.broker.mode == "paper" or recover is None:
            return
        for intent in self.store.pending_intents():
            analysis_id, symbol = intent["analysis_id"], intent["symbol"]
            due = self._due(("intent", analysis_id))
            if not (force or due):
                continue
            if any(p["analysis_id"] == analysis_id for p in self.store.list_positions(status="OPEN")):
                self.store.finish_intent(analysis_id, "DONE")
                continue
            try:
                outcome = await recover(intent, now_ms=time.time_ns() // 1_000_000)
            except DataError as exc:
                self._report_once(("intent", analysis_id), symbol, f"Chưa đối soát được lệnh vào {symbol}: {exc}")
                continue
            if outcome in ("empty", "flat", "flattened"):
                self.store.finish_intent(analysis_id, "ABORTED", outcome)
                self.store.add_log(symbol, "RISK", f"Đối soát lệnh vào {symbol} không có vị thế local: {outcome}", level="WARN")
            elif outcome == "manual":
                self._report_once(
                    ("intent", analysis_id), symbol,
                    f"NGUY HIỂM: vị thế {symbol} trên sàn không khớp lệnh vào của bot; cần kiểm tra thủ công. "
                    "Lệnh mới cho mã này đang bị chặn.",
                )

    async def _book_filled_tp1(self, pos, settings=None):
        """Before touching an exit, record a TP1 that the exchange may already have filled."""
        if (self.broker.mode == "paper" or pos.get("tp1") is None or pos.get("tp1_hit")
                or not pos.get("tp1_order_id")):
            return pos
        return await self._handle_tp1_hit(pos, settings=settings, move_stop=False) or pos

    async def _retry_breakeven(self, pos, mark, settings=None):
        """After TP1, finish a Stage-1 profit-lock/breakeven stop move that failed. Returns (position, closed)."""
        if (self.broker.mode == "paper" or not pos.get("tp1_hit") or pos.get("initial_stop") is None
                or not isclose(float(pos["stop"]), float(pos["initial_stop"]))
                or not self._due(("stop", pos["id"]))):
            return pos, None
        sign = 1 if pos["direction"] == "LONG" else -1
        entry = float(pos["entry"])
        if sign * (mark - entry) <= 0:
            # A breakeven stop would already have triggered, so exit the remainder now.
            return pos, await self._close_position(
                pos["id"], mark, "SL", settings=settings,
                trigger_note="Giá đã về điểm vào khi SL hòa vốn chưa đặt được",
            )
        target_stop = tp1_profit_lock_stop(pos, mark=mark)
        try:
            moved = await self.broker.move_stop(pos, target_stop)
        except DataError as exc:
            self._report_once(("stop", pos["id"]), pos["symbol"], f"Vẫn chưa dời được SL khóa lãi sau TP1: {exc}")
            return pos, None
        new_stop_val = float(moved["stop"])
        rem_risk = 0.0 if sign * (new_stop_val - entry) >= 0 else round(abs(entry - new_stop_val) * float(pos["quantity"]), 2)
        updated = self.store.update_position_stop(
            pos["id"], stop=new_stop_val, sl_order_id=moved.get("sl_order_id"),
            risk_amount=rem_risk,
        )
        self.invalidate_cache()
        self.store.add_log(pos["symbol"], "TRADER", f"Đã dời SL khóa lãi về {new_stop_val:g} sau khi thử lại")
        for warning in moved.get("warnings") or ():
            self.store.add_log(pos["symbol"], "RISK", warning, level="WARN")
        return {**pos, **updated}, None

    async def _maybe_trail_stop_to_tp1(self, pos, mark: float, settings=None):
        """Stage-2 trailing stop: once mark passes 50% of TP1->TP2, move SL to TP1 to lock full TP1 gain."""
        if not pos.get("tp1_hit") or pos.get("tp1") is None or pos.get("target") is None:
            return pos
        sign = 1 if pos["direction"] == "LONG" else -1
        tp1 = float(pos["tp1"])
        target = float(pos["target"])
        cur_stop = float(pos["stop"])
        if sign * (target - tp1) <= 0:
            return pos
        # Already at or beyond TP1
        tol = max(1e-8, abs(tp1) * 1e-6)
        if sign * (tp1 - cur_stop) <= tol:
            return pos
        trigger_mark = tp1 + TP2_HALFWAY_RATIO * (target - tp1)
        passed_halfway = (mark >= trigger_mark) if sign > 0 else (mark <= trigger_mark)
        if not passed_halfway or sign * (mark - tp1) <= 0:
            return pos
        if self.broker.mode != "paper" and not self._due(("trail_tp1", pos["id"])):
            return pos
        try:
            moved = await self.broker.move_stop(pos, tp1)
        except DataError as exc:
            self._report_once(("trail_tp1", pos["id"]), pos["symbol"], f"Chưa dời được SL lên TP1 ({tp1:g}): {exc}")
            return pos
        new_stop = float(moved["stop"])
        updated = self.store.update_position_stop(
            pos["id"], stop=new_stop, sl_order_id=moved.get("sl_order_id"), risk_amount=0.0,
        )
        self.invalidate_cache()
        self.store.add_log(
            pos["symbol"],
            "TRADER",
            f"Trailing SL bậc 2: giá đã vượt 50% đoạn TP1→TP2 (@ {mark:g}), dời SL {cur_stop:g} → {new_stop:g} (TP1) để khóa lãi",
        )
        for warning in moved.get("warnings") or ():
            self.store.add_log(pos["symbol"], "RISK", warning, level="WARN")
        if self.telegram and settings and hasattr(self.telegram, "sl_trailed_to_tp1"):
            await self.telegram.sl_trailed_to_tp1(
                settings,
                {**pos, **updated},
                old_stop=cur_stop,
                new_stop=new_stop,
                mark_price=mark,
            )
        return {**pos, **updated}

    async def _flush_pending_order_cleanups(self):
        cancel_fn = getattr(self.broker, "_cancel_algo_or_legacy_order", None)
        if cancel_fn is None or not self._pending_order_cleanups:
            return
        still_pending: set[tuple[str, str]] = set()
        for sym_c, oid_c in list(self._pending_order_cleanups):
            try:
                await cancel_fn(sym_c, oid_c)
            except DataError as exc:
                still_pending.add((sym_c, oid_c))
                self._report_once(("cleanup", sym_c, oid_c), sym_c, f"Chưa hủy được lệnh cũ {oid_c}: {exc}")
        self._pending_order_cleanups = still_pending

    async def _telegram_wallet_balance(self, *, refresh: bool = True) -> float | None:
        """Return real Binance Demo/Live wallet USDT balance for Telegram notifications (never fake local cash)."""
        if getattr(self.broker, "mode", "paper") == "paper":
            return self.store.trader_account()["cash"]
        if refresh:
            broker_client = getattr(self.broker, "binance", None)
            if broker_client is not None and hasattr(broker_client, "signed") and broker_client.has_credentials():
                try:
                    rows = await broker_client.signed("GET", "/fapi/v2/balance")
                    usdt = next(
                        (b for b in (rows if isinstance(rows, list) else []) if isinstance(b, dict) and b.get("asset") == "USDT"),
                        None,
                    )
                    if usdt is not None:
                        wallet = float(usdt["balance"])
                        available = float(usdt["availableBalance"])
                        if isfinite(wallet) and isfinite(available):
                            self._exchange_wallet = {
                                "wallet": wallet,
                                "available": available,
                                "asset": "USDT",
                                "as_of": time.time_ns() // 1_000_000,
                                "mode": self.broker.mode,
                            }
                            self.invalidate_cache()
                            return wallet
                except Exception:
                    pass
        if isinstance(self._exchange_wallet, dict):
            w = self._exchange_wallet.get("wallet")
            if isinstance(w, (int, float)) and not isinstance(w, bool) and isfinite(w):
                return float(w)
        return None

    async def reconcile_exchange(self, settings=None):
        async with self._exec_lock:
            is_exchange = self.broker.mode != "paper"
            started_seq = self._exchange_reconcile_seq
            previous_block = self._exchange_entries_blocked
            if is_exchange:
                # Close the entry gate before applying or notifying any report; unlock only on clean completion.
                self._exchange_entries_blocked = True
                await self._flush_pending_order_cleanups()

            open_positions = self.store.list_positions(status="OPEN")
            # Book real TP1 executions before comparing local and exchange position quantities.
            if is_exchange:
                for raw in open_positions:
                    if raw.get("execution_mode", self.broker.mode) == self.broker.mode:
                        await self._book_filled_tp1(raw, settings=settings)
                open_positions = self.store.list_positions(status="OPEN")
            try:
                report = await self.broker.reconcile(
                    open_positions,
                    fee_bps=self.store.trader_account()["fee_bps"],
                )
            except Exception:
                self._exchange_wallet = None
                self.invalidate_cache()
                raise
            balance = report.get("balance")
            self._exchange_wallet = (
                {**balance, "asset": "USDT", "as_of": time.time_ns() // 1_000_000, "mode": self.broker.mode}
                if is_exchange and balance else None
            )
            self.invalidate_cache()

            if is_exchange:
                for item_c in report.get("pending_order_cleanups") or ():
                    sym_c = item_c.get("symbol")
                    oid_c = item_c.get("order_id")
                    if sym_c and oid_c:
                        self._pending_order_cleanups.add((str(sym_c), str(oid_c)))

            closed_events = []
            close_failed = False
            for item in report.get("exchange_closed") or []:
                pos = self.store.get_position(item["pos_id"])
                if not pos or pos["status"] != "OPEN":
                    continue
                # Do not book a flat position if the exchange did not provide a verified fee figure.
                if item.get("exit_fee") is None:
                    close_failed = is_exchange
                    self.store.add_log(
                        pos["symbol"], "RISK",
                        "Sàn đã flat nhưng chưa xác minh được phí thoát; giữ vị thế local để đối soát tiếp",
                        level="ERROR",
                    )
                    continue
                account = self.store.trader_account()
                exit_price = float(item["exit_price"])
                final_exit_fee = float(item["exit_fee"])
                sign = 1 if pos["direction"] == "LONG" else -1
                gross = sign * (exit_price - pos["entry"]) * pos["quantity"]
                gross = item.get("gross_pnl", gross)
                returned = max(0.0, pos["margin"] + gross - final_exit_fee)
                tp1_cash_return = float(pos.get("tp1_cash_return") or 0.0)
                tp1_exit_fee = float(pos.get("tp1_exit_fee") or 0.0)
                initial_margin = float(pos.get("initial_margin") if pos.get("initial_margin") is not None else pos["margin"])
                realized = (tp1_cash_return + returned) - initial_margin - pos["entry_fee"]
                try:
                    closed = self.store.close_position(
                        pos["id"], exit_price, tp1_exit_fee + final_exit_fee, realized, "EXCHANGE_SYNC", returned,
                        close_note="Đồng bộ từ sàn: closing order và userTrades đã xác minh",
                    )
                except Exception as exc:
                    close_failed = is_exchange
                    self.store.add_log(pos["symbol"], "RISK", f"Không lưu được vị thế đóng từ sàn: {exc}", level="ERROR")
                    continue
                if closed is None:
                    close_failed = is_exchange
                    continue
                closed_events.append(closed)
                for warning in item.get("warnings") or ():
                    self.store.add_log(pos["symbol"], "EXECUTION", warning, level="WARN")
                self.store.add_log(
                    pos["symbol"], "TRADER",
                    f"Đồng bộ sàn: vị thế {pos['direction']} đã đóng @ {exit_price:g} · PnL {closed['realized_pnl']:+.2f} USDT",
                )
                if item.get("fee_estimated"):
                    self.store.add_log(
                        pos["symbol"], "RISK",
                        "Phí thoát được ước lượng theo fee_bps vì Binance thu commission bằng tài sản khác USDT",
                        level="WARN",
                    )
                if self.telegram and settings:
                    wallet_bal = await self._telegram_wallet_balance(refresh=False)
                    await self.telegram.paper_trade_closed(settings, closed, cash_after=wallet_bal)

            if is_exchange:
                venue_blocked = bool(
                    report.get("entries_blocked") or not report.get("synced", False)
                )
                stream_blocked = self._exchange_stream_required and not self._exchange_stream_connected
                cleanup_blocked = bool(self._pending_order_cleanups)
                newer_event_pending = self._exchange_reconcile_seq != started_seq
                self._exchange_entries_blocked = (
                    venue_blocked or stream_blocked or cleanup_blocked or close_failed or newer_event_pending
                )
                if self._exchange_entries_blocked:
                    for issue in report.get("issues") or ():
                        self._report_once(("exchange", issue), "SYSTEM", str(issue))
                elif previous_block:
                    self.store.add_log(
                        "SYSTEM", "RISK",
                        "Đối soát Binance đã sạch; mở lại quyền đánh giá tín hiệu mới",
                    )

            if closed_events:
                self.invalidate_cache()
            return {
                **report,
                "synced_closed": len(closed_events),
                "pending_order_cleanups_count": len(self._pending_order_cleanups),
                "entries_blocked": self._exchange_entries_blocked if is_exchange else False,
            }

    async def mark_price(self, symbol: str) -> float:
        return (await self.live_quotes.mark_quote(symbol))["mark_price"]

    async def confirmed_fill(self, record, decision, minimum_rr):
        return await self._confirmed_signal_fill(record, decision, check_rr=True, minimum_rr=minimum_rr)

    async def _confirm_opposite_exit(self, record, decision):
        fill, _, _, _, candle, checked_at, _ = await self._confirmed_signal_fill(record, decision, check_rr=False)
        return fill, candle, checked_at

    async def _confirmed_signal_fill(self, record, decision, *, check_rr=True, minimum_rr=MIN_AUTO_TRADE_RR):
        confirmation = decision.get("confirmation_at")
        expiry = decision.get("expires_at")
        if (type(confirmation) is not int or type(expiry) is not int
                or confirmation < ENTRY_INTERVAL_MS or confirmation % ENTRY_INTERVAL_MS
                or expiry <= confirmation):
            raise EntryBlocked("Tín hiệu thiếu mốc thời gian hiệu lực hợp lệ", terminal=True)

        now = await self.binance.clock()
        if now >= expiry:
            raise EntryBlocked("Tín hiệu đã hết hạn", terminal=True)
        if now < confirmation:
            raise EntryBlocked("Đang chờ nến xác nhận 15m đóng")

        direction = decision["direction"]
        kind = decision.get("trigger_kind")
        if kind is None:
            kind = decision.get("plan_id")
            if isinstance(kind, str) and "-" in kind:
                kind = kind.split("-", 1)[1]
        if kind not in ("breakout", "retest", "pullback"):
            raise EntryBlocked("Tín hiệu thiếu loại kích hoạt đã kiểm chứng", terminal=True)

        trigger, stop, target = (float(decision[key]) for key in ("entry", "stop", "target"))
        sign = 1 if direction == "LONG" else -1
        if (not all(map(isfinite, (trigger, stop, target))) or min(trigger, stop, target) <= 0
                or sign * (trigger - stop) <= 0 or sign * (target - trigger) <= 0):
            raise EntryBlocked("Entry/SL/TP trong kế hoạch không hợp lệ", terminal=True)

        symbol = record["symbol"]
        rows = await self.binance.candles(
            symbol, "15m", limit=1,
            startTime=confirmation - ENTRY_INTERVAL_MS, endTime=confirmation - 1,
        )
        candles, _ = normalize(rows, "15m", now, live=False)
        candle = candles[-1]
        if candle.end + 1 != confirmation:
            raise EntryBlocked("Chưa nhận được đúng nến xác nhận 15m từ Binance")

        confirmed, hold_level = evaluate_confirmation_candle(
            direction, kind, trigger, stop,
            high=candle.high, low=candle.low, close=candle.close,
        )
        if not confirmed:
            raise EntryBlocked(
                f"Nến xác nhận 15m đóng {candle.close:g}. Điều kiện {kind}: "
                f"đóng {('≥' if sign > 0 else '≤') if kind == 'pullback' else ('>' if sign > 0 else '<')} "
                f"{hold_level if kind == 'pullback' else trigger:g}. "
                + (f"Nến phải giữ SL {stop:g} (đáy {candle.low:g}, đỉnh {candle.high:g})." if kind == "pullback"
                   else f"Nến phải chạm {trigger:g} (đáy {candle.low:g}, đỉnh {candle.high:g})." if kind == "retest" else ""),
                terminal=True,
            )

        quote = await self.live_quotes.mark_quote(symbol)
        fill, observed = quote["mark_price"], quote["event_at"]
        checked_at = await self.binance.clock()
        if checked_at >= expiry:
            raise EntryBlocked("Tín hiệu đã hết hạn", terminal=True)
        if (not isfinite(fill) or fill <= 0 or type(observed) is not int
                or not max(confirmation, checked_at - STALE_MS) <= observed <= checked_at):
            raise EntryBlocked("Mark price live chưa hợp lệ hoặc đã cũ so với nến xác nhận")

        if (fill <= stop if sign > 0 else fill >= stop):
            raise EntryBlocked(f"Giá live {fill:g} đã chạm mức dừng lỗ/vô hiệu hóa {stop:g}", terminal=True)

        if kind == "breakout":
            if sign * (fill - trigger) < 0:
                raise EntryBlocked(f"Đang chờ giá live chạm mức phá vỡ {trigger:g} (hiện {fill:g})")
        else:
            if sign * (fill - hold_level) < 0:
                raise EntryBlocked(f"Đang chờ giá live vào vùng kích hoạt {trigger:g} (hiện {fill:g})")

        rr = None
        if check_rr:
            try:
                regime = (record["payload"].get("regime") or {}).get("regime")
                rr = checked_fill_rr(direction, fill, stop, target, minimum_rr, regime)
            except ValueError as exc:
                raise EntryBlocked(str(exc)) from exc
        return fill, stop, target, rr, candle, checked_at, observed

    async def open_from_analysis(self, analysis_id: str, settings=None, force: bool = False):
        async with self._exec_lock:
            return await self._open_from_analysis(analysis_id, settings=settings, force=force)

    async def _open_from_analysis(self, analysis_id: str, settings=None, force: bool = False):
        if self.broker.mode != "paper" and self._exchange_entries_blocked:
            raise EntryBlocked(
                "Đang khóa lệnh vào mới vì trạng thái Binance chưa được đối soát sạch",
                terminal=False,
            )
        record = self.store.get(analysis_id)
        if not record or record["kind"] != "analysis":
            raise ValueError("Không tìm thấy bản ghi phân tích")
        payload = record["payload"]
        decision = payload.get("decision") or {}
        direction = decision.get("direction")
        if direction not in ("LONG", "SHORT"):
            raise ValueError("Bản phân tích này là NO TRADE, không có lệnh để vào")
        symbol = record["symbol"]

        account = self.store.trader_account()
        if account.get("kill_switch"):
            reason_ks = account.get("kill_switch_reason") or "đã khóa mở lệnh mới"
            raise EntryBlocked(f"Kill Switch đang kích hoạt ({reason_ks})", terminal=True)
        if not force and not account["auto_trade"]:
            return None
        open_positions = self.store.list_positions(status="OPEN")
        if any(p["symbol"] == symbol for p in open_positions):
            if force:
                raise ValueError(f"Đang có lệnh mở cho {symbol}, hãy đóng lệnh cũ trước")
            return None

        valued = [await self.value_position(pos) for pos in open_positions]
        if any(pos["mark_price"] is None for pos in valued):
            raise EntryBlocked("Thiếu mark price live để đánh giá rủi ro của vị thế đang mở")
        minimum_rr = max(MIN_AUTO_TRADE_RR, settings.min_rr) if settings else MIN_AUTO_TRADE_RR
        entry, stop, target, rr, candle, opened_at, mark_event_at = await self.confirmed_fill(record, decision, minimum_rr)
        clock_mono_at = time.monotonic()
        account = self.store.trader_account()
        if account.get("kill_switch"):
            raise EntryBlocked("Kill Switch đang kích hoạt", terminal=True)
        read_balance = getattr(self.broker, "available_balance", None)
        if self.broker.mode != "paper" and getattr(self.broker, "entries_enabled", True):
            if read_balance is None:
                raise EntryBlocked("Broker không hỗ trợ đọc số dư khả dụng trên sàn")
            try:
                available = await read_balance()
            except DataError as exc:
                raise EntryBlocked(f"Không đọc được số dư sàn: {exc}") from exc
            if not isfinite(available) or available < 0:
                raise EntryBlocked("Số dư khả dụng trên sàn không hợp lệ")
            # Always size from the real Binance exchange balance (never cap by fake local paper cash).
            wallet_cap = (
                float(self._exchange_wallet["wallet"])
                if isinstance(self._exchange_wallet, dict)
                and isinstance(self._exchange_wallet.get("wallet"), (int, float))
                and isfinite(self._exchange_wallet["wallet"])
                and self._exchange_wallet["wallet"] > 0
                else available
            )
            account = {
                **account,
                "cash": available,
                "initial_capital": wallet_cap if wallet_cap > 0 else available,
            }
            if self.binance is not None:
                opened_at = await self.binance.clock()
                clock_mono_at = time.monotonic()
                expiry = decision.get("expires_at")
                if isinstance(expiry, int) and opened_at >= expiry:
                    raise EntryBlocked("Tín hiệu đã hết hạn", terminal=True)
                if opened_at - mark_event_at > STALE_MS:
                    raise EntryBlocked("Mark price live của tín hiệu đã cũ sau khi kiểm tra số dư")
            if self._exchange_entries_blocked:
                raise EntryBlocked(
                    "Đang khóa lệnh vào mới vì phát sinh sự kiện Binance chưa được đối soát sạch",
                    terminal=False,
                )
        if account["cash"] <= 0:
            raise ValueError("Vốn khả dụng không đủ để mở lệnh mới")

        open_positions = self.store.list_positions(status="OPEN")
        if {p["id"] for p in open_positions} != {p["id"] for p in valued}:
            raise EntryBlocked("Danh sách vị thế vừa thay đổi, cần kiểm tra lại")
        if any(opened_at - p["mark_event_at_live"] > STALE_MS for p in valued):
            raise EntryBlocked("Mark price của vị thế đang mở đã cũ")
        history = self.store.closed_stats(opened_at)
        sleeves_cfg = self.store.get_sleeves() if hasattr(self.store, "get_sleeves") else None
        sleeve_key, sleeve_cfg = sleeve_for_symbol(sleeves_cfg, symbol) if sleeves_cfg else (None, None)
        if sleeves_cfg is not None and sleeve_cfg is None:
            raise EntryBlocked(
                f"Mã {symbol} chưa được gán vào rổ vốn nào trong cấu hình phân bổ vốn",
                terminal=True,
            )
        payload = record.get("payload") or {}
        policy = payload.get("policy") or {}
        # Legacy records created before sleeve-aware analysis lack the "sleeve" key altogether;
        # new records always write "sleeve" explicitly (None if unassigned/disabled at analysis time).
        has_sleeve_meta = ("sleeve" in payload) or ("sleeve" in policy)
        signal_sleeve = payload.get("sleeve") if "sleeve" in payload else policy.get("sleeve")
        if sleeve_key is not None and has_sleeve_meta and signal_sleeve != sleeve_key:
            prev_label = signal_sleeve or "chưa gán rổ"
            raise EntryBlocked(
                f"Mã {symbol} đã chuyển từ '{prev_label}' sang rổ '{sleeve_key}', cần phân tích lại theo bộ chỉ báo mới trước khi mở lệnh",
                terminal=True,
            )
        sleeve_state = None
        if sleeve_cfg is not None and sleeve_key is not None:
            closed_agg = (
                self.store.sleeve_closed_stats(opened_at)
                if hasattr(self.store, "sleeve_closed_stats") else None
            )
            sleeve_state = compute_sleeve_metrics(
                sleeves_cfg, account, valued,
                closed_positions=None if closed_agg is not None else self.store.list_positions(status="CLOSED"),
                closed_agg=closed_agg,
                now_ms=opened_at,
            )["items"][sleeve_key]
        portfolio_risk = None
        if self.archive is not None:
            active_syms = active_sleeve_symbols(sleeves_cfg) if sleeves_cfg else ANALYSIS_SYMBOLS
            if symbol not in active_syms:
                active_syms = (*active_syms, symbol)
            open_syms = [p["symbol"] for p in valued if p.get("symbol")]
            portfolio_risk = evaluate_portfolio_risk(
                self.archive,
                active_syms,
                correlation_symbols=open_syms,
                target_symbol=symbol,
                direction=direction,
                open_positions=valued,
                now_ms=opened_at,
            )
        risk_check = evaluate_trade_intent(
            payload,
            {**decision, "entry": entry, "stop": stop, "target": target, "risk_reward": rr},
            account,
            open_positions=valued,
            closed_stats=history,
            minimum_rr=minimum_rr,
            now_ms=opened_at,
            sleeve=sleeve_cfg,
            sleeve_state=sleeve_state,
            portfolio_risk=portfolio_risk,
        )
        if not risk_check["approved"]:
            reason_text = "; ".join(risk_check["reasons"])
            self.store.add_log(symbol, "RISK", f"Risk Engine chặn lệnh {direction}: {reason_text}", level="WARN")
            raise EntryBlocked(f"Risk Engine chặn lệnh: {reason_text}", terminal=True)

        risk_pct = risk_check["risk_pct"]
        leverage = risk_check["leverage"]
        quantity = risk_check["quantity"]
        risk_profile = account.get("risk_profile") or "balanced"
        planned_entry = float(decision["entry"])
        planned_rr = float(decision["risk_reward"]) if decision.get("risk_reward") is not None else None

        sign = 1 if direction == "LONG" else -1
        raw_tp1 = decision.get("tp1")
        pos_tp1 = None
        if isinstance(raw_tp1, (int, float)) and isfinite(raw_tp1) and raw_tp1 > 0:
            tp1_val = float(raw_tp1)
            if sign * (tp1_val - entry) > 0 and sign * (target - tp1_val) > 0:
                pos_tp1 = tp1_val
            elif sign * (target - entry) > 0:
                pos_tp1 = round(entry + sign * min(abs(entry - stop), 0.5 * abs(target - entry)), 8)

        confirmation_at = candle.end + 1
        if self.store.has_entry_conflict(analysis_id, symbol, confirmation_at):
            return None
        live = self.broker.mode != "paper"
        if live:
            if self._exchange_entries_blocked:
                raise EntryBlocked(
                    "Đang khóa lệnh vào mới vì trạng thái Binance chưa được đối soát sạch",
                    terminal=False,
                )
            if not getattr(self.broker, "entries_enabled", True):
                raise EntryBlocked(f"Lệnh vào mới ở chế độ {self.broker.mode} đang bị chặn", terminal=True)
            if not self.store.reserve_intent(
                analysis_id, symbol, direction, entry_client_id(analysis_id), confirmation_at
            ):
                if force:
                    raise ValueError(f"Tín hiệu đã gửi lệnh, hoặc {symbol} còn lệnh vào chưa đối soát")
                return None

        def _assert_pre_send_gate():
            if self._exchange_entries_blocked:
                raise EntryBlocked(
                    "Đang khóa lệnh vào mới vì phát sinh sự kiện Binance trước khi gửi MARKET",
                    terminal=False,
                )
            est_now = opened_at + max(0, int((time.monotonic() - clock_mono_at) * 1000))
            expiry_val = decision.get("expires_at")
            if isinstance(expiry_val, int) and est_now >= expiry_val:
                raise EntryBlocked("Tín hiệu đã hết hạn trước khi gửi MARKET", terminal=True)
            if self.binance is not None and (est_now - mark_event_at) > STALE_MS:
                raise EntryBlocked("Mark price live của tín hiệu đã cũ trước khi gửi MARKET", terminal=False)

        open_kwargs = {
            "mark_price": entry,
            "quantity": quantity,
            "leverage": leverage,
            "stop": stop,
            "target": target,
            "tp1": pos_tp1,
            "fee_bps": account["fee_bps"],
            "client_id": analysis_id,
        }
        if live:
            try:
                sig = inspect.signature(self.broker.open_position)
                if "before_entry" in sig.parameters or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                ):
                    open_kwargs["before_entry"] = _assert_pre_send_gate
            except (TypeError, ValueError):
                pass

        try:
            exec_res = await self.broker.open_position(
                symbol,
                direction,
                **open_kwargs,
            )
        except EntryBlocked:
            if live:
                self.store.release_intent(analysis_id)
            raise
        except ExecutionUnknown as exc:
            # Keep the intent pending: the watcher reconciles it and never re-sends it.
            self.store.add_log(symbol, "RISK", f"Lệnh {direction} chưa rõ kết quả, chờ đối soát: {exc}", level="ERROR")
            raise EntryBlocked(str(exc), terminal=True) from exc
        except ExecutionError as exc:
            if live:
                self.store.finish_intent(analysis_id, "ABORTED", str(exc))
            self.store.add_log(symbol, "TRADER", f"Thực thi lệnh {direction} thất bại: {exc}", level="ERROR")
            raise EntryBlocked(str(exc), terminal=True) from exc
        except DataError:
            # The broker only lets a plain DataError escape from steps before the entry is sent.
            if live:
                self.store.release_intent(analysis_id)
            raise

        fill_entry = exec_res["fill_price"]
        fill_qty = exec_res["quantity"]
        fill_stop = exec_res["stop"]
        fill_target = exec_res["target"]
        fill_tp1 = exec_res["tp1"]
        margin = exec_res["margin"]
        entry_fee = exec_res["entry_fee"]
        actual_risk_amount = round(abs(fill_entry - fill_stop) * fill_qty, 2)
        try:
            regime_name = (payload.get("regime") or {}).get("regime")
            rr = checked_fill_rr(direction, fill_entry, fill_stop, fill_target, minimum_rr, regime_name)
        except ValueError:
            pass

        quality = signal_quality({**payload, "symbol": symbol, "id": analysis_id})
        strategy = decision.get("plan_id") or decision.get("trigger_kind") or "deterministic"

        persist_error = None
        try:
            pos = self.store.create_position({
                "analysis_id": analysis_id,
                "symbol": symbol,
                "direction": direction,
                "entry": fill_entry,
                "stop": fill_stop,
                "target": fill_target,
                "quantity": fill_qty,
                "margin": margin,
                "leverage": leverage,
                "entry_fee": entry_fee,
                "opened_at": opened_at,
                "confirmation_at": candle.end + 1,
                "confirmation_close": candle.close,
                "risk_reward": rr,
                "mark_event_at": mark_event_at,
                "risk_pct": risk_pct,
                "risk_amount": actual_risk_amount,
                "risk_profile": risk_profile,
                "planned_entry": planned_entry,
                "planned_rr": planned_rr,
                "tp1": fill_tp1,
                "initial_quantity": fill_qty,
                "initial_stop": fill_stop,
                "initial_margin": margin,
                "initial_risk_amount": actual_risk_amount,
                "strategy": strategy,
                "confidence_score": quality["score"],
                "confidence_label": quality["label"],
                "execution_mode": exec_res.get("execution_mode", self.broker.mode),
                "exchange_order_id": exec_res.get("exchange_order_id"),
                "sl_order_id": exec_res.get("sl_order_id"),
                "tp_order_id": exec_res.get("tp_order_id"),
                "tp1_order_id": exec_res.get("tp1_order_id"),
                "sleeve": sleeve_key,
            }, risk_pct=risk_pct, fee_bps=account["fee_bps"], force=force)
        except Exception as exc:
            persist_error = exc
            pos = None

        if pos is None and self.broker.mode != "paper":
            # The exchange fill already exists. Never silently lose ownership because SQLite
            # rejected/failed the insert: attempt a reduce-only rollback using this exact fill.
            orphan = {
                "id": analysis_id,
                "symbol": symbol,
                "direction": direction,
                "quantity": fill_qty,
                "sl_order_id": exec_res.get("sl_order_id"),
                "tp_order_id": exec_res.get("tp_order_id"),
                "tp1_order_id": exec_res.get("tp1_order_id"),
            }
            try:
                rollback = await self.broker.close_position(
                    orphan,
                    mark_price=fill_entry,
                    reason="UNPERSISTED_ENTRY",
                    fee_bps=account["fee_bps"],
                )
            except Exception as close_exc:
                detail = (
                    f"NGUY HIỂM: MARKET entry {analysis_id} đã khớp nhưng không lưu được vị thế "
                    f"vào SQLite và rollback thất bại: {close_exc}. Các lệnh Algo bảo vệ phải được giữ "
                    "nguyên và tài khoản cần được đối soát thủ công."
                )
                try:
                    self.store.add_log(symbol, "RISK", detail, level="ERROR")
                except Exception:
                    pass
                raise EntryBlocked(detail, terminal=True) from close_exc

            self.store.finish_intent(analysis_id, "ABORTED", "unpersisted entry rolled back")
            detail = (
                f"Entry {analysis_id} đã khớp nhưng SQLite không nhận vị thế; "
                f"đã gửi đóng khẩn theo khối lượng {fill_qty:g} tại {rollback.get('exit_price', fill_entry):g}"
            )
            if persist_error is not None:
                detail += f" · Lỗi lưu: {type(persist_error).__name__}"
            try:
                self.store.add_log(symbol, "RISK", detail, level="ERROR")
            except Exception:
                pass
            raise EntryBlocked(detail, terminal=True)

        if pos is None:
            if persist_error is not None:
                raise EntryBlocked(
                    f"Không lưu được vị thế Paper vào SQLite: {type(persist_error).__name__}",
                    terminal=True,
                ) from persist_error
            return None
        if live:
            self.store.finish_intent(analysis_id, "DONE")
        self.invalidate_cache()
        for warning in exec_res.get("warnings") or ():
            self.store.add_log(symbol, "EXECUTION", warning, level="WARN")
        profile_label = RISK_PROFILES.get(risk_profile, RISK_PROFILES["balanced"])["label"]
        self.store.add_log(
            symbol, "TRADER",
            f"[{self.broker.mode.upper()}] Mở {direction} · Nến 15m đóng {candle.close:g} · Entry {fill_entry:g} · "
            f"SL {fill_stop:g} · TP {fill_target:g} · R/R {rr:.2f} · Rủi ro {risk_pct:g}% ({actual_risk_amount:.2f} USDT · {profile_label}) · "
            f"Đòn bẩy {leverage:g}x · Ký quỹ {margin:.2f} USDT",
        )
        if self.telegram and settings:
            wallet_bal = await self._telegram_wallet_balance(refresh=True)
            await self.telegram.paper_trade_opened(
                settings, pos, record=record, mark_price=fill_entry, cash_after=wallet_bal,
            )
        return pos

    async def process_pending(self, settings, symbols=ANALYSIS_SYMBOLS):
        async with self._exec_lock:
            await self._process_pending(settings, symbols)

    async def _process_pending(self, settings, symbols=ANALYSIS_SYMBOLS):
        if self.broker.mode != "paper" and self._exchange_entries_blocked:
            return
        account = self.store.trader_account()
        if not account["auto_trade"] or account.get("kill_switch"):
            self._entry_checks.clear()
            return
        now = time.time_ns() // 1_000_000
        signals = self.store.recent_signals(100, since=now - 2 * ENTRY_INTERVAL_MS)
        cohort = {}
        for signal in signals:
            confirmation, expiry = signal["confirmation_at"], signal["expires_at"]
            if (signal["symbol"] in symbols and type(confirmation) is int
                    and type(expiry) is int and confirmation <= now < expiry
                    and confirmation >= ENTRY_INTERVAL_MS and confirmation % ENTRY_INTERVAL_MS == 0):
                cohort.setdefault(signal["symbol"], signal)
        active = {signal["id"] for signal in cohort.values()}
        saved = self.store.executions(list(active))
        self._entry_checks = {key: value for key, value in self._entry_checks.items() if key in active}
        open_symbols = {pos["symbol"] for pos in self.store.list_positions(status="OPEN")}
        traded_analyses = {pos["analysis_id"] for pos in self.store.list_positions()}
        for sym, signal in cohort.items():
            analysis_id = signal["id"]
            previous = self._entry_checks.get(analysis_id)
            if (sym in open_symbols or analysis_id in traded_analyses or (previous and previous[1])
                    or saved.get(analysis_id, {}).get("terminal")):
                continue
            try:
                await self._open_from_analysis(analysis_id, settings=settings)
            except (ValueError, KeyError, TypeError, OverflowError) as exc:
                issue = str(exc) if isinstance(exc, ValueError) else "Dữ liệu giá live sai định dạng"
                if not previous or previous[0] != issue:
                    self.store.save_entry_check(analysis_id, issue, isinstance(exc, EntryBlocked) and exc.terminal)
                    self.store.add_log(signal["symbol"], "TRADER", f"Chưa mở lệnh · {issue}", level="WARN")
                    self.invalidate_cache()
                self._entry_checks[analysis_id] = (issue, isinstance(exc, EntryBlocked) and exc.terminal)

    async def _handle_tp1_hit(self, pos, settings=None, *, move_stop=True):
        if pos.get("tp1") is None or pos.get("tp1_hit"):
            return None
        qty = float(pos["quantity"])
        account = self.store.trader_account()
        old_stop = float(pos["stop"])
        tp1_fill = float(pos["tp1"])
        if self.broker.mode != "paper":
            # A mark-price crossing is only a trigger hint, never proof of an exchange fill.
            try:
                settlement = await self.broker.confirm_tp1_fill(pos, fee_bps=account["fee_bps"])
            except ExecutionError as exc:
                self.store.add_log(
                    pos["symbol"], "TRADER",
                    f"Chưa ghi nhận TP1 vì chưa đối soát được khớp lệnh thật: {exc}",
                    level="WARN",
                )
                return None
            if settlement is None:
                return None
            closed_qty = round(min(float(settlement["closed_qty"]), qty), 8)
            tp1_fill = float(settlement["fill_price"])
            tp1_exit_fee = float(settlement["exit_fee"])
        else:
            closed_qty = round(qty * TP1_CLOSE_RATIO, 8)
            tp1_exit_fee = 0.0
        remaining_qty = round(qty - closed_qty, 8)
        if closed_qty <= 0 or remaining_qty <= 0:
            self.store.add_log(
                pos["symbol"], "TRADER",
                f"TP1 fill không hợp lệ: closed={closed_qty:g}, remaining={remaining_qty:g}",
                level="ERROR",
            )
            return None

        fee_rate = account["fee_bps"] / 10_000.0
        sign = 1 if pos["direction"] == "LONG" else -1
        closed_margin = round(float(pos["margin"]) * (closed_qty / qty), 2)
        remaining_margin = round(float(pos["margin"]) - closed_margin, 2)
        gross = sign * (tp1_fill - float(pos["entry"])) * closed_qty
        if self.broker.mode == "paper":
            tp1_exit_fee = tp1_fill * closed_qty * fee_rate
        cash_return = max(0.0, closed_margin + gross - tp1_exit_fee)
        entry_fee_part = float(pos["entry_fee"]) * (closed_qty / qty)
        tp1_realized_pnl = cash_return - closed_margin - entry_fee_part

        # Stage 1 after TP1: move SL into profit-lock zone (40% of Entry->TP1) with safe buffer.
        # Paper applies immediately; testnet/live only update the ledger after Binance verifies the new SL.
        target_stop = tp1_profit_lock_stop(pos, mark=pos.get("mark_price"))
        if sign * (target_stop - old_stop) <= 0:
            target_stop = old_stop
        new_stop = target_stop if self.broker.mode == "paper" else old_stop
        new_sl_order_id = None
        move_warnings = []
        if self.broker.mode != "paper" and move_stop and target_stop != old_stop:
            self._exchange_checks[("stop", pos["id"])] = time.monotonic()
            try:
                moved = await self.broker.move_stop(pos, target_stop)
                new_stop = float(moved["stop"])
                new_sl_order_id = moved.get("sl_order_id")
                move_warnings.extend(moved.get("warnings") or [])
            except DataError as exc:
                # If profit-lock stop was too close to current mark (-2021), fall back to Entry (breakeven).
                entry_val = float(pos["entry"])
                if target_stop != entry_val and sign * (entry_val - old_stop) > 0:
                    try:
                        moved = await self.broker.move_stop(pos, entry_val)
                        new_stop = float(moved["stop"])
                        new_sl_order_id = moved.get("sl_order_id")
                        move_warnings.extend(moved.get("warnings") or [])
                    except DataError as exc2:
                        move_warnings.append(f"Không dời được SL khóa lãi/hòa vốn; giữ SL cũ {old_stop:g}: {exc2}")
                else:
                    move_warnings.append(f"Không dời được SL khóa lãi; giữ SL cũ {old_stop:g}: {exc}")

        remaining_risk_amount = (
            0.0 if sign * (new_stop - float(pos["entry"])) >= 0
            else round(abs(float(pos["entry"]) - new_stop) * remaining_qty, 2)
        )
        now_ms = time.time_ns() // 1_000_000
        mark_at = pos.get("mark_event_at_live")
        hit_at = int(mark_at) if isinstance(mark_at, int) and mark_at >= int(pos["opened_at"]) else now_ms
        updated = self.store.apply_tp1_partial_close(
            pos["id"],
            tp1_price=tp1_fill,
            closed_qty=closed_qty,
            remaining_qty=remaining_qty,
            remaining_margin=remaining_margin,
            new_stop=new_stop,
            remaining_risk_amount=remaining_risk_amount,
            tp1_exit_fee=tp1_exit_fee,
            tp1_realized_pnl=tp1_realized_pnl,
            cash_return=cash_return,
            hit_at=hit_at,
        )
        if updated is None:
            return None
        if new_sl_order_id:
            self.store.update_position_orders(pos["id"], sl_order_id=new_sl_order_id)
            updated = self.store.get_position(pos["id"])
        self.invalidate_cache()
        self.store.add_log(
            pos["symbol"], "TRADER",
            f"TP1 khớp {pos['direction']} · Chốt {closed_qty:g} @ {tp1_fill:g} "
            f"(PnL {tp1_realized_pnl:+.2f} USDT) · SL {old_stop:g} → {new_stop:g} · Còn {remaining_qty:g}",
        )
        for warning in move_warnings:
            self.store.add_log(pos["symbol"], "RISK", warning, level="WARN")
        if self.telegram and settings:
            wallet_bal = await self._telegram_wallet_balance(refresh=True)
            await self.telegram.tp1_hit(
                settings,
                updated,
                closed_qty=closed_qty,
                tp1_price=tp1_fill,
                tp1_realized_pnl=tp1_realized_pnl,
                tp1_exit_fee=tp1_exit_fee,
                old_stop=old_stop,
                new_stop=new_stop,
                cash_after=wallet_bal,
            )
        return updated

    async def close_position(
        self, pos_id: str, exit_price: float | None = None,
        reason: str = "MANUAL", settings=None,
        *, trigger_analysis_id: str | None = None, trigger_note: str | None = None,
    ):
        async with self._exec_lock:
            return await self._close_position(
                pos_id, exit_price=exit_price, reason=reason, settings=settings,
                trigger_analysis_id=trigger_analysis_id, trigger_note=trigger_note,
            )

    async def _close_position(
        self, pos_id: str, exit_price: float | None = None,
        reason: str = "MANUAL", settings=None,
        *, trigger_analysis_id: str | None = None, trigger_note: str | None = None,
    ):
        pos = self.store.get_position(pos_id)
        if not pos or pos["status"] != "OPEN":
            raise ValueError("Không tìm thấy vị thế đang mở")
        pos = await self._book_filled_tp1(pos, settings=settings)
        account = self.store.trader_account()
        fee_rate = account["fee_bps"] / 10_000.0
        ref_price = exit_price if exit_price is not None else await self.mark_price(pos["symbol"])
        close_res = {}
        if self.broker.mode != "paper" or exit_price is None:
            close_res = await self.broker.close_position(
                pos,
                mark_price=ref_price,
                reason=reason,
                fee_bps=account["fee_bps"],
            )
            price = close_res["exit_price"]
            final_exit_fee = close_res["exit_fee"]
            for warning in close_res.get("warnings") or ():
                self.store.add_log(pos["symbol"], "EXECUTION", warning, level="WARN")
        else:
            price = ref_price
            final_exit_fee = price * pos["quantity"] * fee_rate
        sign = 1 if pos["direction"] == "LONG" else -1
        gross = sign * (price - pos["entry"]) * pos["quantity"]
        gross = close_res.get("gross_pnl", gross)
        returned = max(0.0, pos["margin"] + gross - final_exit_fee)
        tp1_cash_return = float(pos.get("tp1_cash_return") or 0.0)
        tp1_exit_fee = float(pos.get("tp1_exit_fee") or 0.0)
        initial_margin = float(pos.get("initial_margin") if pos.get("initial_margin") is not None else pos["margin"])
        total_exit_fee = tp1_exit_fee + final_exit_fee
        realized = (tp1_cash_return + returned) - initial_margin - pos["entry_fee"]
        closed = self.store.close_position(
            pos_id, price, total_exit_fee, realized, reason, returned,
            close_analysis_id=trigger_analysis_id, close_note=trigger_note,
        )
        if closed is None:
            raise ValueError("Vị thế đã được đóng")
        realized = closed["realized_pnl"]
        self.invalidate_cache()
        risk_info = (
            f" · Rủi ro {pos['risk_pct']:g}% ({pos['risk_amount']:.2f} USDT)"
            if pos.get("risk_pct") is not None and pos.get("risk_amount") is not None
            else ""
        )
        note_info = f" · {trigger_note}" if trigger_note else ""
        self.store.add_log(
            pos["symbol"], "TRADER",
            f"Đóng lệnh {pos['direction']} ({reason}) · Entry {pos['entry']:g} → Exit {price:g} · "
            f"Đòn bẩy {pos['leverage']:g}x{risk_info} · Lãi/Lỗ: {realized:+.2f} USDT{note_info}",
            level="WARN" if reason in ("SL", "REGIME_DISLOCATED", "OPPOSITE_SIGNAL", "KILL_SWITCH") else "INFO",
        )
        if self.telegram and settings:
            wallet_bal = await self._telegram_wallet_balance(refresh=True)
            await self.telegram.paper_trade_closed(settings, closed, cash_after=wallet_bal)
        return closed

    async def _evaluate_position_intervention(self, pos, settings=None):
        if settings is not None and not getattr(settings, "auto_manage_open_positions", True):
            return None

        symbol = pos["symbol"]
        latest = self.store.latest_analysis(symbol)
        if latest and latest["id"] != pos["analysis_id"]:
            regime_info = latest["payload"].get("regime") or {}
            if regime_info.get("regime") == "DISLOCATED":
                snap_as_of = (latest["payload"].get("snapshot") or {}).get("as_of")
                has_as_of = type(snap_as_of) is int and snap_as_of > 0
                analysis_ts = snap_as_of if has_as_of else latest["created_at"]
                if analysis_ts > pos["opened_at"]:
                    mark_at = pos.get("mark_event_at_live")
                    if has_as_of and type(mark_at) is int and mark_at >= analysis_ts - STALE_MS:
                        ref_now = mark_at
                    elif has_as_of and self.binance is not None:
                        try:
                            ref_now = await self.binance.clock()
                        except DataError:
                            ref_now = time.time_ns() // 1_000_000
                    else:
                        ref_now = time.time_ns() // 1_000_000
                    if ref_now - analysis_ts <= DISLOCATED_MAX_AGE_MS:
                        reasons = "; ".join(regime_info.get("reasons") or ()) or "Regime thị trường chuyển DISLOCATED"
                        closed = await self._close_position(
                            pos["id"], pos["mark_price"], "REGIME_DISLOCATED",
                            settings=settings, trigger_analysis_id=latest["id"], trigger_note=reasons,
                        )
                        self._exit_checks = {k: v for k, v in self._exit_checks.items() if k[0] != pos["id"]}
                        return closed

        if self.binance is None:
            return None

        signals = self.store.recent_symbol_signals(symbol, limit=10)
        opp_signals = [
            sig for sig in signals
            if sig["id"] != pos["analysis_id"]
            and sig["direction"] != pos["direction"]
            and type(sig.get("confirmation_at")) is int
            and type(sig.get("expires_at")) is int
            and sig["confirmation_at"] >= ENTRY_INTERVAL_MS
            and sig["confirmation_at"] % ENTRY_INTERVAL_MS == 0
            and sig["expires_at"] > sig["confirmation_at"]
            and sig["confirmation_at"] > pos["opened_at"]
        ]
        if not opp_signals:
            return None

        saved = self.store.executions([sig["id"] for sig in opp_signals])
        mark_at = pos.get("mark_event_at_live")
        approx_now = mark_at if type(mark_at) is int else (time.time_ns() // 1_000_000)

        candidate = None
        for sig in opp_signals:
            if approx_now < sig["confirmation_at"] - 2_000 or approx_now >= sig["expires_at"] + 5_000:
                continue
            if saved.get(sig["id"], {}).get("terminal"):
                continue
            if (self._exit_checks.get((pos["id"], sig["id"])) or (None, False))[1]:
                continue
            candidate = sig
            break

        if candidate is None:
            return None

        record = self.store.get(candidate["id"])
        if not record:
            return None

        try:
            fill, candle, _ = await self._confirm_opposite_exit(record, record["payload"].get("decision") or {})
        except (EntryBlocked, ValueError, KeyError, TypeError, OverflowError, DataError) as exc:
            terminal = isinstance(exc, EntryBlocked) and exc.terminal
            issue = str(exc) if isinstance(exc, ValueError) else "Dữ liệu giá live sai định dạng"
            key = (pos["id"], candidate["id"])
            prev = self._exit_checks.get(key)
            if not prev or prev[0] != issue:
                if terminal:
                    self.store.save_entry_check(candidate["id"], issue, True)
                self.store.add_log(
                    symbol, "TRADER",
                    f"Chưa đóng lệnh theo tín hiệu ngược chiều · {issue}",
                    level="WARN" if terminal else "INFO",
                )
                self.invalidate_cache()
            self._exit_checks[key] = (issue, terminal)
            return None

        skip_note = f"Đã dùng để đóng vị thế {pos['direction']} ({pos['id'][:8]}) — không tự đảo chiều"
        for sig in opp_signals:
            if sig["id"] == candidate["id"] or (
                sig["direction"] == candidate["direction"]
                and sig["confirmation_at"] == candidate["confirmation_at"]
            ):
                self.store.save_entry_check(sig["id"], skip_note, True)

        note = f"Tín hiệu ngược chiều {candidate['direction']} ({candidate['id'][:8]}) xác nhận nến 15m đóng {candle.close:g}"
        closed = await self._close_position(
            pos["id"], fill, "OPPOSITE_SIGNAL",
            settings=settings, trigger_analysis_id=candidate["id"], trigger_note=note,
        )
        self._exit_checks = {k: v for k, v in self._exit_checks.items() if k[0] != pos["id"]}
        return closed

    async def value_position(self, pos):
        try:
            quote = await self.live_quotes.mark_quote(pos["symbol"])
            mark = quote["mark_price"]
            event_at = quote["event_at"]
        except (DataError, KeyError, TypeError, ValueError):
            return {**pos, "mark_price": None, "unrealized_pnl": None,
                    "price_pnl": None, "roe_pct": None}
        sign = 1 if pos["direction"] == "LONG" else -1
        gross = sign * (mark - pos["entry"]) * pos["quantity"]
        init_qty = pos.get("initial_quantity") or pos["quantity"]
        rem_entry_fee = (
            pos["entry_fee"] * (pos["quantity"] / init_qty)
            if (pos.get("tp1_hit") and init_qty > 0)
            else pos["entry_fee"]
        )
        net = gross - rem_entry_fee
        return {**pos, "mark_price": mark, "mark_event_at_live": event_at, "price_pnl": gross,
                "unrealized_pnl": net, "roe_pct": net / pos["margin"] * 100 if pos["margin"] else 0.0}

    async def value_open_positions(self):
        open_positions = self.store.list_positions(status="OPEN")
        return [await self.value_position(pos) for pos in open_positions]

    async def sync_positions(self, settings=None):
        async with self._exec_lock:
            return await self._sync_positions(settings=settings)

    async def _sync_positions(self, settings=None):
        try:
            await self._resolve_pending_intents()
        except Exception as exc:
            self._report_once(("intent", "all"), "SYSTEM", f"Đối soát lệnh chờ lỗi: {exc}")
        open_positions = self.store.list_positions(status="OPEN")
        closed_events = []
        enriched = []
        for raw in open_positions:
            try:
                pos, closed = await self._sync_position(raw, settings=settings)
            except Exception as exc:
                # One failing symbol must not stop protection of the others.
                self._report_once(("sync", raw["id"]), raw["symbol"], f"Lỗi quản lý vị thế {raw['symbol']}: {exc}")
                pos, closed = await self.value_position(self.store.get_position(raw["id"])), None
                if pos["status"] != "OPEN":
                    pos = None
            if closed is not None:
                closed_events.append(closed)
            elif pos is not None:
                enriched.append(pos)
        open_ids = {p["id"] for p in enriched}
        self._exit_checks = {k: v for k, v in self._exit_checks.items() if k[0] in open_ids}
        return enriched, closed_events

    async def _sync_position(self, raw, settings=None):
        """Manage one open position. Returns (still_open_position, closed_position)."""
        pos = await self.value_position(raw)
        mark = pos["mark_price"]
        if mark is None:
            return pos, None
        sign = 1 if pos["direction"] == "LONG" else -1
        if mark <= pos["stop"] if sign > 0 else mark >= pos["stop"]:
            return None, await self._close_position(pos["id"], mark, "SL", settings=settings)
        if mark >= pos["target"] if sign > 0 else mark <= pos["target"]:
            return None, await self._close_position(pos["id"], pos["target"], "TP", settings=settings)
        if pos.get("tp1") is not None and not pos.get("tp1_hit"):
            hit_tp1 = mark >= pos["tp1"] if sign > 0 else mark <= pos["tp1"]
            # On an exchange the TP1 can fill on a wick the mark feed never shows, so also poll.
            poll = self.broker.mode != "paper" and pos.get("tp1_order_id") and self._due(("tp1", pos["id"]))
            if hit_tp1 or poll:
                updated = await self._handle_tp1_hit(pos, settings=settings)
                if updated is not None:
                    gross = sign * (mark - updated["entry"]) * updated["quantity"]
                    init_qty = updated.get("initial_quantity") or updated["quantity"]
                    rem_entry_fee = updated["entry_fee"] * (updated["quantity"] / init_qty) if init_qty > 0 else updated["entry_fee"]
                    net = gross - rem_entry_fee
                    pos = {
                        **updated,
                        "mark_price": mark,
                        "mark_event_at_live": pos.get("mark_event_at_live"),
                        "price_pnl": gross,
                        "unrealized_pnl": net,
                        "roe_pct": net / updated["margin"] * 100 if updated["margin"] else 0.0,
                    }
        pos, closed = await self._retry_breakeven(pos, mark, settings=settings)
        if closed is not None:
            return None, closed
        pos = await self._maybe_trail_stop_to_tp1(pos, mark, settings=settings)
        closed = await self._evaluate_position_intervention(pos, settings=settings)
        return (None, closed) if closed is not None else (pos, None)

    async def _build_state(self, open_positions, closed_now=()):
        account = self.store.trader_account()
        broker_mode = getattr(self.broker, "mode", "paper")
        is_exchange = broker_mode != "paper"
        closed_positions = self.store.list_positions(status="CLOSED", limit=50)
        used_margin = sum(p["margin"] for p in open_positions)
        missing_price_symbols = [p["symbol"] for p in open_positions if p.get("mark_price") is None]
        valuation_complete = len(missing_price_symbols) == 0
        now = time.time_ns() // 1_000_000
        history = self.store.closed_stats(now)
        exchange_wallet = self._exchange_wallet if is_exchange else None
        effective_account = account
        if is_exchange:
            if exchange_wallet is not None:
                wallet_bal = float(exchange_wallet["wallet"])
                avail_bal = float(exchange_wallet["available"])
                effective_account = {
                    **account,
                    "cash": avail_bal,
                    "initial_capital": wallet_bal if wallet_bal > 0 else account["initial_capital"],
                }
                if valuation_complete:
                    unrealized_total = sum(p["unrealized_pnl"] for p in open_positions)
                    equity = wallet_bal + unrealized_total
                    total_return_pct = (history["realized_pnl"] / wallet_bal) * 100.0 if wallet_bal > 0 else 0.0
                    valuation_at = exchange_wallet.get("as_of") or now
                else:
                    unrealized_total = None
                    equity = None
                    total_return_pct = None
                    valuation_at = None
                summary_cash = avail_bal
            else:
                unrealized_total = sum(p["unrealized_pnl"] for p in open_positions) if valuation_complete else None
                equity = None
                total_return_pct = None
                valuation_at = None
                summary_cash = None
        else:
            if valuation_complete:
                unrealized_total = sum(p["unrealized_pnl"] for p in open_positions)
                equity = account["cash"] + used_margin + sum(p["price_pnl"] for p in open_positions)
                total_return_pct = ((equity / account["initial_capital"]) - 1.0) * 100.0 if account["initial_capital"] > 0 else 0.0
                valuation_at = max(
                    (p.get("mark_event_at_live") for p in open_positions if p.get("mark_event_at_live") is not None),
                    default=now,
                )
            else:
                unrealized_total = None
                equity = None
                total_return_pct = None
                valuation_at = None
            summary_cash = account["cash"]
        count = history["closed_count"]
        win_rate = history["wins"] / count * 100 if count else None
        circuit_breaker = evaluate_circuit_breaker(effective_account, open_positions, closed_stats=history, now_ms=now)
        sleeves_cfg = self.store.get_sleeves() if hasattr(self.store, "get_sleeves") else None
        sleeve_closed_agg = (
            self.store.sleeve_closed_stats(now)
            if hasattr(self.store, "sleeve_closed_stats") else None
        )
        sleeves_summary = {
            **compute_sleeve_metrics(
                sleeves_cfg, effective_account, open_positions,
                closed_positions=None if sleeve_closed_agg is not None else closed_positions,
                closed_agg=sleeve_closed_agg,
                now_ms=now,
            ),
            "configured": sleeves_cfg is not None,
        }
        all_closed_metrics = (
            self.store.closed_positions_for_metrics()
            if hasattr(self.store, "closed_positions_for_metrics") else closed_positions
        )
        period_times = [
            t for p in (*all_closed_metrics, *open_positions)
            for t in (p.get("opened_at"), p.get("closed_at"))
            if isinstance(t, int) and t > 0
        ]
        period_start = min(period_times) if period_times else None
        btc_base = (
            btc_baseline_return(self.archive, start_ms=period_start, now_ms=now)
            if self.archive is not None else None
        )
        quant_metrics = compute_quant_metrics(
            effective_account["initial_capital"],
            equity,
            all_closed_metrics,
            btc_baseline_return_pct=btc_base,
            valuation_complete=valuation_complete and (equity is not None),
        )
        portfolio_risk_state = None
        if self.archive is not None:
            active_syms = active_sleeve_symbols(sleeves_cfg) if sleeves_cfg else ANALYSIS_SYMBOLS
            open_syms = [p["symbol"] for p in open_positions if p.get("symbol")]
            pr = evaluate_portfolio_risk(
                self.archive,
                active_syms,
                correlation_symbols=open_syms,
                open_positions=open_positions,
                now_ms=now,
            )
            portfolio_risk_state = {
                "version": pr["version"],
                "risk_multiplier": pr["risk_multiplier"],
                "block_speculative": pr["block_speculative"],
                "reasons": pr["reasons"],
                "turbulence": pr["turbulence"],
                "top_correlated_pairs": pr["top_correlated_pairs"],
            }

        live_prices = {p["symbol"]: p.get("mark_price") for p in open_positions if p.get("mark_price") is not None}
        live_health = None
        if hasattr(self.live_quotes, "snapshot"):
            snap = self.live_quotes.snapshot()
            live_health = snap.get("health")
            for q in snap.get("quotes") or ():
                if q.get("status") == "live" and q.get("mark_price") is not None:
                    live_prices[q["symbol"]] = float(q["mark_price"])

        recent_signals = []
        signals = self.store.recent_signals(15)
        executions = self.store.executions([sig["id"] for sig in signals])
        for sig in signals:
            mark = live_prices.get(sig["symbol"])
            live_rr = None
            if mark is not None and sig.get("stop") and sig.get("target"):
                sign = 1 if sig["direction"] == "LONG" else -1
                risk = sign * (mark - float(sig["stop"]))
                reward = sign * (float(sig["target"]) - mark)
                if risk > 0 and reward > 0:
                    live_rr = round(reward / risk, 2)
            recent_signals.append({**sig, "execution": executions.get(sig["id"]), "mark_price": mark, "live_rr": live_rr})

        has_creds = bool(
            getattr(getattr(self.broker, "binance", None), "has_credentials", lambda: False)()
        ) if is_exchange else False
        return {
            "mode": broker_mode,
            "entries_enabled": bool(getattr(self.broker, "entries_enabled", True)),
            "entries_blocked": bool(self._exchange_entries_blocked) if is_exchange else False,
            "credentials_configured": has_creds,
            "user_stream_connected": bool(self._exchange_stream_connected) if is_exchange else None,
            "kill_switch": bool(account.get("kill_switch")),
            "kill_switch_reason": account.get("kill_switch_reason"),
            "live_health": live_health,
            "exchange_wallet": exchange_wallet,
            "account": effective_account,
            "circuit_breaker": circuit_breaker,
            "sleeves": sleeves_summary,
            "quant_metrics": quant_metrics,
            "portfolio_risk": portfolio_risk_state,
            "live_prices": live_prices,
            "summary": {
                "equity": equity,
                "cash": summary_cash,
                "used_margin": used_margin,
                "unrealized_pnl": unrealized_total,
                "realized_pnl": history["realized_pnl"],
                "total_return_pct": total_return_pct,
                "valuation_complete": valuation_complete,
                "valuation_at": valuation_at,
                "missing_price_symbols": missing_price_symbols,
                "open_count": len(open_positions),
                "closed_count": count,
                "win_rate_pct": win_rate,
            },
            "open_positions": open_positions,
            "closed_positions": closed_positions,
            "recent_signals": recent_signals,
            "closed_now": list(closed_now),
        }

    async def publish_state(self, closed_now=()):
        async with self._state_lock:
            open_positions = await self.value_open_positions()
            payload = await self._build_state(open_positions, closed_now=closed_now)
            self._cached_state = payload
            self._cached_at = time.monotonic()
            return payload

    async def state(self, settings=None, *, execute: bool = False, max_age: float = 0.0):
        """Return trader state. Read-only by default; execution belongs to the background worker."""
        if execute:
            async with self._exec_lock:
                if settings is not None:
                    try:
                        await self._process_pending(settings)
                    except Exception:
                        pass
                open_positions, closed_now = await self._sync_positions(settings=settings)
            async with self._state_lock:
                payload = await self._build_state(open_positions, closed_now=closed_now)
                self._cached_state = payload
                self._cached_at = time.monotonic()
                return payload

        if max_age > 0 and self._cached_state is not None and (time.monotonic() - self._cached_at) <= max_age:
            return self._cached_state

        async with self._state_lock:
            if max_age > 0 and self._cached_state is not None and (time.monotonic() - self._cached_at) <= max_age:
                return self._cached_state
            open_positions = await self.value_open_positions()
            payload = await self._build_state(open_positions, closed_now=())
            self._cached_state = payload
            self._cached_at = time.monotonic()
            return payload
