from decimal import Decimal

from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget


def coverage(trades):
    if not trades:
        return None
    return "{:.1%}".format(sum(Decimal(trade.get("initial_risk") or 0) > 0 for trade in trades) / len(trades))


def page():
    widget = QWidget()
    layout = QVBoxLayout(widget)
    layout.addWidget(QLabel("交易计划覆盖率"))
    description = QLabel("总览看板会显示已关闭交易中录入正数初始计划风险的比例。")
    description.setWordWrap(True)
    layout.addWidget(description)
    layout.addStretch()
    return widget


def register(api):
    api.register_metric("交易计划覆盖率", coverage)
    api.register_page("计划覆盖率", page)
