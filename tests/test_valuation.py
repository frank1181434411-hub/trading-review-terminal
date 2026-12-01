import json
from decimal import Decimal

import pytest

from trading_terminal.finance import planned_risk, unrealized
from test_store import NEXT, TIME


def test_planned_metrics():
    assert planned_risk(1, 10, 100, 95, 115, 2) == (100, 3)
    assert planned_risk(-1, 10, 100, 105, 90, 2) == (100, 2)
    assert planned_risk(1, 10, 100, 105, 90, 2) == (None, None)
    assert planned_risk(1, 10, 100, 95, "", 2) == (100, None)
    assert planned_risk(1, 10, "", 95, 115, 2) == (None, None)


def test_manual_mark_and_review_derived_risk(ledger):
    store, account, _, instrument = ledger
    key = store.trade(account, instrument, -1)
    store.execution(key, dict(timestamp=TIME, side="open", price=100, qty=2))
    store.review(key, 2, {"目标开仓价格": "100", "预设止损": "105", "预设止盈": "90", "计划仓位": "2"})
    record, _ = store.details(key)
    result = json.loads(record["result"])
    assert result["risk"] == "100" and result["planned_ratio"] == "2"
    store.mark(key, "97", NEXT)
    assert unrealized(result, store.mark(key)["price"], -1, record["factor"]) == Decimal(60)
    with pytest.raises(ValueError, match="标记时间"):
        store.mark(key, "97", "2025-12-30T16:00:00Z")
    store.execution(key, dict(timestamp=NEXT, side="close", price=90, qty=2))
    record, _ = store.details(key)
    result = json.loads(record["result"])
    assert result["r"] == "2" and unrealized(result, "97", -1, record["factor"]) is None
