"""Settled exchange events, in strictly increasing exchange time."""
from math import isfinite

from .binance import DataError


async def funding_events(client, symbol, start, end):
    events = []
    while start <= end:
        page = await client.get("/fapi/v1/fundingRate", symbol=symbol, startTime=start,
                                endTime=end, limit=1000)
        if not isinstance(page, list):
            raise DataError("Funding history must be a list")
        for row in page:
            try:
                at = row["fundingTime"]
                rate = float(row["fundingRate"])
                mark = row.get("markPrice")
                mark = None if mark in (None, "", "0", 0) else float(mark)
                if (type(at) is not int or not start <= at <= end or row.get("symbol", symbol) != symbol
                        or not isfinite(rate) or abs(rate) > 0.05
                        or mark is not None and (not isfinite(mark) or mark <= 0)):
                    raise ValueError
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                raise DataError("Invalid funding settlement") from exc
            events.append((at, rate, mark))
            start = at + 1
        if len(page) < 1000:
            break
    return events


async def reconcile_wallet(client, store, through, *, lock=None, on_updated=None):
    # Allow five minutes for newly settled events to appear in exchange history.
    cutoff = through - 300_000
    with store.connection() as db:
        positions = db.execute("""
            SELECT * FROM trader_positions
            WHERE COALESCE(funding_checked_at, opened_at) < MIN(?, COALESCE(closed_at, ?))
            ORDER BY opened_at
        """, (cutoff, cutoff)).fetchall()
    errors = []
    for pos in positions:
        try:
            await _reconcile_position(client, store, pos, cutoff, lock=lock, on_updated=on_updated)
        except DataError as exc:
            errors.append(f"{pos['symbol']} ({pos['id']}): {exc}")
    if errors:
        raise DataError(" | ".join(errors))


async def _reconcile_position(client, store, pos, cutoff, *, lock=None, on_updated=None):
    start = (pos["funding_checked_at"] or pos["opened_at"]) + 1
    end = min(cutoff, pos["closed_at"] or cutoff)
    events = await funding_events(client, pos["symbol"], start, end)
    # Refuse to mark a long empty interval as reconciled.
    if any(b - a > 8 * 3_600_000 + 2000 for a, b in
           zip([start, *(e[0] for e in events)], [*(e[0] for e in events), end])):
        raise DataError("Thiếu lịch sử funding cho " + pos["symbol"])
    sign = -1 if pos["direction"] == "LONG" else 1
    keys = pos.keys() if hasattr(pos, "keys") else pos
    tp1_hit = int(pos["tp1_hit"] or 0) if "tp1_hit" in keys else 0
    tp1_hit_at = pos["tp1_hit_at"] if "tp1_hit_at" in keys else None
    init_qty = pos["initial_quantity"] if ("initial_quantity" in keys and pos["initial_quantity"]) else pos["quantity"]
    delta = sum(
        sign * (init_qty if (tp1_hit_at is not None and at < tp1_hit_at) else pos["quantity"]) * (mark or pos["entry"]) * rate
        for at, rate, mark in events
    )
    fallbacks = sum(mark is None for _, _, mark in events)

    def _apply() -> int:
        with store.connection() as db:
            updated = db.execute("""
                UPDATE trader_positions SET funding_checked_at=?, funding_net=funding_net+?,
                    funding_fallbacks=funding_fallbacks+?, realized_pnl=realized_pnl+?
                WHERE id=? AND opened_at=? AND funding_checked_at IS ?
                    AND quantity=? AND COALESCE(tp1_hit, 0)=?
                    AND (closed_at IS NULL OR closed_at>=?)
            """, (
                end, delta, fallbacks, delta,
                pos["id"], pos["opened_at"], pos["funding_checked_at"],
                pos["quantity"], tp1_hit, end,
            ))
            if updated.rowcount:
                db.execute("UPDATE trader_account SET cash=cash+? WHERE id=1", (delta,))
            return updated.rowcount

    if lock is not None:
        async with lock:
            changed = _apply()
            if changed and callable(on_updated):
                on_updated()
    else:
        changed = _apply()
        if changed and callable(on_updated):
            on_updated()
