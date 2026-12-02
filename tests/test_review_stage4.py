import json
from datetime import date
from decimal import Decimal

import pytest
from PIL import Image
from PySide6.QtCore import QPoint, QPointF, QTimer, Qt
from PySide6.QtGui import QImage, QWheelEvent
from PySide6.QtWidgets import QApplication, QFileDialog, QLabel

from trading_terminal.calendars import archive_path
from trading_terminal.database import Database
from trading_terminal.extensions import Extensions
from trading_terminal.periods import Reporting, bounds
from trading_terminal.store import Store
from trading_terminal.ui.analytics import LEG_NODE, PERIOD_NODE, TRADE_NODE, qdate
from trading_terminal.ui.app import Window
from trading_terminal.ui.image_view import ScreenshotView
from trading_terminal.ui.trade_dialog import TradeDialog
from test_gui_and_plugins import click, fill_dialog
from test_store import TIME, NEXT

JAN = date(2026, 1, 31)
FEB = date(2026, 2, 1)
MON = date(2026, 2, 2)
OPEN = "2026-01-30T05:00:00Z"
PARTIAL = "2026-01-31T07:00:00Z"
CLOSE = "2026-02-01T07:00:00Z"
MOVED = "2026-02-02T07:00:00Z"


def fill(store, trade, stamp, side, qty, price):
    store.execution(trade, dict(timestamp=stamp, side=side, qty=qty, price=price))


def setup_templates(ext):
    checklist = ext.define("Checklist", "盘前检查", {"items": ["检查趋势", "核对止损"]})
    rating = ext.define("评级标准", "纪律标准", {"grades": {"B": "大体按计划"}, "scores": {"8": "少量偏差"}})
    ext.define("策略", "趋势", {"checklist": checklist})
    return checklist, rating


def test_checklist_ratings_and_review_snapshots_survive_template_changes(ledger):
    store, acct, _, asset = ledger
    ext = Extensions(store)
    checklist, rating = setup_templates(ext)
    key = store.trade(acct, asset, 1)
    ext.save_review(
        key,
        2,
        {"策略名称": "趋势", "事前评级": "B"},
        checklist=checklist,
        checked=[True, False],
        rating=rating,
    )
    ext.save_review(key, 4, {"执行评分": "8", "事后评级": "B"})
    saved = store.reviews(key)
    ext.define(
        "Checklist", "盘前检查新版", {"items": ["完全不同", "同条数内容"]}, active=False, key=checklist
    )
    ext.define("评级标准", "纪律标准新版", {"grades": {"B": "已变更"}}, active=False, key=rating)
    assert Extensions(store).review_templates()["Checklist"] == []
    assert store.reviews(key) == saved
    ext.save_review(key, 2, {"策略名称": "趋势", "事前评级": "B"}, checked=[True, True])
    result = store.reviews(key)
    assert result[2]["_checklist"]["name"] == "盘前检查"
    assert result[2]["_checklist"]["items"] == [
        {"text": "检查趋势", "checked": True},
        {"text": "核对止损", "checked": True},
    ]
    assert result[4]["_rating"]["scores"]["8"] == "少量偏差"
    assert result[2]["_rating"]["grades"]["B"] == "大体按计划"
    store.review(key, 2, {"Checklist": "旧调用方式", "事前评级": "C"})
    assert store.reviews(key)[2]["_checklist"] == result[2]["_checklist"]


@pytest.mark.parametrize(("direction", "start", "target"), [(1, "99.9", "100"), (-1, "100.1", "100")])
def test_direction_tolerance_missing_and_authorized_recalculation(ledger, direction, start, target):
    store, acct, _, asset = ledger
    key = store.trade(acct, asset, direction)
    ext = Extensions(store)
    definition = ext.define("数值检定", "沿方向进场", {"operator": "沿方向", "tolerance": ".1"})
    ext.assign(key, definition, {"target": target})
    rule = ext.values(key)[definition]
    assert ext.rule_detail(*store.details(key), rule).status == "无法检定"
    fill(store, key, TIME, "open", 1, start)
    fill(store, key, NEXT, "close", 1, 109)
    record, legs = store.details(key)
    detail = ext.rule_detail(record, legs, rule)
    assert (detail.name, detail.status, detail.actual, detail.target) == (
        "沿方向进场",
        "通过",
        Decimal(start),
        Decimal(target),
    )
    assert ext.rule_detail({**record, "direction": None}, legs, rule).reason == "缺少有效交易方向"
    assert ext.rule_detail(record, legs, {**rule, "target": ""}).reason == "缺少目标阈值"
    ext.define("数值检定", "新版", {"operator": "逆方向", "tolerance": 0}, key=definition)
    ext.assign(key, definition, {"notes": "更新说明"})
    assert ext.values(key)[definition]["rule"] == rule["rule"]
    execution_id = legs[0]["id"]
    # Re-evaluate the same frozen rule after an authorized change of an actual financial field.
    net_rule = ext.define("数值检定", "净盈亏阈值", {"field": "net", "operator": "不低于"})
    ext.assign(key, net_rule, {"target": -100})
    uncertain = ext.define("数值检定", "缺少目标", {"field": "net"})
    ext.assign(key, uncertain, {})
    error_label = ext.define("错误标签", "违纪", {})
    ext.assign(key, error_label, True)
    store.correct_financial_parameters(
        key, authorized=True, reason="凭证复核", charges={execution_id: {"fee": "300"}}
    )
    rows = Reporting(store).campaign_rows([acct])
    assert rows[0]["检定"] == ["通过", "矛盾", "无法检定"]
    assert rows[0]["错误标签"] == ["违纪"]
    report = Reporting(store).report(rows)
    assert report["逻辑一致率"] == Decimal(".5")
    assert (report["检定通过"], report["检定矛盾"], report["无法检定"]) == (1, 1, 1)
    assert Reporting(store).campaign_rows([acct], filters={"检定": "一致"})[0]["id"] == key
    # An edit outside the tolerance still uses the original frozen operator.
    fill_price = "99.89" if direction == 1 else "100.11"
    store.execution(key, {**store.details(key)[1][0], "price": fill_price}, key=execution_id)
    assert ext.rule_detail(*store.details(key), ext.values(key)[definition]).status == "矛盾"


def test_archive_cross_month_deduplicates_and_preserves_notes_on_correction(ledger):
    store, acct, _, asset = ledger
    report = Reporting(store)
    trade = store.trade(acct, asset, 1)
    fill(store, trade, OPEN, "open", 2, 100)
    fill(store, trade, PARTIAL, "close", 1, 105)
    fill(store, trade, CLOSE, "close", 1, 110)
    assert bounds(FEB, "周") == bounds(JAN, "周") == (date(2026, 1, 26), FEB)
    assert archive_path(JAN)[2] == "2026-01-26 至 2026-01-31"
    assert archive_path(FEB)[2] == "2026-02-01 至 2026-02-01"
    assert report.campaign_rows([acct], *bounds(JAN, "月")) == []
    assert len(report.campaign_rows([acct], *bounds(JAN, "周"))) == 1
    assert len(report.campaign_rows([acct], *bounds(JAN, "年"))) == 1
    assert [(day, pnl) for day, _, pnl in report.curves([acct], end=FEB)[1]] == [(JAN, 50), (FEB, 150)]
    for kind, day in (("日", FEB), ("周", JAN), ("月", FEB), ("年", FEB)):
        report.period(acct, kind, day, {"archived": True, "notes": kind + "原备注"})
    assert report.period(acct, "周", FEB)["notes"] == "周原备注"
    entries, saved = report.archive_entries(acct, date(2026, 1, 1), MON)
    assert [(day, key, closed) for day, key, _, closed, _ in entries] == [
        (date(2026, 1, 30), trade, False),
        (JAN, trade, False),
        (FEB, trade, True),
    ]
    assert len(saved) == 4
    _, legs = store.details(trade)
    store.correct_financial_parameters(
        trade, authorized=True, reason="修正成交日", timestamps={legs[-1]["id"]: MOVED}
    )
    assert report.campaign_rows([acct], *bounds(FEB, "周")) == []
    assert [row["id"] for row in report.campaign_rows([acct], *bounds(MON, "日"))] == [trade]
    store.delete(trade)
    assert report.archive_entries(acct, MON, MON)[0] == []
    store.delete(trade, False)
    assert report.archive_entries(acct, MON, MON)[0][0][1] == trade
    for kind, day in (("日", FEB), ("周", FEB), ("月", FEB), ("年", FEB)):
        assert report.period(acct, kind, day)["notes"] == kind + "原备注"
        assert report.period(acct, kind, day)["archived"] == 1
    report.period(acct, "周", FEB, {"archived": False})
    assert report.period(acct, "周", JAN)["notes"] == "周原备注"


def test_atomic_save_cleans_images_and_rolls_back_fields_and_finance(ledger, tmp_path, monkeypatch):
    store, acct, _, asset = ledger
    trade = store.trade(acct, asset, 1)
    ext = Extensions(store)
    img = tmp_path / "source.png"
    Image.new("RGB", (20, 20)).save(img)
    ext.save_review(
        trade,
        2,
        {"事前分析": "原内容", "目标开仓价格": "100", "预设止损": "95", "预设止盈": "110", "计划仓位": "1"},
        images=[img],
    )
    before = store.details(trade), store.reviews(trade), ext.images(trade)
    original = ext.link_images

    def fail_after_link(*args):
        original(*args)
        raise ValueError("模拟写入失败")

    with monkeypatch.context() as patch:
        patch.setattr(ext, "link_images", fail_after_link)
        with pytest.raises(ValueError, match="模拟写入失败"):
            ext.save_review(trade, 2, {"事前分析": "更改"}, images=[img])
    assert (store.details(trade), store.reviews(trade), ext.images(trade)) == before
    assert len(list(ext.screenshot_dir().glob("*.png"))) == 1
    with pytest.raises(FileNotFoundError):
        ext.add_images(trade, 3, [img, tmp_path / "missing.png"])
    assert ext.images(trade) == before[2]
    assert len(list(ext.screenshot_dir().glob("*.png"))) == 1


def test_read_existing_0007_payload_and_mod_config(ledger, tmp_path):
    store, acct, _, asset = ledger
    ext = Extensions(store)
    key = store.trade(acct, asset, 1)
    fill(store, key, TIME, "open", 1, 100)
    fill(store, key, NEXT, "close", 1, 110)
    definition = ext.define("数值检定", "旧名称", {"operator": "接近"})
    label = ext.define("正确标签", "既有标签", {})
    ext.assign(key, label, True)
    store.review(key, 2, {"Checklist": "旧自由文本"})
    store.setting("mod/demo", value={"active": True})
    img = tmp_path / "image.png"
    Image.new("RGB", (8, 9)).save(img)
    ext.add_image(key, 3, img)
    old_rule = {"target": "100", "rule": {"field": "first_entry", "operator": "接近", "tolerance": "0"}}
    with store.db.write() as conn:
        conn.execute("INSERT INTO trade_values VALUES(?,?,?)", (key, definition, json.dumps(old_rule)))
    baseline = store.details(key), store.reviews(key), ext.values(key), ext.images(key)
    path = store.db.path
    store.db.close()
    reopened = Database(path)
    try:
        store = Store(reopened, tmp_path)
        ext = Extensions(store)
        with reopened.read() as conn:
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0008",)
        assert reopened.migration_backup is None
        assert (store.details(key), store.reviews(key), ext.values(key), ext.images(key)) == baseline
        assert store.setting("mod/demo") == {"active": True}
        assert ext.rule_result(*store.details(key), ext.values(key)[definition])[1] == "一致"
    finally:
        reopened.close()


def tree_items(root):
    for i in range(root.childCount()):
        child = root.child(i)
        yield child
        yield from tree_items(child)


def test_windows_review_rule_screenshots_and_archive_mutation(qtbot, tmp_path, monkeypatch):
    window = Window(tmp_path, safe=True, calibrate=False)
    qtbot.addWidget(window)
    window.show()
    store = window.store
    acct = store.account("复盘验收", "模拟", 1000, "CNY", "Asia/Shanghai")
    asset = store.instrument("GUI", "GUI", "股票", "CNY", 1)
    key = store.trade(acct, asset, 1)
    window.reload_accounts(acct)
    ext = Extensions(store)
    checklist, rating = setup_templates(ext)
    ext.define("数值检定", "开仓一致", {"operator": "接近", "target": "100", "tolerance": ".01"})
    dialog = TradeDialog(window.journal, key)
    qtbot.addWidget(dialog)
    dialog.show()
    assert "实际 R（Initial 1R）N/A" in dialog.summary.text()

    def stage(stage, values):
        dialog.tabs.setCurrentIndex(stage)
        QTimer.singleShot(40, lambda: fill_dialog(values))
        click(dialog, "编辑并保存")

    stage(1, {"客观事实": "趋势延续"})

    def save_plan():
        form = QApplication.activeModalWidget()
        selector = form.fields["策略名称"]
        selector.setCurrentIndex(selector.findData("趋势"))
        assert form.fields["checklist_template"].currentData() == checklist
        form.checks[0].setChecked(True)
        picker = form.fields["rating_template"]
        picker.setCurrentIndex(picker.findData(rating))
        pre = form.fields["事前评级"]
        pre.setCurrentIndex(pre.findData("B"))
        fill_dialog({"目标开仓价格": "100", "预设止损": "95", "预设止盈": "110", "计划仓位": "2"})

    dialog.tabs.setCurrentIndex(2)
    QTimer.singleShot(40, save_plan)
    click(dialog, "编辑并保存")
    fill(store, key, OPEN, "open", 2, 100)
    fill(store, key, PARTIAL, "close", 1, 105)
    fill(store, key, CLOSE, "close", 1, 110)
    dialog.refresh()
    stage(3, {"执行纪律": "按计划减仓"})
    stage(4, {"执行评分": "8", "事后总结": "继续复核"})
    dialog.close()
    dialog = TradeDialog(window.journal, key)
    qtbot.addWidget(dialog)
    dialog.show()
    assert "✓ 检查趋势" in dialog.stage2.findItems("盘前检查", Qt.MatchFlag.MatchContains)[0].text()
    assert "少量偏差" in dialog.stage4.findItems("纪律标准", Qt.MatchFlag.MatchContains)[0].text()
    assert "计划盈亏比 2" in dialog.summary.text()
    dialog.tabs.setCurrentIndex(6)

    def accept_rule():
        form = QApplication.activeModalWidget()
        assert any("首笔开仓价 100" in label.text() for label in form.findChildren(QLabel))
        fill_dialog({"target": "100.01"})

    def select_rule():
        QTimer.singleShot(40, accept_rule)
        click(QApplication.activeModalWidget(), "开仓一致")

    QTimer.singleShot(40, select_rule)
    click(dialog, "添加 / 编辑扩展字段或标签")
    dialog.values.selectRow(0)
    assert "通过" in dialog.rule_summary.text()
    assert "容差 0.01" in dialog.rule_summary.text()

    dialog.tabs.setCurrentIndex(5)
    picture = QImage(12, 12, QImage.Format.Format_ARGB32)
    picture.fill(Qt.GlobalColor.red)
    QApplication.clipboard().setImage(picture)
    dialog.paste()
    source = tmp_path / "import.png"
    Image.new("RGB", (16, 16)).save(source)
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", lambda *a, **k: ([str(source)], ""))
    click(dialog, "选择图片")
    qtbot.waitUntil(lambda: dialog.images.rowCount() == 2)
    dialog.images.selectRow(0)

    def close_preview():
        preview = QApplication.activeModalWidget()
        view = preview.findChild(ScreenshotView)
        assert not view.picture.isNull()
        before = view.transform().m11()
        event = QWheelEvent(
            QPointF(5, 5),
            QPointF(5, 5),
            QPoint(),
            QPoint(0, 120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.ScrollUpdate,
            False,
        )
        view.wheelEvent(event)
        assert view.transform().m11() > before
        preview.accept()

    QTimer.singleShot(40, close_preview)
    click(dialog, "预览 / 放大")
    dialog.close()

    page = window.stacked.widget(3)
    page.day.setDate(qdate(FEB))
    window.nav.setCurrentRow(3)

    def save_period():
        form = QApplication.activeModalWidget()
        form.fields["archived"].setChecked(True)
        fill_dialog({"notes": "原归档备注"})

    QTimer.singleShot(40, save_period)
    click(page, "编辑总结 / 归档")
    assert "已归档" in page.heading.text()
    node = next(item for item in tree_items(page.tree.invisibleRootItem()) if item.data(0, TRADE_NODE) == key)
    page.load_legs(node)
    assert node.childCount() == 3
    last = node.child(2)
    leg_key = last.data(0, LEG_NODE)
    assert leg_key == store.details(key)[1][-1]["id"]

    def edit_closed_trade():
        opened = QApplication.activeModalWidget()
        assert opened.executions.current() == leg_key
        QTimer.singleShot(40, lambda: fill_dialog({"timestamp": MOVED}))
        click(opened, "编辑成交")
        opened.accept()

    QTimer.singleShot(40, edit_closed_trade)
    page.go_to_day(last)
    qtbot.waitUntil(lambda: "已关闭交易 0 笔" in page.heading.text())
    assert store.details(key)[0]["closed"].startswith("2026-02-02")
    assert "已归档" in page.heading.text()
    day_node = next(
        item
        for item in tree_items(page.tree.invisibleRootItem())
        if tuple(item.data(0, PERIOD_NODE) or ()) == ("日", FEB.isoformat())
    )
    assert "原归档备注" in day_node.toolTip(0)
    page.day.setDate(qdate(MON))
    assert "已关闭交易 1 笔" in page.heading.text()
    assert window.reporting.period(acct, "日", FEB)["notes"] == "原归档备注"
    window.close()
