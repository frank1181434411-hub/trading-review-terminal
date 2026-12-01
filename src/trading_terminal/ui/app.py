import json
import logging
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from PySide6.QtCore import (
    QLibraryInfo,
    QLocale,
    QLockFile,
    QSignalBlocker,
    QThreadPool,
    QTimer,
    QTranslator,
    Qt,
)
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QProgressDialog,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..backup import automatic
from ..database import Database
from ..periods import Reporting
from ..plugins import Plugins
from ..store import Store
from .analytics import Analytics
from .common import SelectionBox, Worker, alert, button
from .interchange import Interchange
from .history import HistoryPanel, StrategyPanel
from .journal import Journal
from .settings import Funds, Mods, Settings
from .theme import styles

TITLE = "全市场交易复盘与策略回测终端"


class Window(QMainWindow):
    def __init__(self, root, safe=False):
        super().__init__()
        self.root = root
        config = self.root / "config" / "workspace.json"
        self.db_config = config
        location = (
            json.loads(config.read_text(encoding="utf-8")).get("database") if config.is_file() else None
        )
        self.store = Store(Database(location or root / "data" / "terminal.sqlite3"), root)
        self.reporting = Reporting(self.store)
        self.plugins = Plugins(self.store, safe)
        self.plugins.load()
        self.workers = {}
        self.light = self.store.setting("light", False)
        self.red_up = self.store.setting("red_up", True)
        self.setWindowTitle(TITLE)
        self.resize(1290, 840)
        self.setMinimumSize(920, 620)
        self.stacked = QStackedWidget()
        self.nav = QListWidget()
        self.nav.setObjectName("navigation")
        self.account_picker = SelectionBox()
        self.account_picker.setMinimumWidth(170)
        self.clock = QLabel()
        self.clock.setObjectName("muted")
        self.clock.setToolTip("时间按当前账户统计时区显示。")
        self.header = QLabel()
        self.header.setObjectName("pageTitle")
        self.dashboard = Analytics(self)
        self.journal = Journal(self)
        self.positions = Journal(self, open_only=True)
        self.settings = Settings(self)
        self.io = Interchange(self)
        self.add_page("总览看板", self.dashboard)
        self.add_page("交易记录", self.journal)
        self.add_page("当前持仓", self.positions)
        for period, title in (("日", "日度复盘"), ("周", "周度复盘"), ("月", "月度复盘"), ("年", "年度复盘")):
            self.add_page(title, Analytics(self, period))
        self.add_page("多维归因分析", Analytics(self, attribution=True))
        self.add_page("资金管理", Funds(self))
        self.add_page("行情回放", HistoryPanel(self, replay=True))
        self.add_page("策略回测", StrategyPanel(self))
        self.add_page("历史行情图表", HistoryPanel(self, replay=False))
        self.add_page("数据导入导出", self.io)
        self.add_page("MOD 管理", Mods(self))
        self.add_page("系统设置", self.settings)
        for name, factory in self.plugins.registered("page"):
            try:
                self.add_page(name, factory())
            except Exception:
                logging.exception("MOD page could not be created")
        left = QWidget()
        left.setObjectName("sidebar")
        left.setFixedWidth(205)
        sidebar = QVBoxLayout(left)
        brand = QLabel("交易复盘终端")
        brand.setObjectName("brand")
        sidebar.addWidget(brand)
        sidebar.addWidget(self.nav)
        center = QWidget()
        panel = QVBoxLayout(center)
        top = QHBoxLayout()
        top.addWidget(self.header)
        top.addStretch()
        top.addWidget(self.clock)
        top.addWidget(self.account_picker)
        top.addWidget(button("账户设置", self.to_settings))
        panel.addLayout(top)
        panel.addWidget(self.stacked)
        root_widget = QWidget()
        layout = QHBoxLayout(root_widget)
        layout.setContentsMargins(0, 0, 10, 0)
        layout.addWidget(left)
        layout.addWidget(center, 1)
        self.setCentralWidget(root_widget)
        self.nav.currentItemChanged.connect(self.navigate)
        self.account_picker.currentIndexChanged.connect(self.switch_account)
        self.update_theme()
        self.reload_accounts()
        self.nav.setCurrentRow(0)
        self.clock_timer = QTimer(self, interval=1000)
        self.clock_timer.timeout.connect(self.update_clock)
        self.clock_timer.start()
        self.backup_timer = QTimer(self, interval=3600000)
        self.backup_timer.timeout.connect(self.schedule_backup)
        self.backup_timer.start()
        QTimer.singleShot(0, lambda: self.schedule_backup(startup=True))
        QShortcut(QKeySequence("Ctrl+1"), self, activated=lambda: self.nav.setCurrentRow(0))
        QShortcut(QKeySequence("Ctrl+2"), self, activated=lambda: self.nav.setCurrentRow(1))
        self.store.emit("application_started")

    def add_page(self, title, page):
        item = QListWidgetItem(title, self.nav)
        item.setData(Qt.ItemDataRole.UserRole, self.stacked.addWidget(page))

    def navigate(self, current, previous):
        if current is None or current.data(Qt.ItemDataRole.UserRole) is None:
            return
        self.header.setText(current.text())
        self.stacked.setCurrentIndex(current.data(Qt.ItemDataRole.UserRole))
        self.refresh()

    def to_settings(self):
        for i in range(self.nav.count()):
            if self.nav.item(i).text() == "系统设置":
                self.nav.setCurrentRow(i)
                break

    def account(self):
        return self.account_picker.currentData()

    def account_record_by_id(self, key):
        return next((row for row in self.store.list("accounts") if row["id"] == key), {})

    def account_record(self):
        return self.account_record_by_id(self.account())

    def zone(self):
        return ZoneInfo(self.account_record().get("zone", "Asia/Shanghai"))

    def reload_accounts(self, preferred=None):
        key = preferred or self.account() or self.store.setting("last_account")
        with QSignalBlocker(self.account_picker):
            self.account_picker.clear()
            for row in self.store.list("accounts"):
                self.account_picker.addItem(row["name"], row["id"])
            if not self.account_picker.count():
                self.account_picker.addItem("暂无账户", None)
            index = self.account_picker.findData(key)
            self.account_picker.setCurrentIndex(max(0, index))
        self.switch_account()

    def switch_account(self):
        if self.account():
            self.store.setting("last_account", value=self.account())
        self.journal.offset = self.positions.offset = 0
        self.update_clock()
        self.refresh()

    def refresh(self):
        page = self.stacked.currentWidget()
        if hasattr(page, "refresh"):
            page.refresh()

    def update_clock(self):
        moment = datetime.now(self.zone()).strftime("%Y-%m-%d  %H:%M:%S  %Z")
        self.clock.setText(moment)

    def directory(self, key):
        path = Path(self.store.setting(key, str(self.root / key)))
        path.mkdir(parents=True, exist_ok=True)
        return path

    def set_db_location(self, path):
        self.db_config.parent.mkdir(parents=True, exist_ok=True)
        pending = self.db_config.with_suffix(".tmp")
        pending.write_text(json.dumps({"database": str(path)}), encoding="utf-8")
        pending.replace(self.db_config)

    def update_theme(self):
        self.setStyleSheet(styles(self.light))

    def toggle_theme(self):
        self.light = not self.light
        self.store.setting("light", value=self.light)
        self.update_theme()
        self.refresh()

    def toggle_colors(self):
        self.red_up = not self.red_up
        self.store.setting("red_up", value=self.red_up)
        self.refresh()

    def pnl_color(self, value):
        if value == 0:
            return "#6d829c"
        return "#e2797f" if (value > 0) == self.red_up else "#3aac91"

    def schedule_backup(self, startup=False):
        if not self.workers:
            self.background(
                "自动备份",
                lambda: automatic(
                    self.store.db, self.directory("backups") / "automatic", interval=0 if startup else 86400
                ),
                lambda _: None,
                quiet=True,
            )

    def background(
        self,
        label,
        action,
        callback,
        *,
        cancellable=False,
        modal=False,
        quiet=False,
        with_task=False,
        on_error=None,
    ):
        progress = None
        worker = Worker(action, with_task=with_task)
        if not quiet:
            self.statusBar().showMessage(label + "…")
        if modal or cancellable:
            progress = QProgressDialog(label + "…", "取消" if cancellable else "", 0, 0, self)
            if not cancellable:
                progress.setCancelButton(None)
            progress.setWindowModality(
                Qt.WindowModality.ApplicationModal if modal else Qt.WindowModality.NonModal
            )
            progress.setAutoClose(False)
            progress.setAutoReset(False)
            if cancellable:
                progress.canceled.connect(worker.task.cancel)
            progress.show()
        self.workers[worker] = progress

        def set_progress(current, total, detail):
            if progress and not worker.task.cancelled:
                progress.setRange(0, total)
                progress.setLabelText(detail)
                if total:
                    progress.setValue(current)
            elif not quiet and not worker.task.cancelled:
                self.statusBar().showMessage(detail)

        def finish(result, error=False, cancelled=False):
            dialog = self.workers.pop(worker, None)
            canceled = cancelled or worker.task.cancelled
            if dialog:
                dialog.hide()
                dialog.deleteLater()
            if not quiet:
                self.statusBar().clearMessage()
            if canceled:
                self.statusBar().showMessage("作业已取消", 3500)
                return
            if error:
                if on_error:
                    on_error()
                if quiet:
                    logging.error("%s %s", label, result)
                else:
                    alert(self, label, result, QMessageBox.Icon.Warning)
            else:
                callback(result)

        queued = Qt.ConnectionType.QueuedConnection
        worker.signals.done.connect(finish, queued)
        worker.signals.failed.connect(lambda error: finish(error, True), queued)
        worker.signals.cancelled.connect(lambda: finish(None, cancelled=True), queued)
        worker.signals.progress.connect(set_progress, queued)
        QThreadPool.globalInstance().start(worker)
        return worker.task

    def closeEvent(self, event):
        if any(dialog is not None for dialog in self.workers.values()):
            self.statusBar().showMessage("等待数据库作业或网络请求完成。", 4000)
            event.ignore()
            return
        self.store.emit("application_closing")
        super().closeEvent(event)


def workspace(args):
    if args.workspace:
        return args.workspace.resolve()
    if getattr(sys, "frozen", False):
        folder = Path(sys.executable).resolve().parent
        for directory in folder.parents:
            if (directory / "AGENTS.md").is_file() and (directory / "dist") in folder.parents:
                return directory
        return folder
    return Path(__file__).resolve().parents[3]


def run(args):
    app = QApplication([])
    locale = QLocale(QLocale.Language.Chinese, QLocale.Country.China)
    QLocale.setDefault(locale)
    translator = QTranslator(app)
    translations = [QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)]
    if getattr(sys, "frozen", False):
        translations.insert(0, str(Path(sys._MEIPASS) / "translations"))
    if any(translator.load(locale, "qtbase", "_", folder) for folder in translations):
        app.installTranslator(translator)
    app.setApplicationName(TITLE)
    root = workspace(args)
    logs = root / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=logs / "terminal.log", level=logging.INFO, encoding="utf-8")
    lock = QLockFile(str(root / "logs" / "workspace.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        if not args.smoke:
            alert(None, "工作区已打开", "请关闭同一工作区的其他窗口，或使用独立工作区。")
        return 1
    try:
        window = Window(root, args.safe_mode)
    except Exception as exc:
        logging.exception("Startup failed")
        if not args.smoke:
            QMessageBox.critical(None, "启动失败", str(exc))
        return 1
    window.show()
    if args.smoke:
        QTimer.singleShot(300, app.quit)
    result = app.exec()
    QThreadPool.globalInstance().waitForDone()
    window.store.db.engine.dispose()
    return result
