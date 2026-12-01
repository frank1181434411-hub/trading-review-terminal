import json
from pathlib import Path
from datetime import date

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFileDialog, QLabel, QTabWidget, QVBoxLayout, QWidget

from ..ai import SERVICE
from ..backup import backup, check, migrate_database, restore
from ..bundle_backup import create_bundle, restore_bundle
from ..extensions import DEFINITION_TYPES, FIELD_TYPES, Extensions
from ..finance import number
from ..store import rows, utc
from ..numeric import (
    MONEY,
    POSITIVE,
    REQUIRED_MONEY,
    REQUIRED_NONNEGATIVE,
    REQUIRED_POSITIVE,
    RISK,
    FieldError,
)
from .common import Form, Grid, button, confirm, form, guarded, message, ribbon

MARKETS = ("黄金及贵金属", "外汇", "股票", "股指", "商品期货", "股指期货", "自定义")
SPECS = (
    ("exchange", "交易所"),
    ("quote", "报价币"),
    ("size", "每手数量"),
    ("tick", "最小 Tick"),
    ("point", "每点价值（备注）"),
    ("price_point", "每 Point 对应价格差"),
    ("min_qty", "最小交易数量"),
    ("step", "数量步长"),
    ("fee", "手续费规则"),
    ("commission", "佣金规则"),
    ("stamp", "印花税规则"),
    ("spread", "默认点差"),
    ("slippage", "默认滑点"),
    ("zone", "交易时区"),
    ("calendar", "交易日历（例如 XSHG、XNYS）"),
    ("night_start", "夜盘开始（HH:MM）"),
    ("night_end", "夜盘跨日结束（HH:MM，默认 03:00）"),
    ("fee_per_execution", "品种每笔手续费"),
    ("commission_per_unit", "每交易单位佣金"),
    ("tax_on_close", "平仓税率（如 0.001）"),
    ("close_today_fee", "每单位平今手续费"),
    ("close_prior_fee", "每单位平昨手续费"),
)


class Settings(QWidget):
    def __init__(self, host):
        super().__init__()
        self.host, self.store = host, host.store
        self.ext = Extensions(self.store)
        tabs = QTabWidget()
        layout = QVBoxLayout(self)
        layout.addWidget(tabs)
        groups = (
            ("账户", "accounts", ("编号", "账户名称", "类型", "初始资金", "货币", "时区"), self.account),
            ("品种", "instruments", ("编号", "代码", "名称", "市场", "货币", "合约乘数"), self.instrument),
            ("复盘定义", "definitions", ("编号", "名称", "类别", "状态", "配置"), self.definition),
        )
        for title, table, headers, editor in groups:
            page = QWidget()
            tab = QVBoxLayout(page)
            grid = Grid(headers)
            setattr(self, table, grid)
            tab.addLayout(
                ribbon(
                    button("新增", lambda checked=False, fn=editor: fn(None)),
                    button(
                        "编辑选中",
                        lambda checked=False, fn=editor, g=grid: fn(g.current()) if g.current() else None,
                    ),
                )
            )
            if table == "definitions":
                tab.addWidget(button("导入 MOD 中的字段与标签定义", self.mod_definitions))
            tab.addWidget(grid)
            tabs.addTab(page, title)
        page = QWidget()
        tab = QVBoxLayout(page)
        tab.addWidget(QLabel("界面与数据路径"))
        tab.addLayout(
            ribbon(
                button("深色 / 浅色", host.toggle_theme),
                button("涨跌配色", host.toggle_colors),
                button("汇率", self.rates),
                button("历史汇率", self.historical_rate),
                button("交易日历", self.calendar),
                button("目录设置", self.paths),
            )
        )
        tab.addWidget(QLabel("数据库备份与恢复"))
        tab.addLayout(
            ribbon(
                button("立即备份", self.backup),
                button("从备份恢复", self.restore),
                button("完整性检查", self.integrity),
                button("迁移数据库", self.migrate),
            )
        )
        tab.addLayout(
            ribbon(
                button("打包备份数据库与截图", self.backup_zip),
                button("从 ZIP 恢复数据库与截图", self.restore_zip),
            )
        )
        tab.addWidget(QLabel("AI 凭据使用 Windows 凭据管理器。"))
        tab.addLayout(ribbon(button("AI 服务设置", self.ai)))
        tab.addStretch()
        tabs.addTab(page, "系统")

    def selected(self, name, key):
        return next((row for row in self.store.list(name) if row["id"] == key), {})

    def refresh(self):
        for name, keys in (
            ("accounts", ("id", "name", "kind", "initial", "currency", "zone")),
            ("instruments", ("id", "code", "name", "market", "currency", "multiplier")),
            ("definitions", ("id", "name", "kind", "active", "config")),
        ):
            getattr(self, name).fill([[row[k] for k in keys] for row in self.store.list(name)])

    def account(self, key):
        row = self.selected("accounts", key)
        fields = [
            ("name", "账户名称", ""),
            ("kind", "账户类型", "模拟", ("实盘", "模拟", "回测")),
            ("initial", "初始资金", "0", REQUIRED_NONNEGATIVE),
            ("currency", "基础结算货币", "CNY"),
            ("zone", "统计时区（IANA）", "Asia/Shanghai"),
            ("platform", "交易平台", ""),
            ("fee", "默认手续费", "0", MONEY),
            ("risk", "默认风险金额", "0", RISK),
            ("notes", "备注", "", "long"),
        ]
        saved = []
        dialog = Form(
            self,
            "账户设置",
            [(k, label, row.get(k, default), *types) for k, label, default, *types in fields],
        )
        if key:
            with self.store.db.read() as conn:
                locked = conn.execute(
                    "SELECT 1 FROM trades WHERE account_id=? UNION ALL SELECT 1 FROM cash WHERE account_id=?",
                    (key, key),
                ).fetchone()
            if locked:
                dialog.fields["currency"].setReadOnly(True)
        hints = QLabel()
        hints.setWordWrap(True)
        dialog.layout().insertWidget(0, hints)
        defaults = {
            "CNY": ("Asia/Shanghai", "券商或期货交易平台", "境内股票及期货"),
            "USD": ("America/New_York", "MT5 或美股券商", "美元计价外汇、美股"),
            "HKD": ("Asia/Hong_Kong", "港股券商", "港股"),
            "EUR": ("Europe/Paris", "MT5 或欧股券商", "欧元计价资产"),
            "JPY": ("Asia/Tokyo", "日股券商", "日元计价资产"),
        }

        def recommend():
            code = dialog.fields["currency"].text().upper()
            zone, platform, assets = defaults.get(code, ("Asia/Shanghai", "自选平台", "自选品种"))
            if not key and not dialog.fields["zone"].isModified():
                dialog.fields["zone"].setText(zone)
            dialog.fields["platform"].setPlaceholderText(platform)
            hints.setText(f"建议时区 {zone} · 平台 {platform} · 品种 {assets} · 初次记账可选择模拟账户。")

        dialog.fields["currency"].textEdited.connect(lambda _: recommend())
        recommend()

        def save(data):
            if row and (number(data["initial"]) != number(row["initial"]) or data["zone"] != row["zone"]):
                if not confirm(
                    dialog,
                    "重算历史统计",
                    "变更后将按新初始资金或统计时区重算历史报表，已固定的开仓基准保留。确定继续吗？",
                ):
                    raise FieldError(
                        "initial" if number(data["initial"]) != number(row["initial"]) else "zone",
                        "已取消变更",
                    )
            saved.append(self.store.account(**data, key=key))

        dialog.action = save
        if dialog.exec():
            self.host.reload_accounts(saved[0])

    def instrument(self, key):
        row = self.selected("instruments", key)
        present = json.loads(row.get("specs", "{}"))
        fields = [
            ("code", "品种代码", ""),
            ("name", "品种名称", ""),
            ("market", "市场", MARKETS[0], MARKETS),
            ("currency", "结算货币", "CNY"),
            ("multiplier", "合约乘数", "1", REQUIRED_POSITIVE),
        ]

        def save(data):
            specs = {k: data.pop(k) for k, _ in SPECS}
            self.store.instrument(**data, specs=specs, key=key)

        if form(
            self,
            "品种设置",
            [(k, label, row.get(k, default), *types) for k, label, default, *types in fields]
            + [
                (
                    k,
                    label,
                    present.get(k, "1" if k == "size" else ""),
                    POSITIVE
                    if k in {"size", "tick", "point", "price_point", "min_qty", "step"}
                    else MONEY
                    if k
                    in {
                        "fee_per_execution",
                        "commission_per_unit",
                        "tax_on_close",
                        "close_today_fee",
                        "close_prior_fee",
                    }
                    else None,
                )
                for k, label in SPECS
            ],
            save,
        ):
            self.refresh()

    def mod_definitions(self):
        fields = [(name, "字段", config) for name, config in self.host.plugins.registered("trade_field")]
        labels = [(name, kind, {}) for name, kind in self.host.plugins.registered("label")]
        definitions = fields + labels
        if not definitions:
            message(self, "MOD 定义", "已加载的 MOD 没有注册字段或标签。")
            return
        options = [(f"{kind} · {name}", index) for index, (name, kind, _) in enumerate(definitions)]

        def save(data):
            name, kind, config = definitions[data["choice"]]
            self.ext.define(kind, name, config)

        if form(self, "导入一个 MOD 定义", [("choice", "定义", 0, options)], save):
            self.refresh()

    def definition(self, key):
        row = self.selected("definitions", key)

        def save(data):
            if (
                row.get("active")
                and not data["active"]
                and not confirm(self, "停用定义", "保留历史关联，仅停止新增该字段或标签？")
            ):
                raise ValueError("已取消停用")
            self.ext.define(data["kind"], data["name"], json.loads(data["settings"]), data["active"], key)

        fields = [
            ("kind", "类别", row.get("kind"), (row["kind"],) if key else DEFINITION_TYPES),
            ("name", "名称", row.get("name")),
            ("active", "启用", row.get("active", True), "bool"),
            ("settings", '配置 JSON（字段示例 {"type":"数值","stage":2}）', row.get("config", "{}"), "long"),
            ("reference", "字段类型参考", "、".join(FIELD_TYPES), "long"),
        ]
        if form(self, "复盘定义", fields, save):
            self.refresh()

    def rates(self):
        def save(data):
            try:
                rates = json.loads(data["rates"])
            except ValueError as exc:
                raise FieldError("rates", "请检查汇率 JSON 格式") from exc
            if not isinstance(rates, dict) or any(
                len(key.split("/")) != 2 or number(v) <= 0 for key, v in rates.items()
            ):
                raise ValueError('请填写例如 {"USD/CNY": "7.2"}')
            self.store.setting("rates", value={k.upper(): v for k, v in rates.items()})

        form(
            self,
            "自定义换算汇率",
            [("rates", "汇率 JSON", json.dumps(self.store.setting("rates", {})), "long")],
            save,
        )

    def historical_rate(self):
        form(
            self,
            "登记历史汇率",
            [
                ("source", "来源币种", "USD"),
                ("target", "目标币种", "CNY"),
                ("day", "生效日期", date.today().isoformat(), None, date.fromisoformat),
                ("rate", "每单位来源币兑换目标币", "", REQUIRED_POSITIVE),
                ("provenance", "汇率来源", ""),
            ],
            lambda data: self.store.save_rate(**data),
        )

    def calendar(self):
        current = self.store.setting("calendar", {})

        def save(data):
            overrides = json.loads(data["overrides"])
            if not isinstance(overrides, dict):
                raise ValueError("修正需要日期到状态的 JSON 对象")
            self.store.setting("calendar", value={"id": data["id"], "overrides": overrides})

        form(
            self,
            "交易日历",
            [
                ("id", "交易所日历 ID（如 XSHG）", current.get("id")),
                (
                    "overrides",
                    "手动修正 YYYY-MM-DD",
                    json.dumps(current.get("overrides", {}), ensure_ascii=False),
                    "long",
                ),
            ],
            save,
        )

    def paths(self):
        names = (
            ("screenshots", "截图路径"),
            ("exports", "导出路径"),
            ("backups", "备份路径"),
            ("mods", "MOD 路径（重启生效）"),
            ("market_data", "行情缓存预留路径"),
        )

        def save(data):
            for key, path in data.items():
                p = Path(path)
                if not path or not p.is_absolute():
                    raise ValueError("请输入绝对目录")
                p.mkdir(parents=True, exist_ok=True)
            for key, path in data.items():
                self.store.setting(key, value=path)

        form(
            self,
            "目录设置（现有文件请先复制到新目录）",
            [(k, title, self.host.directory(k)) for k, title in names],
            save,
        )

    def backup(self):
        self.host.background(
            "数据库备份",
            lambda: backup(self.store.db, self.host.directory("backups")),
            lambda p: message(self, "已备份", p),
        )

    def allow_restore(self):
        if self.host.workers:
            message(self, "恢复等待", "请等待当前后台作业结束，再恢复工作区。")
            return False
        return True

    def restore(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择数据库备份", str(self.host.directory("backups")), "SQLite (*.sqlite3)"
        )
        if not path or not confirm(self, "恢复数据库", "使用备份替换当前数据库，并先保留一份迁移前快照？"):
            return
        if self.allow_restore():
            self.host.background(
                "恢复数据库", lambda: restore(self.store.db, path), self.restore_done, modal=True
            )

    def backup_zip(self):
        path, _ = QFileDialog.getSaveFileName(
            self,
            "保存整包备份",
            str(self.host.directory("backups") / f"交易复盘备份-{date.today()}.zip"),
            "ZIP 压缩包 (*.zip)",
            options=QFileDialog.Option.DontConfirmOverwrite,
        )
        if path:
            self.host.background(
                "打包备份",
                lambda task: create_bundle(self.store, path, task),
                lambda result: message(self, "整包备份完成", result),
                cancellable=True,
                modal=True,
                with_task=True,
            )

    def restore_zip(self):
        if not self.allow_restore():
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "选择整包备份", str(self.host.directory("backups")), "ZIP 压缩包 (*.zip)"
        )
        if path and confirm(
            self, "恢复整包备份", "用 ZIP 中的数据库和截图恢复工作区？原数据库会保留恢复前快照。"
        ):
            self.host.background(
                "恢复整包备份",
                lambda task: restore_bundle(self.store, path, task),
                self.restore_done,
                cancellable=True,
                modal=True,
                with_task=True,
            )

    def restore_done(self, recovery):
        self.host.reload_accounts()
        message(self, "恢复完成", f"恢复前快照 {recovery}\n重启后会重新载入插件与系统配置。")

    def integrity(self):
        def run():
            with self.store.db.read() as conn:
                check(conn)
            message(self, "数据库检查", "SQLite 与外键检查通过。")

        guarded(self, run)

    def migrate(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "迁移数据库到新位置", str(self.store.db.path), "SQLite (*.sqlite3)"
        )
        if path:

            def run():
                new_db = migrate_database(self.store.db, path)
                self.host.set_db_location(new_db)
                message(self, "迁移完成", "新数据库将在重启后使用。请现在关闭程序。")
                self.host.close()

            guarded(self, run)

    def ai(self):
        import keyring

        config = self.store.setting("ai", {})
        names = (
            ("base", "兼容 API Base URL", ""),
            ("model", "模型", ""),
            ("system", "系统提示词", "你是交易复盘助手。", "long"),
            ("prompt", "复盘提示词", "根据数据总结执行与风险。", "long"),
            ("timeout", "超时秒数", "30"),
            ("key", "API Key（留空保留）", "", "password"),
        )

        def save(data):
            if not 1 <= number(data["timeout"]) <= 120:
                raise ValueError("超时需在 1–120 秒之间")
            data["base"] = data["base"].rstrip("/")
            secret = data.pop("key")
            if secret:
                keyring.set_password(SERVICE, data["base"], secret)
            self.store.setting("ai", value=data)

        form(
            self,
            "AI 服务设置",
            [(key, label, config.get(key, default), *types) for key, label, default, *types in names],
            save,
        )


class Funds(QWidget):
    def __init__(self, host):
        super().__init__()
        self.host = host
        layout = QVBoxLayout(self)
        layout.addLayout(ribbon(button("新增资金流水", self.add), button("每日净值快照", self.snapshot)))
        self.grid = Grid(("编号", "UTC 时间", "类型", "净金额", "关联划转", "备注"))
        layout.addWidget(self.grid)

    def refresh(self):
        with self.host.store.db.read() as conn:
            data = rows(
                conn.execute(
                    "SELECT * FROM cash WHERE account_id=? ORDER BY timestamp DESC,id DESC",
                    (self.host.account(),),
                )
            )
        self.grid.fill(
            [
                (r["id"], r["timestamp"], r["kind"], number(r["amount"]), r["transfer"], r["notes"])
                for r in data
            ]
        )

    def snapshot(self):
        account = self.host.account()
        if not account:
            return
        from datetime import datetime, timedelta
        from .common import show

        box = {}
        selected = datetime.now(self.host.zone()).date() - timedelta(days=1)
        if not form(
            self,
            "生成每日净值快照",
            [("day", "自然日", selected.isoformat(), None, date.fromisoformat)],
            box.update,
        ):
            return

        def done(result):
            balance, floating, equity = result
            message(
                self,
                "每日净值快照",
                f"资金余额 {show(balance)}\n浮动盈亏 {show(floating) if floating is not None else '行情不可用'}"
                f"\n账户净值 {show(equity) if equity is not None else '行情不可用'}",
            )

        self.host.background(
            "计算每日净值",
            lambda: self.host.reporting.daily_snapshot(account, date.fromisoformat(box["day"])),
            done,
            modal=True,
        )

    def add(self):
        from datetime import datetime

        account = self.host.account()
        if not account:
            return
        choices = [("未选择", None)] + [
            (r["name"], r["id"]) for r in self.host.store.list("accounts") if r["id"] != account
        ]
        stamp = datetime.now(self.host.zone()).isoformat()
        fields = [
            ("timestamp", "资金时间（含偏移）", stamp, None, utc),
            ("kind", "类型", "入金", ("入金", "出金", "划转", "利息", "分红", "其他")),
            ("amount", "金额", "", REQUIRED_MONEY),
            ("recipient", "划转收款账户", None, choices),
            ("incoming", "实际到账额（可选）", "", MONEY),
            ("notes", "说明", "", "long"),
        ]
        if form(self, "新增资金流水", fields, lambda data: self.host.store.cash(account, **data)):
            self.refresh()


class Mods(QWidget):
    def __init__(self, host):
        super().__init__()
        self.host = host
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("授权状态在重启后生效。Python MOD 以当前用户权限执行。"))
        layout.addLayout(
            ribbon(
                button("重新扫描", self.refresh),
                button("启用 / 禁用", self.toggle),
                button("打开 MOD 文件夹", self.open_dir),
            )
        )
        self.grid = Grid(("编号", "名称", "版本", "作者", "说明", "授权", "状态"))
        layout.addWidget(self.grid)

    def refresh(self):
        self.entries = self.host.plugins.scan()
        self.grid.fill(
            [
                (
                    i,
                    item.get("name", item["directory"].name),
                    item.get("version"),
                    item.get("author"),
                    item.get("description"),
                    "启用" if item["enabled"] else "禁用",
                    "安全模式（未执行）"
                    if self.host.plugins.safe and item["status"] == "兼容"
                    else item["status"],
                )
                for i, item in enumerate(self.entries)
            ]
        )

    def open_dir(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.host.plugins.path)))

    def toggle(self):
        index = self.grid.current()
        if index is None:
            return
        entry = self.entries[index]
        enabled = not entry["enabled"]
        if confirm(self, "更改授权", "允许此 MOD 在重启后执行 Python 代码？" if enabled else "停用此 MOD？"):
            guarded(self, lambda: self.host.plugins.enable(entry, enabled))
            self.refresh()
