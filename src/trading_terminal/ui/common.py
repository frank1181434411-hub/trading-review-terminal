import json
from decimal import Decimal

from PySide6.QtCore import QObject, QRunnable, Signal, Qt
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
    widget = QComboBox()
    for item in options:
        if isinstance(item, tuple):
            widget.addItem(*item)
        else:
            widget.addItem(item, item)
    return widget


def message(parent, title, detail):
    QMessageBox.information(parent, title, str(detail))


def confirm(parent, title, detail):
    return QMessageBox.question(parent, title, detail) == QMessageBox.StandardButton.Yes


def guarded(parent, action):
    try:
        return action()
    except Exception as exc:
        QMessageBox.warning(parent, "操作失败", str(exc))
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
        layout = QVBoxLayout(self)
        body = QWidget()
        form = QFormLayout(body)
        for item in fields:
            key, label, default = item[:3]
            kind = item[3] if len(item) > 3 else None
            if kind == "long":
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
            form.addRow(label, widget)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(body)
        layout.addWidget(scroll)
        self.error = QLabel()
        self.error.setWordWrap(True)
        self.error.setObjectName("error")
        layout.addWidget(self.error)
        actions = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        actions.accepted.connect(self.accept)
        actions.rejected.connect(self.reject)
        layout.addWidget(actions)
        self.action = None

    def data(self):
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
            data[key] = value
        return data

    def accept(self):
        if self.action:
            try:
                self.action(self.data())
            except Exception as exc:
                self.error.setText(str(exc))
                return
        super().accept()


def form(parent, title, fields, action):
    dialog = Form(parent, title, fields)
    dialog.action = action
    return bool(dialog.exec())


class WorkerSignals(QObject):
    done = Signal(object)
    failed = Signal(str)


class Worker(QRunnable):
    def __init__(self, action):
        super().__init__()
        self.action = action
        self.signals = WorkerSignals()

    def run(self):
        try:
            self.signals.done.emit(self.action())
        except Exception as exc:
            self.signals.failed.emit(str(exc))
