import asyncio

from lca.store import Store
from lca.trader import Trader


class _Broker:
    mode = "testnet"

    def __init__(self):
        self.report = {"synced": False, "entries_blocked": True, "issues": ["stop missing"],
                       "exchange_closed": []}

    async def reconcile(self, open_positions, *, fee_bps=5.0):
        return self.report


class _Quotes:
    async def mark_quote(self, symbol):
        return {"mark_price": 100.0, "event_at": 1}


def test_trader_locks_entries_on_exchange_mismatch_and_unlocks_only_after_clean_reconcile(tmp_path):
    store = Store(tmp_path / "reconcile.db")
    broker = _Broker()
    trader = Trader(None, store, live_quotes=_Quotes(), broker=broker)

    async def run():
        blocked = await trader.reconcile_exchange()
        assert blocked["entries_blocked"] is True
        assert trader._exchange_entries_blocked is True
        # A clean REST result does not unlock entries while a required private stream is offline.
        broker.report = {"synced": True, "entries_blocked": False, "issues": [], "exchange_closed": []}
        trader.enable_user_stream_gate()
        clean_but_offline = await trader.reconcile_exchange()
        assert clean_but_offline["entries_blocked"] is True
        assert trader._exchange_entries_blocked is True
        trader.user_stream_connected()
        clean = await trader.reconcile_exchange()
        assert clean["entries_blocked"] is False
        assert trader._exchange_entries_blocked is False
        trader.user_stream_disconnected()
        still_blocked = await trader.reconcile_exchange()
        assert still_blocked["entries_blocked"] is True
        assert trader._exchange_entries_blocked is True
        assert await trader.consume_exchange_reconcile_request() is True
        assert await trader.consume_exchange_reconcile_request() is False

    asyncio.run(run())


def test_reconcile_keeps_lock_if_stream_event_arrives_mid_reconcile(tmp_path):
    store = Store(tmp_path / "mid_reconcile.db")
    broker = _Broker()
    broker.report = {"synced": True, "entries_blocked": False, "issues": [], "exchange_closed": []}
    trader = Trader(None, store, live_quotes=_Quotes(), broker=broker)

    async def slow_reconcile(open_positions, *, fee_bps=5.0):
        await trader.handle_exchange_event({"e": "ACCOUNT_UPDATE", "o": {"s": "BTCUSDT"}})
        return broker.report

    broker.reconcile = slow_reconcile

    async def run():
        await trader.reconcile_exchange()
        assert trader._exchange_entries_blocked is True

    asyncio.run(run())
