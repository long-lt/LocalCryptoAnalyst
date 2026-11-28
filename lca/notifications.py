from datetime import datetime, timezone
from html import escape
import re

import httpx


def _fmt_price(value):
    return "—" if value is None else f"{value:,.6g}"


def _fmt_time(ms):
    if ms is None:
        return "—"
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).astimezone().strftime("%H:%M %d/%m")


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

    def format_analysis(self, result):
        decision = result["decision"]
        attempts = result.get("attempts") or []
        review = attempts[-1]["reviewer"] if attempts else None
        direction = decision["direction"]
        snap = result.get("snapshot") or {}
        close_15m = ((snap.get("timeframes") or {}).get("15m") or {}).get("indicators", {}).get("close")
        verdict = escape(review["verdict"] if review else "—")
        symbol = escape(result["symbol"])

        if direction in ("LONG", "SHORT"):
            badge = "🟢 <b>MUA (LONG)</b>" if direction == "LONG" else "🔴 <b>BÁN (SHORT)</b>"
            risk_pct = (decision.get("risk") or {}).get("fraction_of_entry")
            risk_text = f" | Rủi ro: <code>{risk_pct * 100:.2f}%</code>" if risk_pct is not None else ""
            lines = [
                f"🚨 <b>TÍN HIỆU {symbol} | {direction}</b> — {badge}",
                f"💵 Giá hiện tại (15m): <code>{_fmt_price(close_15m)}</code>",
                "<blockquote>"
                f"🎯 <b>Điểm vào (Entry):</b> <code>{_fmt_price(decision.get('entry'))}</code>\n"
                f"🛑 <b>Cắt lỗ (SL):</b> <code>{_fmt_price(decision.get('stop'))}</code> <i>({escape(decision.get('stop_logic') or '—')})</i>\n"
                f"🏆 <b>Chốt lời (TP):</b> <code>{_fmt_price(decision.get('target'))}</code> <i>({escape(decision.get('target_logic') or '—')})</i>\n"
                f"⚖️ <b>Tỷ lệ R/R:</b> <code>{decision['risk_reward']:.2f}</code>{risk_text}"
                "</blockquote>",
                f"🛡 Độ tin cậy: <b>{escape(decision.get('confidence') or '—')}</b> | Reviewer: <b>{verdict}</b>",
                f"📌 <b>Kích hoạt:</b> {escape(decision.get('entry_condition') or '—')}",
                f"⚠️ <b>Hủy kèo:</b> {escape(decision.get('invalidation') or '—')}",
                f"⏳ <b>Hết hạn:</b> <code>{_fmt_time(decision.get('expires_at'))}</code>",
            ]
            return "\n".join(lines)

        reason = escape(", ".join(decision.get("unresolved_issues") or []) or result.get("summary") or "Đứng ngoài")
        lines = [f"🟡 <b>{symbol} | NO TRADE</b>"]
        if close_15m is not None:
            lines.append(f"💵 Giá hiện tại (15m): <code>{_fmt_price(close_15m)}</code>")
        lines.append(f"🛡 Reviewer: <b>{verdict}</b>")
        lines.append(f"📝 <i>Lý do: {reason}</i>")
        return "\n".join(lines)

    async def analysis(self, settings, result):
        decision = result["decision"]
        if decision["direction"] == "NO TRADE" and not settings.telegram_notify_no_trade:
            return "filtered"
        return await self.publish(settings, result["symbol"], result["id"],
                                  self.format_analysis(result), parse_mode="HTML")
