import logging
import sys
from zoneinfo import ZoneInfo

from PySide6.QtCore import (
    QEventLoop,
    QLibraryInfo,
    QLocale,
    QLockFile,
    QSignalBlocker,
    Signal,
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
from ..ntp_clock import NetworkClock
from ..paths import WorkspacePaths, find_workspace, resources
from ..periods import Reporting
from ..plugins import Plugins
from ..store import Store
from .analytics import Analytics
from .common import SelectionBox, alert, button
from .task_manager import TaskManager, Worker
from .interchange import Interchange
from .history import HistoryPanel, StrategyPanel
from .journal import Journal
from .settings import Funds, Mods, Settings
from .theme import styles

TITLE = "全市场交易复盘与策略回测终端"


class Window(QMainWindow):
    archive_changed = Signal()

    def __init__(self, root, safe=False, *, database=None, calibrate=False):
        super().__init__()
        self.paths = WorkspacePaths(root)
        self.root = self.paths.root
        self.db_config = self.paths.config
        self.clock_source = NetworkClock(self.paths.resolve("config/ntp-cache.json"))
        self.store = Store(database or Database(self.paths.database()), self.root, clock=self.clock_source)
        self.reporting = Reporting(self.store)
        self.plugins = Plugins(self.store, safe)
        self.plugins.load()
        self.workers = {}
        self.tasks = TaskManager(self)
        self._closing = False
        self.tasks.idle.connect(self.complete_close)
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
        self.archive_refresh = QTimer(self, singleShot=True, interval=0)
        self.archive_refresh.timeout.connect(self.refresh_archive)
        self.archive_changed.connect(self.queue_archive_refresh, Qt.ConnectionType.QueuedConnection)
        for event in (
            "trade_created",
            "execution_added",
            "trade_closed",
            "trade_updated",
            "trade_deleted",
            "data_imported",
            "period_archived",
            "period_reopened",
            "valuation_changed",
            "account_changed",
        ):
            self.store.events[event].append(lambda _: self.archive_changed.emit())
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
        self.ntp_timer = QTimer(self, interval=3600000)
        self.ntp_timer.timeout.connect(self.synchronize_clock)
        if calibrate and self.paths.load_config().get("ntp_enabled", True):
            self.ntp_timer.start()
            QTimer.singleShot(500, self.synchronize_clock)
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

    def queue_archive_refresh(self):
        page = self.stacked.currentWidget()
        if not self._closing and isinstance(page, Analytics):
            self.archive_refresh.start()

    def refresh_archive(self):
        page = self.stacked.currentWidget()
        if not self._closing and isinstance(page, Analytics):
            page.refresh()

    def refresh(self):
        page = self.stacked.currentWidget()
        if hasattr(page, "refresh"):
            page.refresh()

    def update_clock(self):
        moment = self.clock_source.utcnow().astimezone(self.zone()).strftime("%Y-%m-%d  %H:%M:%S  %Z")
        self.clock.setText(moment)
        source = "NTP 校准" if self.clock_source.offset() is not None else "系统时钟"
        self.clock.setToolTip(f"账户统计时区 · {source}")

    def synchronize_clock(self):
        if not self._closing:
            self.background(
                "校准时钟", self.clock_source.synchronize, lambda _: self.update_clock(), quiet=True
            )

    def directory(self, key):
        return self.store.directory(key, create=True)

    def set_db_location(self, path):
        self.paths.choose_database(path)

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
        if not self._closing and (startup or not self.workers):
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
        on_cancel=None,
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
            if self._closing:
                return
            if canceled:
                if on_cancel:
                    on_cancel()
                if not quiet:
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

        return self.tasks.start(
            worker,
            done=finish,
            failed=lambda error: finish(error, True),
            cancelled=lambda: finish(None, cancelled=True),
            progress=set_progress,
        )

    def complete_close(self):
        if self._closing and self.isVisible():
            QTimer.singleShot(0, self.close)

    def closeEvent(self, event):
        if not self._closing:
            self._closing = True
            self.tasks.shutdown()
            self.backup_timer.stop()
            self.ntp_timer.stop()
        if self.workers:
            self.statusBar().showMessage("正在结束后台任务及提交账本。")
            event.ignore()
            return
        self.store.emit("application_closing")
        super().closeEvent(event)


def workspace(args):
    return find_workspace(args.workspace)


def run(args):
    app = QApplication([])
    locale = QLocale(QLocale.Language.Chinese, QLocale.Country.China)
    QLocale.setDefault(locale)
    translator = QTranslator(app)
    translations = [QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)]
    if getattr(sys, "frozen", False):
        translations.insert(0, str(resources() / "translations"))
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
    database = window = None
    try:
        database = open_database(WorkspacePaths(root), args.smoke)
        window = Window(root, args.safe_mode, database=database, calibrate=not args.smoke)
        window.show()
        if args.smoke:
            QTimer.singleShot(300, app.quit)
        return app.exec()
    except Exception as exc:
        logging.exception("启动失败")
        if not args.smoke:
            alert(None, "启动失败", str(exc), QMessageBox.Icon.Critical)
        return 1
    finally:
        if window:
            window.tasks.shutdown()
            window.tasks.wait()
        if database:
            database.close()
        lock.unlock()


def open_database(paths, smoke):
    loop = QEventLoop()
    tasks = TaskManager()
    progress = QProgressDialog("正在检查账本及数据库版本…", "", 0, 0)
    progress.setCancelButton(None)
    progress.setWindowTitle("打开交易账本")
    progress.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, False)
    outcome = {}

    def finish(**values):
        outcome.update(values)
        loop.quit()

    tasks.start(
        Worker(lambda: Database(paths.database())),
        done=lambda db: finish(database=db),
        failed=lambda error: finish(error=error),
        cancelled=lambda: finish(error="数据库打开已取消"),
        progress=lambda *_: None,
    )
    if not smoke:
        progress.show()
    loop.exec()
    tasks.wait()
    progress.hide()
    if "error" in outcome:
        raise RuntimeError(outcome["error"])
    return outcome["database"]
