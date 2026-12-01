import json
from decimal import Decimal

import pytest
from PySide6.QtCore import QPoint, QPointF, QTimer, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QPushButton, QTabWidget

from trading_terminal.extensions import Extensions
from trading_terminal.instrument_terms import price_values
from trading_terminal.numeric import FieldError, REQUIRED_MONEY, number
from trading_terminal.presets import (
    ACCOUNT_PRESETS,
    INSTRUMENT_PRESETS,
    PLATFORMS,
    find_instrument_preset,
    tag_presets,
)
from trading_terminal.ui.app import Window
from trading_terminal.ui.common import Form
from trading_terminal.ui.controls import (
    DecimalPriceSpin,
    NumericInput,
    SearchableDictCombo,
    StrictEnumCombo,
    TimezoneCombo,
)
from trading_terminal.ui.settings_forms import account_form, instrument_form


def test_numeric_paste_formats_and_retains_errors(qtbot):
    control = NumericInput("10,622.64", REQUIRED_MONEY)
    qtbot.addWidget(control)
    assert control.decimal_value() == Decimal("10622.64")
    assert control.text() == "10,622.64"
    control.set_value("１０，６２２．６４")
    assert control.text() == "10,622.64"
    assert number("10\u202f622.64") == control.decimal_value()
    control.setText("10,62.64")
    control.display(grouped=True)
    assert control.text() == "10,62.64"
    with pytest.raises(ValueError, match="千分位"):
        control.decimal_value()
    control.setText("999,999,999.99")
    assert control.decimal_value() == Decimal("999999999.99")
    control.setText("1,000,000,000.00")
    with pytest.raises(ValueError, match="不得超过"):
        control.decimal_value()


def test_tick_steps_are_decimal_and_old_precision_is_retained(qtbot):
    control = DecimalPriceSpin("0.0500", "10.123")
    qtbot.addWidget(control)
    assert control.decimals == 2 and control.decimal_value() == Decimal("10.123")
    control.stepBy(1)
    assert control.decimal_value() == Decimal("10.15")
    control.stepBy(-2)
    assert control.decimal_value() == Decimal("10.05")
    control.set_tick("0.00001")
    assert control.decimals == 5 and control.text() == "10.05000"
    control.stepBy(1)
    assert control.decimal_value() == Decimal("10.05001")


def test_dictionary_search_alias_custom_and_strict_values(qtbot):
    control = SearchableDictCombo(PLATFORMS, allow_custom=True)
    qtbot.addWidget(control)
    control.completer().setCompletionPrefix("q7")
    assert control.completer().completionCount() == 1
    control.setEditText("mt5")
    assert control.value() == "MetaTrader 5"
    control.setEditText("自定义平台")
    assert control.value() == "自定义平台" and control.count() == len(PLATFORMS)
    fixed = StrictEnumCombo(("实盘", "模拟"), "模拟")
    qtbot.addWidget(fixed)
    assert not fixed.isEditable() and fixed.currentData() == "模拟"
    zone = TimezoneCombo("Asia/Shanghai")
    qtbot.addWidget(zone)
    zone.setEditText("东京")
    assert zone.value() == "Asia/Tokyo"
    zone.setEditText("Asia/Missing")
    with pytest.raises(ValueError, match="IANA"):
        zone.value()


def test_wheel_without_focus_and_error_in_collapsed_group(qtbot):
    control = DecimalPriceSpin("0.05", "1.00")
    selector = StrictEnumCombo(("甲", "乙"), "甲")
    qtbot.addWidget(control)
    qtbot.addWidget(selector)
    for widget in (control, selector):
        event = QWheelEvent(
            QPointF(),
            QPointF(),
            QPoint(),
            QPoint(0, 120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        widget.wheelEvent(event)
        assert not event.isAccepted()
    assert control.decimal_value() == Decimal("1.00") and selector.currentData() == "甲"
    dialog = Form(
        None, "分组", [("amount", "金额", "", REQUIRED_MONEY)], sections=(("可折叠", ("amount",), False),)
    )
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.action = lambda _: None
    assert not dialog.section_toggles["amount"].isChecked()
    dialog.accept()
    assert dialog.section_toggles["amount"].isChecked() and dialog.invalid == "amount"


def test_presets_and_user_tag_seed_are_idempotent(ledger):
    store, *_ = ledger
    assert len(INSTRUMENT_PRESETS) >= 20
    assert len({item.code for item in INSTRUMENT_PRESETS}) == len(INSTRUMENT_PRESETS)
    assert find_instrument_preset(" gold ").code == "XAUUSD"
    assert find_instrument_preset("eur/usd").code == "EURUSD"
    assert find_instrument_preset("600519.SH").code == "600519"
    assert find_instrument_preset("沪金").code == "AU"
    ext = Extensions(store)
    key = ext.define("正确标签", "遵守交易计划", {"note": "用户配置"}, active=False)
    assert ext.seed_tags() == len(tag_presets()) - 1
    assert ext.seed_tags() == 0
    prior = next(row for row in store.list("definitions") if row["id"] == key)
    assert prior["active"] == 0 and json.loads(prior["config"]) == {"note": "用户配置"}


def test_account_preset_and_legacy_fields(qtbot, ledger):
    store, _, _, _ = ledger
    dialog = account_form(None, {}, {})
    qtbot.addWidget(dialog)
    dialog.fields["name"].setText("测试")
    picker = dialog.fields["template"]
    for key, item in ACCOUNT_PRESETS.items():
        picker.setCurrentIndex(picker.findData(key))
        data = dialog.data()
        assert (data["currency"], data["platform"], data["zone"], data["market"]) == (
            item.currency,
            item.platform,
            item.zone,
            item.market,
        )
    key = store.account(
        "定制账户",
        "实盘",
        "10,622.64",
        "HKD",
        "Asia/Hong_Kong",
        "MT5",
        profile={"broker": "用户经纪商", "exchange": "港交所", "other": "保留"},
    )
    row = next(row for row in store.list("accounts") if row["id"] == key)
    edit = account_form(None, row, store.account_profile(key))
    qtbot.addWidget(edit)
    assert edit.data()["platform"] == "MT5" and edit.data()["exchange"] == "港交所"
    store.account(
        "定制账户", "实盘", "10,622.64", "HKD", "Asia/Hong_Kong", "MT5", key=key, profile={"broker": "更新"}
    )
    assert store.account_profile(key) == {"broker": "更新", "exchange": "港交所", "other": "保留"}


def test_point_tick_and_old_trades(qtbot, ledger):
    store, account, _, _ = ledger
    instrument = store.instrument(
        "POINT",
        "点数测试",
        "商品期货",
        "CNY",
        10,
        {"size": "2", "tick": ".25", "price_point": ".01", "point": "旧备注"},
    )
    old = store.trade(account, instrument, 1)
    store.instrument(
        "POINT",
        "点数测试",
        "商品期货",
        "CNY",
        20,
        {"size": "3", "tick": ".25", "price_point": ".01", "point": "旧备注"},
        key=instrument,
    )
    assert store.details(old)[0]["factor"] == "20"
    assert store.details(store.trade(account, instrument, 1))[0]["factor"] == "60"
    assert price_values(20, 3, ".25", ".01") == (Decimal(60), Decimal(15), Decimal(".6"))
    with pytest.raises(FieldError) as err:
        store.instrument("POINT", "点数测试", "商品期货", "CNY", 20, {"tick": "-0.1"}, key=instrument)
    assert err.value.field == "tick"
    row = next(row for row in store.list("instruments") if row["id"] == instrument)
    dialog = instrument_form(None, row)
    qtbot.addWidget(dialog)
    assert dialog.fields["point_view"].isReadOnly()
    assert dialog.fields["point_view"].text() == "0.60 CNY"
    assert dialog.fields["tick_view"].text() == "15.00 CNY"
    assert dialog.data()["zone"] == ""


def click_label(parent, label):
    next(
        button for button in parent.findChildren(QPushButton) if button.isVisible() and button.text() == label
    ).click()


def test_real_settings_workflow(qtbot, tmp_path):
    window = Window(tmp_path)
    qtbot.addWidget(window)
    window.show()
    window.to_settings()
    settings = window.settings
    tabs = settings.findChild(QTabWidget)

    def submit(edit):
        dialog = QApplication.activeModalWidget()
        try:
            edit(dialog)
            buttons = dialog.findChild(QDialogButtonBox)
            save = buttons.button(QDialogButtonBox.StandardButton.Ok)
            assert save.isVisibleTo(dialog)
            assert dialog.rect().contains(save.mapTo(dialog, save.rect().bottomRight()))
            save.click()
        finally:
            if dialog.isVisible():
                dialog.done(0)

    def account(dialog):
        picker = dialog.fields["template"]
        picker.setCurrentIndex(picker.findData("fx"))
        dialog.fields["name"].setText("向导验证")
        dialog.fields["initial"].setText("10,622.64")
        dialog.fields["broker"].set_value("测试经纪商")

    QTimer.singleShot(40, lambda: submit(account))
    click_label(settings, "新增")
    assert window.account_record()["initial"] == "10622.64"
    assert window.store.account_profile(window.account())["broker"] == "测试经纪商"

    def instrument(dialog):
        selector = dialog.fields["template"]
        selector.lineEdit().setFocus()
        qtbot.keyClicks(selector.lineEdit(), "GOLD")
        click_label(dialog, "应用品种模板")
        assert dialog.fields["code"].text() == "XAUUSD"
        assert dialog.fields["point_view"].text() == "1.00 USD"

    tabs.setCurrentIndex(1)
    QTimer.singleShot(40, lambda: submit(instrument))
    click_label(settings, "新增")
    assert window.store.list("instruments")[0]["code"] == "XAUUSD"

    tabs.setCurrentIndex(2)
    QTimer.singleShot(
        40,
        lambda: submit(
            lambda dialog: (
                dialog.fields["kind"].setCurrentIndex(dialog.fields["kind"].findData("正确标签")),
                dialog.fields["name"].setText("验证标签"),
            )
        ),
    )
    click_label(settings, "新增")
    assert window.store.list("definitions")[0]["name"] == "验证标签"
    QTimer.singleShot(40, lambda: QApplication.activeModalWidget().accept())
    click_label(settings, "添加内置预设标签")
    assert len(window.store.list("definitions")) == 1 + len(tag_presets())
    window.toggle_theme()
    assert window.light
    qtbot.waitUntil(lambda: not window.workers)
    window.close()
