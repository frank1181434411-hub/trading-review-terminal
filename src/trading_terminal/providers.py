import csv
from datetime import timezone
from pathlib import Path
from typing import Protocol

from openpyxl import load_workbook

from .timebase import utc_ms
from .tasks import Task

REQUIRED = ("external_id", "execution_id", "code", "direction", "timestamp", "side", "qty", "price")


class DataProvider(Protocol):
    def orders(self, start, end): ...
    def deals(self, start, end): ...
    def ticks(self, symbol, start, end): ...
    def bars(self, symbol, start, end): ...
    def cash(self, start, end): ...


class MetaTrader:
    def __init__(self, path=None):
        import MetaTrader5

        self.api = MetaTrader5
        self.path = path

    def __enter__(self):
        options = {"timeout": 5000}
        args = (self.path,) if self.path else ()
        if not self.api.initialize(*args, **options):
            raise ConnectionError(f"MT5 初始化失败 {self.api.last_error()[0]}")
        if self.api.account_info() is None:
            self.api.shutdown()
            raise ConnectionError("MT5 未识别已登录账户")
        return self

    def __exit__(self, *error):
        self.api.shutdown()

    def request(self, name, *args):
        value = getattr(self.api, name)(*args)
        if value is None:
            raise ConnectionError(f"{name} 失败 {self.api.last_error()[0]}")
        return value

    def interval(self, start, end):
        if not start.utcoffset() == timezone.utc.utcoffset(start) or not (
            end.utcoffset() == timezone.utc.utcoffset(end) and end > start
        ):
            raise ValueError("请指定正向 UTC 时间区间")
        return start, end

    def orders(self, start, end):
        return self.request("history_orders_get", *self.interval(start, end))

    def deals(self, start, end):
        return self.request("history_deals_get", *self.interval(start, end))

    def ticks(self, symbol, start, end):
        return self.request("copy_ticks_range", symbol, *self.interval(start, end), self.api.COPY_TICKS_ALL)

    def bars(self, symbol, start, end):
        return self.request("copy_rates_range", symbol, self.api.TIMEFRAME_M1, *self.interval(start, end))

    def cash(self, start, end):
        return [
            deal
            for deal in self.deals(start, end)
            if deal.type not in {self.api.DEAL_TYPE_BUY, self.api.DEAL_TYPE_SELL}
        ]


def read_file(path, mapping=None, zone=None):
    path = Path(path)
    mapping = mapping or {}
    if not isinstance(mapping, dict):
        raise ValueError("字段映射必须是 JSON 对象")
    if path.suffix.lower() in {".html", ".htm"}:
        from .reports_import import parse_mapped_report, parse_mt4_report

        if not mapping:
            try:
                headers, data = parse_mapped_report(path, mapping, REQUIRED)
            except ValueError:
                if not zone:
                    raise ValueError(
                        "MT4 报告需要经纪商时间的 IANA 时区，其他 HTML 格式需要表头映射"
                    ) from None
                return parse_mt4_report(path, zone)
        else:
            headers, data = parse_mapped_report(path, mapping, REQUIRED)
    elif path.suffix.lower() == ".xlsx":
        book = load_workbook(path, read_only=True, data_only=True)
        try:
            cells = book.active.values
            headers = next(cells)
            data = [dict(zip(headers, row)) for row in cells if any(value is not None for value in row)]
        finally:
            book.close()
    elif path.suffix.lower() == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as source:
            reader = csv.DictReader(source)
            headers = reader.fieldnames or ()
            data = list(reader)
    else:
        raise ValueError("请选择 HTML、CSV 或 XLSX")
    columns = [mapping.get(k, k) for k in headers if k not in ("", None)]
    if len(set(columns)) != len(columns):
        raise ValueError("字段映射后存在重复的表头")
    remapped = [{mapping.get(k, k): v for k, v in row.items() if k not in ("", None)} for row in data]
    missing = set(REQUIRED) - set(columns)
    if missing:
        raise ValueError("缺少必要字段 " + "、".join(sorted(missing)))
    if zone:
        from .reports_import import aware_local

        for index, row in enumerate(remapped, 2):
            try:
                row["timestamp"] = aware_local(str(row["timestamp"]), zone)
            except (ValueError, KeyError) as exc:
                raise ValueError(f"第 {index} 行的时间格式无效 {exc}") from exc
    return remapped


def import_executions(store, account, path, source, data, *, task=None):
    task = task or Task()
    source = source.strip()
    if not source or source == "manual":
        raise ValueError("请输入独立的数据来源名称")
    instruments = {row["code"]: row["id"] for row in store.list("instruments")}
    order = []
    for index, item in enumerate(data, 2):
        task.check()
        try:
            timestamp = utc_ms(item["timestamp"])
        except ValueError as exc:
            raise ValueError(f"第 {index} 行的时间无效，需包含 UTC 偏移") from exc
        order.append((timestamp, index, item))
    order.sort(key=lambda item: (item[0], item[1]))

    def insert(conn):
        count = 0
        valuation_changes = {}
        for visited, (_, index, data) in enumerate(order):
            if visited % 100 == 0:
                task.report(visited, len(order), "正在原子导入成交")
            else:
                task.check()
            try:
                ext = str(data["external_id"] or "").strip()
                if not ext:
                    raise ValueError("主交易外部编号为空")
                ref = str(data.get("execution_id") or "").strip()
                if not ref:
                    raise ValueError("成交外部编号为空")
                instrument = instruments[str(data["code"]).strip().upper()]
                raw_direction = str(data["direction"]).strip().casefold()
                direction_aliases = {"buy": 1, "sell": -1, "买": 1, "卖": -1, "多": 1, "空": -1}
                direction = (
                    direction_aliases[raw_direction]
                    if raw_direction in direction_aliases
                    else int(raw_direction)
                )
                raw_side = str(data["side"]).strip().casefold()
                side_aliases = {
                    "开仓": "open",
                    "加仓": "open",
                    "平仓": "close",
                    "平今": "close",
                    "平昨": "close",
                }
                data = {**data, "side": side_aliases.get(raw_side, raw_side)}
                row = conn.execute(
                    """SELECT id,instrument_id,direction FROM trades WHERE account_id=?
                                    AND source=? AND external_id=?""",
                    (account, source, ext),
                ).fetchone()
                if row is None:
                    trade = store.trade(
                        account, instrument, direction, source=source, external=ext, conn=conn
                    )
                else:
                    trade, asset, side = row
                    if (asset, side) != (instrument, direction):
                        raise ValueError("外部主交易编号已关联其他方向或品种")
                if conn.execute(
                    "SELECT 1 FROM executions WHERE trade_id=? AND source=? AND external_id=?",
                    (trade, source, ref),
                ).fetchone():
                    continue
                store.execution(
                    trade,
                    {**data, "source": source, "external_id": ref},
                    conn=conn,
                    valuation_changes=valuation_changes,
                )
                count += 1
            except Exception as exc:
                raise ValueError(f"第 {index} 行 {exc}") from exc
        for key, day in valuation_changes.items():
            task.check()
            store.refresh_valuations(conn, key, day)
        task.commit_boundary()
        imported = store.timestamp()
        conn.execute(
            """INSERT INTO imports(account_id,source,filename,imported,count,imported_utc_ms)
                       VALUES(?,?,?,?,?,?)""",
            (account, source, Path(path).name, imported, count, utc_ms(imported)),
        )
        return count

    count = store.db.transaction(insert)
    store.emit("data_imported", account=account, count=count)
    return count


def probe():
    try:
        with MetaTrader() as mt:
            print("MT5 terminal version", mt.api.version())
            print("MT5 connected. Market coverage requires an explicit symbol and time range.")
    except (ImportError, ConnectionError) as exc:
        print(exc)


if __name__ == "__main__":
    probe()
