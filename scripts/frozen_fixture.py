from datetime import date
from pathlib import Path
from zipfile import ZipFile
import json
import traceback

from PySide6.QtCore import QTimer
from PySide6.QtGui import QImage
from PySide6.QtWidgets import (
    QApplication,
    QDialogButtonBox,
    QFileDialog,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
)
from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[2]


def click(widget, text):
    button = next(b for b in widget.findChildren(QPushButton) if b.isVisible() and b.text() == text)
    button.click()


def handle_error(action):
    def run():
        try:
            action()
        except Exception:
            (ROOT / "verify-error.txt").write_text(traceback.format_exc(), encoding="utf-8")
            QApplication.exit(7)

    return run


def delayed(action, ms=60):
    QTimer.singleShot(ms, handle_error(action))


def fill(values):
    dialog = QApplication.activeModalWidget()
    for k, v in values.items():
        field = dialog.fields[k]
        if isinstance(field, QPlainTextEdit):
            field.setPlainText(v)
        else:
            field.setText(v)
    dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok).click()


def select(window, name):
    for row in range(window.nav.count()):
        if window.nav.item(row).text() == name:
            window.nav.setCurrentRow(row)
            return window.stacked.currentWidget()
    raise AssertionError(name)


def first(window):
    window.to_settings()
    delayed(lambda: fill({"name": "EXE test", "initial": "1000"}))
    click(window.settings, "新增")
    assert window.account_record()["name"] == "EXE test"
    window.store.instrument("QA", "QA", "股票", "CNY", 1)
    select(window, "交易记录")

    def detail():
        dialog = QApplication.activeModalWidget()
        delayed(lambda: fill({"timestamp": "2026-04-22T09:00:00+08:00", "price": "100"}))
        click(dialog, "新增成交")
        delayed(lambda: fill({"timestamp": "2026-04-22T10:00:00+08:00", "price": "112"}))
        click(dialog, "新增成交")
        assert dialog.executions.rowCount() == 2
        dialog.tabs.setCurrentIndex(5)
        image = QImage(30, 24, QImage.Format.Format_RGB32)
        image.fill(0xFF4477CC)
        from PySide6.QtCore import QBuffer, QIODevice
        from io import BytesIO

        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        image.save(buffer, "PNG")
        dialog.ext.add_image(dialog.key, 1, BytesIO(bytes(buffer.data())))
        dialog.refresh()
        assert dialog.images.rowCount() == 1
        dialog.accept()

    def new_trade():
        fill({"risk": "4"})
        delayed(detail)

    delayed(new_trade)
    click(window.journal, "新增主交易")
    assert window.journal.grid.rowCount() == 1
    mods = select(window, "MOD 管理")
    for row in range(mods.grid.rowCount()):
        if mods.grid.item(row, 1).value == "交易计划覆盖率":
            mods.grid.selectRow(row)
            break

    def approve():
        box = QApplication.activeModalWidget()
        box.button(QMessageBox.StandardButton.Yes).click()

    delayed(approve)
    click(mods, "启用 / 禁用")
    assert any(item["enabled"] for item in mods.entries if item.get("id") == "example_mod")
    assert not window.plugins.registered("metric")
    (ROOT / "first.json").write_text(
        json.dumps({"account": window.account(), "campaign": 1, "external_plugin_enabled": True}),
        encoding="utf-8",
    )
    window.close()


def second(window):
    from trading_terminal.backup import backup, restore
    from trading_terminal.calendars import describe_session
    from trading_terminal.store import Store

    assert "rate_day" in Store.cash.__code__.co_varnames
    store = window.store
    snapshot = backup(store.db, ROOT / "audit-backups")
    from contextlib import closing
    import sqlite3

    with closing(sqlite3.connect(snapshot)) as database:
        database.execute("INSERT INTO settings VALUES ('mod/untrusted-qa','true')")
        database.commit()
    restore(store.db, snapshot)
    assert store.setting("mod/untrusted-qa") is None
    from trading_terminal.market import cache_rows, indexed, viewport
    from trading_terminal.replay import Rules
    from trading_terminal.strategy_worker import run_strategy
    from trading_terminal.tasks import Task
    from decimal import Decimal
    import MetaTrader5

    assert MetaTrader5.__version__
    bars = [
        {"timestamp": f"2025-05-29T00:0{index}:00+00:00", "open": 10, "high": 11, "low": 9, "close": 10}
        for index in range(3)
    ]
    cache_rows(window.store, bars, "QA", "打包测试夹具", "1m")
    assert len(viewport(window.store, indexed(window.store)[0]["id"], bars[-1]["timestamp"])) == 3
    replay = select(window, "行情回放")
    assert not replay.jump_button.isEnabled()
    program = ROOT / "verify_strategy.py"
    program.write_text("def on_bar(bar, state):\n    return {'action': 'hold'}\n", encoding="utf-8")
    config = Rules(*(Decimal(value) for value in (100, 1, 1, 1, 1, 0, 1)), False, lambda stamp: stamp[:10])
    assert run_strategy(program, bars, config, Task())["余额"] == "100"

    assert describe_session(date(2025, 7, 3), "XNYS", {}) == "提前收盘"
    assert window.account_record()["name"] == "EXE test"
    record = window.store.trades(window.account())[0]
    assert json.loads(record["result"])["net"] == "12"
    select(window, "计划覆盖率")
    select(window, "总览看板")
    assert any(
        window.dashboard.metrics.item(i, 0).value == "交易计划覆盖率"
        for i in range(window.dashboard.metrics.rowCount())
    )
    io = select(window, "数据导入导出")
    path = ROOT / "frozen_report.xlsx"
    original = QFileDialog.getSaveFileName
    QFileDialog.getSaveFileName = lambda *args, **kwargs: (str(path), "*.xlsx")
    try:
        click(io, "导出当前看板筛选")
    finally:
        QFileDialog.getSaveFileName = original

    def verify_export():
        box = QApplication.activeModalWidget()
        if not isinstance(box, QMessageBox):
            delayed(verify_export)
            return
        assert box.windowTitle() == "导出完成", box.text()
        book = load_workbook(path, read_only=True)
        assert len(book.worksheets) == 6 and book.worksheets[-1]["H2"].value == 12
        book.close()
        with ZipFile(path) as workbook:
            assert any(name.startswith("xl/media/") for name in workbook.namelist())
        box.accept()
        (ROOT / "second.json").write_text(
            json.dumps(
                {
                    "persisted_net": 12,
                    "workbook_sheets": 6,
                    "external_page_and_metric": True,
                }
            ),
            encoding="utf-8",
        )
        delayed(window.close)

    delayed(verify_export)


def run():
    window = next(w for w in QApplication.topLevelWidgets() if hasattr(w, "journal"))
    (second if (ROOT / "first.json").exists() else first)(window)


def register(api):
    api.subscribe_event("application_started", lambda data: delayed(run, 300))
