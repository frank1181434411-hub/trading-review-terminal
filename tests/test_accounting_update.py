import json
from datetime import date
from decimal import Decimal
from zoneinfo import ZoneInfo

from trading_terminal.accounting import convert_points, market_day
from trading_terminal.periods import Reporting
from test_store import TIME, NEXT


def test_costs_fixed_basis_and_observed(ledger):
    store, account, _, _ = ledger
    asset = store.instrument(
        "TEST2",
        "手续费",
        "期货",
        "CNY",
        10,
        {
            "fee_per_execution": "2",
            "commission_per_unit": "1",
            "tax_on_close": ".001",
            "close_today_fee": "3",
            "close_prior_fee": "4",
        },
    )
    trade = store.trade(account, asset, 1, risk=20)
    store.execution(trade, dict(timestamp=TIME, side="open", price=100, qty=1))
    store.cash(account, NEXT, "入金", 10000)
    store.set_risk(trade, 999, 0)
    store.execution(trade, dict(timestamp=NEXT, side="close", price=110, qty=1, spread=5, slippage=8))
    row, legs = store.details(trade)
    result = json.loads(row["result"])
    assert (row["locked_risk"], row["opening_equity"]) == ("20", "1000")
    assert Decimal(result["net"]) == Decimal("90.9")
    assert legs[1]["fee"] == "4" and Decimal(legs[1]["tax"]) == Decimal("1.1")
    observed = store.trade(account, asset, 1, disposition="观察未成交")
    assert observed not in [row["id"] for row in store.trades(account, status="open")]
    assert len(Reporting(store).campaign_rows([account])) == 1


def test_historical_rates(ledger):
    store, account, _, _ = ledger
    asset = store.instrument("US", "美元合约", "外汇", "USD", 1)
    store.save_rate("USD", "CNY", date(2025, 12, 30), "7.1", "测试")
    store.save_rate("USD", "CNY", date(2026, 1, 1), "7.2", "测试")
    trade = store.trade(account, asset, 1)
    store.execution(trade, dict(timestamp=TIME, side="open", price=10, qty=1))
    store.execution(trade, dict(timestamp=NEXT, side="close", price=12, qty=1))
    assert Reporting(store).campaign_rows([account])[0]["net"] == Decimal("14.4")
    assert store.rate("CNY", "USD", date(2025, 12, 31)) == 1 / Decimal("7.1")


def test_night_session_and_points():
    assert convert_points(25, "0.01", 2, 100) == (Decimal(".25"), 50)
    assert market_day(
        "2025-06-06T13:15:00+00:00", ZoneInfo("Asia/Shanghai"), {"calendar": "XSHG", "night_start": "21:00"}
    ) == date(2025, 6, 9)
