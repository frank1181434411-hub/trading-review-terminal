from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from zoneinfo import ZoneInfo

from .finance import number
from .store import utc


def aware_local(text, zone):
    value = datetime.fromisoformat(text.replace(".", "-", 2) if len(text) > 9 and text[4] == "." else text)
    if value.tzinfo is not None:
        return utc(value)
    zone = ZoneInfo(zone) if isinstance(zone, str) else zone
    choices = {
        local.astimezone(timezone.utc)
        for fold in (0, 1)
        if (local := value.replace(tzinfo=zone, fold=fold))
        .astimezone(timezone.utc)
        .astimezone(zone)
        .replace(tzinfo=None)
        == value
    }
    if len(choices) != 1:
        raise ValueError("时间位于夏令时重复或跳过区间，请在报告中提供 UTC 偏移")
    return utc(choices.pop())


class Tables(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows, self.row, self.cell = [], None, None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.row = []
        elif tag in {"td", "th"} and self.row is not None:
            self.cell = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in {"td", "th"} and self.cell is not None and self.row is not None:
            self.row.append(" ".join("".join(self.cell).split()))
            self.cell = None
        elif tag == "tr" and self.row is not None:
            self.rows.append(self.row)
            self.row = self.cell = None


def tables_from(path):
    payload = Path(path).read_bytes()
    for encoding in ("utf-8-sig", "utf-16", "gb18030", "cp1252"):
        try:
            text = payload.decode(encoding)
            break
        except UnicodeError:
            continue
    else:
        raise ValueError("无法识别 HTML 报告编码")
    table = Tables()
    table.feed(text)
    return table.rows


def parse_mapped_report(path, mapping, required):
    table = tables_from(path)
    for index, header in enumerate(table):
        mapped = [mapping.get(field, field) for field in header]
        if set(required).issubset(mapped):
            columns = [name for name in mapped if name]
            if len(columns) != len(set(columns)):
                raise ValueError("HTML 报告映射后存在重复列")
            external = mapped.index("execution_id")
            data = [
                dict(zip(header, values))
                for values in table[index + 1 :]
                if len(values) == len(header) and values[external]
            ]
            return header, data
    raise ValueError("HTML 报告没有包含所需字段的表格，请确认表头映射")


def parse_mt4_report(path, zone):
    result, header = [], None
    for row in tables_from(path):
        flat = [field.casefold() for field in row]
        if len(flat) >= 14 and flat[:5] in (
            ["ticket", "open time", "type", "size", "item"],
            ["订单号", "开仓时间", "类型", "手数", "品种"],
        ):
            header = flat
            continue
        if header is None or len(row) < 14 or flat[2] not in {"buy", "sell", "买入", "卖出"}:
            continue
        (
            ticket,
            opened,
            direction,
            qty,
            symbol,
            opened_price,
            _,
            _,
            closed,
            closed_price,
            commission,
            tax,
            swap,
            profit,
        ) = row[:14]
        try:
            start, end = aware_local(opened, zone), aware_local(closed, zone)
            if start > end:
                raise ValueError("平仓时间早于开仓时间")
            data = {
                "external_id": ticket,
                "code": symbol,
                "qty": str(number(qty)),
                "direction": 1 if direction.casefold() in {"buy", "买入"} else -1,
            }
            result.extend(
                (
                    {
                        **data,
                        "execution_id": ticket + "/open",
                        "side": "open",
                        "timestamp": start,
                        "price": str(number(opened_price)),
                    },
                    {
                        **data,
                        "execution_id": ticket + "/close",
                        "side": "close",
                        "timestamp": end,
                        "price": str(number(closed_price)),
                        "commission": str(-number(commission or 0)),
                        "tax": str(-number(tax or 0)),
                        "swap": str(number(swap or 0)),
                        "platform_pnl": str(number(profit)),
                    },
                )
            )
        except ValueError as exc:
            raise ValueError(f"MT4 订单 {ticket} 的金额或时间无法解析 {exc}") from exc
    if not result:
        raise ValueError("未找到受支持的 MT4 已平仓报告；券商或期货报告可先导出 CSV 后映射")
    return result
