import json


from PySide6.QtCore import QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QLabel, QLineEdit, QVBoxLayout, QWidget

from ..accounting import disposition
from ..finance import number
from ..periods import campaign_day
from ..numeric import MONEY, POSITIVE, RISK, FieldError
from .common import Grid, button, combo, confirm, form, message, ribbon
from .trade_dialog import TradeDialog


class Journal(QWidget):
    def __init__(self, host, open_only=False):
        super().__init__()
        self.host = host
        self.store = host.store
        self.open_only = open_only
        self.offset = 0
        self.page_size = 100
        self.more = False
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索品种代码或主单编号")
        self.status = combo(
            [
                ("全部交易", "active"),
                ("已清仓", "closed"),
                ("持仓中", "open"),
                ("未成交", "unfilled"),
                ("回收站", "deleted"),
            ]
        )
        self.view = combo(("精简", "完整", "量化", "复盘"))
        self.grid = Grid(
            (
                "编号",
                "品种",
                "方向",
                "剩余数量",
                "已实现净盈亏",
                "清仓日期",
                "状态",
                "加权开仓",
                "初始 R",
                "手续费",
                "点差",
                "滑点",
                "事前评级",
                "事后评级",
                "策略",
            )
        )
        self.count = QLabel()
        layout = QVBoxLayout(self)
        layout.addLayout(
            ribbon(
                button("新增主交易", lambda: self.create()),
                button("详情 / 编辑", self.edit),
                button("删除 / 恢复", self.delete),
                self.view,
                self.search,
            )
        )
        if not open_only:
            layout.addWidget(self.status)
        layout.addWidget(self.grid)
        layout.addLayout(
            ribbon(
                button("上一页", lambda: self.change(-1)),
                button("下一页", lambda: self.change(1)),
                self.count,
            )
        )
        self.timer = QTimer(self, singleShot=True, interval=180)
        self.timer.timeout.connect(self.refresh)
        self.search.textChanged.connect(self.reset)
        self.status.currentIndexChanged.connect(self.reset)
        self.view.currentIndexChanged.connect(self.columns)
        self.grid.doubleClicked.connect(lambda _: self.edit())
        self.columns()
        QShortcut(QKeySequence("Ctrl+N"), self, activated=self.create)

    def reset(self):
        self.offset = 0
        self.timer.start()

    def columns(self):
        selection = self.view.currentText()
        for col in range(self.grid.columnCount()):
            self.grid.setColumnHidden(
                col,
                (selection == "精简" and col > 8)
                or (selection == "量化" and col > 11)
                or (selection == "复盘" and 7 <= col <= 11),
            )

    def change(self, direction):
        if direction > 0 and not self.more:
            return
        self.offset = max(0, self.offset + direction * self.page_size)
        self.refresh()

    def refresh(self):
        account = self.host.account()
        status = "open" if self.open_only else self.status.currentData()
        records = (
            self.store.trades(account, self.search.text().strip(), status, self.offset, self.page_size + 1)
            if account
            else []
        )
        if not records and self.offset:
            self.offset = 0
            return self.refresh()
        self.more = len(records) > self.page_size
        result = []
        zone = self.host.zone()
        for row in records[: self.page_size]:
            value = json.loads(row["result"])
            review = self.store.reviews(row["id"])
            try:
                local = campaign_day(row["closed"], zone, json.loads(row["specs"])) if row["closed"] else ""
            except FieldError:
                local = "历史时区未确认"
            result.append(
                (
                    row["id"],
                    row["code"],
                    "做多" if row["direction"] == 1 else "做空",
                    number(value.get("qty", 0)),
                    number(value.get("net", 0)),
                    local,
                    disposition(row, value),
                    number(value["average"]) if value.get("opened") else None,
                    number(value["r"]) if value.get("r") else None,
                    number(value.get("fee", 0)),
                    number(value.get("spread", 0)),
                    number(value.get("slippage", 0)),
                    review.get(2, {}).get("事前评级"),
                    review.get(4, {}).get("事后评级"),
                    review.get(2, {}).get("策略名称"),
                )
            )
        self.grid.fill(result)
        self.count.setText(f"第 {self.offset // self.page_size + 1} 页 · 当前 {len(result)} 条")

    def create(self, entry_day=None):
        account = self.host.account()
        instruments = self.store.list("instruments")
        if not account or not instruments:
            message(self, "新增主交易", "请先在系统设置建立账户和品种。")
            return
        result = {}
        account_settings = self.host.account_record()
        currency = account_settings["currency"]
        instruments.sort(key=lambda item: item["currency"] != currency)

        def save(data):
            result["id"] = self.store.trade(
                account,
                data["instrument"],
                data["direction"],
                data["risk"] or None,
                data["added"] or None,
                disposition=data["disposition"],
                requested_qty=data["requested_qty"],
                opening_equity_value=data["opening_equity"],
            )

        if form(
            self,
            "新增主交易",
            [
                (
                    "instrument",
                    "品种",
                    None,
                    [
                        (
                            f"{i['code']}  {i['name']} · {i['currency']}"
                            + (" （同币种）" if i["currency"] == currency else ""),
                            i["id"],
                        )
                        for i in instruments
                    ],
                ),
                ("direction", "方向", 1, [("做多", 1), ("做空", -1)]),
                ("risk", "初始计划风险", account_settings.get("risk", ""), RISK),
                ("added", "追加风险", "", RISK),
                ("disposition", "订单状态", "正常", ("正常", "已撤单", "观察未成交")),
                ("requested_qty", "计划成交数量", "", POSITIVE),
                ("opening_equity", "开仓账户净值（可选）", "", MONEY),
            ],
            save,
        ):
            TradeDialog(self, result["id"], entry_day=entry_day).exec()
            self.host.refresh()

    def edit(self):
        if self.grid.current():
            TradeDialog(self, self.grid.current()).exec()
            self.host.refresh()

    def delete(self):
        key = self.grid.current()
        if key:
            deleted = self.status.currentData() == "deleted"
            if confirm(
                self,
                "恢复交易" if deleted else "删除交易",
                "将该交易恢复到台账？" if deleted else "将主交易和子成交移至回收站？",
            ):
                self.store.delete(key, not deleted)
                self.host.refresh()
