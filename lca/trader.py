import asyncio
from html import escape
from math import isfinite
import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .binance import ANALYSIS_SYMBOLS, INTERVALS, DataError
from .decision import MIN_AUTO_TRADE_RR, checked_fill_rr, evaluate_confirmation_candle
from .indicators import normalize
from .live import STALE_MS
from .notifications import _fmt_price
from .risk import evaluate_circuit_breaker, evaluate_trade_intent

ENTRY_INTERVAL_MS = INTERVALS["15m"]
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


def decide_sizing(payload: dict, decision: dict, account: dict | None = None) -> tuple[float, float]:
    """Tự quyết định % rủi ro và đòn bẩy bằng Deterministic Risk Engine (Decimal)."""
    probe_account = {"cash": 1000.0, "fee_bps": 5.0, **(account or {})}
    verdict = evaluate_trade_intent(payload or {}, decision, probe_account)
    return verdict["risk_pct"], verdict["leverage"]


class Trader:
    def __init__(self, binance, store, telegram=None, *, live_quotes):
        self.binance = binance
        self.store = store
        self.telegram = telegram
        self.live_quotes = live_quotes
        self._entry_checks = {}
        self._exec_lock = asyncio.Lock()
        self._state_lock = asyncio.Lock()
        self._cached_state = None
        self._cached_at = 0.0

    def invalidate_cache(self):
        self._cached_state = None
        self._cached_at = 0.0

    async def configure(self, req: TraderConfigRequest, settings=None):
        async with self._exec_lock:
            defaults = RISK_PROFILES.get(req.risk_profile, {})
            updated = self.store.configure_trader_account(
                req.initial_capital, req.auto_trade, req.reset_wallet, req.risk_profile,
                req.max_risk_pct or defaults.get("max_risk_pct"),
                req.max_leverage or defaults.get("max_leverage"),
            )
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
                    f"🤖 Tự động vào lệnh theo AI: {auto_text}"
                    f"</blockquote>"
                )
                await self.telegram.publish(settings, "TRADER", f"config-{int(time.time())}", msg, parse_mode="HTML", channel="trader")
            return updated

    async def mark_price(self, symbol: str) -> float:
        return (await self.live_quotes.mark_quote(symbol))["mark_price"]

    async def confirmed_fill(self, record, decision, minimum_rr):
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
            attempts = record["payload"].get("attempts") or []
            plan_id = (attempts[-1].get("analyst") or {}).get("plan_id") if attempts else None
            kind = {f"{direction.lower()}-{name}": name for name in ("breakout", "retest", "pullback")}.get(plan_id)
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

        # Kiểm tra vô hiệu hóa nếu giá live đã chạm SL
        if (fill <= stop if sign > 0 else fill >= stop):
            raise EntryBlocked(f"Giá live {fill:g} đã chạm mức dừng lỗ/vô hiệu hóa {stop:g}", terminal=True)

        if kind == "breakout":
            if sign * (fill - trigger) < 0:
                raise EntryBlocked(f"Đang chờ giá live chạm mức phá vỡ {trigger:g} (hiện {fill:g})")
        else:
            if sign * (fill - hold_level) < 0:
                raise EntryBlocked(f"Đang chờ giá live vào vùng kích hoạt {trigger:g} (hiện {fill:g})")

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
        account = self.store.trader_account()
        if account["cash"] <= 0:
            raise ValueError("Vốn khả dụng không đủ để mở lệnh mới")

        open_positions = self.store.list_positions(status="OPEN")
        if {p["id"] for p in open_positions} != {p["id"] for p in valued}:
            raise EntryBlocked("Danh sách vị thế vừa thay đổi, cần kiểm tra lại")
        if any(opened_at - p["mark_event_at_live"] > STALE_MS for p in valued):
            raise EntryBlocked("Mark price của vị thế đang mở đã cũ")
        history = self.store.closed_stats(opened_at)
        risk_check = evaluate_trade_intent(
            payload,
            {**decision, "entry": entry, "stop": stop, "target": target, "risk_reward": rr},
            account,
            open_positions=valued,
            closed_stats=history,
            minimum_rr=minimum_rr,
            now_ms=opened_at,
        )
        if not risk_check["approved"]:
            reason_text = "; ".join(risk_check["reasons"])
            self.store.add_log(symbol, "RISK", f"Risk Engine chặn lệnh {direction}: {reason_text}", level="WARN")
            raise EntryBlocked(f"Risk Engine chặn lệnh: {reason_text}", terminal=True)

        risk_pct = risk_check["risk_pct"]
        leverage = risk_check["leverage"]
        quantity = risk_check["quantity"]
        margin = risk_check["margin"]
        entry_fee = risk_check["entry_fee"]
        actual_risk_amount = risk_check["risk_amount"]
        risk_profile = account.get("risk_profile") or "balanced"

        pos = self.store.create_position({
            "analysis_id": analysis_id,
            "symbol": symbol,
            "direction": direction,
            "entry": entry,
            "stop": stop,
            "target": target,
            "quantity": quantity,
            "margin": margin,
            "leverage": leverage,
            "entry_fee": entry_fee,
            "opened_at": opened_at,
            "confirmation_at": candle.end + 1,
            "confirmation_close": candle.close,
            "risk_reward": rr,
            "mark_event_at": mark_event_at,
            "risk_pct": risk_pct,
            "risk_amount": round(actual_risk_amount, 2),
            "risk_profile": risk_profile,
        }, risk_pct=risk_pct, fee_bps=account["fee_bps"], force=force)
        if pos is None:
            return None
        self.invalidate_cache()
        profile_label = RISK_PROFILES.get(risk_profile, RISK_PROFILES["balanced"])["label"]
        self.store.add_log(
            symbol, "TRADER",
            f"Mở lệnh {direction} theo giá live · Nến 15m đóng {candle.close:g} · Entry {entry:g} · "
            f"SL {stop:g} · TP {target:g} · R/R {rr:.2f} · Rủi ro {risk_pct:g}% ({actual_risk_amount:.2f} USDT · {profile_label}) · "
            f"Đòn bẩy {leverage:g}x · Ký quỹ {margin:.2f} USDT · Phân tích {analysis_id}",
        )
        if self.telegram and settings:
            badge = "🟢 MUA (LONG)" if direction == "LONG" else "🔴 BÁN (SHORT)"
            msg = (
                f"🤖 <b>TRADER ĐÃ VÀO LỆNH (PAPER)</b>\n"
                f"🪙 <b>{escape(symbol)}</b> — {badge}\n"
                f"<blockquote>"
                f"🎯 Entry thực tế: <code>{_fmt_price(entry)}</code> · R/R: <code>{rr:.4f}</code>\n"
                f"🛑 SL: <code>{_fmt_price(stop)}</code>\n"
                f"🏆 TP: <code>{_fmt_price(target)}</code>\n"
                f"🛡 Quản lý vốn: Rủi ro <code>{risk_pct:g}%</code> · Đòn bẩy <code>{leverage:g}x</code>\n"
                f"📦 Khối lượng: <code>{quantity:.6g}</code> · Ký quỹ: <code>{margin:,.2f} USDT</code>"
                f"</blockquote>"
            )
            await self.telegram.publish(settings, symbol, pos["id"], msg, parse_mode="HTML", channel="trader")
        return pos

    async def process_pending(self, settings, symbols=ANALYSIS_SYMBOLS):
        async with self._exec_lock:
            await self._process_pending(settings, symbols)

    async def _process_pending(self, settings, symbols=ANALYSIS_SYMBOLS):
        if not self.store.trader_account()["auto_trade"]:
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
                # Tín hiệu chờ nến kế tiếp không che mất tín hiệu vừa đến kỳ xác nhận.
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

    async def close_position(self, pos_id: str, exit_price: float | None = None,
                             reason: str = "MANUAL", settings=None):
        async with self._exec_lock:
            return await self._close_position(pos_id, exit_price=exit_price, reason=reason, settings=settings)

    async def _close_position(self, pos_id: str, exit_price: float | None = None,
                              reason: str = "MANUAL", settings=None):
        pos = self.store.get_position(pos_id)
        if not pos or pos["status"] != "OPEN":
            raise ValueError("Không tìm thấy vị thế đang mở")
        price = exit_price if exit_price is not None else await self.mark_price(pos["symbol"])
        account = self.store.trader_account()
        fee_rate = account["fee_bps"] / 10_000.0
        sign = 1 if pos["direction"] == "LONG" else -1
        gross = sign * (price - pos["entry"]) * pos["quantity"]
        exit_fee = price * pos["quantity"] * fee_rate
        returned = max(0.0, pos["margin"] + gross - exit_fee)
        realized = returned - pos["margin"] - pos["entry_fee"]
        closed = self.store.close_position(pos_id, price, exit_fee, realized, reason, returned)
        if closed is None:
            raise ValueError("Vị thế đã được đóng")
        realized = closed["realized_pnl"]
        self.invalidate_cache()
        risk_info = (
            f" · Rủi ro {pos['risk_pct']:g}% ({pos['risk_amount']:.2f} USDT)"
            if pos.get("risk_pct") is not None and pos.get("risk_amount") is not None
            else ""
        )
        self.store.add_log(
            pos["symbol"], "TRADER",
            f"Đóng lệnh {pos['direction']} ({reason}) · Entry {pos['entry']:g} → Exit {price:g} · "
            f"Đòn bẩy {pos['leverage']:g}x{risk_info} · Lãi/Lỗ: {realized:+.2f} USDT",
            level="WARN" if reason == "SL" else "INFO",
        )
        if self.telegram and settings:
            icon = "🏆 CHỐT LỜI (TP)" if reason == "TP" else "🛑 CẮT LỖ (SL)" if reason == "SL" else "⚪ ĐÓNG LỆNH THỦ CÔNG"
            pnl_icon = "🟢" if realized >= 0 else "🔴"
            msg = (
                f"{icon} (PAPER) — <b>{escape(pos['symbol'])} ({pos['direction']})</b>\n"
                f"<blockquote>"
                f"🎯 Entry: <code>{_fmt_price(pos['entry'])}</code> → Exit: <code>{_fmt_price(price)}</code>\n"
                f"{pnl_icon} <b>Lãi/Lỗ ròng:</b> <code>{realized:+,.2f} USDT</code>\n"
                f"💼 Vốn khả dụng mới: <code>{self.store.trader_account()['cash']:,.2f} USDT</code>"
                f"</blockquote>"
            )
            await self.telegram.publish(settings, pos["symbol"], pos_id, msg, parse_mode="HTML", channel="trader")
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
        net = gross - pos["entry_fee"]
        return {**pos, "mark_price": mark, "mark_event_at_live": event_at, "price_pnl": gross,
                "unrealized_pnl": net, "roe_pct": net / pos["margin"] * 100 if pos["margin"] else 0.0}

    async def value_open_positions(self):
        open_positions = self.store.list_positions(status="OPEN")
        return [await self.value_position(pos) for pos in open_positions]

    async def sync_positions(self, settings=None):
        async with self._exec_lock:
            return await self._sync_positions(settings=settings)

    async def _sync_positions(self, settings=None):
        open_positions = self.store.list_positions(status="OPEN")
        closed_events = []
        enriched = []
        for pos in open_positions:
            pos = await self.value_position(pos)
            mark = pos["mark_price"]
            if mark is None:
                enriched.append(pos)
                continue
            sign = 1 if pos["direction"] == "LONG" else -1
            hit_stop = mark <= pos["stop"] if sign > 0 else mark >= pos["stop"]
            hit_target = mark >= pos["target"] if sign > 0 else mark <= pos["target"]
            if hit_stop:
                closed = await self._close_position(pos["id"], mark, "SL", settings=settings)
                closed_events.append(closed)
                continue
            if hit_target:
                closed = await self._close_position(pos["id"], pos["target"], "TP", settings=settings)
                closed_events.append(closed)
                continue
            enriched.append(pos)
        return enriched, closed_events

    async def _build_state(self, open_positions, closed_now=()):
        account = self.store.trader_account()
        closed_positions = self.store.list_positions(status="CLOSED", limit=50)
        used_margin = sum(p["margin"] for p in open_positions)
        missing_price_symbols = [p["symbol"] for p in open_positions if p.get("mark_price") is None]
        valuation_complete = len(missing_price_symbols) == 0
        now = time.time_ns() // 1_000_000
        history = self.store.closed_stats(now)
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
        count = history["closed_count"]
        win_rate = history["wins"] / count * 100 if count else None
        circuit_breaker = evaluate_circuit_breaker(account, open_positions, closed_stats=history, now_ms=now)

        live_prices = {p["symbol"]: p.get("mark_price") for p in open_positions if p.get("mark_price") is not None}
        if hasattr(self.live_quotes, "snapshot"):
            snap = self.live_quotes.snapshot()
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

        return {
            "mode": "paper",
            "account": account,
            "circuit_breaker": circuit_breaker,
            "live_prices": live_prices,
            "summary": {
                "equity": equity,
                "cash": account["cash"],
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
        """Return paper trader state. Read-only by default; execution belongs to the background worker."""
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
