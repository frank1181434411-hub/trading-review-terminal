import json

import pytest

from trading_terminal.database import Database
from trading_terminal.extensions import Extensions
from trading_terminal.store import Store

TIME = "2025-12-31T15:59:00+00:00"
NEXT = "2025-12-31T16:01:00+00:00"


@pytest.fixture
def ledger(tmp_path):
    store = Store(Database(tmp_path / "trades.sqlite3"), tmp_path)
    account = store.account("主账户", "模拟", 1000, "CNY", "Asia/Shanghai")
    other = store.account("备账户", "实盘", 2000, "USD", "America/New_York")
    asset = store.instrument("TEST", "测试", "期货", "CNY", 10)
    return store, account, other, asset


def test_trade_edit_delete_and_rules(ledger):
    s, account, other, asset = ledger
    key = s.trade(account, asset, 1, 10)
    s.execution(key, dict(timestamp=TIME, side="open", price=100, qty=2))
    s.execution(key, dict(timestamp=NEXT, side="close", price=110, qty=1, fee=1))
    assert len(s.trades(account, status="open")) == 1
    assert not s.trades(other)
    with pytest.raises(ValueError, match="超过"):
        s.execution(key, dict(timestamp=NEXT, side="close", price=110, qty=2))
    s.execution(key, dict(timestamp=NEXT, side="close", price=110, qty=1))
    record, legs = s.details(key)
    assert len(legs) == 3 and json.loads(record["result"])["net"] == "199"
    s.review(key, 2, {"事前评级": "B"})
    s.review(key, 4, {"事后评级": "C", "执行评分": "8"})
    assert s.reviews(key)[2]["事前评级"] == "B"
    ext = Extensions(s)
    definition = ext.define("数值检定", "开仓位置", {"field": "entry", "operator": "沿方向"})
    ext.assign(key, definition, {"target": 101})
    assert ext.rule_result(record, legs, ext.values(key)[definition])[1] == "矛盾"
    s.delete(key)
    assert not s.trades(account) and len(s.trades(account, status="deleted")) == 1
    s.delete(key, False)
    s.remove_execution(key, legs[-1]["id"])
    assert s.trades(account, status="open")


def test_transfer_atomic_and_missing_fx(ledger):
    s, account, other, _ = ledger
    with pytest.raises(ValueError, match="汇率"):
        s.cash(account, TIME, "划转", 100, recipient=other)
    s.setting("rates", value={"CNY/USD": "0.15"})
    s.cash(account, TIME, "划转", 100, recipient=other)
    with s.db.read() as conn:
        result = conn.execute("SELECT amount,transfer FROM cash ORDER BY account_id").fetchall()
    assert len(result) == 2 and result[0][1] == result[1][1]
    assert [row[0] for row in result] == ["-100", "15.00"]
