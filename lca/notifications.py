from datetime import datetime, timedelta, timezone
import hashlib
from html import escape
import json
from math import isfinite
import re

import httpx

from .decision import MIN_AUTO_TRADE_RR, confirmation_hold_level, signal_quality
from .risk import evaluate_trade_intent

_UTC_PLUS_7 = timezone(timedelta(hours=7))


def _base_asset(symbol: str) -> str:
    s = (symbol or "").upper()
    return s[:-4] if s.endswith("USDT") and len(s) > 4 else s


def _trim_decimal(formatted: str) -> str:
    if "." in formatted:
        formatted = formatted.rstrip("0").rstrip(".")
    return "0" if formatted in ("-0", "") else formatted


def _fmt_price(value):
    if value is None or not isinstance(value, (int, float)) or isinstance(value, bool) or not isfinite(value):
        return "—"
    v = float(value)
    av = abs(v)
    decimals = 2 if av >= 1000 else (4 if av >= 1 else (5 if av >= 0.01 else 8))
    return _trim_decimal(f"{v:,.{decimals}f}")


def _fmt_money(value, signed=False):
    if value is None or not isinstance(value, (int, float)) or isinstance(value, bool) or not isfinite(value):
        return "—"
    return f"{value:+,.2f}" if signed else f"{value:,.2f}"


def _fmt_money_unit(value, unit="USDT", signed=False):
    txt = _fmt_money(value, signed=signed)
    return "—" if txt == "—" else f"{txt} {unit}"


def _fmt_qty(value):
    if value is None or not isinstance(value, (int, float)) or isinstance(value, bool) or not isfinite(value):
        return "—"
    v = float(value)
    decimals = 4 if abs(v) >= 1 else 6
    return _trim_decimal(f"{v:,.{decimals}f}")


def _fmt_pct(value, signed=False):
    if value is None or not isinstance(value, (int, float)) or isinstance(value, bool) or not isfinite(value):
        return "—"
    return f"{value:+.2f}" if signed else f"{value:.2f}"


def _fmt_pct_unit(value, signed=False):
    txt = _fmt_pct(value, signed=signed)
    return "—" if txt == "—" else f"{txt}%"


def _fmt_slippage(slippage: float, slippage_pct: float) -> str:
    if abs(slippage) < 1e-9:
        return "0 USDT (0.000%)"
    sign = "+" if slippage > 0 else "-"
    return f"{sign}{_fmt_price(abs(slippage))} USDT ({slippage_pct:+.3f}%)"


def _localize_trigger_condition(decision: dict) -> str:
    raw = str(decision.get("entry_condition") or "").strip()
    if raw.startswith("Next 15m candle"):
        kind = decision.get("trigger_kind")
        direction = decision.get("direction")
        sign = 1 if direction == "LONG" else -1
        entry = decision.get("entry")
        stop = decision.get("stop")
        if kind == "pullback":
            m = re.search(r"closes\s*([<>]=?)\s*([0-9.eE+-]+)", raw)
            hold = float(m.group(2)) if m else (
                confirmation_hold_level(direction, float(entry), float(stop))
                if isinstance(entry, (int, float)) and isinstance(stop, (int, float))
                else entry
            )
            op = "≥" if sign > 0 else "≤"
            return f"Nến 15m đóng {op} {_fmt_price(hold)}, không chạm SL"
        if kind == "retest":
            side = "trên" if sign > 0 else "dưới"
            return f"Nến 15m test {_fmt_price(entry)} và đóng {side}"
        if kind == "breakout":
            side = "trên" if sign > 0 else "dưới"
            return f"Nến 15m đóng {side} {_fmt_price(entry)}"
    return raw or "Chờ nến 15m đóng xác nhận"


def _localize_invalidation(decision: dict) -> str:
    raw = str(decision.get("invalidation") or "").strip()
    if raw.startswith("Live price "):
        sign = 1 if decision.get("direction") == "LONG" else -1
        op = "≤" if sign > 0 else "≥"
        return f"Giá {op} {_fmt_price(decision.get('stop'))} hoặc hết hạn"
    return raw or f"Giá chạm SL {_fmt_price(decision.get('stop'))} hoặc hết hạn"


def _fmt_duration(ms):
    if ms is None or not isinstance(ms, (int, float)) or ms < 0:
        return "—"
    sec = int(ms // 1000)
    if sec < 60:
        return f"{sec}s"
    minutes = sec // 60
    if minutes < 60:
        return f"{minutes}m"
    hours, rem_m = divmod(minutes, 60)
    if hours < 24:
        return f"{hours}h {rem_m}m"
    days, rem_h = divmod(hours, 24)
    return f"{days}d {rem_h}h {rem_m}m"


def _fmt_timeframes(tfs):
    items = tfs or ("1d", "4h", "1h", "15m")
    return " / ".join(tf.upper() if tf != "15m" else "15m" for tf in items)


def _dir_dot(direction):
    return "🟢" if direction == "LONG" else "🔴"


def _dir_label(direction):
    return f"{_dir_dot(direction)} {escape(str(direction))}"


def _fmt_time(ms):
    if ms is None:
        return "—"
    return datetime.fromtimestamp(ms / 1000, tz=_UTC_PLUS_7).strftime("%H:%M %d/%m (UTC+7)")


def _norm_num(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value):
        return round(float(value), 8)
    return None


def _hash_payload(payload: dict) -> str:
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def analysis_fingerprint(result: dict) -> tuple[str, str]:
    decision = (result or {}).get("decision") or {}
    direction = decision.get("direction") or "NO TRADE"
    symbol = str((result or {}).get("symbol") or "").upper()
    regime = ((result or {}).get("regime") or {}).get("regime") or ""
    is_fallback = (
        (result or {}).get("decision_mode") == "deterministic_fallback"
        or bool((result or {}).get("ai_fallback_reason"))
    )
    fallback_extra = {"ai_fallback": True} if is_fallback else {}
    if direction == "NO TRADE":
        reasons = sorted(str(r).strip() for r in (decision.get("unresolved_issues") or []) if str(r).strip())
        return (
            "NO_TRADE",
            _hash_payload({
                "event": "NO_TRADE",
                "symbol": symbol,
                "direction": "NO TRADE",
                "regime": regime,
                "reasons": reasons,
                **fallback_extra,
            }),
        )
    strategy = str(decision.get("plan_id") or decision.get("trigger_kind") or "").lower()
    tp2 = decision.get("tp2") if decision.get("tp2") is not None else decision.get("target")
    return (
        "NEW_SIGNAL",
        _hash_payload({
            "event": "NEW_SIGNAL",
            "symbol": symbol,
            "direction": direction,
            "strategy": strategy,
            "regime": regime,
            "entry": _norm_num(decision.get("entry")),
            "stop": _norm_num(decision.get("stop")),
            "tp1": _norm_num(decision.get("tp1")),
            "tp2": _norm_num(tp2),
            **fallback_extra,
        }),
    )


def trade_event_fingerprint(event_type: str, pos: dict) -> str:
    return _hash_payload({
        "event": event_type,
        "pos_id": str((pos or {}).get("id") or ""),
        "analysis_id": str((pos or {}).get("analysis_id") or ""),
        "symbol": str((pos or {}).get("symbol") or "").upper(),
        "direction": (pos or {}).get("direction"),
        "entry": _norm_num((pos or {}).get("entry")),
        "stop": _norm_num((pos or {}).get("stop")),
        "tp1": _norm_num((pos or {}).get("tp1")),
        "tp1_hit": int(bool((pos or {}).get("tp1_hit"))),
        "target": _norm_num((pos or {}).get("target")),
        "exit_price": _norm_num((pos or {}).get("exit_price")),
        "close_reason": (pos or {}).get("close_reason"),
    })


class Telegram:
    def __init__(self, http, store):
        self.http, self.store = http, store

    @staticmethod
    def _valid_token(token):
        return bool(token and re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token))

    async def _send_one(self, token, chat_id, text, parse_mode=None):
        body = {"chat_id": chat_id, "text": text}
        if parse_mode:
            body["parse_mode"] = parse_mode
        response = await self.http.post(f"https://api.telegram.org/bot{token}/sendMessage", json=body)
        if response.status_code == 403:
            return "blocked"
        if response.is_success and response.json().get("ok") is True:
            return "sent"
        return "failed"

    async def sync_subscribers(self, settings):
        token = settings.telegram_token
        if settings.telegram_chat_id and not any(
            u["chat_id"] == str(settings.telegram_chat_id) for u in self.store.list_subscribers()
        ):
            self.store.upsert_subscriber(settings.telegram_chat_id, chat_type="private", display_name="Chủ bot (.env)", active=True)
        summary = {"synced": 0, "added": 0, "stopped": 0}
        if not self._valid_token(token):
            return summary
        offset = self.store.telegram_offset()
        params = {"timeout": 0, "allowed_updates": '["message","my_chat_member","channel_post"]'}
        if offset > 0:
            params["offset"] = offset + 1
        try:
            response = await self.http.get(f"https://api.telegram.org/bot{token}/getUpdates", params=params)
            if not response.is_success:
                return summary
            data = response.json()
            if data.get("ok") is not True:
                return summary
        except (httpx.HTTPError, ValueError, AttributeError):
            return summary

        max_id = offset
        for item in data.get("result") or []:
            uid = item.get("update_id")
            if isinstance(uid, int) and uid > max_id:
                max_id = uid
            summary["synced"] += 1

            member = item.get("my_chat_member")
            if member and isinstance(member.get("chat"), dict):
                chat = member["chat"]
                cid = str(chat["id"])
                new_status = (member.get("new_chat_member") or {}).get("status")
                name = chat.get("title") or " ".join(filter(None, (chat.get("first_name"), chat.get("last_name")))).strip()
                if new_status in ("kicked", "left"):
                    self.store.upsert_subscriber(cid, chat.get("type", "private"), chat.get("username") or "", name, active=False)
                    summary["stopped"] += 1
                elif new_status in ("member", "administrator"):
                    if self.store.upsert_subscriber(cid, chat.get("type", "private"), chat.get("username") or "", name, active=True):
                        summary["added"] += 1
                continue

            msg = item.get("message") or item.get("channel_post") or {}
            chat = msg.get("chat")
            if not isinstance(chat, dict) or chat.get("id") is None:
                continue
            cid = str(chat["id"])
            ctype = chat.get("type", "private")
            username = chat.get("username") or ""
            name = chat.get("title") or " ".join(filter(None, (chat.get("first_name"), chat.get("last_name")))).strip()
            text = (msg.get("text") or "").strip()
            cmd = text.split()[0].split("@")[0].lower() if text.startswith("/") else ""

            if cmd == "/stop":
                self.store.upsert_subscriber(cid, ctype, username, name, active=False)
                summary["stopped"] += 1
                try:
                    await self._send_one(token, cid, "🟡 Đã hủy nhận cảnh báo từ Local Crypto Analyst. Nhắn /start để đăng ký lại.")
                except (httpx.HTTPError, ValueError, AttributeError):
                    pass
            elif cmd == "/start" or not any(u["chat_id"] == cid for u in self.store.list_subscribers()):
                is_new = self.store.upsert_subscriber(cid, ctype, username, name, active=True)
                if is_new:
                    summary["added"] += 1
                if cmd == "/start":
                    try:
                        await self._send_one(
                            token, cid,
                            "🟢 <b>Đăng ký thành công!</b>\nBạn sẽ tự động nhận báo cáo thị trường và tín hiệu giao dịch từ <b>Local Crypto Analyst</b>.\n<i>Nhắn /stop bất cứ lúc nào để dừng nhận tin.</i>",
                            parse_mode="HTML",
                        )
                    except (httpx.HTTPError, ValueError, AttributeError):
                        pass

        if max_id > offset:
            self.store.set_telegram_offset(max_id)
        return summary

    async def publish(self, settings, symbol, source_id, text, parse_mode=None, *, channel="analysis"):
        token = settings.telegram_token
        status = "disabled"
        channel_key = "notify_trader" if channel == "trader" else "notify_analysis"
        payload = {"source_id": source_id, "channel": channel, "status": "pending", "message": text[:4000]}
        alert_id = self.store.save("alert", symbol, payload)
        sent_count = failed_count = 0
        recipients = []
        if self._valid_token(token):
            await self.sync_subscribers(settings)
            all_users = self.store.list_subscribers(active_only=False)
            recipients = [u["chat_id"] for u in all_users if u["active"] and u.get(channel_key, True)]
            if not all_users and settings.telegram_chat_id:
                recipients = [str(settings.telegram_chat_id)]
            elif all_users and not recipients:
                status = "filtered"
            if recipients:
                status = "failed"
                for cid in recipients:
                    try:
                        outcome = await self._send_one(token, cid, payload["message"], parse_mode=parse_mode)
                        if outcome == "sent":
                            sent_count += 1
                        elif outcome == "blocked":
                            failed_count += 1
                            self.store.set_subscriber_active(cid, False)
                        else:
                            failed_count += 1
                    except (httpx.HTTPError, ValueError, AttributeError):
                        failed_count += 1
                if sent_count > 0:
                    status = "sent"
        self.store.finish_alert(alert_id, {
            **payload, "status": status, "recipients": len(recipients),
            "sent_count": sent_count, "failed_count": failed_count,
        })
        return status

    def format_new_signal(self, result, settings=None, account=None):
        decision = result["decision"]
        direction = decision["direction"]
        symbol = str(result.get("symbol") or "—")
        dot = _dir_dot(direction)
        frames = (result.get("snapshot") or {}).get("timeframes") or {}
        futures = (result.get("snapshot") or {}).get("futures") or {}

        current_price = (futures.get("funding") or {}).get("mark_price")
        if current_price is None:
            current_price = ((frames.get("15m") or {}).get("indicators") or {}).get("close")

        regime_raw = (result.get("regime") or {}).get("regime") or ""
        regime_txt = regime_raw.replace("_", " ") if regime_raw else "READY"

        entry = decision.get("entry")
        stop = decision.get("stop")
        tp1 = decision.get("tp1")
        tp2 = decision.get("tp2") if decision.get("tp2") is not None else decision.get("target")
        risk_dist = (
            abs(float(entry) - float(stop))
            if isinstance(entry, (int, float)) and isinstance(stop, (int, float)) and entry > 0 and stop > 0
            else None
        )
        price_risk_pct = (risk_dist / float(entry) * 100.0) if (risk_dist is not None and entry > 0) else None
        tp1_rr = (
            abs(float(tp1) - float(entry)) / risk_dist
            if isinstance(tp1, (int, float)) and isfinite(tp1) and risk_dist and risk_dist > 0
            else None
        )
        tp2_rr = decision.get("risk_reward")
        if not (isinstance(tp2_rr, (int, float)) and isfinite(tp2_rr)) and isinstance(tp2, (int, float)) and risk_dist and risk_dist > 0:
            tp2_rr = abs(float(tp2) - float(entry)) / risk_dist

        lev_txt = "—"
        risk_pct_txt = "—"
        acct = account if account is not None else (self.store.trader_account() if self.store is not None else None)
        if acct and isinstance(entry, (int, float)) and isinstance(stop, (int, float)) and entry > 0 and stop > 0:
            min_rr_val = (result.get("policy") or {}).get("min_rr") or (settings.min_rr if settings else MIN_AUTO_TRADE_RR)
            sizing = evaluate_trade_intent(result, decision, acct, minimum_rr=min_rr_val)
            if sizing.get("leverage") is not None:
                lev_txt = f"{sizing['leverage']:g}x"
            if sizing.get("risk_pct") is not None:
                risk_pct_txt = f"{sizing['risk_pct']:g}%"

        quality = signal_quality(result)
        trigger = _localize_trigger_condition(decision)
        cancel = _localize_invalidation(decision)
        signal_id = result.get("id") or "—"
        tp1_rr_txt = f"{tp1_rr:.2f}R" if tp1_rr is not None else "—"
        tp2_rr_txt = f"{tp2_rr:.2f}R" if isinstance(tp2_rr, (int, float)) and isfinite(tp2_rr) else "—"

        rev_status = quality["review_status"]
        if rev_status.startswith("ACCEPT"):
            val_line = f"• Validation: ✅ {escape(rev_status)}"
        elif rev_status.startswith("FALLBACK"):
            val_line = f"• Validation: ⚠️ {escape(rev_status)}"
        elif "PASSED" in rev_status:
            val_line = "• Validation: ✅ PASSED"
        else:
            val_line = f"• Validation: {escape(rev_status)}"
        ai_note_line = None
        if decision.get("ai_thesis"):
            ai_note_line = f"• AI Thesis: {escape(str(decision['ai_thesis'])[:220])}"
        elif result.get("ai_fallback_reason"):
            ai_note_line = f"• AI Fallback: {escape(str(result['ai_fallback_reason'])[:180])}"

        lines = [
            f"🚨 <b>{escape(symbol)} | {escape(direction)}</b> {dot}",
            f"<code>PENDING</code> · <code>{escape(regime_txt)}</code>",
            "",
            f"💵 Current Price: <code>{_fmt_price(current_price)}</code>",
            "",
            "🎯 <b>TRADE SETUP</b>",
            f"• Entry: <code>{_fmt_price(entry)}</code>",
            f"• SL: <code>{_fmt_price(stop)}</code> (<code>{_fmt_pct_unit(price_risk_pct)}</code>)",
            f"• TP1: <code>{_fmt_price(tp1)}</code> (<code>{tp1_rr_txt}</code>)",
            f"• TP2: <code>{_fmt_price(tp2)}</code> (<code>{tp2_rr_txt}</code>)",
            "",
            "⚙️ <b>RISK</b>",
            f"• Leverage: <code>{escape(lev_txt)}</code> · Isolated",
            f"• Account Risk: <code>{escape(risk_pct_txt)}</code>",
            "",
            "🧠 <b>QUALITY</b>",
            f"• Confidence: <code>{quality['score']}/100</code>",
            val_line,
            *([ai_note_line] if ai_note_line else []),
            "",
            f"📌 Trigger: <code>{escape(str(trigger))}</code>",
            f"❌ Cancel: <code>{escape(str(cancel))}</code>",
            "",
            f"⏳ Expiry: <code>{_fmt_time(decision.get('expires_at'))}</code>",
            f"🆔 <code>{escape(str(signal_id))}</code>",
            "",
            "⚠️ Chờ kích hoạt, chưa có vị thế.",
        ]
        return "\n".join(lines)

    def format_analysis(self, result, settings=None, account=None):
        decision = result["decision"]
        direction = decision["direction"]
        symbol = escape(result["symbol"])
        if direction == "NO TRADE":
            reasons = decision.get("unresolved_issues") or []
            reason = "; ".join(reasons) or result.get("summary") or "Chưa có thiết lập phù hợp."
            return f"🟡 <b>{symbol} | NO TRADE</b>\n{escape(str(reason)[:240])}"
        return self.format_new_signal(result, settings=settings, account=account)

    def format_paper_trade_opened(self, pos, *, record=None, mark_price=None, cash_after=None):
        _ = record
        symbol = str(pos["symbol"])
        base = _base_asset(symbol)
        direction = pos["direction"]
        dot = _dir_dot(direction)
        fill_price = float(pos["entry"])
        qty = float(pos["quantity"])
        notional = qty * fill_price
        margin = float(pos["margin"])
        leverage = float(pos["leverage"])
        entry_fee = float(pos["entry_fee"])
        cur_mark = float(mark_price) if mark_price is not None else fill_price
        sign = 1 if direction == "LONG" else -1
        unrealized_pnl = sign * (cur_mark - fill_price) * qty - entry_fee
        pnl_pct = (unrealized_pnl / margin * 100.0) if margin else None
        tp1 = pos.get("tp1")
        tp2 = pos["target"]
        mode_title = self._trade_mode_title(pos)
        wallet_cash = self._wallet_cash(cash_after, pos=pos)

        lines = [
            f"✅ <b>{mode_title} OPENED</b>",
            f"{dot} <b>{escape(direction)}: {escape(symbol)}</b>",
            "",
            "💰 <b>EXECUTION</b>",
            f"• Entry: <code>{_fmt_price(fill_price)}</code>",
            f"• Quantity: <code>{_fmt_qty(qty)} {escape(base)}</code>",
            f"• Position Size: <code>{_fmt_money_unit(notional)}</code>",
            f"• Leverage: <code>{leverage:g}x</code>",
            "",
            "🎯 <b>TRADE MANAGEMENT</b>",
            f"• Stop Loss: <code>{_fmt_price(pos['stop'])}</code>",
            f"• TP1: <code>{_fmt_price(tp1)}</code>",
            f"• TP2: <code>{_fmt_price(tp2)}</code>",
            "",
            "📊 <b>LIVE PERFORMANCE</b>",
            f"• Mark Price: <code>{_fmt_price(cur_mark)}</code>",
            f"• Unrealized PnL: <code>{_fmt_money_unit(unrealized_pnl, signed=True)}</code>",
            f"• PnL: <code>{_fmt_pct_unit(pnl_pct, signed=True)}</code>",
        ]
        if wallet_cash is not None:
            lines.extend(["", f"💼 <b>TỔNG VÍ:</b> <code>{_fmt_money_unit(wallet_cash)}</code>"])
        return "\n".join(lines)

    def _wallet_cash(self, cash_after=None, *, pos=None):
        if isinstance(cash_after, (int, float)) and not isinstance(cash_after, bool) and isfinite(cash_after):
            return float(cash_after)
        mode_key = str((pos or {}).get("execution_mode") or "paper").lower()
        if mode_key != "paper":
            # Never fall back to fake local SQLite paper cash for Binance Demo/Live trades.
            return None
        if self.store is not None and hasattr(self.store, "trader_account"):
            try:
                acct = self.store.trader_account()
                if isinstance(acct, dict) and isinstance(acct.get("cash"), (int, float)) and isfinite(acct["cash"]):
                    return float(acct["cash"])
            except Exception:
                return None
        return None

    @staticmethod
    def _trade_mode_title(pos: dict) -> str:
        mode = str((pos or {}).get("execution_mode") or "paper").lower()
        if mode == "live":
            return "LIVE TRADE"
        if mode == "testnet":
            return "TESTNET TRADE"
        return "PAPER TRADE"

    def format_tp1_hit(
        self,
        pos,
        *,
        closed_qty,
        tp1_price,
        tp1_realized_pnl,
        tp1_exit_fee,
        old_stop,
        new_stop,
        cash_after=None,
    ):
        _ = tp1_exit_fee
        symbol = str(pos["symbol"])
        base = _base_asset(symbol)
        direction = pos["direction"]
        dot = _dir_dot(direction)
        mode_title = self._trade_mode_title(pos)
        pnl_val = float(tp1_realized_pnl or 0.0)
        pnl_label = "Lãi TP1" if pnl_val >= 0 else "Lỗ TP1"
        res_emoji = "🟢" if pnl_val >= 0 else "🔴"
        wallet_cash = self._wallet_cash(cash_after, pos=pos)
        entry_val = float(pos.get("entry") or 0.0)
        sign = 1 if direction == "LONG" else -1
        if new_stop == old_stop:
            sl_note = "(giữ nguyên)"
        elif entry_val > 0 and sign * (float(new_stop) - entry_val) > 0:
            sl_note = "(Khóa lãi)"
        else:
            sl_note = "(Breakeven)"

        lines = [
            f"🏁 <b>{mode_title}</b> - {escape(symbol)} | {escape(direction)} {dot}",
            f"{res_emoji} <b>Chốt lời TP1 (Chốt 1 phần)</b>",
            "",
            "💰 <b>TRADE RESULT</b>",
            f"• Entry: <code>{_fmt_price(pos.get('entry'))}</code> -&gt; Exit (TP1): <code>{_fmt_price(tp1_price)}</code>",
            f"• Quantity: <code>{_fmt_qty(closed_qty)} {escape(base)}</code> (còn <code>{_fmt_qty(pos['quantity'])} {escape(base)}</code>)",
            f"• {pnl_label}: <code>{_fmt_money_unit(pnl_val, signed=True)}</code>",
            f"• SL mới: <code>{_fmt_price(new_stop)}</code> {sl_note}",
        ]
        if wallet_cash is not None:
            lines.append(f"💼 <b>TỔNG VÍ:</b> <code>{_fmt_money_unit(wallet_cash)}</code>")
        return "\n".join(lines)

    def format_paper_trade_closed(self, pos, *, cash_after=None):
        symbol = str(pos["symbol"])
        base = _base_asset(symbol)
        direction = pos["direction"]
        dot = _dir_dot(direction)
        mode_title = self._trade_mode_title(pos)
        reason = pos.get("close_reason") or "MANUAL"
        has_tp1 = pos.get("tp1") is not None
        tp1_hit = bool(pos.get("tp1_hit"))

        if reason == "TP":
            action_label = "Chốt lời (Chốt hết TP2)" if has_tp1 else "Chốt lời (Chốt hết)"
        elif reason == "SL":
            net_check = float(pos.get("realized_pnl") or 0.0)
            if tp1_hit and net_check > 0:
                action_label = "Chốt lãi bảo vệ (Trailing SL sau TP1)"
            elif tp1_hit:
                action_label = "Cắt lỗ (Hòa vốn sau TP1)"
            else:
                action_label = "Cắt lỗ (SL)"
        elif reason == "OPPOSITE_SIGNAL":
            action_label = "Đóng lệnh (Tín hiệu đảo chiều)"
        elif reason == "REGIME_DISLOCATED":
            action_label = "Đóng khẩn (Regime DISLOCATED)"
        elif reason == "KILL_SWITCH":
            action_label = "Đóng khẩn (Kill Switch)"
        elif reason == "EXCHANGE_SYNC":
            action_label = "Đóng lệnh (Đối soát sàn)"
        elif reason == "MANUAL":
            action_label = "Đóng thủ công"
        else:
            action_label = f"Đóng lệnh ({reason})"

        avg_entry = float(pos["entry"])
        rem_qty = float(pos["quantity"])
        final_exit = float(pos.get("exit_price") if pos.get("exit_price") is not None else avg_entry)

        if tp1_hit and pos.get("tp1_closed_qty") and pos.get("tp1_price"):
            tp1_qty = float(pos["tp1_closed_qty"])
            tp1_price = float(pos["tp1_price"])
            total_qty = tp1_qty + rem_qty
            avg_exit = (tp1_qty * tp1_price + rem_qty * final_exit) / total_qty if total_qty > 0 else final_exit
        else:
            total_qty = float(pos.get("initial_quantity") if pos.get("initial_quantity") is not None else rem_qty)
            avg_exit = final_exit

        net_pnl = float(pos.get("realized_pnl") or 0.0)
        if net_pnl > 0:
            res_emoji, res_text, pnl_label = "🟢", "CLOSED AT WIN", "Lãi"
        elif net_pnl < 0:
            res_emoji, res_text, pnl_label = "🔴", "CLOSED AT LOSS", "Lỗ"
        else:
            res_emoji, res_text, pnl_label = "⚪", "BREAKEVEN", "Hòa vốn"

        wallet_cash = self._wallet_cash(cash_after, pos=pos)
        lines = [
            f"🏁 <b>{mode_title}</b> - {escape(symbol)} | {escape(direction)} {dot}",
            f"{res_emoji} <b>{escape(action_label)} · {res_text}</b>",
            "",
            "💰 <b>TRADE RESULT</b>",
            f"• Entry: <code>{_fmt_price(avg_entry)}</code> -&gt; Exit: <code>{_fmt_price(avg_exit)}</code>",
            f"• Quantity: <code>{_fmt_qty(total_qty)} {escape(base)}</code>",
            f"• {pnl_label}: <code>{_fmt_money_unit(net_pnl, signed=True)}</code>",
        ]
        if wallet_cash is not None:
            lines.append(f"💼 <b>TỔNG VÍ:</b> <code>{_fmt_money_unit(wallet_cash)}</code>")
        return "\n".join(lines)

    def format_sl_trailed_to_tp1(self, pos, *, old_stop, new_stop, mark_price=None):
        symbol = str(pos["symbol"])
        direction = pos["direction"]
        dot = _dir_dot(direction)
        mode_title = self._trade_mode_title(pos)
        lines = [
            f"🔒 <b>{mode_title}</b> - {escape(symbol)} | {escape(direction)} {dot}",
            "🟢 <b>Dời SL lên TP1 (Khóa lãi)</b>",
            "",
            f"• Giá hiện tại: <code>{_fmt_price(mark_price)}</code>",
            f"• SL cũ: <code>{_fmt_price(old_stop)}</code> -&gt; SL mới: <code>{_fmt_price(new_stop)}</code> (TP1)",
            f"• Mục tiêu TP2: <code>{_fmt_price(pos.get('target'))}</code>",
        ]
        return "\n".join(lines)

    async def analysis(self, settings, result, *, dedup: bool = True):
        decision = result["decision"]
        direction = decision["direction"]
        symbol = str(result["symbol"]).upper()
        event_type, fp = analysis_fingerprint(result)
        tracker_key = f"analysis:{symbol}"

        if direction == "NO TRADE" and not settings.telegram_notify_no_trade:
            if self.store is not None:
                self.store.upsert_notification_tracker(
                    tracker_key,
                    symbol=symbol,
                    channel="analysis",
                    event_type="NO_TRADE",
                    fingerprint=fp,
                    source_id=str(result.get("id") or ""),
                    expires_at=None,
                )
            return "filtered"

        if dedup and self.store is not None:
            if direction in ("LONG", "SHORT"):
                open_positions = self.store.list_positions(status="OPEN")
                if any(p["symbol"] == symbol and p["direction"] == direction for p in open_positions):
                    if self.store.get_notification_tracker(tracker_key) is not None:
                        self.store.bump_notification_suppressed(tracker_key)
                    return "deduplicated"
            prev = self.store.get_notification_tracker(tracker_key)
            if prev is not None and prev["fingerprint"] == fp:
                self.store.bump_notification_suppressed(tracker_key)
                return "deduplicated"

        status = await self.publish(
            settings, result["symbol"], result["id"],
            self.format_analysis(result, settings=settings), parse_mode="HTML",
        )
        if status == "sent" and self.store is not None:
            self.store.upsert_notification_tracker(
                tracker_key,
                symbol=symbol,
                channel="analysis",
                event_type=event_type,
                fingerprint=fp,
                source_id=str(result.get("id") or ""),
                expires_at=decision.get("expires_at"),
            )
        return status

    async def _publish_tracked_trade(self, settings, pos, *, event_type: str, source_id: str, text: str, dedup: bool = True):
        symbol = str(pos["symbol"]).upper()
        tracker_key = f"trader:{event_type}:{pos['id']}"
        fp = trade_event_fingerprint(event_type, pos)
        if dedup and self.store is not None:
            prev = self.store.get_notification_tracker(tracker_key)
            if prev is not None and prev["fingerprint"] == fp:
                self.store.bump_notification_suppressed(tracker_key)
                return "deduplicated"
        status = await self.publish(settings, pos["symbol"], source_id, text, parse_mode="HTML", channel="trader")
        if status == "sent" and self.store is not None:
            self.store.upsert_notification_tracker(
                tracker_key,
                symbol=symbol,
                channel="trader",
                event_type=event_type,
                fingerprint=fp,
                source_id=str(pos["id"]),
            )
        return status

    async def paper_trade_opened(self, settings, pos, *, record=None, mark_price=None, cash_after=None, dedup: bool = True):
        text = self.format_paper_trade_opened(pos, record=record, mark_price=mark_price, cash_after=cash_after)
        return await self._publish_tracked_trade(
            settings, pos, event_type="PAPER_OPENED", source_id=pos["id"], text=text, dedup=dedup,
        )

    async def tp1_hit(self, settings, pos, *, closed_qty, tp1_price, tp1_realized_pnl, tp1_exit_fee, old_stop, new_stop, cash_after=None, dedup: bool = True):
        text = self.format_tp1_hit(
            pos,
            closed_qty=closed_qty,
            tp1_price=tp1_price,
            tp1_realized_pnl=tp1_realized_pnl,
            tp1_exit_fee=tp1_exit_fee,
            old_stop=old_stop,
            new_stop=new_stop,
            cash_after=cash_after,
        )
        return await self._publish_tracked_trade(
            settings, pos, event_type="TP1_HIT", source_id=f"{pos['id']}:tp1", text=text, dedup=dedup,
        )

    async def sl_trailed_to_tp1(self, settings, pos, *, old_stop, new_stop, mark_price=None, dedup: bool = True):
        text = self.format_sl_trailed_to_tp1(pos, old_stop=old_stop, new_stop=new_stop, mark_price=mark_price)
        return await self._publish_tracked_trade(
            settings, pos, event_type="SL_TRAIL_TP1", source_id=f"{pos['id']}:trail_tp1", text=text, dedup=dedup,
        )

    async def paper_trade_closed(self, settings, pos, *, cash_after=None, dedup: bool = True):
        text = self.format_paper_trade_closed(pos, cash_after=cash_after)
        return await self._publish_tracked_trade(
            settings, pos, event_type="PAPER_CLOSED", source_id=pos["id"], text=text, dedup=dedup,
        )
