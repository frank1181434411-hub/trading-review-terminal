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
    QVBoxLayout,
    QWidget,
)


from ..numeric import DecimalField, FieldError, format_number
from ..tasks import Cancelled, Task


class SelectionBox(QComboBox):
    def wheelEvent(self, event):
        event.ignore()


class DecimalEdit(QLineEdit):
    def __init__(self, default, spec):
        super().__init__("" if default is None else str(default))
        self.spec = spec
        self.display(True)

    def display(self, grouped):
        raw = self.text().strip()
        if raw and len(raw) <= 120:
            try:
                value = self.spec.parse(raw)
                if len(value) <= 160:
                    self.setText(format_number(value, grouped=grouped))
            except ValueError:
                pass

    def focusInEvent(self, event):
        self.display(False)
        super().focusInEvent(event)

    def focusOutEvent(self, event):
        self.display(True)
        super().focusOutEvent(event)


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
    widget = SelectionBox()
    for item in options:
        if isinstance(item, tuple):
            widget.addItem(*item)
        else:
            widget.addItem(item, item)
    return widget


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
    def __init__(self, parent, title, fields):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(620, 520)
        self.fields = {}
        self.labels = {}
        self.validators = {}
        self.invalid = None
        layout = QVBoxLayout(self)
        body = QWidget()
        form = QFormLayout(body)
        for item in fields:
            key, label, default = item[:3]
            kind = item[3] if len(item) > 3 else None
            if len(item) > 4:
                self.validators[key] = item[4]
            if isinstance(kind, DecimalField):
                widget = DecimalEdit(default, kind)
            elif kind == "long":
                widget = QPlainTextEdit(str(default or ""))
                widget.setMaximumHeight(86)
            elif kind == "bool":
                widget = QCheckBox()
                widget.setChecked(bool(default))
            elif isinstance(kind, (tuple, list)):
                widget = combo(kind)
                index = widget.findData(default)
                if index != -1:
                    widget.setCurrentIndex(index)
            else:
                widget = QLineEdit("" if default is None else str(default))
                if kind == "password":
                    widget.setEchoMode(QLineEdit.EchoMode.Password)
            self.fields[key] = widget
            title = QLabel(label)
            title.setWordWrap(True)
            self.labels[key] = title
            form.addRow(title, widget)
        self.scroll = QScrollArea()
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
            elif isinstance(field, QComboBox):
                value = field.currentData()
            elif isinstance(field, QCheckBox):
                value = field.isChecked()
            else:
                value = field.text().strip()
            if isinstance(field, DecimalEdit) or validate:
                try:
                    if isinstance(field, DecimalEdit):
                        value = field.spec.parse(value)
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
