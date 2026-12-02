from .finance import execution_slippage

STAGES = {
    1: ("交易时段", "下单类型", "交易所时间", "本地时间", "大周期市场结构", "市场环境", "客观事实"),
    2: (
        "策略名称",
        "多周期框架",
        "入场逻辑",
        "趋势判断",
        "预期走势",
        "Checklist",
        "目标开仓价格",
        "预设止损",
        "预设止盈",
        "失效条件",
        "计划仓位",
        "计划盈亏比",
        "事前评级",
        "事前分析",
    ),
    3: ("止盈止损调整", "盘面变化", "执行纪律", "临时决策", "情绪心理"),
    4: ("MAE", "MFE", "执行偏差", "原因分析", "具体失误", "改进措施", "执行评分", "事后评级", "事后总结"),
}


def checklist_items(info):
    items = info.get("items", [])
    if (
        not isinstance(items, list)
        or not items
        or not all(isinstance(item, str) and item.strip() for item in items)
        or len({item.strip() for item in items}) != len(items)
    ):
        raise ValueError("Checklist 的 items 须为不重复的非空文本列表")
    return [item.strip() for item in items]


def rating_criteria(info):
    normalized = {}
    for key, allowed in (("grades", set("ABCDEFG")), ("scores", {str(n) for n in range(1, 11)})):
        value = info.get(key, {})
        if (
            not isinstance(value, dict)
            or not set(value) <= allowed
            or not all(isinstance(text, str) and text.strip() for text in value.values())
        ):
            raise ValueError("评分标准使用 grades（A–G）和 scores（1–10）中的文字说明")
        normalized[key] = {code: desc.strip() for code, desc in value.items()}
    if not any(normalized.values()):
        raise ValueError("评分标准至少填写一条评级或评分说明")
    return normalized


def entry_deviation(plan, result, direction):
    target, price = plan.get("目标开仓价格"), result.get("first_entry")
    if direction not in (-1, 1) or target in (None, "") or price in (None, ""):
        return None
    return execution_slippage({"side": "open", "price": price, "reference": target, "qty": 1}, direction, 1)
