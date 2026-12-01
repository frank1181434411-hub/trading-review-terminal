"""Public Qt financial and dictionary controls."""

from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, localcontext

from PySide6.QtCore import Qt
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import QAbstractSpinBox, QComboBox, QCompleter, QLineEdit

from ..numeric import DecimalField, POSITIVE, format_number, number
from ..presets import Choice, timezone_choices


class NumericInput(QLineEdit):
    def __init__(self, default=None, spec=DecimalField(), parent=None):
        super().__init__("" if default is None else str(default), parent)
        self.spec = spec
        self.display(grouped=True)

    def parse_value(self):
        return self.spec.parse(self.text().strip())

    def decimal_value(self):
        value = self.parse_value()
        return number(value) if value != "" else None

    def display(self, grouped):
        try:
            value = self.parse_value()
        except ValueError:
            return
        if value:
            self.setText(format_number(value, grouped))

    def set_value(self, value):
        self.setText("" if value is None else str(value))
        self.display(grouped=not self.hasFocus())

    def focusInEvent(self, event):
        self.display(grouped=False)
        super().focusInEvent(event)

    def focusOutEvent(self, event):
        self.display(grouped=True)
        super().focusOutEvent(event)


@dataclass(frozen=True)
class PriceField:
    tick: str | Decimal
    spec: DecimalField = POSITIVE


class DecimalPriceSpin(QAbstractSpinBox):
    def __init__(self, tick, default=None, spec=POSITIVE, parent=None):
        super().__init__(parent)
        self.spec = spec
        self.tick = Decimal(1)
        self.decimals = 0
        self.setLineEdit(NumericInput(default, spec))
        self.setKeyboardTracking(False)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.set_tick(tick)

    def set_tick(self, tick):
        value = number(tick)
        if value <= 0:
            raise ValueError("Tick 必须大于 0")
        self.tick = value
        fixed = format(value, "f")
        self.decimals = len(fixed.rstrip("0").split(".")[-1]) if "." in fixed else 0
        self.setToolTip(f"价格步长 {format(value, 'f')} · 最少显示 {self.decimals} 位小数")
        self.refresh_precision()

    def refresh_precision(self):
        try:
            value = self.lineEdit().decimal_value()
        except ValueError:
            return
        if value is not None:
            places = max(self.decimals, -value.as_tuple().exponent)
            grouping = "" if self.hasFocus() or self.lineEdit().hasFocus() else ","
            self.lineEdit().setText(format(value, f"{grouping}.{places}f"))

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.refresh_precision()

    def text(self):
        return self.lineEdit().text()

    def setText(self, text):
        self.lineEdit().setText(text)

    def parse_value(self):
        return self.lineEdit().parse_value()

    def decimal_value(self):
        return self.lineEdit().decimal_value()

    def stepEnabled(self):
        flags = QAbstractSpinBox.StepEnabledFlag
        return flags.StepNone if self.isReadOnly() else flags.StepUpEnabled | flags.StepDownEnabled

    def stepBy(self, steps):
        if not steps:
            return
        try:
            value = self.decimal_value()
        except ValueError:
            return
        with localcontext() as ctx:
            ctx.prec = 640
            base = Decimal(0) if value is None else value / self.tick
            rounding = ROUND_FLOOR if steps > 0 else ROUND_CEILING
            price = max(self.tick, (base.to_integral_value(rounding=rounding) + steps) * self.tick)
        self.lineEdit().set_value(price)
        self.refresh_precision()

    def wheelEvent(self, event):
        if self.hasFocus() or self.lineEdit().hasFocus():
            super().wheelEvent(event)
        else:
            event.ignore()


class StrictEnumCombo(QComboBox):
    def __init__(self, options=(), default=None, parent=None):
        super().__init__(parent)
        self.setEditable(False)
        for item in options:
            if isinstance(item, tuple):
                self.addItem(*item)
            else:
                self.addItem(item, item)
        index = self.findData(default)
        if index != -1:
            self.setCurrentIndex(index)

    def wheelEvent(self, event):
        event.ignore()


class DictionaryCompleter(QCompleter):
    def pathFromIndex(self, index):
        return index.data(Qt.ItemDataRole.DisplayRole)


@dataclass(frozen=True)
class DictionaryField:
    choices: tuple
    allow_custom: bool = False


class SearchableDictCombo(StrictEnumCombo):
    def __init__(self, choices, default="", *, allow_custom=False, parent=None):
        super().__init__(parent=parent)
        self.allow_custom = allow_custom
        self.setEditable(True)
        self.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(12)
        self._choices = {}
        search_role = Qt.ItemDataRole.UserRole + 1
        model = QStandardItemModel(self)
        for choice in choices:
            self.addItem(choice.label, choice.value)
            item = QStandardItem(choice.label)
            item.setData(" ".join((choice.label, choice.value, *choice.aliases)), search_role)
            model.appendRow(item)
            for text in (choice.label, choice.value, *choice.aliases):
                if text:
                    self._choices.setdefault(text.casefold(), choice)
        completer = DictionaryCompleter(model, self)
        completer.setCompletionRole(search_role)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self.setCompleter(completer)
        self.set_value(default)

    def set_value(self, value):
        raw = str(value or "")
        choice = self._choices.get(raw.casefold())
        self.setCurrentIndex(self.findData(choice.value) if choice else -1)
        self.setEditText(choice.label if choice else raw)

    def setText(self, value):
        self.set_value(value)

    def value(self, validate=True):
        raw = self.currentText().strip()
        choice = self._choices.get(raw.casefold())
        if choice:
            return choice.value
        if self.allow_custom or not validate:
            return raw
        raise ValueError("请从字典中选择有效选项")


class TimezoneCombo(SearchableDictCombo):
    def __init__(self, default="Asia/Shanghai", parent=None, *, allow_empty=False):
        self.allow_empty = allow_empty
        choices = timezone_choices()
        if default and not any(choice.value == default for choice in choices):
            from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

            try:
                ZoneInfo(default)
            except (ValueError, ZoneInfoNotFoundError):
                pass
            else:
                choices += (Choice(default, default),)
        super().__init__(choices, default, parent=parent)

    def value(self, validate=True):
        try:
            if self.allow_empty and not self.currentText().strip():
                return ""
            return super().value(validate=validate)
        except ValueError as exc:
            raise ValueError("请选择有效 IANA 时区，例如 Asia/Shanghai") from exc
