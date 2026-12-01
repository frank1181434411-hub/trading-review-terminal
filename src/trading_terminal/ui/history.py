import json
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QFileDialog, QLabel, QVBoxLayout, QWidget

from ..accounting import market_day
from ..finance import number
from ..market import RESOLUTION, chronological, indexed, viewport
from ..numeric import REQUIRED_NONNEGATIVE, REQUIRED_POSITIVE, MONEY
from ..replay import Rules, aggregate, available_periods, eligible_datasets
from ..store import utc
from ..strategy_worker import run_strategy
from .common import button, combo, confirm, form, message, ribbon


def moment(value):
    return datetime.fromisoformat(utc(value))


class CandlePlot(pg.PlotWidget):
    def __init__(self, host):
        super().__init__(axisItems={"bottom": pg.DateAxisItem(utcOffset=0)})
        self.host = host
        self.sample = []
        self.x_values = np.array([])
        self.showGrid(x=True, y=True, alpha=0.12)
        self.scene().sigMouseMoved.connect(self.hover)

    def draw(self, data, period):
        self.clear()
        self.setBackground("#ffffff" if self.host.light else "#151e2e")
        self.sample = data
        self.x_values = np.array([moment(row["timestamp"]).timestamp() for row in data])
        if not data:
            self.setTitle("该范围暂无可显示的 K 线")
            return
        op, hi, lo, cl = ([float(row[key]) for row in data] for key in ("open", "high", "low", "close"))
        width = min(np.diff(self.x_values)[np.diff(self.x_values) > 0], default=60.0) * 0.67
        for positive in (True, False):
            mask = np.array([(close >= opened) == positive for opened, close in zip(op, cl)])
            x = self.x_values[mask]
            if not len(x):
                continue
            color = self.host.pnl_color(1 if positive else -1)
            self.plot(
                np.repeat(x, 2),
                np.stack((np.array(lo)[mask], np.array(hi)[mask]), axis=1).ravel(),
                connect="pairs",
                pen=pg.mkPen(color),
            )
            self.addItem(
                pg.BarGraphItem(
                    x=x, y0=np.array(op)[mask], y1=np.array(cl)[mask], width=width, brush=color, pen=color
                )
            )
        self.vertical = pg.InfiniteLine(angle=90, movable=False, pen=pg.mkPen("#8697b4"))
        self.horizontal = pg.InfiniteLine(angle=0, movable=False, pen=pg.mkPen("#8697b4"))
        self.addItem(self.vertical, ignoreBounds=True)
        self.addItem(self.horizontal, ignoreBounds=True)
        self.vertical.hide()
        self.horizontal.hide()
        self.setTitle(f"{period} · UTC")

    def hover(self, pos):
        if not self.sample or not self.sceneBoundingRect().contains(pos):
            return
        view = self.plotItem.vb.mapSceneToView(pos)
        index = min(
            max(
                0,
                int(np.searchsorted(self.x_values, view.x())),
            ),
            len(self.sample) - 1,
        )
        if index and abs(self.x_values[index - 1] - view.x()) < abs(self.x_values[index] - view.x()):
            index -= 1
        record = self.sample[index]
        self.vertical.setPos(self.x_values[index])
        self.horizontal.setPos(view.y())
        self.vertical.show()
        self.horizontal.show()
        self.setTitle(
            f"{record['timestamp'][0:16].replace('T', ' ')} UTC · "
            f"开 {record['open']}   高 {record['high']}   低 {record['low']}   收 {record['close']}"
        )


class HistoryPanel(QWidget):
    def __init__(self, host, *, replay):
        super().__init__()
        self.host, self.replay = host, replay
        self.datasets = combo([])
        self.period, self.period2 = combo([]), combo([])
        self.datasets.currentIndexChanged.connect(self.dataset_changed)
        self.period.currentIndexChanged.connect(self.render)
        self.period2.currentIndexChanged.connect(self.render)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.plots = (CandlePlot(host), CandlePlot(host))
        self.plots[1].setXLink(self.plots[0])
        self.cursor, self.pending = None, False
        self.rows = []
        self.timer = QTimer(self, interval=500)
        self.timer.timeout.connect(self.step)
        layout = QVBoxLayout(self)
        layout.addWidget(self.status)
        layout.addLayout(ribbon(self.datasets, self.period, self.period2))
        self.jump_button = button("跳转到指定 UTC 时间", self.jump)
        if replay:
            self.controls = [
                self.jump_button,
                button("播放", lambda: self.timer.start()),
                button("暂停", self.timer.stop),
                button("单步", self.step),
                button("快进 15 根", lambda: self.step(15)),
            ]
        else:
            self.controls = [self.jump_button]
        layout.addLayout(ribbon(*self.controls))
        for chart in self.plots:
            layout.addWidget(chart)
        self.rows = []

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def refresh(self):
        rows = eligible_datasets(self.host.store) if self.replay else indexed(self.host.store)
        if rows == self.rows and self.datasets.count():
            return
        self.rows = rows
        previous = self.datasets.currentData()
        self.datasets.blockSignals(True)
        self.datasets.clear()
        for row in rows:
            prices = "前复权分析" if row["price_basis"] == "qfq" else "原始价格"
            self.datasets.addItem(f"{row['symbol']} · {row['resolution']} · {prices}", row["id"])
        index = self.datasets.findData(previous)
        self.datasets.setCurrentIndex(max(0, index))
        self.datasets.blockSignals(False)
        self.dataset_changed()

    def dataset(self):
        return next((row for row in self.rows if row["id"] == self.datasets.currentData()), None)

    def dataset_changed(self):
        self.timer.stop()
        row = self.dataset()
        self.cursor = (
            (moment(row["first"]) - timedelta(microseconds=1) if self.replay else moment(row["last"]))
            if row
            else None
        )
        for control in self.controls:
            control.setEnabled(row is not None)
        self.status.setText(
            "请选择真实行情缓存。"
            if not self.replay
            else "需要先在「数据导入导出」同步并验证 MT5 真实历史行情。"
        )
        if not row:
            return
        periods = available_periods(row["resolution"])
        for i, control in enumerate((self.period, self.period2)):
            control.blockSignals(True)
            control.clear()
            for period in periods:
                control.addItem(period, period)
            control.setCurrentIndex(min(i + 1, len(periods) - 1) if i else 0)
            control.blockSignals(False)
        self.render()

    def jump(self):
        row = self.dataset()
        if not row:
            return
        self.timer.stop()

        def set_time(data):
            target = moment(data["stamp"])
            if (
                not moment(row["first"])
                <= target
                <= moment(row["last"]) + timedelta(seconds=RESOLUTION[row["resolution"]])
            ):
                raise ValueError("时间超出缓存范围")
            self.cursor = target - timedelta(seconds=RESOLUTION[row["resolution"]]) if self.replay else target

        if form(
            self,
            "跳转行情时间",
            [("stamp", "UTC 时间（含偏移）", self.cursor.isoformat(), None, moment)],
            set_time,
        ):
            self.render()

    def step(self, count=1):
        if isinstance(count, bool):
            count = 1
        row = self.dataset()
        if not row or self.pending:
            return
        cursor = self.cursor
        limit = moment(row["last"])
        start = cursor + timedelta(microseconds=1)
        self.pending = True

        def fetch():
            from itertools import islice

            stream = chronological(self.host.store, row["id"], start, limit, executable=True)
            try:
                return list(islice(stream, count))
            finally:
                stream.close()

        def finish(data):
            self.pending = False
            if row != self.dataset() or self.cursor != cursor:
                self.render()
                return
            if not data:
                self.timer.stop()
                self.status.setText("已到真实行情缓存末尾。")
                return
            self.cursor = moment(data[-1]["timestamp"])
            self.render()

        self.host.background("载入回放步进", fetch, finish, on_error=lambda: setattr(self, "pending", False))

    def render(self):
        row = self.dataset()
        if not row or self.cursor is None or self.pending:
            return
        selected = (self.period.currentData(), self.period2.currentData())
        cursor = self.cursor
        if None in selected:
            return
        self.pending = True

        def fetch():
            data = viewport(self.host.store, row["id"], cursor)
            return [aggregate(data, row["resolution"], period) for period in selected]

        def finish(results):
            self.pending = False
            if (
                row != self.dataset()
                or self.cursor != cursor
                or selected != (self.period.currentData(), self.period2.currentData())
            ):
                self.render()
                return
            stamp = cursor + (
                timedelta(seconds=RESOLUTION[row["resolution"]]) if self.replay else timedelta()
            )
            self.status.setText(f"{row['source']} · {stamp.isoformat()} · 从最近最多 5,000 根基础 K 线合成")
            for plot, data, period in zip(self.plots, results, selected, strict=True):
                plot.draw(data, period)

        self.host.background("载入行情视口", fetch, finish, on_error=lambda: setattr(self, "pending", False))


class StrategyPanel(QWidget):
    def __init__(self, host):
        super().__init__()
        self.host = host
        self.data = combo([])
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.start = button("选择策略脚本并运行", self.run)
        layout = QVBoxLayout(self)
        layout.addWidget(self.status)
        layout.addLayout(ribbon(self.data, self.start))
        layout.addStretch()

    def refresh(self):
        self.rows = eligible_datasets(self.host.store)
        self.data.clear()
        for row in self.rows:
            self.data.addItem(f"{row['symbol']} · {row['resolution']} · {row['source']}", row["id"])
        self.start.setEnabled(bool(self.rows))
        self.status.setText(
            "需要验证 MT5 历史行情。"
            if not self.rows
            else "使用原始行情、逐根处理；策略以当前用户权限独立运行。"
        )

    def run(self):
        dataset = next((row for row in self.rows if row["id"] == self.data.currentData()), None)
        if not dataset:
            return
        path, _ = QFileDialog.getOpenFileName(self, "选择本地策略脚本", "", "Python (*.py)")
        if not path or not confirm(
            self, "运行策略脚本", "只运行您信任的脚本。脚本以当前 Windows 用户权限运行。是否继续？"
        ):
            return
        config = json.loads(dataset["source_specs"])
        symbol = dataset["symbol"]
        asset = next((r for r in self.host.store.list("instruments") if r["code"] == symbol), None)
        specs = json.loads(asset["specs"]) if asset else {}
        factor = config.get("trade_contract_size") or (
            number(asset["multiplier"]) * number(specs.get("size") or 1) if asset else 1
        )
        step = config.get("volume_step") or specs.get("step") or 1
        minimum = config.get("volume_min") or specs.get("min_qty") or step
        fields = [
            ("initial", "初始资金（品种结算币）", "100000", REQUIRED_NONNEGATIVE),
            ("qty", "买卖数量", str(minimum), REQUIRED_POSITIVE),
            ("margin", "保证金比例（1 表示全额）", "1", REQUIRED_POSITIVE),
            ("fee", "每笔手续费", specs.get("fee_per_execution") or "0", MONEY),
            ("t1", "使用 T+1（股票）", bool(asset and asset["market"] == "股票"), "bool"),
        ]
        params = {}
        if not form(self, "回测市场规则", fields, params.update):
            return
        zone = ZoneInfo(specs.get("zone") or "UTC")

        def close_fee(key):
            return number(specs[key]) if specs.get(key) not in (None, "") else None

        rules = Rules(
            number(params["initial"]),
            number(params["qty"]),
            number(factor),
            number(step),
            number(minimum),
            number(params["fee"] or 0),
            number(params["margin"]),
            params["t1"],
            lambda timestamp: market_day(timestamp, zone, specs),
            close_fee("close_today_fee"),
            close_fee("close_prior_fee"),
        )

        def run(task):
            stream = chronological(
                self.host.store, dataset["id"], dataset["first"], dataset["last"], executable=True, task=task
            )
            return run_strategy(Path(path), stream, rules, task)

        def done(result):
            trades = result["成交"]
            self.status.setText(
                f"已平仓 {len(trades)} 笔 · 已实现余额 {result['余额']} · "
                + ("末尾仍有持仓" if result["最后仍持仓"] else "已无持仓")
            )
            message(
                self,
                "回测结果",
                self.status.text()
                + "\n"
                + "\n".join(
                    f"{item['开仓']} → {item['平仓']} · {item['原因']} · {item['净盈亏']}"
                    for item in trades[-10:]
                ),
            )

        self.host.background("策略回测", run, done, cancellable=True, with_task=True)
