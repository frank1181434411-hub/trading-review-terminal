from time import perf_counter

from trading_terminal.periods import Reporting
from test_store import NEXT, TIME  # noqa: F401


def test_ten_thousand_trades(ledger):
    store, account, _, asset = ledger
    started = perf_counter()
    with store.db.write() as conn:
        for _ in range(10_000):
            trade = store.trade(account, asset, 1, conn=conn)
            store.execution(trade, dict(timestamp=TIME, side="open", price=100, qty=1), conn=conn)
            store.execution(trade, dict(timestamp=NEXT, side="close", price=102, qty=1), conn=conn)
    inserted = perf_counter()
    report = Reporting(store)
    selected = report.campaign_rows([account])
    assert report.report(selected)["净盈亏"] == 200_000
    assert len(selected) == 10_000
    assert len(store.trades(account, offset=9_900, limit=100)) == 100
    assert report.curves([account])[1][-1][1] == 201_000
    print(
        f"10,000 trades / 20,000 fills: write {inserted - started:.3f}s, read+analytics {perf_counter() - inserted:.3f}s"
    )
