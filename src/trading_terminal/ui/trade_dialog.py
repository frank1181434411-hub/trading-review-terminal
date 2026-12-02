import json
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo
from io import BytesIO

from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QLabel,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..extensions import Extensions
from ..finance import execution_slippage, number, post_executions, unrealized
from ..review_fields import STAGES
from ..numeric import DecimalField, MONEY, NONNEGATIVE, POSITIVE, REQUIRED_POSITIVE, RISK, SCORE
from ..timebase import as_utc, in_zone, known_legacy_ms, utc, utc_ms
from ..reports_import import aware_local
from .controls import PriceField
from .common import Form, Grid, button, combo, confirm, form, guarded, message, ribbon, show


from .image_view import preview as preview_image
from .tag_picker import TagPicker


class TradeDialog(QDialog):
    def __init__(self, journal, key, entry_day=None):
        super().__init__(journal)
        self.host = journal.host
        self.store, self.key = journal.store, key
        self.entry_day = entry_day
        self.ext = Extensions(self.store)
        self.setWindowTitle(f"主交易 #{key}")
        self.resize(960, 650)
        layout = QVBoxLayout(self)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)
        self.executions = Grid(
            (
                "编号",
                "账户时区成交时刻",
                "动作",
                "数量",
                "价格",
                "手续费",
                "点差",
                "滑点",
                "止损",
                "止盈",
                "平台原始盈亏",
            )
        )
        panel = self.tab("子成交")
        self.mark_button = button("手动估值", self.mark)
        panel.addLayout(
            ribbon(
                button("新增成交", lambda: self.execution(None)),
                button("编辑成交", lambda: self.execution(self.executions.current())),
                button("移除成交", self.remove),
                button("计划风险", self.risk),
                self.mark_button,
            )
        )
        panel.addLayout(
            ribbon(
                button("记录移动止损", self.move_stop),
                button("历史金融参数修正", self.correct_finance),
            )
        )
        panel.addWidget(self.executions)
        for stage, title in enumerate(("事前事实", "事前决策", "事中执行", "事后评价"), 1):
            panel = self.tab(title)
            panel.addWidget(button("编辑并保存", lambda checked=False, i=stage: self.review(i)))
            grid = Grid(("字段", "内容"))
            grid.setColumnWidth(0, 190)
            setattr(self, f"stage{stage}", grid)
            panel.addWidget(grid)
        panel = self.tab("截图")
        self.stage = combo([(f"阶段 {i}", i) for i in STAGES])
        self.images = Grid(("编号", "阶段", "文件"))
        panel.addLayout(
            ribbon(
                self.stage,
                button("选择图片", self.add_image),
                button("粘贴截图", self.paste),
                button("预览 / 放大", self.preview),
                button("删除图片", self.remove_image),
            )
        )
        panel.addWidget(self.images)
        self.images.doubleClicked.connect(lambda _: self.preview())
        QShortcut(QKeySequence.StandardKey.Paste, panel.parentWidget(), activated=self.paste)
        panel = self.tab("扩展字段和标签")
        self.values = Grid(("定义编号", "类别", "名称", "内容", "检定结果"))
        panel.addLayout(
            ribbon(button("添加 / 编辑扩展字段或标签", self.assign), button("解除关联", self.detach))
        )
        panel.addWidget(self.values)
        self.refresh()

    def tab(self, title):
        page = QWidget()
        self.tabs.addTab(page, title)
        return QVBoxLayout(page)

    def refresh(self):
        self.record, self.legs = self.store.details(self.key)
        value = json.loads(self.record["result"])
        unknown_times = any(known_legacy_ms(leg["timestamp"]) is None for leg in self.legs)
        discrepancy = ""
        if not unknown_times:
            _, postings = post_executions(self.legs, self.record["direction"], self.record["factor"])
            closing = [
                event for leg, event in zip(self.legs, postings, strict=True) if leg["side"] == "close"
            ]
            differences = [
                event.platform_difference for event in closing if event.platform_difference is not None
            ]
            if any(event.platform_pnl is not None for event in closing):
                discrepancy = (
                    f"    平台差异按币种逐笔核对（{len(differences)}/{len(closing)} 笔）"
                    if len(differences) != len(closing) or not differences
                    else f"    平台差异 {sum(value != 0 for value in differences)} 笔"
                )
        self.mark_button.setEnabled(
            bool(number(value.get("qty", 0))) and not self.record["deleted"] and not unknown_times
        )
        mark = self.store.mark(self.key)
        valuation = ""
        if self.mark_button.isEnabled():
            mark_us = known_legacy_ms(mark["timestamp"]) if mark else None
            usable = mark_us is not None and mark_us >= utc_ms(self.legs[-1]["timestamp"])
            floating = (
                unrealized(value, mark["price"], self.record["direction"], self.record["factor"])
                if usable
                else None
            )
            valuation = (
                f"\n手动标价 {mark['price']}（{mark['timestamp']}）    浮动盈亏 {show(floating)}"
                if usable
                else "\n未设置成交后有效标价"
            )
        if self.legs and any(not (leg["snapshot"] or {}).get("verified") for leg in self.legs):
            valuation += "\n历史成交参数待核实"
        if self.legs and value.get("account_net") is None and self.record.get("finance_terms"):
            valuation += "\n账户币净盈亏不可用，请核对历史汇率"
        if unknown_times:
            valuation += "\n历史成交时区未确认，已有汇总为历史缓存。编辑对应成交可更正时间。"
        self.summary.setText(
            f"持仓 {value.get('qty', '0')}    毛盈亏 {value.get('gross', '0')}    "
            f"净盈亏 {value.get('net', '0')} {self.record['currency']}    "
            f"初始 R {show(value.get('r'))}    最大风险 R {show(value.get('max_r'))}{discrepancy}\n"
            f"初始计划风险 {show(value.get('risk', self.record['initial_risk']))}    "
            f"最大计划风险 {show(value.get('maximum_risk'))}    开仓净值 {show(self.record['opening_equity'])}\n"
            f"计划盈亏比 {show(value.get('planned_ratio'))}{valuation}"
        )
        zone = self.host.zone()
        self.executions.fill(
            [
                (
                    leg["id"],
                    in_zone(leg["timestamp"], zone).isoformat()
                    if known_legacy_ms(leg["timestamp"]) is not None
                    else f"{leg['timestamp']}（时区未确认）",
                    leg["execution_type"],
                    *[leg[k] for k in ("qty", "price", "fee", "spread")],
                    execution_slippage(leg, self.record["direction"], self.record["factor"]),
                    *[
                        leg[k]
                        for k in (
                            "stop",
                            "target",
                            "platform_pnl",
                        )
                    ],
                )
                for leg in self.legs
            ],
            sort=False,
        )
        fields = self.store.reviews(self.key)
        for stage, names in STAGES.items():
            getattr(self, f"stage{stage}").fill(
                [(k, fields.get(stage, {}).get(k)) for k in names], sort=False
            )
        self.images.fill([(r["id"], r["stage"], r["filename"]) for r in self.ext.images(self.key)])
        definitions = {item["id"]: item for item in self.store.list("definitions")}
        data = []
        for definition, value in self.ext.values(self.key).items():
            item = definitions[definition]
            outcome = (
                self.ext.rule_result(self.record, self.legs, value) if item["kind"] == "数值检定" else None
            )
            data.append(
                (
                    definition,
                    item["kind"],
                    item["name"],
                    value,
                    f"{outcome[1]} · 实际 {show(outcome[0])}" if outcome else "",
                )
            )
        self.values.fill(data)

    def execution(self, key):
        leg = next((row for row in self.legs if row["id"] == key), {})
        zone = self.host.zone()
        asset = next(
            row for row in self.store.list("instruments") if row["id"] == self.record["instrument_id"]
        )
        specs = json.loads(asset["specs"])
        recorded = (leg.get("snapshot") or {}).get("contract")
        campaign = json.loads(self.record["finance_terms"]) if self.record["finance_terms"] else {}
        session = campaign.get("session", specs)
        exchange = ZoneInfo(session["zone"]) if session.get("zone") else zone
        old_stamp = leg.get("timestamp")
        unconfirmed = old_stamp is not None and known_legacy_ms(old_stamp) is None
        source_time = self.host.clock_source.utcnow() if unconfirmed or not old_stamp else as_utc(old_stamp)
        if key is None and self.entry_day:
            source_time = (
                as_utc(self.legs[-1]["timestamp"]) + timedelta(minutes=1)
                if self.legs and known_legacy_ms(self.legs[-1]["timestamp"]) is not None
                else datetime.combine(self.entry_day, time(9, 30), tzinfo=zone)
            )
        local = source_time.astimezone(zone)
        venue = source_time.astimezone(exchange)
        side = leg.get("side") or ("close" if self.legs else "open")
        names = (
            ("qty", "数量", "1"),
            ("price", "成交价", ""),
            ("fee", "手续费（留空采用默认规则）", ""),
            ("commission", "佣金（正数扣款）", ""),
            ("tax", "税费（正数扣款）", ""),
            ("rebate", "返佣收入", "0"),
            ("spread", "点差成本", "0"),
            ("slippage", "滑点成本", "0"),
            ("swap", "隔夜利息", "0"),
            ("adjustment", "成交调整", "0"),
            ("stop", "实际止损价", ""),
            ("target", "实际止盈价", ""),
            ("reference", "目标执行价（自动算滑点）", ""),
            ("platform_pnl", "平台原始盈亏", ""),
        )
        fields = [
            (
                "timestamp",
                f"账户本地成交时间（原文 {old_stamp}，需填 UTC 偏移）" if unconfirmed else "账户本地成交时间",
                "" if unconfirmed else local.isoformat(),
                None,
                utc if unconfirmed else lambda value: aware_local(value, zone),
            ),
            (
                "venue_time",
                f"交易所成交时间 · {exchange.key}",
                "" if unconfirmed else venue.isoformat(),
                None,
                lambda value: aware_local(value, exchange) if value or not unconfirmed else None,
            ),
            (
                "side",
                "开平",
                side,
                [("开仓 / 加仓", "open"), ("减仓 / 平仓", "close")]
                + (
                    [("反向成交（超出余额并新建主单）", "reverse")]
                    if key is None and self.legs and not self.record["closed"]
                    else []
                ),
            ),
            ("execution_type", "类型", (leg.get("execution_type") or "").split("|")[0]),
        ]
        tick = (recorded or campaign.get("contract") or specs).get("tick")
        try:
            tick = number(tick) if tick else None
        except ValueError:
            tick = None
        for key_name, label, default in names:
            if key_name in {"price", "stop", "target", "reference"}:
                spec = REQUIRED_POSITIVE if key_name == "price" else POSITIVE
                kind = PriceField(tick, spec) if tick is not None and tick > 0 else spec
            elif key_name == "qty":
                kind = REQUIRED_POSITIVE
            else:
                kind = NONNEGATIVE if key_name == "spread" else MONEY
            fields.append((key_name, label, leg.get(key_name, default), kind))
        units = [
            ("货币金额", "money"),
            ("价格差", "difference"),
            ("Points（报价点）", "points"),
            ("Tick 数", "ticks"),
        ]
        fields += [
            ("spread_unit", "点差单位", "money", units),
            ("slippage_unit", "手动滑点单位", "money", units),
            (
                "platform_currency",
                "平台盈亏币种（三字母）",
                (leg.get("snapshot") or {}).get("platform_currency") or "",
            ),
            ("manual_slippage", "手动覆盖滑点", leg.get("manual_slippage", False), "bool"),
            ("notes", "备注", leg.get("notes", ""), "long"),
        ]
        dialog = Form(self, "编辑成交" if key else "新增成交", fields)
        account_clock, venue_clock = dialog.fields["timestamp"], dialog.fields["venue_time"]

        def convert(source, source_zone, target, target_zone):
            try:
                target.setText(
                    as_utc(
                        utc(source.text().strip())
                        if unconfirmed
                        else aware_local(source.text().strip(), source_zone)
                    )
                    .astimezone(target_zone)
                    .isoformat()
                )
            except (ValueError, KeyError):
                return

        account_clock.textEdited.connect(lambda _: convert(account_clock, zone, venue_clock, exchange))
        venue_clock.textEdited.connect(lambda _: convert(venue_clock, exchange, account_clock, zone))

        def save(data):
            data["timestamp"] = (
                utc(data["timestamp"]) if unconfirmed else aware_local(data["timestamp"], zone)
            )
            if data["side"] == "reverse":
                self.store.reverse(self.key, {**leg, **data})
            else:
                self.store.execution(self.key, {**leg, **data}, key)

        dialog.action = save
        if dialog.exec():
            self.refresh()

    def move_stop(self):
        if form(
            self,
            "记录移动止损",
            [
                ("timestamp", "变更时间（含 UTC 偏移）", self.store.timestamp(), None, utc),
                ("price", "新止损价（留空撤销）", "", POSITIVE),
            ],
            lambda d: self.store.record_stop(self.key, d["timestamp"], d["price"] or None),
        ):
            self.refresh()

    def correct_finance(self):
        fields = [
            ("reason", "修正理由", ""),
            ("provenance", "合约凭证来源（修正规格时必填）", ""),
            ("multiplier", "历史合约乘数", "", POSITIVE),
            ("size", "历史每成交单位数量", "", POSITIVE),
            ("tick", "历史 Tick", "", POSITIVE),
            ("point", "历史 Point", "", POSITIVE),
            ("initial_risk", "历史 Initial 1R（账户币）", "", POSITIVE),
            ("opening_equity", "历史开仓净值（账户币）", "", MONEY),
            ("fx_execution", "待修正的成交编号（见子成交表）", "", POSITIVE),
            ("rate", "该笔历史汇率", "", POSITIVE),
            ("day", "汇率日期（YYYY-MM-DD）", ""),
            ("fx_source", "汇率凭证来源", ""),
            ("authorized", "授权重算选中主单并保留审计记录", False, "bool"),
        ]

        def save(data):
            terms = {name: data[name] for name in ("multiplier", "size", "tick", "point") if data[name]}
            basis = {name: data[name] for name in ("initial_risk", "opening_equity") if data[name]}
            fx = {}
            if any(data[name] for name in ("fx_execution", "rate", "day", "fx_source")):
                if not all(data[name] for name in ("fx_execution", "rate", "day", "fx_source")):
                    raise ValueError("请填写成交编号、汇率、日期和凭证来源")
                identity = number(data["fx_execution"])
                if identity != int(identity):
                    raise ValueError("成交编号必须为整数")
                fx[int(identity)] = {
                    "rate": data["rate"],
                    "day": data["day"],
                    "provenance": data["fx_source"],
                }
            self.store.correct_financial_parameters(
                self.key,
                authorized=data["authorized"],
                reason=data["reason"],
                terms=terms or None,
                basis=basis or None,
                fx=fx or None,
                provenance=data["provenance"],
            )

        if form(self, "修正历史金融参数（可只填需要修正的字段）", fields, save):
            self.refresh()

    def remove(self):
        key = self.executions.current()
        if key and confirm(self, "删除成交", "删除此成交并重新计算其余成交？"):
            guarded(self, lambda: self.store.remove_execution(self.key, key))
            self.refresh()

    def mark(self):
        last = self.store.mark(self.key)
        timestamp = self.host.clock_source.utcnow().astimezone(self.host.zone()).isoformat()
        fields = [
            ("price", "标记价格", last.get("price"), REQUIRED_POSITIVE),
            (
                "timestamp",
                "标价时间（含 UTC 偏移）",
                timestamp,
                None,
                lambda value: aware_local(value, self.host.zone()),
            ),
        ]
        if form(
            self,
            "手动估值",
            fields,
            lambda d: self.store.mark(self.key, d["price"], aware_local(d["timestamp"], self.host.zone())),
        ):
            self.refresh()

    def risk(self):
        if form(
            self,
            "计划风险",
            [
                ("risk", "初始计划风险", self.record["initial_risk"], RISK),
                ("added", "追加风险", self.record["added_risk"], RISK),
            ],
            lambda d: self.store.set_risk(self.key, d["risk"], d["added"]),
        ):
            self.refresh()

    def review(self, stage):
        existing = self.store.reviews(self.key).get(stage, {})
        options = {
            "事前评级": ("", *tuple("ABCDEFG")),
            "事后评级": ("", *tuple("ABCDEFG")),
            "执行评分": SCORE,
            "目标开仓价格": POSITIVE,
            "预设止损": POSITIVE,
            "预设止盈": POSITIVE,
            "计划仓位": POSITIVE,
            "计划盈亏比": POSITIVE,
            "MAE": DecimalField(),
            "MFE": DecimalField(),
        }
        for kind, field in (("策略", "策略名称"), ("Checklist", "Checklist")):
            values = [
                row["name"] for row in self.store.list("definitions") if row["kind"] == kind and row["active"]
            ]
            if values:
                options[field] = tuple(dict.fromkeys(("", *values, existing.get(field, ""))))
        if form(
            self,
            "编辑复盘",
            [(name, name, existing.get(name, ""), options.get(name, "long")) for name in STAGES[stage]],
            lambda d: self.store.review(self.key, stage, d),
        ):
            self.refresh()

    def assign(self):
        definitions = [
            row
            for row in self.store.list("definitions")
            if row["active"] and row["kind"] in {"字段", "正确标签", "错误标签", "数值检定"}
        ]
        if not definitions:
            message(self, "扩展字段", "请先在系统设置中创建字段或标签定义。")
            return
        selector = TagPicker(self, definitions, self.ext.values(self.key))
        if not selector.exec():
            return
        definition_id = selector.selected_id
        row = next(d for d in definitions if d["id"] == definition_id)
        config = json.loads(row["config"])
        value = self.ext.values(self.key).get(definition_id, config.get("default"))
        if row["kind"] == "数值检定":
            value = value or {}
            rule = value.get("rule", config)
            actual, outcome = self.ext.rule_result(self.record, self.legs, {**value, "rule": rule})
            fields = [
                (
                    "target",
                    f"目标（实际 {show(actual)}，{outcome}）",
                    value.get("target", config.get("target")),
                    DecimalField(),
                ),
                ("applicable", "适用", value.get("applicable", True), "bool"),
                (
                    "notes",
                    f"{config.get('operator', '接近')} · 容差 {config.get('tolerance', 0)} · 说明",
                    value.get("notes", ""),
                    "long",
                ),
            ]
            fields.append(("tolerance", "检定容差", rule.get("tolerance", "0"), NONNEGATIVE))
            if config.get("field", "first_entry") in {"first_entry", "entry"}:
                fields.append(
                    (
                        "field",
                        "参考开仓价",
                        rule.get("field", "first_entry"),
                        [("首笔开仓价", "first_entry"), ("加权开仓均价", "entry")],
                    )
                )
            form(self, row["name"], fields, lambda d: self.ext.assign(self.key, definition_id, d))
        elif row["kind"] in {"正确标签", "错误标签"}:
            guarded(self, lambda: self.ext.assign(self.key, definition_id, True))
        else:
            kind = config["type"]
            typed_json = kind in {"多选", "图片关联"}
            initial = json.dumps(value, ensure_ascii=False) if typed_json and value is not None else value
            choices = {
                "单选": tuple(config.get("options", [])),
                "布尔": "bool",
                "评级": tuple("ABCDEFG"),
                "长文本": "long",
                "数值": DecimalField(),
                "百分比": DecimalField(),
            }
            form(
                self,
                row["name"],
                [("value", f"值（{kind}）", initial, choices.get(kind))],
                lambda d: self.ext.assign(
                    self.key, definition_id, json.loads(d["value"]) if typed_json else d["value"]
                ),
            )
        self.refresh()

    def detach(self):
        definition = self.values.current()
        if definition and confirm(self, "解除关联", "移除此交易的扩展字段值或标签？"):
            self.ext.assign(self.key, definition, None)
            self.refresh()

    def add_image(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "选择一张或多张截图", "", "图片 (*.png *.jpg *.jpeg *.webp *.bmp)"
        )
        if not paths:
            return
        stage = self.stage.currentData()

        def work(task):
            for index, path in enumerate(paths):
                task.report(index, len(paths), "正在导入截图")
                self.ext.add_image(self.key, stage, path)

        self.host.background(
            "导入截图", work, lambda _: self.refresh(), modal=True, with_task=True, on_error=self.refresh
        )

    def paste(self):
        image = QApplication.clipboard().image()
        if image.isNull():
            return
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        image.save(buffer, "PNG")
        guarded(
            self,
            lambda: self.ext.add_image(self.key, self.stage.currentData(), BytesIO(bytes(buffer.data()))),
        )
        self.refresh()

    def preview(self):
        key = self.images.current()
        row = next((item for item in self.ext.images(self.key) if item["id"] == key), None)
        if row:
            preview_image(self, self.ext.screenshot_dir() / row["filename"])

    def remove_image(self):
        key = self.images.current()
        if key and confirm(self, "删除截图", "永久删除所选截图？"):
            guarded(self, lambda: self.ext.remove_image(self.key, key))
            self.refresh()
