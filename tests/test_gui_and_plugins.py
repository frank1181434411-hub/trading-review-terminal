import copy
import json
import shutil
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QPlainTextEdit, QPushButton

from trading_terminal.backup import backup, restore
from trading_terminal.extensions import Extensions
from trading_terminal.plugins import Plugins
from trading_terminal.ui.app import Window
from test_store import NEXT, TIME

EXAMPLE = Path(__file__).resolve().parents[1] / "mods" / "example_mod"


def click(widget, label):
    control = next(
        button for button in widget.findChildren(QPushButton) if button.isVisible() and button.text() == label
    )
    control.click()


def fill_dialog(values):
    dialog = QApplication.activeModalWidget()
    assert dialog is not None, "Form did not open"
    for key, value in values.items():
        field = dialog.fields[key]
        if isinstance(field, QPlainTextEdit):
            field.setPlainText(value)
        else:
            field.setText(value)
    dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok).click()


def test_desktop_ledger_workflow(qtbot, tmp_path):
    window = Window(tmp_path)
    qtbot.addWidget(window)
    window.show()
    window.to_settings()
    QTimer.singleShot(40, lambda: fill_dialog({"name": "UI 测试账户", "initial": "1000"}))
    click(window.settings, "新增")
    assert window.account()
    window.store.instrument("TEST", "测试", "股票", "CNY", 1)
    window.nav.setCurrentRow(1)

    def fill_trade():
        fill_dialog({"risk": "10"})
        QTimer.singleShot(30, edit_trade)

    def edit_trade():
        dialog = QApplication.activeModalWidget()
        try:
            QTimer.singleShot(30, lambda: fill_dialog({"timestamp": TIME, "price": "100"}))
            click(dialog, "新增成交")
            QTimer.singleShot(30, lambda: fill_dialog({"timestamp": NEXT, "price": "110"}))
            click(dialog, "新增成交")
            assert dialog.executions.rowCount() == 2
            dialog.tabs.setCurrentIndex(4)
            QTimer.singleShot(30, lambda: fill_dialog({"事后总结": "复盘说明", "执行评分": "9"}))
            click(dialog, "编辑并保存")
        finally:
            dialog.accept()

    QTimer.singleShot(30, fill_trade)
    click(window.journal, "新增主交易")
    assert window.journal.grid.rowCount() == 1
    record = window.store.trades(window.account())[0]
    assert json.loads(record["result"])["net"] == "10"
    assert window.store.reviews(record["id"])[4]["执行评分"] == "9"
    window.toggle_theme()
    assert window.light
    pic = tmp_path / "fixture.png"
    Image.new("RGB", (32, 24), "red").save(pic)
    ext = Extensions(window.store)
    assert ext.add_image(record["id"], 3, pic)
    assert len(ext.images(record["id"])) == 1
    window.nav.setCurrentRow(3)
    window.nav.setCurrentRow(0)
    for index in range(window.dashboard.view.count()):
        window.dashboard.view.setCurrentIndex(index)
    account = window.account()
    snapshot = backup(window.store.db, tmp_path / "snapshots")
    window.store.delete(record["id"])
    assert not window.store.trades(account)
    restore(window.store.db, snapshot)
    assert len(window.store.trades(account)) == 1
    results = []
    window.background("验证作业", lambda: 123, results.append)
    qtbot.waitUntil(lambda: results == [123], timeout=3000)
    window.close()
    again = Window(tmp_path)
    qtbot.addWidget(again)
    assert again.light and len(again.store.trades(account)) == 1
    again.close()


def test_plugins(qtbot, tmp_path):
    window = Window(tmp_path)
    qtbot.addWidget(window)
    mods = window.plugins.path
    shutil.copytree(EXAMPLE, mods / "example_mod")
    plugin = Plugins(window.store)
    item = plugin.scan()[0]
    assert not item["enabled"]
    plugin.load()
    assert not plugin.registered("page")
    plugin.enable(item, True)
    assert not Plugins(window.store, safe=True).registered("page")
    plugin.load()
    assert plugin.registered("metric")[0][1]([{"initial_risk": "5"}]) == "100.0%"
    page = plugin.registered("page")[0][1]()
    qtbot.addWidget(page)
    (mods / "invalid").mkdir()
    (mods / "invalid" / "manifest.json").write_text("{", encoding="utf-8")
    assert any(item["status"] != "兼容" for item in plugin.scan() if item["directory"].name == "invalid")
    shutil.copytree(EXAMPLE, mods / "duplicate")
    assert sum(item["status"] == "MOD ID 冲突" for item in plugin.scan()) == 2
    manifest = json.loads((EXAMPLE / "manifest.json").read_text(encoding="utf-8"))
    folder = mods / "third"
    folder.mkdir()
    revised = copy.deepcopy(manifest)
    revised.update(id="third", api_version="99")
    file = folder / "manifest.json"
    file.write_text(json.dumps(revised), encoding="utf-8")
    assert any("不兼容" in item["status"] for item in plugin.scan())
    revised["api_version"] = "1.0"
    file.write_text(json.dumps(revised), encoding="utf-8")
    (folder / "main.py").write_text("raise RuntimeError('init failure')", encoding="utf-8")
    plugin = Plugins(window.store)
    plugin.enable(next(r for r in plugin.scan() if r.get("id") == "third"), True)
    safe = Plugins(window.store, safe=True)
    safe.load()
    assert not safe.loaded
    plugin.load()
    assert "init failure" in plugin.loaded["third"][0]
    window.close()
