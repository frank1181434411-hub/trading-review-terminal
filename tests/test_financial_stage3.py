import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine

from trading_terminal.accounting import monetary_cost
from trading_terminal.database import Database
from trading_terminal.finance import drawdown, return_on_equity, summarize
from trading_terminal.ledger_finance import AccountLedger, mtm_performance
from trading_terminal.periods import Reporting
from trading_terminal.store import Store
from test_store import NEXT, TIME

D = Decimal
DAY = date(2026, 1, 1)
AFTER = "2026-01-02T10:00:00+00:00"
MIDDLE = "2026-01-01T02:00:00+00:00"
LATER = "2026-01-01T10:00:00+00:00"


def fill(store, trade, timestamp, side, qty, price, **fields):
    store.execution(trade, dict(timestamp=timestamp, side=side, qty=qty, price=price, **fields))


def state(store, key):
    return json.loads(store.details(key)[0]["result"])


def test_frozen_contract_default_charges_and_authorized_correction(ledger):
    store, acct, _, _ = ledger
    asset = store.instrument(
        "SNAP", "SNAP", "期货", "CNY", 10, {"size": "2", "tick": ".2", "price_point": ".05"}
    )
    store.account("主账户", "模拟", 1000, "CNY", "Asia/Shanghai", fee=2, key=acct)
    key = store.trade(acct, asset, 1)
    fill(store, key, TIME, "open", 1, 100, spread=3, spread_unit="ticks")
    store.instrument(
        "SNAP",
        "SNAP",
        "期货",
        "USD",
        50,
        {"tick": "1", "price_point": ".5", "fee_per_execution": "3"},
        key=asset,
    )
    fill(
        store,
        key,
        NEXT,
        "close",
        1,
        104,
        slippage=2,
        slippage_unit="points",
        manual_slippage=True,
        platform_pnl=81,
        platform_currency="CNY",
    )
    row, legs = store.details(key)
    assert (row["factor"], row["currency"]) == ("20", "CNY")
    assert state(store, key)["net"] == "76"
    assert D(legs[0]["spread"]) == 12 and D(legs[1]["slippage"]) == 2
    assert D(legs[0]["snapshot"]["contract"]["point"]) == D(".05")
    assert legs[1]["snapshot"]["fees"]["account_fee"] == "2"
    assert D(json.loads(legs[1]["finance_result"])["gross"]) == 80
    assert D(json.loads(legs[1]["finance_result"])["platform_difference"]) == 1
    store.instrument("SNAP", "SNAP", "期货", "CNY", 90, {"fee_per_execution": "8"}, key=asset)
    assert Reporting(store).campaign_rows([acct])[0]["net"] == 76
    future = store.trade(acct, asset, 1)
    fill(store, future, AFTER, "open", 1, 105)
    assert store.details(future)[1][0]["fee"] == "8"
    with pytest.raises(ValueError, match="授权"):
        store.correct_financial_parameters(key, reason="结算单", terms={"multiplier": "12"})
    assert not store.financial_audit(key)
    store.correct_financial_parameters(
        key, authorized=True, reason="复核交易所结算单", terms={"multiplier": "12"}, provenance="存档结算单"
    )
    assert state(store, key)["net"] == "92"  # (104 - 100) * 24 - 2 - 2
    assert len(store.financial_audit(key)) == 1
    evidence = store.financial_audit(key)[0]
    assert json.loads(evidence["previous"])["trade"]["factor"] == "20"
    assert json.loads(evidence["revised"])["trade"]["factor"] == "24"
    assert store.details(key)[1][1]["platform_pnl"] == "81"


@pytest.mark.parametrize(
    ("direction", "second", "third", "partial", "final"), [(1, 115, 130, 120, 140), (-1, 85, 70, 80, 60)]
)
def test_multiple_adds_partials_and_flat_cost(ledger, direction, second, third, partial, final):
    store, acct, _, asset = ledger
    key = store.trade(acct, asset, direction)
    fill(store, key, TIME, "open", 1, 100)
    fill(store, key, MIDDLE, "open", 1, second)
    fill(store, key, MIDDLE, "open", 1, third)
    fill(store, key, LATER, "close", 1, partial)
    assert D(state(store, key)["average"]) == second
    assert state(store, key)["qty"] == "2"
    ledger_api = AccountLedger(store)
    assert ledger_api.realized_postings(acct)[-1][2] == 50
    assert ledger_api.balance(acct, AFTER) == 1050
    assert Reporting(store).campaign_rows([acct]) == []
    with pytest.raises(ValueError, match="超过"):
        fill(store, key, AFTER, "close", 3, final)
    assert state(store, key)["qty"] == "2"
    fill(store, key, AFTER, "close", 2, final)
    assert state(store, key)["qty"] == "0"
    assert Reporting(store).campaign_rows([acct])[0]["net"] == 550


def test_reverse_is_atomic_and_cancelled_is_excluded(ledger):
    store, acct, _, asset = ledger
    key = store.trade(acct, asset, 1)
    fill(store, key, TIME, "open", 2, 100)
    with pytest.raises(ValueError, match="超过"):
        store.reverse(key, dict(timestamp=NEXT, qty=2, price=110))
    with pytest.raises(ValueError, match="止损"):
        store.reverse(key, dict(timestamp=NEXT, qty=3, price=110, stop=-1))
    assert len(store.trades(acct)) == 1 and state(store, key)["qty"] == "2"
    opposite = store.reverse(key, dict(timestamp=NEXT, qty=3, price=110, fee=3, spread=6))
    assert state(store, key)["net"] == "198"
    assert state(store, opposite)["net"] == "-1"
    assert state(store, key)["spread"] == "4" and state(store, opposite)["spread"] == "2"
    row, _ = store.details(opposite)
    assert row["direction"] == -1 and state(store, opposite)["qty"] == "1"
    assert D(row["opening_equity"]) == 1198
    cancelled = store.trade(acct, asset, 1, disposition="已撤单")
    with pytest.raises(ValueError, match="撤单"):
        fill(store, cancelled, NEXT, "open", 1, 100)
    assert [row["id"] for row in Reporting(store).campaign_rows([acct])] == [key]


def test_initial_maximum_and_entry_equity_each_have_own_basis(ledger):
    store, acct, _, asset = ledger
    key = store.trade(acct, asset, 1)
    fill(store, key, TIME, "open", 1, 100, stop=95)
    store.cash(acct, MIDDLE, "入金", 1000)
    fill(store, key, MIDDLE, "open", 1, 110)
    # Average 105, two units, stop 95 and point value 10, so maximum was 200.
    store.record_stop(key, LATER, 104)
    store.record_stop(key, "2026-01-01T11:00:00Z", 106)
    store.set_risk(key, 999, 10)
    fill(store, key, AFTER, "close", 2, 115)
    result = state(store, key)
    assert (D(result["risk"]), D(result["maximum_risk"]), D(result["entry_equity"])) == (50, 200, 1000)
    assert (D(result["r"]), D(result["max_r"])) == (4, 1)
    assert return_on_equity(result["account_net"], result["entry_equity"]) == D(".2")


def test_missing_entry_equity_and_no_backfill_of_initial_risk(ledger):
    store, acct, _, asset = ledger
    ambiguous = store.trade(acct, asset, 1)
    fill(store, ambiguous, TIME, "open", 1, 100)
    key = store.trade(acct, asset, 1)
    fill(store, key, MIDDLE, "open", 1, 100)
    assert state(store, key)["entry_equity"] is None
    assert state(store, key)["risk"] is None
    store.review(key, 2, {"目标开仓价格": "100", "预设止损": "90", "计划仓位": "1"})
    store.set_risk(key, 100, 0)
    assert state(store, key)["risk"] is None
    store.correct_financial_parameters(
        key, authorized=True, reason="出示当时风险记录", basis={"initial_risk": 70, "opening_equity": 1010}
    )
    assert D(state(store, key)["risk"]) == 70
    assert D(state(store, key)["entry_equity"]) == 1010


def test_cost_signs_point_tick_and_exact_precision(ledger):
    store, acct, _, _ = ledger
    symbol = store.instrument(
        "ROUND", "ROUND", "自定义", "CNY", 1, {"money_decimals": 2, "money_rounding": "ROUND_HALF_UP"}
    )
    key = store.trade(acct, symbol, 1)
    fill(store, key, TIME, "open", 1, 100, fee="1.005", commission=".505")
    fill(store, key, NEXT, "close", 1, "110.005", tax=".205", swap="-1", rebate=".40", spread=4, slippage=7)
    row = state(store, key)
    assert D(row["gross"]) == D("10.01")
    assert D(row["net"]) == D("7.68")  # 10.01 - 1.01 - .51 - .21 - 1 + .40
    assert monetary_cost(25, "points", 2, 100, ".01", ".05") == 50
    assert monetary_cost(25, "ticks", 2, 100, ".01", ".05") == 250
    assert monetary_cost(".25", "difference", 2, 100) == 50
    with pytest.raises(ValueError, match="快照"):
        monetary_cost(1, "ticks", 1, 1)
    with pytest.raises(ValueError, match="有限"):
        fill(store, store.trade(acct, symbol, 1), NEXT, "open", 1, "NaN")
    assert return_on_equity(10, 0) is None


def test_rate_snapshots_and_missing_marks_and_cash(ledger):
    store, acct, _, _ = ledger
    asset = store.instrument("USD-TEST", "USD-TEST", "外汇", "USD", 1)
    store.save_rate("USD", "CNY", "2025-12-31", 7, "历史一")
    store.save_rate("USD", "CNY", "2026-01-01", 8, "历史二")
    key = store.trade(acct, asset, 1, risk=20)
    fill(store, key, TIME, "open", 2, 100, fee=1)
    fill(store, key, MIDDLE, "close", 1, 103)
    store.cash(acct, MIDDLE, "入金", 10, currency="USD")
    store.save_rate("USD", "CNY", "2026-01-01", 9, "修订报价")
    api = AccountLedger(store)
    assert api.balance(acct, AFTER) == 1097  # 1000 - 7 + 3 * 8 + 10 * 8
    assert api.mtm(acct, DAY) == (1097, None, None)
    store.mark(key, "104", LATER)
    assert api.mtm(acct, DAY) == (1097, 36, 1133)
    assert Reporting(store).campaign_rows([acct]) == []
    fill(store, key, AFTER, "close", 1, 104)
    assert D(state(store, key)["account_net"]) == 53  # -7 + 24 + 4 * 9
    assert Reporting(store).campaign_rows([acct])[0]["net"] == 53

    unknown = store.instrument("EUR-TEST", "EUR-TEST", "外汇", "EUR", 1)
    pending = store.trade(acct, unknown, 1, risk=20)
    fill(store, pending, TIME, "open", 1, 100)
    fill(store, pending, NEXT, "close", 1, 105)
    assert api.balance(acct, AFTER) is None and state(store, pending)["r"] is None
    store.save_rate("EUR", "CNY", "2026-01-01", 8, "事后录入")
    assert api.balance(acct, AFTER) is None
    assert any(issue["trade_id"] == pending for issue in store.financial_issues())
    close = store.details(pending)[1][1]["id"]
    store.correct_financial_parameters(
        pending,
        authorized=True,
        reason="对账",
        fx={close: {"day": "2026-01-01", "rate": 8, "provenance": "结算回单"}},
    )
    assert D(state(store, pending)["account_net"]) == 40
    with pytest.raises(ValueError, match="汇率"):
        store.cash(acct, NEXT, "出金", 10, currency="JPY")


def test_imported_platform_amount_currency_is_preserved(ledger):
    store, acct, _, _ = ledger
    asset = store.instrument("BROKER", "BROKER", "外汇", "USD", 1, {"money_decimals": 2})
    store.save_rate("USD", "CNY", "2025-12-31", 7, "凭证")
    key = store.trade(acct, asset, 1, source="broker")
    fill(store, key, TIME, "open", 1, 100, fee=1, cost_currency="CNY", source="broker")
    fill(
        store,
        key,
        NEXT,
        "close",
        1,
        101,
        fee=1,
        cost_currency="CNY",
        source="broker",
        platform_pnl="7.50",
        platform_currency="CNY",
    )
    assert D(state(store, key)["account_net"]) == 5
    assert Reporting(store).campaign_rows([acct])[0]["net"] == 5
    _, legs = store.details(key)
    assert legs[1]["snapshot"]["original_costs"]["amounts"]["fee"] == "1"
    assert D(json.loads(legs[1]["finance_result"])["platform_difference"]) == D(".50")


def test_returns_drawdown_and_empty_statistics():
    assert mtm_performance(100, [(120, 20), (108, 0)]) == (D("-.1"), (D(".1"), D(".1")))
    assert mtm_performance(100, [(None, 0)]) == (None, (None, None))
    assert mtm_performance(0, [(10, 0)]) == (None, (None, None))
    assert drawdown([D("-10"), D("-30")]) == (20, None)
    assert summarize([])["胜率"] is None
    assert summarize([{"net": "0"}])["保本率"] == 1
    assert summarize([{"net": "1"}])["总盈亏比"] is None
    assert summarize([{"net": "-1"}])["平均盈亏比"] is None


def test_migrate_from_0006_without_manufacturing_snapshots(tmp_path):
    path = tmp_path / "old.sqlite3"
    engine = create_engine(f"sqlite:///{path.as_posix()}")
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "migrations"))
    with engine.begin() as conn:
        config.attributes["connection"] = conn
        command.upgrade(config, "0006")
        conn.exec_driver_sql(
            """INSERT INTO accounts(id,name,kind,initial,currency,zone,platform,fee,risk,notes,created,created_utc_ms)
            VALUES(1,'旧账户','模拟','1000','CNY','Asia/Shanghai','','0','0','',?,1767196740000)""",
            (TIME,),
        )
        conn.exec_driver_sql("INSERT INTO instruments VALUES(1,'LEGACY','旧合约','期货','CNY','999','{}')")
        conn.exec_driver_sql(
            """INSERT INTO trades (id,account_id,instrument_id,direction,created,created_utc_ms,factor,currency,closed,closed_utc_ms,result)
            VALUES(1,1,1,1,?,1767196740000,'10','CNY',?,1767196860000,'{"net":"20"}')""",
            (TIME, NEXT),
        )
        conn.exec_driver_sql(
            """INSERT INTO executions(id,trade_id,timestamp,timestamp_utc_ms,side,qty,price,fee,spread,slippage,swap,adjustment,execution_type,notes,platform_pnl)
            VALUES(1,1,?,1767196740000,'open','1','100','0','0','0','0','0','开仓','保留','12')""",
            (TIME,),
        )
        conn.exec_driver_sql('INSERT INTO reviews VALUES(1,4,\'{"事后总结":"保留"}\')')
        conn.exec_driver_sql("INSERT INTO settings VALUES('mod/demo','true')")
        conn.exec_driver_sql("INSERT INTO definitions(kind,name,config) VALUES('正确标签','保留标签','{}')")
        conn.exec_driver_sql("INSERT INTO trade_values VALUES(1,1,'true')")
        conn.exec_driver_sql("INSERT INTO screenshots VALUES(1,1,4,?)", ("a" * 32 + ".png",))
    engine.dispose()
    db = Database(path)
    store = Store(db, tmp_path)
    assert db.migration_backup.is_file()
    with db.read() as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0008",)
        assert conn.execute("SELECT factor,finance_terms,result FROM trades").fetchone() == (
            "10",
            None,
            '{"net":"20"}',
        )
        assert conn.execute(
            "SELECT platform_pnl,finance_snapshot,finance_result FROM executions"
        ).fetchone() == ("12", None, None)
        assert conn.execute(
            "SELECT name,value FROM definitions JOIN trade_values ON definition_id=definitions.id"
        ).fetchone() == ("保留标签", "true")
        assert conn.execute("SELECT filename FROM screenshots WHERE trade_id=1").fetchone() == (
            "a" * 32 + ".png",
        )
    assert store.financial_issues()[0]["reason"] == "旧成交缺少参数与汇率快照"
    assert store.reviews(1)[4]["事后总结"] == "保留" and store.setting("mod/demo") is True
    db.close()
    reopened = Database(path)
    assert reopened.migration_backup is None
    reopened.close()


def test_quote_settlement_and_account_currency_are_distinct(ledger):
    store, _, acct, _ = ledger
    # Quote in EUR, settle in CNY, account in USD.
    asset = store.instrument("DUAL", "DUAL", "自定义", "CNY", 1, {"quote": "EUR"})
    pending = store.trade(acct, asset, 1)
    with pytest.raises(ValueError, match="报价币"):
        fill(store, pending, TIME, "open", 1, 100)
    assert store.details(pending)[1] == []
    store.save_rate("EUR", "CNY", "2025-12-31", 7, "当日汇率")
    store.save_rate("EUR", "CNY", "2026-01-01", 8, "当日汇率")
    store.save_rate("CNY", "USD", "2025-12-31", ".1", "当日汇率")
    store.save_rate("CNY", "USD", "2026-01-01", ".2", "当日汇率")
    # At TIME the New York account is still on Dec 31.
    fill(store, pending, TIME, "open", 1, 100, stop=95)
    fill(store, pending, LATER, "close", 1, 102)
    result = state(store, pending)
    assert D(result["gross"]) == 16
    assert D(result["account_net"]) == D("3.2")
    assert D(result["risk"]) == D("3.5")


def test_realized_curve_ignores_deposits_and_withdrawals_and_history_mark(ledger):
    store, acct, _, asset = ledger
    key = store.trade(acct, asset, 1)
    fill(store, key, TIME, "open", 1, 100)
    store.cash(acct, MIDDLE, "出金", 200)
    fill(store, key, AFTER, "close", 1, 110)
    store.mark(key, 104, LATER)
    assert AccountLedger(store).mtm(acct, DAY) == (800, 40, 840)
    beginning, curve, mdd, _ = Reporting(store).curves([acct])
    assert beginning == 1000
    assert curve[-1][1:] == (900, 100)
    assert mdd == (0, 0)


def test_gui_historical_correction_requires_authorization(qtbot, tmp_path):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    from trading_terminal.ui.app import Window
    from trading_terminal.ui.trade_dialog import TradeDialog
    from test_gui_and_plugins import click, fill_dialog

    window = Window(tmp_path, calibrate=False)
    qtbot.addWidget(window)
    window.show()
    store = window.store
    acct = store.account("校验账户", "模拟", 1000, "CNY", "Asia/Shanghai")
    asset = store.instrument("GUI", "GUI", "股票", "CNY", 1)
    trade = store.trade(acct, asset, 1, risk=5)
    fill(store, trade, TIME, "open", 1, 100)
    fill(store, trade, NEXT, "close", 1, 110)
    dialog = TradeDialog(window.journal, trade)
    qtbot.addWidget(dialog)
    dialog.show()

    def submit():
        active = QApplication.activeModalWidget()
        active.fields["authorized"].setChecked(True)
        fill_dialog({"reason": "凭单复核", "provenance": "交割记录", "multiplier": "2"})

    QTimer.singleShot(50, submit)
    click(dialog, "历史金融参数修正")
    assert D(state(store, trade)["net"]) == 20
    assert D(state(store, trade)["r"]) == 4
    assert store.financial_audit(trade)[0]["reason"] == "凭单复核"
    dialog.close()
    window.close()
