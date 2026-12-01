import json
from datetime import date, datetime, UTC, timedelta
from pathlib import Path

from PySide6.QtWidgets import QFileDialog, QLabel, QMessageBox, QProgressDialog, QVBoxLayout, QWidget

from ..ai import prepare, save
from ..deals_sync import fetch_deals
from ..excel import export_xlsx
from ..market import cache_bars, indexed
from ..market_sync import synchronize
from ..store import rows, utc
from ..providers import REQUIRED, import_executions, read_file
from .common import Grid, alert, button, confirm, form, guarded, message, ribbon
from .network import NetworkRequest


class Interchange(QWidget):
    def __init__(self, host):
        super().__init__()
        self.host = host
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("交易导入和 Excel 报告"))
        layout.addLayout(
            ribbon(
                button("预览并导入 CSV / XLSX", self.import_file),
                button("导出至 Excel", self.export),
                button("导出当前看板筛选", lambda: self.export(True)),
                button("导出图片链接版", lambda: self.export(image_mode="link")),
            )
        )
        layout.addLayout(
            ribbon(
                button("缓存真实本地 K 线", self.market_file),
                button("行情缓存目录索引", self.market_index),
                button("同步 MT5 历史行情", self.sync_market),
                button("导入 MT5 成交", self.sync_deals),
            )
        )
        if host.plugins.registered("importer") or host.plugins.registered("exporter"):
            layout.addLayout(
                ribbon(button("使用 MOD 导入器", self.mod_import), button("使用 MOD 导出器", self.mod_export))
            )
        layout.addWidget(QLabel("AI 分析"))
        layout.addLayout(ribbon(button("发送统计并生成分析", self.ai)))
        self.notes = Grid(("范围", "UTC 时间", "分析"))
        self.notes.setColumnWidth(0, 260)
        self.notes.setColumnWidth(1, 230)
        self.notes.doubleClicked.connect(self.open_note)
        layout.addWidget(self.notes)

    def refresh(self):
        with self.host.store.db.read() as conn:
            self.notes.fill(
                [
                    (row["scope"], row["created"], row["analysis"])
                    for row in rows(
                        conn.execute(
                            "SELECT scope,created,created_utc_ms,analysis FROM ai_notes WHERE account_id=? ORDER BY id DESC",
                            (self.host.account(),),
                        )
                    )
                ]
            )

    def choose_mod_handler(self, slot, title):
        choices = self.host.plugins.registered(slot)
        if not choices:
            message(self, title, "没有对应的已启用 MOD。")
            return None
        chosen = {}
        fields = [("name", "已启用扩展", choices[0][0], [name for name, _ in choices])]
        if form(self, title, fields, chosen.update):
            return chosen["name"], dict(choices)[chosen["name"]]
        return None

    def mod_import(self):
        account = self.host.account()
        if not account:
            message(self, "MOD 导入", "请先创建目标账户。")
            return
        handler = self.choose_mod_handler("importer", "MOD 导入器")
        if not handler:
            return
        name, reader = handler
        path, _ = QFileDialog.getOpenFileName(self, "交给 MOD 读取的文件")
        if not path:
            return

        def preview(data):
            if confirm(self, "确认 MOD 导入", f"{name} 返回 {len(data)} 行，导入到当前账户？"):
                self.host.background(
                    "导入 MOD 成交",
                    lambda task: import_executions(
                        self.host.store, account, path, "mod:" + name, data, task=task
                    ),
                    self.imported,
                    modal=True,
                    cancellable=True,
                    with_task=True,
                )

        self.host.background("读取 MOD 文件", lambda: list(reader(Path(path))), preview, modal=True)

    def mod_export(self):
        handler = self.choose_mod_handler("exporter", "MOD 导出器")
        account = self.host.account()
        if not handler or not account:
            return
        name, _ = handler
        path, _ = QFileDialog.getSaveFileName(
            self,
            "选择 MOD 导出文件",
            str(self.host.directory("exports")),
            options=QFileDialog.Option.DontConfirmOverwrite,
        )
        if not path:
            return
        path = Path(path)

        def run():
            report = self.host.reporting.campaign_rows([account])
            writer, context = next(
                (fn, trades)
                for key, fn, trades in self.host.plugins.analysis_handlers("exporter", report)
                if key == name
            )
            created = False
            try:
                with path.open("xb") as output:
                    created = True
                    writer(output, context)
            except BaseException:
                if created:
                    path.unlink(missing_ok=True)
                raise
            return path

        self.host.background(
            "MOD 导出", run, lambda result: message(self, "MOD 导出完成", result), modal=True
        )

    def market_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择本地真实行情文件", "", "行情 (*.csv *.xlsx)")
        if not path:
            return
        params = {}
        if form(
            self,
            "登记真实历史 K 线（CSV/XLSX 表头 timestamp, open, high, low, close）",
            [
                ("symbol", "品种", ""),
                ("source", "真实来源", ""),
                ("resolution", "周期", "1m", ("1m", "1D")),
                ("price_basis", "价格口径", "raw", [("原始价格", "raw"), ("前复权（日线分析）", "qfq")]),
            ],
            params.update,
        ):
            self.host.background(
                "验证并缓存行情",
                lambda task: cache_bars(self.host.store, path, task=task, **params),
                lambda result: message(
                    self,
                    "行情已缓存",
                    f"{result[0]} 条。超预期时间间隔 {result[1]} 处，"
                    "可能包含正常休市。回放仍待 MT 真实环境验证。",
                ),
                cancellable=True,
                with_task=True,
            )

    def sync_deals(self):
        account = self.host.account()
        if not account:
            message(self, "导入 MT5 成交", "请先创建本地账户。")
            return
        end = datetime.now(UTC).replace(microsecond=0)
        values = {}
        fields = [
            ("start", "开始时间（含 UTC 偏移）", (end - timedelta(days=30)).isoformat(), None, utc),
            ("end", "结束时间（含 UTC 偏移）", end.isoformat(), None, utc),
            ("path", "MT5 终端路径（留空自动查找）", ""),
        ]
        if not form(self, "读取 MT5 历史成交", fields, values.update):
            return

        def work(task):
            return fetch_deals(
                datetime.fromisoformat(utc(values["start"])),
                datetime.fromisoformat(utc(values["end"])),
                values["path"] or None,
                task,
            )

        def preview(result):
            source, records = result
            if not records:
                message(self, "MT5 成交", "该时段没有可导入的买卖成交。")
                return
            target = self.host.account_record_by_id(account)["name"]
            if confirm(
                self,
                "确认导入 MT5 成交",
                f"来源 {source}\n本地账户 {target}\n{len(records):,} 笔。请确认包含所选持仓的完整开仓历史。",
            ):
                self.host.background(
                    "导入 MT5 成交",
                    lambda task: import_executions(
                        self.host.store, account, "MT5", source, records, task=task
                    ),
                    self.imported,
                    modal=True,
                    cancellable=True,
                    with_task=True,
                )

        self.host.background("读取 MT5 历史成交", work, preview, cancellable=True, with_task=True)

    def sync_market(self):
        end = datetime.now(UTC).replace(second=0, microsecond=0)
        start = end - timedelta(days=1)
        fields = [
            ("symbol", "MT5 品种代码", ""),
            ("start", "开始时间（含 UTC 偏移）", start.isoformat(), None, utc),
            ("end", "结束时间（含 UTC 偏移）", end.isoformat(), None, utc),
            ("price", "Tick 报价口径", "bid", [("买价", "bid"), ("卖价", "ask"), ("实际成交价", "last")]),
            ("path", "MT5 终端路径（留空自动查找）", ""),
        ]
        values = {}
        if not form(self, "查询 MT5 历史行情", fields, values.update):
            return

        def work(task):
            return synchronize(
                self.host.store,
                values["symbol"],
                datetime.fromisoformat(utc(values["start"])),
                datetime.fromisoformat(utc(values["end"])),
                values["price"],
                values["path"] or None,
                task,
            )

        def done(result):
            precision, count, gaps, specs = result
            message(
                self,
                "MT5 行情同步完成",
                f"{precision} · {count:,} 根 · 间隔 {gaps} 处\n"
                f"合约大小 {specs['trade_contract_size']} · 报价点 {specs['point']} · "
                f"最小成交量 {specs['volume_min']} · 终端点差 {specs['spread']} 点",
            )

        self.host.background("查询 MT5", work, done, cancellable=True, with_task=True)

    def market_index(self):
        lines = [
            f"{row['symbol']} / {row['source']} / {row['resolution']} / {row['first']} 至 {row['last']}"
            for row in indexed(self.host.store)
        ]
        message(self, "行情缓存索引", "\n".join(lines[:100]) if lines else "暂无已缓存行情。")

    def open_note(self, index):
        message(self, "AI 分析", self.notes.item(index.row(), 2).value)

    def import_file(self):
        account = self.host.account()
        if not account:
            message(self, "导入", "请先创建目标账户。")
            return
        path, _ = QFileDialog.getOpenFileName(self, "选择报告", "", "交易报告 (*.csv *.xlsx *.htm *.html)")
        if not path:
            return
        input_data = {}
        expected = "、".join(REQUIRED)
        html = Path(path).suffix.lower() in {".htm", ".html"}
        if not form(
            self,
            "导入字段映射",
            [
                ("source", "来源名称", "MT4" if html else "report"),
                ("zone", "报告时区（IANA，ISO 时区已明确可留空）", self.host.zone().key if html else ""),
                ("mapping", f"CSV 或 XLSX 表头映射 JSON，目标必填 {expected}", "{}", "long"),
            ],
            lambda data: input_data.update(
                source=data["source"], mapping=json.loads(data["mapping"]), zone=data["zone"] or None
            ),
        ):
            return

        def preview(data):
            lines = [json.dumps(row, default=str, ensure_ascii=False) for row in data[:5]]
            sample = "\n".join(lines)
            if confirm(
                self,
                "确认导入",
                f"目标账户 {self.host.account_record_by_id(account)['name']}\n"
                f"共 {len(data)} 行，前五行预览\n{sample}\n\n导入全部成交？",
            ):
                self.host.background(
                    "导入成交",
                    lambda task: import_executions(
                        self.host.store, account, path, input_data["source"], data, task=task
                    ),
                    self.imported,
                    modal=True,
                    cancellable=True,
                    with_task=True,
                )

        self.host.background(
            "读取报告",
            lambda: read_file(path, input_data["mapping"], input_data["zone"]),
            preview,
            modal=True,
        )

    def imported(self, count):
        self.host.refresh()
        message(self, "导入完成", f"新增 {count} 条成交。已有成交已按外部编号去重。")

    def scope(self, title, allow_id=False):
        account = self.host.account()
        available = self.host.store.list("accounts")
        if not available:
            message(self, title, "请先创建账户。")
            return None
        fields = [
            (
                "account",
                "账户",
                account,
                [(a["name"], a["id"]) for a in available] + ([] if allow_id else [("全部账户", -1)]),
            ),
            ("start", "开始日期 YYYY-MM-DD（留空不限）", ""),
            ("end", "结束日期 YYYY-MM-DD（留空不限）", ""),
            ("currency", "报表结算币（可选，联合时必填）", ""),
        ]
        if allow_id:
            fields.append(("trade", "仅分析指定主交易编号（留空分析日期范围）", ""))
        out = {}

        def save_scope(data):
            start = date.fromisoformat(data["start"]) if data["start"] else None
            end = date.fromisoformat(data["end"]) if data["end"] else None
            accounts = [data["account"]] if data["account"] != -1 else [a["id"] for a in available]
            if start and end and start > end:
                raise ValueError("开始日期必须早于结束日期")
            currency = data["currency"].upper() or None
            if len(accounts) > 1 and not currency:
                raise ValueError("联合导出需填写结算币")
            out.update(
                accounts=accounts,
                start=start,
                end=end,
                currency=currency,
                trade=int(data["trade"]) if data.get("trade") else None,
            )

        return out if form(self, title, fields, save_scope) else None

    def export(self, current=False, image_mode="auto"):
        if current:
            accounts, start, end, currency, filters = self.host.dashboard.selected_scope()
        else:
            scope = self.scope("Excel 导出范围")
            if not scope:
                return
            accounts, start, end, currency = (scope[k] for k in ("accounts", "start", "end", "currency"))
            filters = None
        if not accounts:
            return
        name = f"交易复盘-{datetime.now().strftime('%Y%m%d-%H%M%S')}.xlsx"
        path, _ = QFileDialog.getSaveFileName(
            self,
            "保存 Excel",
            str(self.host.directory("exports") / name),
            "Excel (*.xlsx)",
            options=QFileDialog.Option.DontConfirmOverwrite,
        )
        if path:
            path = Path(path)
            if path.suffix.lower() != ".xlsx":
                path = path.with_suffix(".xlsx")
            reporting = self.host.reporting
            self.host.background(
                "导出 Excel",
                lambda task: export_xlsx(
                    path, reporting, accounts, start, end, currency, filters, task=task, image_mode=image_mode
                ),
                lambda count: message(
                    self, "导出完成", f"{path}\n已关闭交易 {count} 笔。超过 100 张截图时使用原图链接。"
                ),
                modal=True,
                cancellable=True,
                with_task=True,
            )

    def ai(self):
        config = self.host.store.setting("ai", {})
        if not config.get("base") or not config.get("model"):
            message(self, "AI 服务", "请先在系统设置配置 AI 服务。")
            return
        scope = self.scope("AI 分析范围", allow_id=True)
        if not scope:
            return
        account = scope["accounts"][0]
        prefix = "自选范围"
        if scope["trade"]:
            key = scope["trade"]
            detail = guarded(self, lambda: self.host.store.details(key))
            if not detail or detail[0]["account_id"] != account or detail[0]["deleted"]:
                return
            trade, legs = detail
            fields = ("side", "qty", "price", "fee", "spread", "slippage", "timestamp")
            payload = {
                "方向": trade["direction"],
                "计算结果": json.loads(trade["result"]),
                "四阶段复盘文字": self.host.store.reviews(key),
                "子成交": [{k: leg[k] for k in fields} for leg in legs],
            }
            prefix = f"主交易 #{key}"
            disclosure = "方向、盈亏与数量、成交价格和时间、手续费、点差、滑点、四阶段复盘文字"
        else:
            data = guarded(
                self,
                lambda: self.host.reporting.campaign_rows(
                    [account], scope["start"], scope["end"], scope["currency"]
                ),
            )
            if data is None:
                return
            payload = self.host.reporting.report(data)
            prefix = f"{scope['start'] or '不限'} 至 {scope['end'] or '不限'}"
            disclosure = "所选日期范围的汇总统计、执行评分汇总和错误标签排名"
        if confirm(
            self,
            "允许将数据发送至外部服务",
            f"服务地址 {config['base']}\n发送内容 {disclosure}\n同时发送已配置的提示词。",
        ):

            def done(result):
                save(self.host.store, account, prefix, result)
                self.refresh()
                message(self, "AI 分析", result)

            def send(request):
                dialog = QProgressDialog("正在等待 AI 服务响应", "取消", 0, 0, self)
                dialog.setWindowTitle("AI 请求")
                dialog.setMinimumDuration(0)
                job = NetworkRequest(dialog, request, config["timeout"])

                def complete(result):
                    dialog.hide()
                    dialog.deleteLater()
                    done(result)

                def fail(detail):
                    dialog.hide()
                    dialog.deleteLater()
                    alert(self, "AI 请求失败", detail, QMessageBox.Icon.Warning)

                dialog.canceled.connect(job.cancel)
                dialog.canceled.connect(dialog.deleteLater)
                job.completed.connect(complete)
                job.failed.connect(fail)
                dialog.show()

            self.host.background("准备 AI 请求", lambda: prepare(config, payload), send, cancellable=True)
