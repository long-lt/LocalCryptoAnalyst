import asyncio

import pytest

from lca import trader as trader_module
from lca.binance import DataError
from lca.execution import ExecutionError
from lca.trader import EntryBlocked
from tests.test_p0_safety import Venue, make_trader, venue_broker


class BalanceVenue(Venue):
    def __init__(self, rows):
        super().__init__()
        self.rows = rows

    async def signed(self, method, route, **params):
        if route == "/fapi/v2/balance":
            if isinstance(self.rows, Exception):
                raise self.rows
            return self.rows
        return await super().signed(method, route, **params)


def usdt(available):
    return [{"asset": "USDT", "balance": "99999", "availableBalance": str(available)}]


def open_and_capture(tmp_path, monkeypatch, rows):
    venue = BalanceVenue(rows)
    store, trader, signal = make_trader(tmp_path, monkeypatch, venue_broker(venue))
    seen = []

    def intent(payload, decision, account, **kwargs):
        seen.append(account["cash"])
        return {"approved": True, "risk_pct": 1.0, "leverage": 2.0, "quantity": 1.0}

    monkeypatch.setattr(trader_module, "evaluate_trade_intent", intent)
    local = store.trader_account()["cash"]
    return venue, trader, signal(), seen, local


@pytest.mark.parametrize("available", [250.0, 10**9])
def test_sizing_uses_the_smaller_of_local_cash_and_exchange_balance(tmp_path, monkeypatch, available):
    venue, trader, ident, seen, local = open_and_capture(tmp_path, monkeypatch, usdt(available))
    asyncio.run(trader.open_from_analysis(ident, force=True))
    assert seen == [min(local, available)]


@pytest.mark.parametrize("rows", [
    DataError("Binance /fapi/v2/balance: HTTP 503"), [], usdt("nan"), usdt(0),
])
def test_unreadable_or_empty_balance_sends_no_order(tmp_path, monkeypatch, rows):
    venue, trader, ident, _, _ = open_and_capture(tmp_path, monkeypatch, rows)
    with pytest.raises((EntryBlocked, ExecutionError, ValueError)):
        asyncio.run(trader.open_from_analysis(ident, force=True))
    assert venue.entries == 0
    assert trader.store.pending_intents() == []
