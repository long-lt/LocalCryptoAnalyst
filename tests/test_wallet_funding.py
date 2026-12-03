import asyncio

import pytest

from lca.funding import reconcile_wallet
from lca.store import Store
from test_trader_regressions import open_position


@pytest.mark.parametrize("direction,sign", [("LONG", -1), ("SHORT", 1)])
def test_reconcile_restart_close_restore(tmp_path, direction, sign):
    path = tmp_path / "wallet.db"
    store = Store(path)
    pos = open_position(store, direction)
    start = pos["opened_at"]
    cash = store.trader_account()["cash"]

    class Client:
        async def get(self, route, *, startTime, endTime, **kwargs):
            return [dict(fundingTime=t, markPrice=mark, fundingRate=0.001)
                    for t, mark in [(start, 10), (start + 1, 120), (start + 2, None)]
                    if startTime <= t <= endTime]

    asyncio.run(reconcile_wallet(Client(), store, start + 300001))
    store.close_position(pos["id"], 100, 0, -0.25, "MANUAL", 200)
    store = Store(path)
    asyncio.run(reconcile_wallet(Client(), store, start + 300002))
    store.restore_trader(store.trader_backup())
    asyncio.run(reconcile_wallet(Client(), store, start + 300002))
    closed = store.get_position(pos["id"])
    assert closed["funding_net"] == pytest.approx(sign * 1.1)
    assert closed["funding_fallbacks"] == 1
    assert closed["realized_pnl"] == pytest.approx(-0.25 + sign * 1.1)
    assert store.trader_account()["cash"] == pytest.approx(cash + 200 + sign * 1.1)
