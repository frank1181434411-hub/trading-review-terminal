from PySide6.QtWidgets import QDialog, QGridLayout, QLabel, QLineEdit, QScrollArea, QVBoxLayout, QWidget

from .common import button


class TagPicker(QDialog):
    def __init__(self, parent, definitions, assigned):
        super().__init__(parent)
        self.setWindowTitle("分组查找字段和标签")
        self.resize(680, 420)
        self.selected_id = None
        self.definitions, self.assigned = definitions, assigned
        layout = QVBoxLayout(self)
        self.query = QLineEdit()
        self.query.setPlaceholderText("输入标签名称或类别")
        layout.addWidget(self.query)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        layout.addWidget(self.scroll)
        layout.addWidget(button("取消", self.reject))
        self.query.textChanged.connect(self.update_groups)
        self.update_groups("")

    def update_groups(self, text):
        terms = text.strip().casefold()
        container = QWidget()
        layout = QVBoxLayout(container)
        for category in ("正确标签", "错误标签", "数值检定", "字段"):
            matching = [
                row
                for row in self.definitions
                if row["kind"] == category and terms in (row["name"] + category).casefold()
            ]
            if not matching:
                continue
            layout.addWidget(QLabel(category))
            grid = QGridLayout()
            for index, row in enumerate(matching):
                key = row["id"]
                item = button(
                    ("✓ " if key in self.assigned else "") + row["name"],
                    lambda checked=False, selected=key: self.select(selected),
                )
                item.setStyleSheet("QPushButton { border-radius: 12px; }")
                grid.addWidget(item, index // 3, index % 3)
            layout.addLayout(grid)
        layout.addStretch()
        self.scroll.setWidget(container)

    def select(self, key):
        self.selected_id = key
        self.accept()
