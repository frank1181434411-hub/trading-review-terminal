from pathlib import Path
import sys

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QLabel, QMainWindow

from trading_terminal.database import Database


def workspace(args):
    if args.workspace:
        return args.workspace.resolve()
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent.parent.parent
    return Path(__file__).resolve().parents[3]


def run(args):
    app = QApplication([])
    app.setApplicationName("全市场交易复盘与策略回测终端")
    database = Database(workspace(args) / "data" / "terminal.sqlite3")
    app.aboutToQuit.connect(database.engine.dispose)
    window = QMainWindow()
    window.setWindowTitle(app.applicationName())
    window.setCentralWidget(QLabel("交易复盘工作区"))
    window.resize(1150, 750)
    window.show()
    if args.smoke:
        QTimer.singleShot(250, app.quit)
    return app.exec()
