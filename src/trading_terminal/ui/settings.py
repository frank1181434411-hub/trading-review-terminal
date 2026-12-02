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
from ..store import packed, rows, utc
from ..numeric import (
    MONEY,
    REQUIRED_MONEY,
    REQUIRED_POSITIVE,
    POSITIVE,
    FieldError,
)
from .common import Form, Grid, button, confirm, form, guarded, message, ribbon
from .settings_forms import BASE_KEYS, INSTRUMENT_SPECS, account_form, instrument_form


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
                tab.addLayout(
                    ribbon(
                        button("添加内置预设标签", self.seed_tags),
                        button("导入 MOD 中的字段与标签定义", self.mod_definitions),
                    )
                )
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
                button("历史时间问题", self.time_issues),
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
        dialog = account_form(self, row, self.store.account_profile(key))
        if key:
            with self.store.db.read() as conn:
                locked = conn.execute(
                    "SELECT 1 FROM trades WHERE account_id=? UNION ALL SELECT 1 FROM cash WHERE account_id=?",
                    (key, key),
                ).fetchone()
            if locked:
                currency = dialog.fields["currency"]
                currency.setEnabled(False)
                currency.setToolTip("已有交易或流水，结算货币已锁定")
        saved = []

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
            profile = {name: data.pop(name) for name in ("template", "broker", "market", "exchange")}
            saved.append(self.store.account(**data, key=key, profile=profile))

        dialog.action = save
        if dialog.exec():
            self.host.reload_accounts(saved[0])

    def instrument(self, key):
        row = self.selected("instruments", key)
        dialog = instrument_form(self, row)

        def save(data):
            previous = json.loads(row.get("specs", "{}"))
            updates = {name: data[name] for name in INSTRUMENT_SPECS if name in previous or data[name] != ""}
            self.store.instrument(
                **{name: data[name] for name in BASE_KEYS}, specs={**previous, **updates}, key=key
            )

        dialog.action = save
        if dialog.exec():
            self.refresh()

    def seed_tags(self):
        count = self.ext.seed_tags()
        self.refresh()
        message(self, "预设标签", f"新增 {count} 条预设标签。现有同名配置已保留。")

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
            try:
                settings = json.loads(data["settings"])
            except ValueError as exc:
                raise FieldError("settings", "配置须为有效 JSON 对象，例如 {}") from exc
            self.ext.define(data["kind"], data["name"], settings, data["active"], key)

        fields = [
            ("kind", "类别", row.get("kind"), (row["kind"],) if key else DEFINITION_TYPES),
            ("name", "名称 *", row.get("name")),
            ("active", "启用", row.get("active", True), "bool"),
            ("settings", '配置 JSON（字段示例 {"type":"数值","stage":2}）', row.get("config", "{}"), "long"),
            (
                "reference",
                "配置示例",
                "\n".join(
                    (
                        "字段类型：" + "、".join(FIELD_TYPES),
                        'Checklist {"items":["核对交易时段","已设止损"]}',
                        '策略 {"checklist":"盘前检查"}',
                        '评级标准 {"grades":{"A":"完全符合计划"},"scores":{"10":"完全按计划执行"}}',
                        '数值检定 {"field":"first_entry","operator":"接近","target":"100","tolerance":"0.05"}',
                    )
                ),
                "long",
            ),
        ]
        dialog = Form(
            self,
            "复盘定义",
            fields,
            sections=(
                ("标签或字段", ("kind", "name", "active"), True),
                ("配置及参考", ("settings", "reference"), True),
            ),
        )
        dialog.fields["reference"].setReadOnly(True)
        dialog.action = save
        if dialog.exec():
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

    def time_issues(self):
        issues = self.store.time_issues()
        if not issues:
            message(self, "历史时间问题", "迁移未发现缺少时区的历史时间。")
            return
        lines = [
            f"{row['table_name']}.{row['column_name']} {row['record_key']} · {row['original_text']}"
            for row in issues[:25]
        ]
        message(self, "历史时间问题", f"迁移记录 {len(issues)} 项，保留原文。\n" + "\n".join(lines))

    def paths(self):
        names = (
            ("screenshots", "截图路径"),
            ("exports", "导出路径"),
            ("backups", "备份路径"),
            ("mods", "MOD 路径（重启生效）"),
            ("market_data", "行情缓存预留路径"),
        )

        def save(data):
            locations = {}
            for key, path in data.items():
                if not path or not Path(path).is_absolute():
                    raise FieldError(key, "请输入绝对目录")
                try:
                    locations[key] = self.store.paths.resolve(path)
                except (OSError, ValueError) as exc:
                    raise FieldError(key, str(exc)) from exc
            for path in locations.values():
                path.mkdir(parents=True, exist_ok=True)
            with self.store.db.write() as conn:
                conn.executemany(
                    "INSERT OR REPLACE INTO settings VALUES(?,?)",
                    [(key, packed(str(path))) for key, path in locations.items()],
                )

        form(
            self,
            "目录设置（现有文件请先复制到新目录）",
            [(k, title, self.store.directory(k)) for k, title in names],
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
        self.host.background(
            "数据库检查",
            lambda: self.check_integrity(),
            lambda _: message(self, "数据库检查", "SQLite 与外键检查通过。"),
        )

    def check_integrity(self):
        with self.store.db.read() as conn:
            check(conn)

    def migrate(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "迁移数据库到新位置", str(self.store.db.path), "SQLite (*.sqlite3)"
        )
        if path and self.allow_restore():

            def migrate():
                new_db = migrate_database(self.store.db, path)
                self.host.set_db_location(new_db)
                return new_db

            def done(_):
                message(self, "迁移完成", "新数据库将在重启后使用。")
                self.host.close()

            self.host.background("迁移数据库", migrate, done, modal=True)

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
        self.entries = []
        layout = QVBoxLayout(self)
        layout.addLayout(
            ribbon(
                button("新增资金流水", self.add),
                button("更正资金流水", self.correct),
                button("撤销资金流水", self.revoke),
                button("每日净值快照", self.snapshot),
            )
        )
        self.grid = Grid(("编号", "UTC 时间", "类型", "净金额", "关联划转", "备注"))
        layout.addWidget(self.grid)

    def refresh(self):
        with self.host.store.db.read() as conn:
            self.entries = rows(
                conn.execute(
                    "SELECT * FROM cash WHERE account_id=? ORDER BY timestamp_utc_ms DESC,id DESC",
                    (self.host.account(),),
                )
            )
        self.grid.fill(
            [
                (r["id"], r["timestamp"], r["kind"], number(r["amount"]), r["transfer"], r["notes"])
                for r in self.entries
            ]
        )

    def selected_cash(self):
        key = self.grid.current()
        return next((item for item in self.entries if item["id"] == key), None)

    def correct(self):
        row = self.selected_cash()
        if not row:
            return
        if row["transfer"]:
            message(self, "更正资金流水", "划转需先撤销两端，再按实际到账金额重新登记。")
            return
        evidence = json.loads(row["fx_snapshot"] or "{}")
        original = number(evidence.get("original", row["amount"]))
        if row["kind"] in {"入金", "出金"}:
            original = abs(original)
        account = self.host.account()
        fields = [
            ("timestamp", "正确时间（含 UTC 偏移）", row["timestamp"], None, utc),
            ("amount", "正确原币金额", original, REQUIRED_MONEY),
            ("currency", "原币", evidence.get("source", self.host.account_record()["currency"])),
            ("rate", "更正入账汇率（可选）", "", POSITIVE),
            ("day", "汇率日期（可选）", ""),
            ("provenance", "汇率凭证（可选）", ""),
            ("reason", "更正理由", ""),
            ("authorized", "授权更正并重新计算相关日值", False, "bool"),
        ]

        def save(data):
            fx = (
                {key: data[key] for key in ("rate", "day", "provenance")}
                if any(data[key] for key in ("rate", "day", "provenance"))
                else None
            )
            if fx and not all(fx.values()):
                raise ValueError("请同时填写费率、日期和来源")
            self.host.store.change_cash(
                account,
                row["id"],
                authorized=data["authorized"],
                reason=data["reason"],
                timestamp=data["timestamp"],
                amount=data["amount"],
                currency=data["currency"],
                evidence=fx,
            )

        if form(self, "更正资金流水", fields, save):
            self.refresh()

    def revoke(self):
        row = self.selected_cash()
        if row and form(
            self,
            "撤销划转两端" if row["transfer"] else "撤销资金流水",
            [("reason", "撤销理由", ""), ("authorized", "授权撤销并重新计算", False, "bool")],
            lambda data: self.host.store.change_cash(self.host.account(), row["id"], remove=True, **data),
        ):
            self.refresh()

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
                f"资金余额 {show(balance)}\n浮动盈亏 {show(floating) if floating is not None else '缺少可信行情或历史汇率'}"
                f"\n账户净值 {show(equity) if equity is not None else '缺少可信行情或历史汇率'}",
            )

        self.host.background(
            "计算每日净值",
            lambda: self.host.reporting.daily_snapshot(account, date.fromisoformat(box["day"])),
            done,
            modal=True,
        )

    def add(self):
        account = self.host.account()
        if not account:
            return
        choices = [("未选择", None)] + [
            (r["name"], r["id"]) for r in self.host.store.list("accounts") if r["id"] != account
        ]
        stamp = self.host.clock_source.utcnow().astimezone(self.host.zone()).isoformat()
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
