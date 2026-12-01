def styles(light):
    if light:
        base, panel, fg, subdued, line, hover, active = (
            "#f0f4fa",
            "#ffffff",
            "#1e2d45",
            "#566984",
            "#ced8e6",
            "#e5eefb",
            "#d9eaff",
        )
    else:
        base, panel, fg, subdued, line, hover, active = (
            "#0e1523",
            "#151e2e",
            "#e6edf8",
            "#a7b9d4",
            "#293954",
            "#23334f",
            "#244879",
        )
    return f"""
    QWidget {{ background: {base}; color: {fg}; font-family: 'Microsoft YaHei UI', 'Segoe UI'; font-size: 13px; }}
    QWidget#sidebar {{ background: {panel}; border-right: 1px solid {line}; }}
    QLabel#brand {{ font-size: 15px; font-weight: 700; background: transparent; }}
    QLabel#pageTitle {{ font-size: 25px; font-weight: 700; }}
    QLabel#error {{ color: #e46868; }}
    QLabel#muted {{ color: {subdued}; }}
    QStatusBar {{ color: {subdued}; }}
    QPushButton, QLineEdit, QDateEdit, QComboBox, QPlainTextEdit {{
        background: {panel}; color: {fg}; border: 1px solid {line}; border-radius: 5px; padding: 7px 9px;
    }}
    QPushButton:hover {{ background: {hover}; }}
    QPushButton:pressed {{ background: {active}; }}
    QComboBox::drop-down {{ subcontrol-origin: padding; subcontrol-position: top right; width: 25px; border: 0; }}
    QComboBox QLineEdit, QAbstractSpinBox QLineEdit {{ border: 0; background: transparent; padding: 0; }}
    QComboBox QAbstractItemView, QCompleter QAbstractItemView, QMenu {{
        background: {panel}; color: {fg}; border: 1px solid {line};
        selection-background-color: {active}; selection-color: {fg}; outline: 0;
    }}
    QAbstractSpinBox {{ background: {panel}; border: 1px solid {line}; border-radius: 5px; padding: 6px 9px; }}
    QScrollArea#editableForm {{ border: 0; }}
    QToolButton#formSection {{
        background: {panel}; color: {fg}; border: 1px solid {line}; border-radius: 5px;
        padding: 6px 9px; font-weight: bold;
    }}
    QScrollBar:vertical {{ width: 12px; background: {base}; margin: 0; border: 0; }}
    QScrollBar:horizontal {{ height: 12px; background: {base}; margin: 0; border: 0; }}
    QScrollBar::handle {{ background: {subdued}; border-radius: 5px; min-height: 24px; min-width: 24px; }}
    QScrollBar::handle:hover {{ background: {active}; }}
    QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; border: 0; }}
    QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
    QTableView, QTreeView, QListWidget {{
        background: {panel}; gridline-color: {line}; alternate-background-color: {base};
        selection-background-color: {active}; selection-color: {fg}; border: 1px solid {line};
    }}
    QListWidget#navigation {{ border: 0; outline: none; }}
    QListWidget#navigation::item {{ padding: 8px 12px; border-radius: 4px; }}
    QListWidget#navigation::item:disabled {{ color: {subdued}; }}
    QListWidget#navigation::item:hover {{ background: {hover}; }}
    QHeaderView::section {{ background: {hover}; color: {fg}; padding: 8px 7px; border: 0; }}
    QTabWidget::pane {{ border: 1px solid {line}; }}
    QTabBar::tab {{ background: {panel}; color: {subdued}; padding: 10px 15px; }}
    QTabBar::tab:selected {{ background: {active}; color: {fg}; }}
    """
