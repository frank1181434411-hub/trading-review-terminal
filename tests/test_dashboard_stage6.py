import math
import os
from datetime import date, datetime
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFileDialog

from trading_terminal.dashboard_report import DAILY_COLUMNS, PERIOD_COLUMNS, SUMMARY_COLUMNS, assemble
from trading_terminal.excel import export_dashboard_xlsx
from trading_terminal.ui.app import Window

JAN30 = date(2026, 1, 30)
JAN31 = date(2026, 1, 31)
FEB1 = date(2026, 2, 1)
FEB2 = date(2026, 2, 2)


def values(sheet):
    return {row[0]: row[1] for row in sheet.iter_rows(min_row=2, values_only=True)}


def numerics(sheet, columns, keys):
    indexes = {key: i for i, (_, key) in enumerate(columns)}
    return [tuple(row[indexes[key]] for key in keys) for row in sheet.iter_rows(min_row=2, values_only=True)]


def test_dashboard_workbook_from_ui_and_live_revaluation(qtbot, tmp_path, monkeypatch):
    window = Window(tmp_path, safe=True, calibrate=False)
    qtbot.addWidget(window)
    window.show()
    store = window.store
    store.timestamp = lambda: "2026-01-26T00:00:00Z"
    account = store.account("样例账本", "模拟", 1000, "CNY", "Asia/Shanghai")
    store.timestamp = lambda: "2026-02-02T11:00:00Z"
    asset = store.instrument("SAMPLE", "样例合约", "期货", "CNY", 10)
    trade = store.trade(account, asset, 1)

    def fill(day, side, qty, price, fee):
        store.execution(trade, dict(timestamp=f"{day}T10:00:00Z", side=side, qty=qty, price=price, fee=fee))

    fill(JAN30, "open", 2, 100, 2)
    store.cash(account, f"{JAN30}T11:00:00Z", "入金", 100)
    store.mark(trade, 103, f"{JAN30}T11:00:00Z")
    fill(JAN31, "close", 1, 106, 1)
    store.mark(trade, 105, f"{FEB1}T11:00:00Z")
    fill(FEB2, "close", 1, 110, 1)
    page = window.dashboard
    page.start, page.end = JAN30, FEB2
    page.filters = {"code": "SAMPLE"}
    window.reload_accounts(account)
    assert "估值状态" in page.heading.text() and "CNY" in page.heading.text()
    assert page.daily_grid.rowCount() == 4 and page.period_grid.rowCount() == 2
    assert [row["realized"] for row in page.snapshot.daily] == [-2, 59, 0, 99]
    assert [row["cumulative"] for row in page.snapshot.daily] == [-2, 57, 57, 156]
    assert "仅 Realized" in page.daily_grid.item(3, 10).text()
    page.mode.setCurrentIndex(page.mode.findData("mtm"))
    line = page.trend.listDataItems()[0]
    assert line.opts["connect"] == "finite"
    assert (line.yData[0], line.yData[2]) == (1158, 1207) and math.isnan(line.yData[1])
    assert len(line.yData) == 3
    output = (
        Path(os.environ["STAGE6_SAMPLE"]) if "STAGE6_SAMPLE" in os.environ else tmp_path / "看板验收.xlsx"
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(output), ""))
    done = []
    monkeypatch.setattr("trading_terminal.ui.analytics.message", lambda *a: done.append(a))
    qtbot.mouseClick(page.export_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: bool(done), timeout=10000)
    workbook = load_workbook(output)
    try:
        assert workbook.sheetnames == ["汇总", "周期统计", "每日明细"]
        summary = values(workbook["汇总"])
        assert summary["账户"] == "样例账本"
        assert summary["计价币"] == "CNY"
        assert "Asia/Shanghai" in summary["账本时区"]
        assert summary["主单筛选"] == "code=SAMPLE"
        assert summary["范围开始（空白为不限）"] == datetime(2026, 1, 30)
        assert summary["Realized 净盈亏"] == 156
        assert summary["净资金流（已结日）"] == 100
        assert summary["MTM 盯市盈亏"] is None
        daily = workbook["每日明细"]
        assert daily.max_row == page.daily_grid.rowCount() + 1
        expected = ["day", "closing_equity", "realized", "mtm", "net_cash", "cumulative", "status"]
        actual = numerics(daily, DAILY_COLUMNS, expected)
        assert actual == [
            (datetime.combine(row["day"], datetime.min.time()), *(row[key] for key in expected[1:]))
            for row in page.snapshot.daily
        ]
        assert daily["A2"].data_type == "d" and daily["D4"].data_type == "n"
        assert daily["D4"].value == 0 and daily["C3"].value is None and daily["C5"].value is None
        periods = workbook["周期统计"]
        assert periods.max_row == page.period_grid.rowCount() + 1
        assert numerics(periods, PERIOD_COLUMNS, ["period_start", "period_end", "realized"]) == [
            (datetime(2026, 1, 26), datetime(2026, 2, 1), 57),
            (datetime(2026, 2, 2), datetime(2026, 2, 8), 99),
        ]
        for label, key in SUMMARY_COLUMNS:
            assert (
                summary[label] == page.snapshot.summarize(page.snapshot.daily, page.snapshot.campaigns)[key]
            )
    finally:
        workbook.close()
    store.mark(trade, 104, f"{JAN31}T11:00:00Z")
    qtbot.waitUntil(
        lambda: page.daily_grid.item(1, 2) is not None and page.daily_grid.item(1, 2).value == 1197
    )
    assert page.snapshot.summarize(page.snapshot.daily, page.snapshot.campaigns)["mtm"] == 107
    execution = store.details(trade)[1][-1]["id"]
    store.correct_financial_parameters(
        trade, authorized=True, reason="修正本日费用", charges={execution: {"fee": 2}}
    )
    qtbot.waitUntil(lambda: page.daily_grid.item(3, 3) is not None and page.daily_grid.item(3, 3).value == 98)
    assert page.snapshot.daily[-1]["cumulative"] == 155
    page.filters = {"code": "不会命中"}
    page.refresh()
    assert page.snapshot.summarize(page.snapshot.daily, page.snapshot.campaigns)["closed_count"] == 0
    window.close()


def test_empty_workbook_and_failed_save_leave_destination_intact(tmp_path, monkeypatch):
    snapshot = assemble([], None, None, "CNY", {}, "2026-02-02T00:00:00Z", [], [], [], ("", "", ""))
    output = tmp_path / "空报表.xlsx"
    assert export_dashboard_xlsx(output, snapshot, "周") == 0
    workbook = load_workbook(output)
    try:
        assert workbook["周期统计"].max_row == workbook["每日明细"].max_row == 1
        assert values(workbook["汇总"])["Realized 净盈亏"] is None
        assert values(workbook["汇总"])["已关闭主单"] == 0
    finally:
        workbook.close()
    previous = output.read_bytes()
    with pytest.raises(FileExistsError):
        export_dashboard_xlsx(output, snapshot, "周")
    assert output.read_bytes() == previous

    def fail(self, path):
        Path(path).write_bytes(b"incomplete")
        raise OSError("模拟保存失败")

    monkeypatch.setattr(Workbook, "save", fail)
    failed = tmp_path / "失败报表.xlsx"
    with pytest.raises(OSError, match="模拟保存失败"):
        export_dashboard_xlsx(failed, snapshot, "周")
    assert not failed.exists()
    assert list(tmp_path.iterdir()) == [output]
