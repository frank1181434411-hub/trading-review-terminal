from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from decimal import Decimal

import pyqtgraph as pg
from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QDateEdit,
    QFileDialog,
    QLabel,
    QMenu,
    QSplitter,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..dashboard_report import DAILY_COLUMNS, PERIOD_COLUMNS, assemble
from ..excel import export_dashboard_xlsx
from ..store import get
from ..calendars import archive_path, describe_session
from ..finance import ZERO
from ..periods import bounds
from ..timebase import in_zone, utc_ms
from .common import Grid, button, combo, confirm, form, message, ribbon, show

PERIOD_NODE = Qt.ItemDataRole.UserRole
TRADE_NODE = Qt.ItemDataRole.UserRole + 1
LEG_NODE = Qt.ItemDataRole.UserRole + 2
DAY_LEGS = Qt.ItemDataRole.UserRole + 3

VIEWS = (
    "累计交易盈亏",
    "账户资金",
    "资金回撤",
    "日盈亏",
    "周盈亏",
    "月盈亏",
    "年盈亏",
    "胜率走势",
    "盈亏分布",
    "初始风险 R 倍数分布",
    "高频问题",
    "多空对比",
    "策略对比",
    "品种对比",
    "评级分布",
    "检定结果计数",
    "盈亏日历",
)


def qdate(value):
    return QDate(value.year, value.month, value.day)


class Analytics(QWidget):
    def __init__(self, host, period=None, attribution=False):
        super().__init__()
        self.host, self.period, self.attribution = host, period, attribution
        self.filters = {}
        self.scope_version = 0
        self.scope_task = None
        self.target = None
        self.included = None
        self.data = []
        self.curve = []
        self.summary_context = None
        self.mode = combo([("Realized · 已实现", "realized"), ("MTM · 逐日盯市", "mtm")])
        self.snapshot = None
        self.snapshot_scope = None
        self.pending_export = False
        self.export_button = button("导出看板 Excel", self.export_current)
        self.export_button.setEnabled(False)
        self.grouping = combo([("日度", "日"), ("自然周", "周"), ("月度", "月"), ("年度", "年")])
        self.grouping.setCurrentIndex(self.grouping.findData(period or "周"))
        self.daily_grid = Grid(tuple(label for label, _ in DAILY_COLUMNS))
        self.period_grid = Grid(tuple(label for label, _ in PERIOD_COLUMNS))
        self.trend = pg.PlotWidget()
        self.trend.setMinimumHeight(145)
        self.trend.setMaximumHeight(205)
        self.trend.hide()
        self.chart = pg.PlotWidget()
        self.chart.showGrid(x=False, y=True, alpha=0.16)
        self.chart.setMinimumHeight(260)
        self.view = combo([*VIEWS, *[(name, ("mod", name)) for name, _ in host.plugins.registered("chart")]])
        self.metrics = Grid(("指标", "数值"))
        self.metrics.setColumnWidth(0, 170)
        self.heading = QLabel()
        self.heading.setWordWrap(True)
        self.day = QDateEdit(qdate(date.today()))
        self.day.setCalendarPopup(True)
        self.day.setDisplayFormat("yyyy-MM-dd")
        layout = QVBoxLayout(self)
        layout.addWidget(self.heading)
        if period:
            self.tree = QTreeWidget()
            self.tree.setHeaderLabels(["年 / 月 / 周片段 / 日 / 交易 / 成交"])
            self.tree.itemActivated.connect(self.go_to_day)
            self.tree.itemExpanded.connect(self.load_legs)
            self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            self.tree.customContextMenuRequested.connect(self.period_menu)
            layout.addLayout(
                ribbon(
                    self.day,
                    button("编辑总结 / 归档", self.edit_period),
                    button("进入下一日", self.next_day),
                    self.mode,
                    self.export_button,
                )
            )
        else:
            layout.addLayout(
                ribbon(
                    button("日期 / 账户", self.scope),
                    button("维度筛选", self.filter),
                    button("清除筛选", self.clear_filters),
                    self.view,
                    self.mode,
                    self.grouping,
                    self.export_button,
                )
            )
        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(self.metrics)
        self.detail_tabs = QTabWidget()
        self.detail_tabs.addTab(self.tree if period else self.chart, "周期归档" if period else "交易图表")
        self.detail_tabs.addTab(self.daily_grid, "逐日净值与对账")
        self.detail_tabs.addTab(self.period_grid, "周期统计")
        split.addWidget(self.detail_tabs)
        split.setSizes([320, 790])
        layout.addWidget(self.trend)
        layout.addWidget(split)
        self.day.dateChanged.connect(lambda _: self.refresh())
        self.view.currentIndexChanged.connect(lambda _: self.plot())
        self.mode.currentIndexChanged.connect(self.change_mode)
        self.grouping.currentIndexChanged.connect(self.render_periods)
        self.start = self.end = None

    def scope(self):
        accounts = self.host.store.list("accounts")
        selection = ", ".join(str(i) for i in self.included or [])
        fields = [
            ("start", "开始日期 YYYY-MM-DD", self.start),
            ("end", "结束日期 YYYY-MM-DD", self.end),
            ("accounts", "联合账户编号（逗号分隔，留空使用当前账户）", selection),
            ("target", "联合结算币（如 CNY）", self.target),
            ("reference", "本机账户编号", ", ".join(f"{a['id']} {a['name']}" for a in accounts)),
        ]

        def save(data):
            left = date.fromisoformat(data["start"]) if data["start"] else None
            right = date.fromisoformat(data["end"]) if data["end"] else None
            keys = list(dict.fromkeys(int(v) for v in data["accounts"].split(",") if v.strip()))
            target = data["target"].upper() or None
            if left and right and left > right:
                raise ValueError("开始日期应早于结束日期")
            if any(i not in {a["id"] for a in accounts} for i in keys) or (len(keys) > 1 and not target):
                raise ValueError("账户编号无效，或联合分析缺少统一结算币")
            self.start, self.end, self.target, self.included = left, right, target, keys

        if form(self, "统计范围", fields, save):
            self.refresh()

    def filter(self):
        fields = (
            ("code", "品种"),
            ("direction", "方向（1 多 / -1 空）"),
            ("market", "市场"),
            *[
                (name, name)
                for name in ("策略名称", "交易时段", "事前评级", "事后评级", "执行评分", "错误标签", "检定")
            ],
        )
        fields += tuple(
            ("field/" + row["name"], row["name"])
            for row in self.host.store.list("definitions")
            if row["kind"] == "字段"
        )
        if form(
            self,
            "维度筛选",
            [(key, label, self.filters.get(key)) for key, label in fields],
            lambda result: setattr(self, "filters", {k: v for k, v in result.items() if v}),
        ):
            self.refresh()

    def clear_filters(self):
        self.filters = {}
        self.refresh()

    def selected_scope(self):
        account = self.host.account()
        accounts = self.included or ([account] if account else [])
        start, end = self.start, self.end
        if self.period:
            start, end = bounds(self.day.date().toPython(), self.period)
        return accounts, start, end, self.target, self.filters

    def refresh(self):
        scope = self.selected_scope()
        accounts, _, _, _, _ = scope
        self.scope_version += 1
        version = self.scope_version
        if self.scope_task:
            self.scope_task.cancel()
            self.scope_task = None
        self.data = []
        self.curve = []
        self.metrics.fill([])
        self.daily_grid.fill([])
        self.period_grid.fill([])
        self.trend.hide()
        self.snapshot = None
        self.snapshot_scope = None
        self.export_button.setEnabled(False)
        self.summary_context = None
        self.heading.setText("请先创建账户并登记交易。")
        if not accounts:
            self.pending_export = False
            self.plot() if not self.period else self.tree.clear()
            return
        if self.host.reporting.large_scope(accounts) or self.period == "年":
            self.heading.setText("正在后台计算统计…")
            self.scope_task = self.host.background(
                "计算交易统计",
                lambda task: self.calculate_scope(scope, task),
                lambda result: self.show_scope(scope, version, result),
                with_task=True,
                cancellable=True,
                quiet=True,
                on_error=lambda: self.show_scope(scope, version, (None, "统计计算失败")),
                on_cancel=lambda: self.show_scope(scope, version, (None, "统计计算已取消")),
            )
        else:
            self.show_scope(scope, version, self.calculate_scope(scope))

    def calculate_scope(self, scope, task=None):
        accounts, start, end, target, filters = scope
        report = self.host.reporting
        archive = None
        errors = []
        data, curve, beginning, metrics = [], [], ZERO, {}
        values = []
        valuation_error = ""
        campaign_error = ""
        curve_error = ""
        activity = ()
        as_of = self.host.store.timestamp()
        try:
            if task:
                task.report(0, 3, "正在准备逐日净值")
            report.valuations(accounts, start, end, target)
        except ValueError as exc:
            valuation_error = str(exc)
        with report.db.read() as conn:
            identities = [
                get(conn, "SELECT name,zone,currency FROM accounts WHERE id=?", (key,)) for key in accounts
            ]
            if task:
                task.report(1, 3, "正在汇总交易")
            if not valuation_error:
                values, _ = report.valuations(accounts, start, end, target, conn=conn)
            if self.period:
                archive = report.archive_entries(accounts[0], start, end)
            try:
                data = report.campaign_rows(accounts, start, end, target, filters)
                metrics = report.report(data)
            except ValueError as exc:
                campaign_error = str(exc)
                errors.append(campaign_error)
            try:
                if task:
                    task.report(2, 3, "正在计算资金曲线")
                beginning, curve, (amount, fraction), sharpe_value = report.curves(
                    accounts, target, start, end, before=utc_ms(as_of) + 1
                )
                metrics["资金余额"] = curve[-1][1] if curve else beginning
                metrics["已实现盈亏最大回撤"] = amount
                metrics["已实现盈亏回撤率"] = fraction
                metrics["夏普（有活动日）"] = sharpe_value
            except ValueError as exc:
                curve_error = str(exc)
                errors.append(curve_error)
                activity = report.activity_days(conn, accounts, start, end, utc_ms(as_of) + 1)
        return (
            data,
            curve,
            beginning,
            metrics,
            archive,
            valuation_error,
            assemble(
                identities,
                start,
                end,
                target,
                filters,
                as_of,
                values,
                curve,
                data,
                (valuation_error, campaign_error, curve_error),
                activity,
                beginning=beginning if not curve_error else None,
            ),
        ), "；".join(dict.fromkeys(errors))

    def show_scope(self, scope, version, result):
        if version != self.scope_version:
            return
        self.scope_task = None
        accounts, start, end, target, filters = scope
        payload, error = result
        if payload is None:
            self.pending_export = False
            self.heading.setText(error)
            self.plot() if not self.period else self.tree.clear()
            return
        (
            self.data,
            self.curve,
            self.beginning,
            metrics,
            archive,
            valuation_error,
            self.snapshot,
        ) = payload
        self.snapshot_scope = scope
        for name, metric, context in self.host.plugins.analysis_handlers("metric", self.data):
            try:
                metrics[name] = metric(context)
            except Exception:
                metrics[name] = "计算失败"
        currency = self.snapshot.currency
        bounds_text = f"{start or '不限'} 至 {end or '不限'}"
        ledger_text = "、".join(f"{name}（{zone}）" for name, zone in self.snapshot.accounts)
        status = (
            f"{bounds_text}    ·    计价币 {currency}    ·    已关闭交易 {len(self.data)} 笔\n{ledger_text}"
        )
        if self.period:
            saved = self.host.reporting.period(accounts[0], self.period, self.day.date().toPython())
            if self.period == "日":
                settings = self.host.store.setting("calendar", {})
                status += (
                    f"    ·    {describe_session(start, settings.get('id'), settings.get('overrides', {}))}"
                )
            if saved:
                status += f"    ·    {'已归档' if saved['archived'] else '可编辑'}\n{saved['summary']}"
            self.archive_tree(archive or ([], []), start, end)
        else:
            if filters:
                status += "    ·    已应用维度筛选（逐日净值按完整账户）"
            if not self.data:
                status += "    ·    当前范围暂无已关闭交易"
            self.plot()
        if error:
            status += "\n完整主单或资金统计 · " + error
        if valuation_error:
            status += "\n逐日净值 · " + valuation_error
        self.summary_context = status, metrics
        self.daily_grid.fill(
            [
                tuple(row[key] if row[key] is not None else "N/A" for _, key in DAILY_COLUMNS)
                for row in self.snapshot.daily
            ],
            sort=False,
        )
        self.render_periods()
        self.render_metrics()
        self.export_button.setEnabled(True)
        if self.pending_export:
            self.pending_export = False
            self.export_current()
        self.host.store.emit("statistics_updated", accounts=accounts, count=len(self.data))

    def change_mode(self):
        self.detail_tabs.setCurrentIndex(1 if self.mode.currentData() == "mtm" else 0)
        self.render_metrics()

    def render_metrics(self):
        if self.summary_context is None:
            return
        status, metrics = self.summary_context
        subtotal = self.snapshot.summarize(self.snapshot.daily, self.snapshot.campaigns)
        mtm = self.mode.currentData() == "mtm"
        name = "MTM · 逐日盯市" if mtm else "Realized · 已实现（含已入账当日成交）"
        requested_end = self.snapshot.end
        valuation_status = subtotal["status"]
        if not subtotal["count"]:
            coverage = "范围内无已结日快照"
        else:
            coverage = f"已结 {subtotal['count']} 日 · {subtotal['incomplete']} 日估值或对账不完整"
            last_settled = next(row["day"] for row in reversed(self.snapshot.daily) if row["settled"])
            if requested_end and last_settled < requested_end:
                coverage += " · 周期后续日期尚未结日"
        self.heading.setText(f"{name}    ·    {coverage}\n{status}\n估值状态 {valuation_status}")
        self.render_trend(mtm)
        summary_fields = [
            ("期间盯市盈亏", "mtm") if mtm else ("期间已实现净盈亏", "realized"),
            ("期间盯市收益率", "mtm_return") if mtm else ("期间已实现收益率", "realized_return"),
            ("期初净值", "opening_equity"),
            ("期末净值", "closing_equity"),
            ("净资金流", "net_cash"),
            ("其他权益变动", "other_equity"),
            ("净值对账差额", "reconciliation"),
        ]
        percentage = {"胜率", "亏损率", "保本率", "逻辑一致率", "已实现盈亏回撤率", "已实现交易收益率"}
        scores = [
            (label, f"{value:.2%}" if "return" in key else value)
            if (value := subtotal.get(key)) is not None
            else (label, "N/A")
            for label, key in summary_fields
        ]
        scores.extend(
            (
                "清仓主单净盈亏"
                if label == "净盈亏"
                else "平均 R（Initial 1R）"
                if label == "平均 R"
                else label,
                f"{value:.2%}" if value is not None and label in percentage else value,
            )
            for label, value in metrics.items()
        )
        self.metrics.fill(scores, sort=False)

    def render_periods(self):
        if self.snapshot is None:
            return
        self.period_grid.fill(
            [
                tuple(row[key] if row[key] is not None else "N/A" for _, key in PERIOD_COLUMNS)
                for row in self.snapshot.periods(self.grouping.currentData())
            ],
            sort=False,
        )

    def render_trend(self, mtm):
        self.trend.clear()
        rows = tuple(row for row in self.snapshot.daily if row["settled"] or not mtm)
        self.trend.setVisible(bool(rows))
        if not rows:
            return
        key = "closing_equity" if mtm else "cumulative"
        title = "MTM 日终净值" if mtm else "累计已实现盈亏"
        self.trend.setBackground("#ffffff" if self.host.light else "#151e2e")
        self.trend.setTitle(f"{title} · {self.snapshot.currency}", color="#5f83ad", size="11pt")
        step = max(1, (len(rows) + 7) // 8)
        self.trend.getAxis("bottom").setTicks(
            [[(i, str(row["day"])) for i, row in enumerate(rows) if i % step == 0]]
        )
        values = [float(row[key]) if row[key] is not None else float("nan") for row in rows]
        if any(row[key] is not None for row in rows):
            self.trend.plot(
                list(range(len(rows))),
                values,
                connect="finite",
                pen=pg.mkPen("#5895ed", width=2),
                symbol="o" if len(rows) < 40 else None,
            )

    def export_current(self):
        if self.snapshot is None or self.snapshot_scope != self.selected_scope():
            if self.selected_scope()[0]:
                self.pending_export = True
                if self.scope_task is None:
                    self.refresh()
            return
        snapshot, grouping = self.snapshot, self.grouping.currentData()
        filename = f"周期统计-{datetime.now(self.host.zone()):%Y%m%d-%H%M%S}.xlsx"
        path, _ = QFileDialog.getSaveFileName(
            self,
            "保存看板 Excel",
            str(self.host.directory("exports") / filename),
            "Excel (*.xlsx)",
            options=QFileDialog.Option.DontConfirmOverwrite,
        )
        if path:
            dest = Path(path)
            if dest.suffix.lower() != ".xlsx":
                dest = dest.with_suffix(".xlsx")
            self.host.background(
                "导出看板 Excel",
                lambda task: export_dashboard_xlsx(dest, snapshot, grouping, task=task),
                lambda count: message(self, "导出完成", f"{dest}\n每日明细 {count} 行"),
                modal=True,
                with_task=True,
                cancellable=True,
            )

    def archive_tree(self, archive, start, end):
        entries, saved = archive
        self.tree.clear()
        nodes = {(): self.tree.invisibleRootItem()}
        records = {(item["kind"], item["first"]): item for item in saved}

        def branch(day, depth=4):
            path = archive_path(day)
            for size, kind in enumerate("年月周日"[:depth], 1):
                prefix = path[:size]
                if prefix not in nodes:
                    first, _ = bounds(day, kind)
                    record = records.get((kind, first))
                    title = prefix[-1]
                    if record is not None:
                        title += " · 已归档" if record["archived"] else " · 有备注"
                    node = QTreeWidgetItem(nodes[prefix[:-1]], [title])
                    node.setData(0, PERIOD_NODE, (kind, day.isoformat()))
                    if record:
                        node.setToolTip(0, "\n".join(filter(None, (record["summary"], record["notes"]))))
                    nodes[prefix] = node
            return nodes[path[:depth]]

        # Archived weeks can be reached from each month fragment. Their saved period key is shared.
        for record in sorted(saved, key=lambda item: (item["first"], item["kind"])):
            anchor = max(start, record["first"])
            depth = "年月周日".index(record["kind"]) + 1
            branch(anchor, depth)
            if record["kind"] == "周":
                _, month_end = bounds(anchor, "月")
                last = min(end, record["last"])
                if last > month_end:
                    branch(month_end + timedelta(days=1), depth)
        amounts = {row["id"]: row["net"] for row in self.data}
        for day, key, code, closed, legs in entries:
            caption = f"#{key} · {code}"
            caption += f" · 清仓 {show(amounts.get(key))}" if closed else " · 当日成交"
            trade = QTreeWidgetItem(branch(day), [caption])
            trade.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
            trade.setData(0, TRADE_NODE, key)
            if not closed:
                trade.setData(0, DAY_LEGS, legs)
        root = self.tree.invisibleRootItem()
        self.sort_archive_children(root)

    @staticmethod
    def sort_archive_children(parent):
        parent.sortChildren(0, Qt.SortOrder.AscendingOrder)
        for index in range(parent.childCount()):
            Analytics.sort_archive_children(parent.child(index))

    def period_menu(self, point):
        node = self.tree.itemAt(point)
        if not self.host.account():
            return
        data = None
        while node and not data:
            data = node.data(0, PERIOD_NODE)
            node = node.parent()
        kind, stamp = data or (self.period, self.day.date().toPython().isoformat())
        day = date.fromisoformat(stamp)
        menu = QMenu(self)
        menu.addAction("重新打开周期", lambda: self.open_period(kind, day))
        record = self.host.reporting.period(self.host.account(), kind, day)
        if record.get("archived"):
            menu.addAction("撤销归档", lambda: self.reopen_period(kind, day, record))
        menu.addAction("补录交易", lambda: self.backfill(day))
        menu.exec(self.tree.viewport().mapToGlobal(point))

    def open_period(self, kind, day):
        for i in range(self.host.nav.count()):
            item = self.host.nav.item(i)
            page = self.host.stacked.widget(item.data(Qt.ItemDataRole.UserRole))
            if isinstance(page, Analytics) and page.period == kind:
                page.day.setDate(qdate(day))
                self.host.nav.setCurrentRow(i)
                return

    def reopen_period(self, kind, day, record):
        if confirm(self, "撤销归档", f"重新打开 {day} 所属的{kind}度复盘并保留已有内容？"):
            self.host.reporting.period(self.host.account(), kind, day, {"archived": False})
            self.refresh()

    def backfill(self, day):
        self.host.journal.create(day)
        self.refresh()

    def load_legs(self, item):
        trade = item.data(0, TRADE_NODE)
        if trade and item.childCount() == 0:
            _, legs = self.host.store.details(trade)
            subset = item.data(0, DAY_LEGS)
            for leg in legs:
                if subset is not None and leg["id"] not in subset:
                    continue
                action = "开仓 / 加仓" if leg["side"] == "open" else "减仓 / 平仓"
                try:
                    when = in_zone(leg["timestamp"], self.host.zone()).isoformat(sep=" ", timespec="seconds")
                except ValueError:
                    when = leg["timestamp"]
                child = QTreeWidgetItem(item, [f"{when}  {action}  {leg['qty']} @ {leg['price']}"])
                child.setData(0, TRADE_NODE, trade)
                child.setData(0, LEG_NODE, leg["id"])

    def go_to_day(self, item):
        period = item.data(0, PERIOD_NODE)
        if period:
            kind, stamp = period
            self.open_period(kind, date.fromisoformat(stamp))
            return
        key = item.data(0, TRADE_NODE)
        if key:
            from .trade_dialog import TradeDialog

            dialog = TradeDialog(self.host.journal, key)
            leg = item.data(0, LEG_NODE)
            if leg is not None:
                dialog.locate_execution(leg)
            dialog.exec()
            self.refresh()

    def edit_period(self):
        account = self.host.account()
        if not account:
            return
        day = self.day.date().toPython()
        old = self.host.reporting.period(account, self.period, day)
        if old.get("archived") and not confirm(self, "更改归档周期", "继续编辑已归档的复盘？"):
            return
        choices = self.host.plugins.registered("period_template")
        if choices and not old:
            select = {}
            if form(
                self,
                "周期总结模板",
                [("name", "模板", None, [("空白", None), *[(name, name) for name, _ in choices]])],
                select.update,
            ) and select.get("name"):
                old = {**dict(choices)[select["name"]]}
        fields = [
            (key, label, old.get(key), "long")
            for key, label in (
                ("summary", "总结"),
                ("notes", "备注"),
                ("issues", "问题"),
                ("improvement", "改进计划"),
            )
        ]
        fields.append(("archived", "标记为已归档", bool(old.get("archived")), "bool"))
        if form(
            self,
            "周期复盘",
            fields,
            lambda values: self.host.reporting.period(account, self.period, day, values),
        ):
            self.refresh()

    def next_day(self):
        self.day.setDate(self.day.date().addDays(1))

    def plot(self):
        label = self.view.currentText()
        self.chart.clear()
        self.chart.setBackground("#ffffff" if self.host.light else "#151e2e")
        self.chart.setTitle(label, color="#31476a" if self.host.light else "#b8c9e7", size="12pt")
        self.chart.getAxis("bottom").setTicks(None)
        self.chart.getAxis("left").setTicks(None)
        view = self.view.currentData()
        if isinstance(view, tuple):
            from .common import guarded

            for name, renderer, context in self.host.plugins.analysis_handlers("chart", self.data):
                if name == view[1]:
                    guarded(self, lambda: renderer(self.chart, context))
                    break
            return
        if label in {"账户资金", "累计交易盈亏", "资金回撤"}:
            peak = getattr(self, "beginning", ZERO)
            values = []
            for day, money, pnl in self.curve:
                peak = max(peak, money)
                values.append(
                    (
                        day.isoformat(),
                        money if label == "账户资金" else pnl if label == "累计交易盈亏" else money - peak,
                    )
                )
            self.series(values)
            return
        if not self.data:
            return
        buckets = defaultdict(list)
        if label in {"盈亏分布", "初始风险 R 倍数分布"}:
            import numpy as np

            field = "net" if label == "盈亏分布" else "r"
            numbers = [float(r[field]) for r in self.data if r[field] is not None]
            if numbers:
                hist, edges = np.histogram(numbers, bins="auto")
                self.series([(f"{edge:.3g}", count) for edge, count in zip(edges, hist)], bars=True)
            return
        if label in {"高频问题", "评级分布", "检定结果计数"}:
            if label == "高频问题":
                counts = Counter(tag for r in self.data for tag in r["错误标签"]).most_common(5)
            elif label == "评级分布":
                counts = sorted(Counter(r.get("事后评级", "未评级") for r in self.data).items())
            else:
                counts = sorted(Counter(value for r in self.data for value in r["检定"]).items())
            self.series(counts, bars=True)
            return
        for row in self.data:
            if label[0] in "日周月年" or label in {"胜率走势", "盈亏日历"}:
                kind = label[0] if label[0] in "日周月年" else "日"
                key = bounds(row["date"], kind)[0].isoformat()
            elif label == "多空对比":
                key = "做多" if row["direction"] == 1 else "做空"
            else:
                key = row.get("策略名称", "未分类") if label == "策略对比" else row["code"]
            buckets[key].append(row["net"])
        if label == "盈亏日历":
            limit = max((abs(sum(values)) for values in buckets.values()), default=Decimal(1)) or Decimal(1)
            first = date.fromisoformat(min(buckets))
            monday = bounds(first, "周")[0]
            points = []
            for key, values in sorted(buckets.items()):
                day = date.fromisoformat(key)
                net = sum(values)
                pos = ((day - monday).days // 7, 6 - day.weekday())
                color = self.host.pnl_color(net)
                points.append(
                    dict(
                        pos=pos,
                        brush=pg.mkBrush(color),
                        size=9 + 12 * float(abs(net) / limit),
                        data=f"{key} · {show(net)}",
                    )
                )
            scatter = pg.ScatterPlotItem(points, hoverable=True, tip=lambda x, y, data: data)
            self.chart.addItem(scatter)
            self.chart.getAxis("left").setTicks(
                [[(6 - i, "周" + day) for i, day in enumerate("一二三四五六日")]]
            )
            return
        rates = label == "胜率走势"
        self.series(
            [
                (key, sum(v > 0 for v in values) / len(values) if rates else sum(values))
                for key, values in sorted(buckets.items())
            ],
            bars=not rates,
        )

    def series(self, pairs, bars=False):
        self.chart.getAxis("left").setTicks(None)
        if not pairs:
            return
        step = max(1, (len(pairs) + 7) // 8)
        self.chart.getAxis("bottom").setTicks(
            [[(i, str(label)) for i, (label, _) in enumerate(pairs) if i % step == 0]]
        )
        xs = list(range(len(pairs)))
        ys = [float(value) for _, value in pairs]
        if bars:
            self.chart.addItem(
                pg.BarGraphItem(
                    x=xs, height=ys, width=0.62, brushes=[pg.mkBrush(self.host.pnl_color(v)) for v in ys]
                )
            )
        else:
            self.chart.plot(xs, ys, pen=pg.mkPen("#5895ed", width=2), symbol="o" if len(xs) < 30 else None)
