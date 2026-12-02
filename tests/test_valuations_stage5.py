import json
from datetime import date
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine

from trading_terminal.database import Database
from trading_terminal.periods import Reporting, bounds
from trading_terminal.store import Store
from trading_terminal.timebase import utc_ms

JAN30 = date(2026, 1, 30)
JAN31 = date(2026, 1, 31)
FEB1 = date(2026, 2, 1)
FEB2 = date(2026, 2, 2)


def at(day, hour="10:00"):
    return f"{day}T{hour}:00Z"


def fill(store, trade, day, side, qty, price, fee=0):
    store.execution(trade, dict(timestamp=at(day), side=side, qty=qty, price=price, fee=fee))


@pytest.fixture
def book(tmp_path):
    db = Database(tmp_path / "isolated.sqlite3")
    store = Store(db, tmp_path)
    store.timestamp = lambda: "2026-01-26T00:00:00Z"
    account = store.account("复算主账本", "模拟", 1000, "CNY", "Asia/Shanghai")
    store.timestamp = lambda: "2026-04-01T00:00:00Z"
    asset = store.instrument("LINEAR", "线性合约", "期货", "CNY", 10)
    yield store, account, asset
    db.close()


def test_realized_vs_mtm_and_cross_month_week(book):
    store, account, asset = book
    trade = store.trade(account, asset, 1)
    fill(store, trade, JAN30, "open", 2, 100, 2)
    store.cash(account, at(JAN30), "入金", 100)
    store.cash(account, at(JAN30), "利息", 2)
    store.mark(trade, 103, at(JAN30, "11:00"))
    fill(store, trade, JAN31, "close", 1, 106, 1)
    store.cash(account, at(JAN31), "出金", 50)
    store.mark(trade, 104, at(JAN31, "11:00"))
    store.mark(trade, 105, at(FEB1, "11:00"))
    fill(store, trade, FEB2, "close", 1, 110, 1)
    report = Reporting(store)
    daily, summary = report.valuations([account], JAN30, FEB2)
    columns = [
        "opening_equity",
        "closing_equity",
        "realized",
        "mtm",
        "net_cash",
        "other_equity",
        "opening_unrealized",
        "closing_unrealized",
    ]
    assert [tuple(day[col] for col in columns) for day in daily] == [
        (1000, 1160, -2, 58, 100, 2, 0, 60),
        (1160, 1149, 59, 39, -50, 0, 60, 40),
        (1149, 1159, 0, 10, 0, 0, 40, 50),
        (1159, 1208, 99, 49, 0, 0, 50, 0),
    ]
    assert summary["realized"] == summary["mtm"] == 156
    assert summary["reconciliation"] == 0 and summary["incomplete"] == 0
    assert all(row["reconciliation"] == 0 for row in daily)
    _, week = report.valuations([account], *bounds(JAN31, "周"))
    assert week["count"] == 7
    assert (week["realized"], week["mtm"], week["opening_equity"], week["closing_equity"]) == (
        57,
        107,
        1000,
        1159,
    )
    _, january_part = report.valuations([account], date(2026, 1, 26), JAN31)
    _, february_part = report.valuations([account], FEB1, FEB1)
    assert week["mtm"] == january_part["mtm"] + february_part["mtm"]
    assert report.campaign_rows([account], *bounds(JAN31, "周")) == []
    assert report.campaign_rows([account], FEB2, FEB2)[0]["net"] == 156
    assert report.valuations([account], JAN30, FEB2)[0] == daily


def test_missing_cost_mark_and_opening_equity_propagation(book):
    store, account, asset = book
    key = store.trade(account, asset, 1)
    fill(store, key, JAN30, "open", 1, 100)
    store.mark(key, 103, at(JAN31))
    rows, summary = Reporting(store).valuations([account], JAN30, FEB1)
    assert rows[0]["realized"] == 0
    assert rows[0]["closing_equity"] is rows[0]["mtm"] is None
    assert rows[1]["closing_equity"] == 1030 and rows[1]["mtm"] is None
    assert rows[2]["opening_equity"] == 1030 and rows[2]["closing_equity"] is None
    assert summary["realized"] == 0 and summary["mtm"] is summary["mtm_return"] is None
    assert summary["incomplete"] == 3
    with store.db.read() as conn:
        assert conn.execute("SELECT closing_equity FROM daily_valuations ORDER BY day").fetchall() == [
            (None,),
            ("1030",),
            (None,),
        ]
    early, _ = Reporting(store).valuations([account], date(2026, 1, 25), date(2026, 1, 25))
    assert "缺少账本期初基准" in early[0]["issues"]
    assert early[0]["opening_equity"] is None


def test_internal_transfer_edits_recalculate_both_accounts(book):
    store, account, _ = book
    store.timestamp = lambda: "2026-01-26T00:00:00Z"
    other = store.account("收款账本", "模拟", 500, "CNY", "Asia/Shanghai")
    store.timestamp = lambda: "2026-04-01T00:00:00Z"
    store.cash(account, at(JAN30), "划转", 120, recipient=other)
    store.cash(account, at(JAN31), "入金", 30)
    report = Reporting(store)
    source, _ = report.valuations([account], JAN30, JAN31)
    receiver, _ = report.valuations([other], JAN30, JAN31)
    assert source[0]["net_cash"] == -120 and receiver[0]["net_cash"] == 120
    combined, summary = report.valuations([account, other], JAN30, JAN31, "CNY")
    assert combined[0]["net_cash"] == combined[0]["mtm"] == combined[0]["reconciliation"] == 0
    assert (summary["opening_equity"], summary["closing_equity"], summary["net_cash"]) == (1500, 1530, 30)
    with store.db.read() as conn:
        move = conn.execute(
            "SELECT id FROM cash WHERE account_id=? AND transfer IS NOT NULL", (account,)
        ).fetchone()[0]
        deposit = conn.execute(
            "SELECT id FROM cash WHERE account_id=? AND kind='入金'", (account,)
        ).fetchone()[0]
    store.change_cash(account, move, authorized=True, reason="对账撤销", remove=True)
    store.change_cash(account, deposit, authorized=True, reason="到账日更正", timestamp=at(JAN30), amount=40)
    corrected, summary = report.valuations([account, other], JAN30, JAN31, "CNY")
    assert [row["net_cash"] for row in corrected] == [40, 0]
    assert summary["closing_equity"] == 1540
    with store.db.read() as conn:
        assert conn.execute("SELECT count(*) FROM cash_corrections").fetchone() == (2,)


def test_marks_and_fx_corrections_do_not_rewrite_execution_fx(book):
    store, account, _ = book
    asset = store.instrument("DOLLAR", "美元合约", "期货", "USD", 1)
    key = store.trade(account, asset, 1)
    store.save_rate("USD", "CNY", JAN30, 7, "汇率表")
    fill(store, key, JAN30, "open", 1, 100, 1)
    store.mark(key, 105, at(JAN30, "11:00"))
    store.mark(key, 104, at(JAN31, "11:00"))
    report = Reporting(store)
    before = report.valuations([account], JAN30, JAN31)[0]
    assert [row["mtm"] for row in before] == [28, -7]
    store.save_rate("USD", "CNY", JAN30, 8, "修正后的日估值率")
    revised = report.valuations([account], JAN30, JAN31)[0]
    assert [row["mtm"] for row in revised] == [33, -8]
    assert revised[0]["realized"] == -7
    leg = store.details(key)[1][0]
    store.correct_financial_parameters(
        key,
        authorized=True,
        reason="入账汇率更正",
        fx={leg["id"]: {"rate": "8", "day": str(JAN30), "provenance": "银行单据"}},
    )
    assert report.valuations([account], JAN30, JAN31)[0][0]["realized"] == -8


def test_cascades_rollback_and_are_repeatable(book, monkeypatch):
    store, account, asset = book
    key = store.trade(account, asset, 1)
    fill(store, key, JAN30, "open", 1, 100)
    store.mark(key, 103, at(JAN30, "11:00"))
    fill(store, key, JAN31, "close", 1, 105)
    report = Reporting(store)
    before = report.valuations([account], JAN30, FEB1)[0]
    execution = store.details(key)[1][-1]
    original = store.daily.save

    def fail_after_write(*args):
        original(*args)
        raise RuntimeError("模拟统计写入失败")

    def move():
        store.correct_financial_parameters(
            key, authorized=True, reason="成交改期", timestamps={execution["id"]: at(FEB1)}
        )

    with monkeypatch.context() as patch:
        patch.setattr(store.daily, "save", fail_after_write)
        with pytest.raises(RuntimeError, match="模拟统计"):
            move()
    assert store.details(key)[1][-1] == execution
    assert store.financial_audit(key) == []
    assert report.valuations([account], JAN30, FEB1)[0] == before
    move()
    changed = report.valuations([account], JAN30, FEB1)[0]
    assert [row["realized"] for row in changed] == [0, 0, 50]
    assert changed[1]["closing_equity"] is None
    assert changed[2]["closing_equity"] == 1050
    with store.db.write() as conn:
        store.refresh_valuations(conn, account, JAN31)
    assert report.valuations([account], JAN30, FEB1)[0] == changed
    store.delete(key)
    assert report.valuations([account], JAN30, FEB1)[0][-1]["realized"] == 0
    store.delete(key, deleted=False)
    assert report.valuations([account], JAN30, FEB1)[0] == changed


def test_daylight_saving_days_use_actual_utc_boundaries(book):
    store, _, _ = book
    store.timestamp = lambda: "2026-01-27T00:00:00Z"
    account = store.account("纽约账本", "模拟", 1000, "USD", "America/New_York")
    store.timestamp = lambda: "2026-12-01T00:00:00Z"
    march = date(2026, 3, 8)
    november = date(2026, 11, 1)
    store.cash(account, "2026-03-09T03:59:59Z", "入金", 10)
    store.cash(account, "2026-03-09T04:00:00Z", "入金", 20)
    report = Reporting(store)
    spring, _ = report.valuations([account], march, date(2026, 3, 9))
    fall, _ = report.valuations([account], november, november)
    assert spring[0]["end_ms"] - spring[0]["start_ms"] == 23 * 3600000
    assert fall[0]["end_ms"] - fall[0]["start_ms"] == 25 * 3600000
    assert [row["net_cash"] for row in spring] == [10, 20]
    assert spring[0]["end_ms"] == spring[1]["start_ms"]


def test_0008_upgrade_and_reversible_downgrade(tmp_path):
    path = tmp_path / "previous.sqlite3"
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "migrations"))
    engine = create_engine(f"sqlite:///{path.as_posix()}")
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "0007")
        stamp = at(JAN30)
        conn.exec_driver_sql(
            """INSERT INTO accounts(id,name,kind,initial,currency,zone,platform,fee,risk,notes,created,created_utc_ms)
                 VALUES(1,'原账户','模拟','1000','CNY','Asia/Shanghai','','0','0','',?,?)""",
            (stamp, utc_ms(stamp)),
        )
        conn.exec_driver_sql(
            """INSERT INTO daily_equity(account_id,day,currency,balance,floating,equity,cutoff,cutoff_utc_ms)
                 VALUES(1,?,'CNY','1000','0','1000',?,?)""",
            (str(JAN30), at(JAN31), utc_ms(at(JAN31))),
        )
        conn.exec_driver_sql("INSERT INTO settings VALUES('mod/test',?)", (json.dumps({"intact": True}),))
    db = Database(path)
    with db.read() as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0008",)
        assert conn.execute("SELECT count(*) FROM daily_valuations").fetchone() == (0,)
        assert conn.execute("SELECT equity FROM daily_equity WHERE account_id=1").fetchone() == ("1000",)
    assert db.migration_backup.is_file()
    db.close()
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "0007")
        assert conn.exec_driver_sql("SELECT version_num FROM alembic_version").scalar() == "0007"
        assert conn.exec_driver_sql("SELECT equity FROM daily_equity WHERE account_id=1").scalar() == "1000"
        assert (
            conn.exec_driver_sql("SELECT name FROM sqlite_master WHERE name='daily_valuations'").scalar()
            is None
        )
        assert json.loads(
            conn.exec_driver_sql("SELECT value FROM settings WHERE key='mod/test'").scalar()
        ) == {"intact": True}
    engine.dispose()


def test_combined_cross_currency_uses_reconcilable_equity_adjustments(book):
    store, account, _ = book
    store.timestamp = lambda: "2026-01-26T00:00:00Z"
    other = store.account("外币账本", "模拟", 100, "USD", "Asia/Shanghai")
    store.timestamp = lambda: "2026-04-01T00:00:00Z"
    store.save_rate("USD", "CNY", date(2026, 1, 29), 7, "对账日汇率")
    store.save_rate("USD", "CNY", JAN30, 8, "对账日汇率")
    store.cash(account, at(JAN30), "划转", 160, recipient=other, incoming=20)
    combined, summary = Reporting(store).valuations([account, other], JAN30, JAN30, "CNY")
    assert combined[0]["net_cash"] == combined[0]["mtm"] == 0
    assert summary["opening_equity"] == 1700 and summary["closing_equity"] == 1800
    assert combined[0]["other_equity"] == 100
    assert combined[0]["reconciliation"] == 0


def test_windows_statistics_modes_and_missing_valuation(qtbot, tmp_path):
    from trading_terminal.ui.analytics import qdate
    from trading_terminal.ui.app import Window

    window = Window(tmp_path, safe=True, calibrate=False)
    qtbot.addWidget(window)
    window.show()
    store = window.store
    store.timestamp = lambda: "2026-01-27T00:00:00Z"
    account = store.account("盯市界面", "模拟", 1000, "CNY", "Asia/Shanghai")
    store.timestamp = lambda: "2026-04-01T00:00:00Z"
    asset = store.instrument("MTM", "测试", "期货", "CNY", 10)
    trade = store.trade(account, asset, 1)
    fill(store, trade, JAN30, "open", 1, 100, 2)
    window.reload_accounts(account)
    window.nav.setCurrentRow(3)
    page = window.stacked.widget(3)
    page.day.setDate(qdate(JAN30))
    assert "Realized" in page.heading.text() and "CNY" in page.heading.text()
    assert page.daily_grid.item(0, 3).value == -2
    assert "估值或对账不完整" in page.heading.text()
    page.mode.setCurrentIndex(page.mode.findData("mtm"))
    assert page.detail_tabs.currentWidget() is page.daily_grid
    assert "MTM" in page.heading.text()
    assert page.daily_grid.item(0, 4).text() == "N/A"
    assert "缺少当日有效标价" in page.daily_grid.item(0, 10).text()
    store.mark(trade, 104, at(JAN30, "11:00"))
    qtbot.waitUntil(lambda: page.daily_grid.item(0, 4) is not None and page.daily_grid.item(0, 4).value == 38)
    assert page.daily_grid.item(0, 2).value == 1038
    assert page.daily_grid.item(0, 10).text() == "完整"
    window.close()


def test_missing_fx_keeps_native_records_and_marks_daily_values_unavailable(book):
    store, account, _ = book
    asset = store.instrument("MISSING-FX", "无换汇凭证", "期货", "USD", 1)
    key = store.trade(account, asset, 1)
    fill(store, key, JAN30, "open", 1, 100, 1)
    store.mark(key, 103, at(JAN30, "11:00"))
    rows, stats = Reporting(store).valuations([account], JAN30, JAN30)
    row = rows[0]
    assert row["opening_equity"] == 1000
    assert row["realized"] is row["closing_equity"] is row["mtm"] is None
    assert "缺少成交入账汇率" in row["issues"] and "缺少估值汇率" in row["issues"]
    assert stats["realized_return"] is stats["mtm_return"] is None
    assert json.loads(store.details(key)[0]["result"])["net"] == "-1"


def test_realized_as_of_now_without_persisting_current_day_mtm(book):
    store, account, asset = book
    day = date(2026, 4, 1)
    key = store.trade(account, asset, 1)
    store.execution(key, dict(timestamp=at(day, "00:00"), side="open", qty=1, price=100, fee=2))
    store.execution(key, dict(timestamp=at(day, "01:00"), side="close", qty=1, price=110, fee=1))
    report = Reporting(store)
    _, curve, _, _ = report.curves([account], start=day, end=day, before=utc_ms(store.timestamp()) + 1)
    assert curve == [(day, 998, -2)]
    assert report.valuations([account], day, day)[0] == []


def test_transfer_revoke_rolls_back_both_snapshot_ranges_on_error(book, monkeypatch):
    store, account, _ = book
    store.timestamp = lambda: "2026-01-27T00:00:00Z"
    other = store.account("第二账本", "模拟", 1000, "CNY", "Asia/Shanghai")
    store.timestamp = lambda: "2026-04-01T00:00:00Z"
    store.cash(account, at(JAN30), "划转", 40, recipient=other)
    report = Reporting(store)
    before = report.valuations([account, other], JAN30, JAN31, "CNY")
    with store.db.read() as conn:
        key = conn.execute("SELECT min(id) FROM cash").fetchone()[0]
    save = store.daily.save

    def fail_second(conn, acct, start, end):
        rows = save(conn, acct, start, end)
        if acct["id"] == other:
            raise RuntimeError("第二账本统计写入失败")
        return rows

    monkeypatch.setattr(store.daily, "save", fail_second)
    with pytest.raises(RuntimeError, match="第二账本"):
        store.change_cash(account, key, authorized=True, reason="撤销测试", remove=True)
    with store.db.read() as conn:
        assert conn.execute("SELECT count(*) FROM cash").fetchone() == (2,)
        assert conn.execute("SELECT count(*) FROM cash_corrections").fetchone() == (0,)
    assert report.valuations([account, other], JAN30, JAN31, "CNY") == before
