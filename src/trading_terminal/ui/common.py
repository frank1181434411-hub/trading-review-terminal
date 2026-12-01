import json
from decimal import Decimal

from PySide6.QtCore import QObject, QRunnable, Signal, Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)


from ..numeric import DecimalField, FieldError
from .controls import (
    DecimalPriceSpin,
    DictionaryField,
    NumericInput,
    PriceField,
    SearchableDictCombo,
    StrictEnumCombo,
    TimezoneCombo,
)
from ..tasks import Cancelled, Task


# Legacy import names remain available for external UI extensions.
class SelectionBox(StrictEnumCombo):
    def __init__(self, parent=None):
        super().__init__(parent=parent)


DecimalEdit = NumericInput


def button(text, fn):
    control = QPushButton(text)
    control.clicked.connect(fn)
    return control


def ribbon(*widgets):
    layout = QHBoxLayout()
    for widget in widgets:
        layout.addWidget(widget)
    layout.addStretch()
    return layout


def combo(options):
    return StrictEnumCombo(options)


def alert(parent, title, detail, icon=QMessageBox.Icon.Information):
    box = QMessageBox(icon, title, str(detail), QMessageBox.StandardButton.Ok, parent)
    box.button(QMessageBox.StandardButton.Ok).setText("确定")
    box.exec()


def message(parent, title, detail):
    alert(parent, title, detail)


def confirm(parent, title, detail):
    box = QMessageBox(
        QMessageBox.Icon.Question,
        title,
        detail,
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        parent,
    )
    box.button(QMessageBox.StandardButton.Yes).setText("是")
    box.button(QMessageBox.StandardButton.No).setText("否")
    box.setDefaultButton(QMessageBox.StandardButton.No)
    return box.exec() == QMessageBox.StandardButton.Yes


def guarded(parent, action):
    try:
        return action()
    except Exception as exc:
        alert(parent, "操作失败", str(exc), QMessageBox.Icon.Warning)
        return None


def show(value):
    if value is None:
        return "—"
    if isinstance(value, Decimal):
        return f"{value:,.4f}".rstrip("0").rstrip(".")
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


class Item(QTableWidgetItem):
    def __init__(self, value):
        super().__init__(show(value))
        self.value = value

    def __lt__(self, other):
        if isinstance(self.value, (int, Decimal)) and isinstance(
            getattr(other, "value", None), (int, Decimal)
        ):
            return self.value < other.value
        return super().__lt__(other)


class Grid(QTableWidget):
    def __init__(self, headers):
        super().__init__(0, len(headers))
        self.setHorizontalHeaderLabels(headers)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setAlternatingRowColors(True)
        self.setWordWrap(True)
        self.verticalHeader().setVisible(False)
        header = self.horizontalHeader()
        header.setSectionsMovable(True)
        header.setStretchLastSection(True)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header.customContextMenuRequested.connect(self.columns)

    def columns(self, point):
        from PySide6.QtWidgets import QMenu

        menu = QMenu(self)
        for index in range(self.columnCount()):
            action = menu.addAction(self.horizontalHeaderItem(index).text())
            action.setCheckable(True)
            action.setChecked(not self.isColumnHidden(index))
            action.toggled.connect(lambda visible, i=index: self.setColumnHidden(i, not visible))
        menu.exec(self.horizontalHeader().mapToGlobal(point))

    def fill(self, data, sort=True):
        self.setSortingEnabled(False)
        self.setRowCount(len(data))
        for i, row in enumerate(data):
            for j, value in enumerate(row):
                self.setItem(i, j, Item(value))
        self.setSortingEnabled(sort)

    def current(self):
        row = self.currentRow()
        item = self.item(row, 0) if row >= 0 else None
        return item.value if item is not None else None


class Form(QDialog):
    def __init__(self, parent, title, fields, *, sections=()):
        super().__init__(parent)
        self.setWindowTitle(title)
        screen = self.screen()
        if screen:
            area = screen.availableGeometry()
            self.resize(min(620, max(360, area.width() - 64)), min(520, max(300, area.height() - 64)))
        else:
            self.resize(620, 520)
        self.fields = {}
        self.labels = {}
        self.validators = {}
        self.invalid = None
        layout = QVBoxLayout(self)
        body = QWidget()
        contents = QVBoxLayout(body)
        default_panel = QWidget()
        contents.addWidget(default_panel)
        form = QFormLayout(default_panel)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        by_field = {}
        self.section_toggles = {}
        for label, fields_in_section, expanded in sections:
            toggle = QToolButton()
            toggle.setText(label)
            toggle.setObjectName("formSection")
            toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            toggle.setCheckable(True)
            contents.addWidget(toggle)
            panel = QWidget()
            subform = QFormLayout(panel)
            subform.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
            contents.addWidget(panel)

            def expand(opened, target=panel, caption=toggle):
                target.setVisible(opened)
                caption.setArrowType(Qt.ArrowType.DownArrow if opened else Qt.ArrowType.RightArrow)

            toggle.toggled.connect(expand)
            toggle.setChecked(expanded)
            expand(expanded)
            for field in fields_in_section:
                by_field[field] = subform
                self.section_toggles[field] = toggle
        for item in fields:
            key, label, default = item[:3]
            kind = item[3] if len(item) > 3 else None
            if len(item) > 4 and item[4] is not None:
                self.validators[key] = item[4]
            if isinstance(kind, PriceField):
                widget = DecimalPriceSpin(kind.tick, default, kind.spec)
            elif isinstance(kind, DecimalField):
                widget = NumericInput(default, kind)
            elif isinstance(kind, DictionaryField):
                widget = SearchableDictCombo(kind.choices, default, allow_custom=kind.allow_custom)
            elif kind in ("timezone", "optional_timezone"):
                widget = TimezoneCombo(default, allow_empty=kind == "optional_timezone")
            elif kind == "long":
                widget = QPlainTextEdit(str(default or ""))
                widget.setMaximumHeight(86)
            elif kind == "bool":
                widget = QCheckBox()
                widget.setChecked(bool(default))
            elif isinstance(kind, (tuple, list)):
                widget = StrictEnumCombo(kind, default)
            else:
                widget = QLineEdit("" if default is None else str(default))
                if kind == "password":
                    widget.setEchoMode(QLineEdit.EchoMode.Password)
            self.fields[key] = widget
            title = QLabel(label)
            title.setWordWrap(True)
            self.labels[key] = title
            title.setBuddy(widget)
            by_field.get(key, form).addRow(title, widget)
            if len(item) > 5 and item[5]:
                widget.setToolTip(item[5])
                title.setToolTip(item[5])
        default_panel.setVisible(form.rowCount() > 0)
        contents.addStretch()
        self.scroll = QScrollArea()
        self.scroll.setObjectName("editableForm")
        self.scroll.setWidgetResizable(True)
        self.scroll.setWidget(body)
        layout.addWidget(self.scroll)
        self.error = QLabel()
        self.error.setWordWrap(True)
        self.error.setObjectName("error")
        layout.addWidget(self.error)
        actions = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        actions.button(QDialogButtonBox.StandardButton.Ok).setText("保存")
        actions.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        actions.accepted.connect(self.accept)
        actions.rejected.connect(self.reject)
        layout.addWidget(actions)
        self.action = None
        self.saved = False
        self.baseline = self.data(validate=False)

    def data(self, validate=True):
        data = {}
        for key, field in self.fields.items():
            if isinstance(field, QPlainTextEdit):
                value = field.toPlainText()
            elif isinstance(field, SearchableDictCombo):
                value = field.value(validate=False)
            elif isinstance(field, QComboBox):
                value = field.currentData()
            elif isinstance(field, QCheckBox):
                value = field.isChecked()
            else:
                value = field.text().strip()
            try:
                if isinstance(field, (NumericInput, DecimalPriceSpin)):
                    value = field.parse_value()
                elif isinstance(field, SearchableDictCombo) and validate:
                    value = field.value()
                if validate and key in self.validators:
                    self.validators[key](value)
            except ValueError as exc:
                if validate:
                    raise FieldError(key, str(exc)) from exc
            data[key] = value
        return data

    def reject(self):
        if self.action is not None and not self.saved and self.data(validate=False) != self.baseline:
            if not confirm(self, "放弃更改", "此表单有未保存的内容，确定放弃吗？"):
                return
        super().reject()

    def flag(self, key, detail):
        if self.invalid:
            self.fields[self.invalid].setStyleSheet("")
            self.labels[self.invalid].setStyleSheet("")
        self.invalid = key if key in self.fields else None
        if not self.invalid:
            self.error.setText(detail)
            return
        if key in self.section_toggles:
            self.section_toggles[key].setChecked(True)
        field, label = self.fields[key], self.labels[key]
        field.setStyleSheet("border: 1px solid #df6464;")
        label.setStyleSheet("color: #df6464;")
        self.error.setText(f"{label.text()} · {detail}")
        field.setFocus()
        if isinstance(field, QLineEdit):
            field.selectAll()
        QTimer.singleShot(0, lambda: self.scroll.ensureWidgetVisible(field))

    def accept(self):
        if self.action:
            try:
                self.action(self.data())
            except Exception as exc:
                self.flag(getattr(exc, "field", None), str(exc))
                return
        self.saved = True
        super().accept()


def form(parent, title, fields, action):
    dialog = Form(parent, title, fields)
    dialog.action = action
    return bool(dialog.exec())


class WorkerSignals(QObject):
    done = Signal(object)
    failed = Signal(str)
    progress = Signal(int, int, str)
    cancelled = Signal()


class Worker(QRunnable):
    def __init__(self, action, with_task=False):
        super().__init__()
        self.action = action
        self.with_task = with_task
        self.signals = WorkerSignals()
        self.task = Task(self.signals.progress.emit)

    def run(self):
        try:
            self.task.check()
            result = self.action(self.task) if self.with_task else self.action()
            self.signals.done.emit(result)
        except Cancelled:
            self.signals.cancelled.emit()
        except Exception as exc:
            self.signals.failed.emit(str(exc))
