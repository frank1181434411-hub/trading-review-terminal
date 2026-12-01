import csv
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

from openpyxl import load_workbook

from .finance import number
from .store import rows, utc

COLUMNS = ("timestamp", "open", "high", "low", "close")


def input_rows(path):
    if path.suffix.lower() == ".xlsx":
        book = load_workbook(path, read_only=True, data_only=True)
        try:
            data = book.active.values
            headers = next(data, ())
            yield from (dict(zip(headers, line)) for line in data if any(v is not None for v in line))
        finally:
            book.close()
    elif path.suffix.lower() == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as source:
            yield from csv.DictReader(source)
    else:
        raise ValueError("行情文件必须为 CSV 或 XLSX")


def cache_bars(store, path, symbol, source, resolution):
    path = Path(path)
    if not symbol.strip() or not source.strip() or resolution not in {"1m", "1D"}:
        raise ValueError("请填写品种、真实数据来源及文件 K 线周期")
    count = gaps = 0
    previous = first = None
    interval = timedelta(minutes=1) if resolution == "1m" else timedelta(days=1)
    folder = Path(store.setting("market_data", str(store.root / "market_data")))
    folder.mkdir(parents=True, exist_ok=True)
    output = folder / f"bars-{uuid4().hex}.csv"
    try:
        with output.open("x", encoding="utf-8", newline="") as cached:
            writer = csv.writer(cached)
            writer.writerow(COLUMNS)
            for index, row in enumerate(input_rows(path), 2):
                try:
                    timestamp = utc(row["timestamp"])
                    moment = datetime.fromisoformat(timestamp)
                    open_, high, low, close = (number(row[key]) for key in COLUMNS[1:])
                    if not (low <= min(open_, close) <= max(open_, close) <= high):
                        raise ValueError("OHLC 上下界无效")
                    if previous is not None and moment <= previous:
                        raise ValueError("时间必须严格递增且无重复")
                    if resolution == "1m" and (moment.second or moment.microsecond):
                        raise ValueError("分钟线时间应对齐到整分钟")
                except (KeyError, ValueError) as exc:
                    raise ValueError(f"行情第 {index} 行 {exc}") from exc
                if previous is not None and moment - previous > interval:
                    gaps += 1
                first = first or timestamp
                previous = moment
                writer.writerow((timestamp, open_, high, low, close))
                count += 1
        if not count:
            raise ValueError("文件没有行情数据")
        with store.db.write() as conn:
            conn.execute(
                "INSERT INTO market_index VALUES(NULL,?,?,?,?,?,?)",
                (source, symbol.upper(), resolution, first, utc(previous), str(output)),
            )
    except BaseException:
        output.unlink(missing_ok=True)
        raise
    return count, gaps


def indexed(store):
    with store.db.read() as conn:
        return rows(conn.execute("SELECT * FROM market_index ORDER BY id DESC"))
