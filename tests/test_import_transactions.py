from types import SimpleNamespace

import pytest

from trading_terminal.deals_sync import executions
from trading_terminal.providers import import_executions
from trading_terminal.tasks import Cancelled, Task
from test_store import NEXT, TIME


def test_cancelling_import_rolls_back_insertions(ledger):
    store, account, _, _ = ledger
    opens = {
        "external_id": "a",
        "execution_id": "1",
        "direction": 1,
        "code": "TEST",
        "timestamp": TIME,
        "side": "open",
        "qty": 2,
        "price": 100,
    }
    closes = {**opens, "execution_id": "2", "timestamp": NEXT, "side": "close", "price": 110}
    task = Task(lambda *_: task.cancel())
    with pytest.raises(Cancelled):
        import_executions(store, account, "source.csv", "broker", [opens, closes], task=task)
    assert store.trades(account) == []
    assert import_executions(store, account, "source.csv", "broker", [opens, closes]) == 2


def test_mt5_deal_sides_and_charge_signs():
    api = SimpleNamespace(
        DEAL_TYPE_BUY=0, DEAL_TYPE_SELL=1, DEAL_ENTRY_IN=0, DEAL_ENTRY_OUT=1, DEAL_ENTRY_OUT_BY=3
    )
    opened = dict(
        ticket=111,
        position_id=4,
        symbol="TEST",
        volume=2,
        price=100,
        time_msc=1767225600000,
        commission=-3,
        fee=-1,
        swap=-2,
        profit=0,
        type=api.DEAL_TYPE_BUY,
        entry=api.DEAL_ENTRY_IN,
    )
    closed = {**opened, "ticket": 112, "type": api.DEAL_TYPE_SELL, "entry": api.DEAL_ENTRY_OUT}
    result = list(executions([SimpleNamespace(**item) for item in (opened, closed)], api, Task()))
    assert [(row["side"], row["direction"]) for row in result] == [("open", 1), ("close", 1)]
    assert (result[0]["commission"], result[0]["fee"], result[0]["swap"]) == ("3", "1", "-2")
