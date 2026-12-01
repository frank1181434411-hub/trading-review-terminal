from decimal import Decimal

import pytest
from PySide6.QtWidgets import QDialogButtonBox

from trading_terminal.numeric import REQUIRED_MONEY, number
from trading_terminal.ui.common import Form


def test_grouped_number_parsing():
    assert number(" ９９９，９９９，９９９．９９ ") == Decimal("999999999.99")
    assert number("-1,234.5001") == Decimal("-1234.5001")
    for invalid in ("1,23", "NaN", "1e99999999", "1_123"):
        with pytest.raises(ValueError):
            number(invalid)


def test_numeric_form_focus_and_error(qtbot):
    widget = Form(None, "金额输入", [("memo", "说明", ""), ("amount", "金额", "1234.56", REQUIRED_MONEY)])
    qtbot.addWidget(widget)
    widget.show()
    widget.activateWindow()
    amount = widget.fields["amount"]
    amount.setFocus()
    qtbot.waitUntil(amount.hasFocus)
    assert amount.text() == "1234.56"
    widget.fields["memo"].setFocus()
    assert amount.text() == "1,234.56"
    accepted = []
    widget.action = accepted.append
    amount.setText("1,000,000,000.00")
    widget.accept()
    assert widget.invalid == "amount" and "金额" in widget.error.text()
    assert amount.hasFocus()
    amount.setText("999,999,999.99")
    widget.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok).click()
    assert accepted == [{"memo": "", "amount": "999999999.99"}]


def test_reject_prompts_only_if_dirty(qtbot, monkeypatch):
    widget = Form(None, "编辑", [("amount", "金额", "1234", REQUIRED_MONEY)])
    qtbot.addWidget(widget)
    widget.action = lambda result: None
    widget.fields["amount"].setText("1,234")
    assert widget.baseline == widget.data(validate=False)
    widget.fields["amount"].setText("5678")
    monkeypatch.setattr("trading_terminal.ui.common.confirm", lambda *args: False)
    widget.show()
    widget.reject()
    assert widget.isVisible()
    monkeypatch.setattr("trading_terminal.ui.common.confirm", lambda *args: True)
    widget.reject()
    assert not widget.isVisible()
