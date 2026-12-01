"""Editors for account identity, instrument terms and reusable definitions."""

import json

from ..instrument_terms import price_values
from ..numeric import (
    MONEY,
    NONNEGATIVE,
    POSITIVE,
    REQUIRED_NONNEGATIVE,
    REQUIRED_POSITIVE,
    RISK,
    FieldError,
)
from ..presets import (
    ACCOUNT_PRESETS,
    BROKERS,
    CURRENCIES,
    EXCHANGES,
    INSTRUMENT_PRESETS,
    MARKETS,
    PLATFORMS,
    Choice,
    find_instrument_preset,
)
from .common import Form, button
from .controls import DictionaryField


BASE_KEYS = ("code", "name", "market", "currency", "multiplier")
INSTRUMENT_SPECS = (
    "exchange",
    "quote",
    "quantity_unit",
    "size",
    "tick",
    "price_point",
    "min_qty",
    "step",
    "zone",
    "calendar",
    "night_start",
    "night_end",
    "fee_per_execution",
    "commission_per_unit",
    "tax_on_close",
    "close_today_fee",
    "close_prior_fee",
    "fee",
    "commission",
    "stamp",
    "spread",
    "slippage",
)


def dictionary(options, prior=""):
    if prior and not any(entry.value == prior for entry in options):
        options = (Choice(prior, prior), *options)
    return DictionaryField(options, allow_custom=True)


def previous_option(options, current):
    return (*options, current) if current and current not in options else options


def account_form(parent, row, profile):
    values = {**profile, **row}
    values["template"] = profile.get("template", "custom")
    fields = [
        ("template", "账户模板", "custom", tuple((item.label, key) for key, item in ACCOUNT_PRESETS.items())),
        ("name", "账户名称 *", ""),
        ("kind", "账户类型 *", "模拟", ("实盘", "模拟", "回测")),
        ("initial", "初始资金 *", "0", REQUIRED_NONNEGATIVE),
        ("currency", "基础结算货币 *", "CNY", dictionary(CURRENCIES, row.get("currency"))),
        ("zone", "统计时区 *", "Asia/Shanghai", "timezone"),
        ("broker", "券商／经纪商", "", dictionary(BROKERS, profile.get("broker"))),
        ("platform", "交易软件平台", "", dictionary(PLATFORMS, row.get("platform"))),
        ("market", "主要市场", "自定义", previous_option(MARKETS, profile.get("market"))),
        ("exchange", "主要交易所", "", dictionary(EXCHANGES, profile.get("exchange"))),
        ("fee", "默认手续费（结算币）", "0", MONEY),
        ("risk", "默认风险金额（结算币）", "0", RISK),
        ("notes", "备注", "", "long"),
    ]
    sections = (
        ("账户信息", ("template", "name", "kind", "initial", "currency", "zone"), True),
        ("经纪商、平台和市场", ("broker", "platform", "market", "exchange"), not bool(row)),
        ("风险及备注", ("fee", "risk", "notes"), False),
    )
    form = Form(
        parent,
        "账户设置" if row else "新建账户向导",
        [(key, label, values.get(key, default), *rest) for key, label, default, *rest in fields],
        sections=sections,
    )
    picker = form.fields["template"]

    def apply_template(index):
        if index < 0:
            return
        template = ACCOUNT_PRESETS[picker.itemData(index)]
        for key in ("currency", "platform", "zone"):
            form.fields[key].set_value(getattr(template, key))
        market = form.fields["market"]
        market.setCurrentIndex(market.findData(template.market))

    if row:
        picker.setEnabled(False)
    else:
        picker.activated.connect(apply_template)
        picker.currentIndexChanged.connect(apply_template)
    return form


def instrument_form(parent, row):
    specs = json.loads(row.get("specs", "{}"))
    values = {**specs, **row}
    entries = tuple(
        Choice(f"{item.code} · {item.name}", item.code, (item.name, *item.aliases))
        for item in INSTRUMENT_PRESETS
    )
    units = tuple(Choice(unit, unit) for unit in ("手", "股", "份", "张", "单位"))
    fields = [
        ("code", "品种代码 *", ""),
        ("name", "品种名称 *", ""),
        ("market", "市场类别 *", "自定义", previous_option(MARKETS, row.get("market"))),
        ("exchange", "交易所", "", dictionary(EXCHANGES, specs.get("exchange"))),
        ("currency", "结算货币 *", "CNY", dictionary(CURRENCIES, row.get("currency"))),
        ("quote", "报价货币", "", dictionary(CURRENCIES, specs.get("quote"))),
        ("quantity_unit", "成交数量单位", "单位", dictionary(units, specs.get("quantity_unit"))),
        ("multiplier", "合约乘数 *", "1", REQUIRED_POSITIVE, None, "每基础单位的线性合约系数"),
        (
            "size",
            "每成交单位含基础数量 *",
            "1",
            REQUIRED_POSITIVE,
            None,
            "按股录入填 1。按手录入时，请按品种规格核对每手基础数量",
        ),
        ("tick", "Tick（最小价格变动）", "", POSITIVE, None, "价格单位，用于价格控件步长"),
        (
            "price_point",
            "每 Point 对应价格差",
            "",
            POSITIVE,
            None,
            "价格单位，独立于 Tick，留空时不能按 Points 折算",
        ),
        ("min_qty", "最小成交数量（成交单位）", "", POSITIVE),
        ("step", "数量步长（成交单位）", "", POSITIVE),
        ("factor_view", "合约系数（计算值）", ""),
        ("tick_view", "每成交单位 Tick 价值", ""),
        ("point_view", "每成交单位 Point 价值", ""),
        ("zone", "交易所 IANA 时区", "", "optional_timezone"),
        ("calendar", "交易日历代码", ""),
        ("night_start", "夜盘开始（HH:MM）", ""),
        ("night_end", "夜盘跨日结束（HH:MM）", ""),
        ("fee_per_execution", "每笔手续费（结算币）", "", MONEY),
        ("commission_per_unit", "每成交单位佣金", "", MONEY),
        ("tax_on_close", "平仓税率（如 0.001）", "", NONNEGATIVE),
        ("close_today_fee", "每成交单位平今手续费", "", MONEY),
        ("close_prior_fee", "每成交单位平昨手续费", "", MONEY),
        ("fee", "旧手续费规则备注", ""),
        ("commission", "旧佣金规则备注", ""),
        ("stamp", "旧印花税规则备注", ""),
        ("spread", "默认点差备注", ""),
        ("slippage", "默认滑点备注", ""),
    ]
    if not row:
        fields[:0] = [
            ("template", "品种模板", "", dictionary(entries)),
        ]
    sections = (
        ("基本信息", ("template", "code", "name", "market", "exchange", "currency", "quote"), True),
        (
            "数量及价格规格",
            (
                "quantity_unit",
                "multiplier",
                "size",
                "tick",
                "price_point",
                "min_qty",
                "step",
                "factor_view",
                "tick_view",
                "point_view",
            ),
            True,
        ),
        ("交易时区和日历", ("zone", "calendar", "night_start", "night_end"), False),
        (
            "费用及旧版备注",
            (
                "fee_per_execution",
                "commission_per_unit",
                "tax_on_close",
                "close_today_fee",
                "close_prior_fee",
                "fee",
                "commission",
                "stamp",
                "spread",
                "slippage",
            ),
            False,
        ),
    )
    normalized = []
    for key, label, default, *options in fields:
        current = values.get(key, default)
        if key == "size" and current in (None, ""):
            current = "1"
        if key in {"tick", "price_point", "min_qty", "step", "tax_on_close"} and current not in (None, ""):
            spec = options[0]
            try:
                spec.parse(current)
            except ValueError:

                def validate(text, prior=current, parser=spec):
                    if text != prior:
                        parser.parse(text)

                options = [None, validate, "保留旧值。修改时须填写有效数值"]
        normalized.append((key, label, current, *options))

    form = Form(parent, "品种设置", normalized, sections=sections)
    for key in ("factor_view", "tick_view", "point_view"):
        form.fields[key].setReadOnly(True)

    def update_values():
        currency = form.fields["quote"].value() or form.fields["currency"].value()
        try:
            computed = price_values(
                *(form.fields[name].text() for name in ("multiplier", "size", "tick", "price_point"))
            )
        except FieldError:
            computed = (None, None, None)
        for key, value in zip(("factor_view", "tick_view", "point_view"), computed, strict=True):
            suffix = f" {currency}" if key != "factor_view" and currency else ""
            form.fields[key].setText(format(value, ",f") + suffix if value is not None else "—")

    def apply_template(query=None):
        picker = form.fields["template"]
        template = find_instrument_preset(picker.value() if query is None else query)
        if not template:
            form.flag("template", "请选择预设，或输入完整品种代码或别名")
            return
        picker.set_value(template.code)
        for key, value in template.defaults().items():
            field = form.fields[key]
            if hasattr(field, "set_value"):
                field.set_value(value)
            elif key == "market":
                field.setCurrentIndex(field.findData(value))
            else:
                field.setText(value)
        update_values()

    for key in ("multiplier", "size", "tick", "price_point"):
        form.fields[key].textChanged.connect(update_values)
    for key in ("quote", "currency"):
        form.fields[key].currentTextChanged.connect(update_values)
    if not row:
        picker = form.fields["template"]
        picker.activated.connect(lambda _: apply_template())
        picker.completer().activated[str].connect(lambda label: apply_template(label.split(" · ", 1)[0]))
        action = button("应用品种模板", lambda: apply_template())
        action.setAutoDefault(False)
        form.layout().insertWidget(0, action)
    update_values()
    form.baseline = form.data(validate=False)
    return form
