import csv
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import duckdb
from openpyxl import load_workbook

from .finance import number
from .store import get, packed, rows, utc
from .tasks import Task
from .timebase import utc_ms

COLUMNS = ("timestamp", "open", "high", "low", "close")
VIEW_LIMIT = 5000
RESOLUTION = {"30s": 30, "1m": 60, "1D": 86400}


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


def cache_bars(store, path, symbol, source, resolution, *, price_basis="raw", task=None):
    if resolution not in {"1m", "1D"}:
        raise ValueError("本地 K 线文件只接受真实 1 分钟或日线。30 秒须由真实 Tick 聚合。")
    return cache_rows(store, input_rows(Path(path)), symbol, source, resolution, price_basis, task)


def cache_rows(
    store,
    source_rows,
    symbol,
    source,
    resolution,
    price_basis="raw",
    task=None,
    *,
    verified=False,
    source_specs=None,
):
    task = task or Task()
    if not symbol.strip() or not source.strip() or resolution not in RESOLUTION:
        raise ValueError("请填写品种、真实数据来源及 K 线周期")
    if price_basis not in {"raw", "qfq"} or price_basis == "qfq" and resolution != "1D":
        raise ValueError("前复权仅用于日线分析")
    interval = timedelta(seconds=RESOLUTION[resolution])
    count = gaps = 0
    previous = first = None
    root = store.directory("market_data", create=True)
    folder = root / f"bars-{uuid4().hex}"
    folder.mkdir()
    shards = []
    with TemporaryDirectory(prefix="parquet-", dir=root) as scratch:
        temp = Path(scratch) / "data.csv"
        batch = []

        def flush(conn):
            with temp.open("w", encoding="utf-8", newline="") as file:
                csv.writer(file).writerows(batch)
            path = folder / f"{len(shards):07d}.parquet"
            conn.read_csv(
                str(temp), header=False, columns={column: "VARCHAR" for column in COLUMNS}
            ).write_parquet(str(path))
            shards.append((batch[0][0], batch[-1][0], str(path), len(batch)))
            batch.clear()

        try:
            with duckdb.connect(config={"threads": 2}) as conn:
                for index, row in enumerate(source_rows, 2):
                    task.check()
                    try:
                        stamp = utc(row["timestamp"])
                        moment = datetime.fromisoformat(stamp)
                        open_, high, low, close = (number(row[key]) for key in COLUMNS[1:])
                        if not (low <= min(open_, close) <= max(open_, close) <= high):
                            raise ValueError("OHLC 上下界无效")
                        if previous is not None and moment <= previous:
                            raise ValueError("时间必须严格递增且无重复")
                        if resolution != "1D" and (
                            moment.second % RESOLUTION[resolution] or moment.microsecond
                        ):
                            raise ValueError("K 线时间未对齐到周期边界")
                    except (KeyError, ValueError) as exc:
                        raise ValueError(f"行情第 {index} 行 {exc}") from exc
                    if previous is not None and moment - previous > interval:
                        gaps += 1
                    first = first or stamp
                    previous = moment
                    batch.append((stamp, open_, high, low, close))
                    count += 1
                    if len(batch) == VIEW_LIMIT:
                        flush(conn)
                        task.report(count, 0, f"已写入 {count:,} 根 K 线")
                if batch:
                    flush(conn)
            if not count or (verified and count < 2):
                raise ValueError("行情为空或真实历史行情少于两根 K 线")
            task.commit_boundary()
            with store.db.write() as conn:
                key = conn.execute(
                    """INSERT INTO market_index(source,symbol,resolution,first,last,path,price_basis,feed_verified,source_specs,first_utc_ms,last_utc_ms)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        source,
                        symbol.upper(),
                        resolution,
                        first,
                        utc(previous),
                        str(folder),
                        price_basis,
                        int(verified),
                        packed(source_specs or {}),
                        utc_ms(first),
                        utc_ms(previous),
                    ),
                ).lastrowid
                conn.executemany(
                    """INSERT INTO market_shards(market_id,first,last,path,bar_count,first_utc_ms,last_utc_ms)
                        VALUES(?,?,?,?,?,?,?)""",
                    [(key, *shard, utc_ms(shard[0]), utc_ms(shard[1])) for shard in shards],
                )
        except BaseException:
            for path in folder.glob("*.parquet"):
                path.unlink()
            folder.rmdir()
            raise
    return count, gaps


def viewport(store, market_id, end, *, start=None, limit=VIEW_LIMIT, executable=False):
    limit = min(max(1, limit), VIEW_LIMIT)
    end = utc(end)
    start = utc(start) if start else ""
    with store.db.read() as conn:
        dataset = get(conn, "SELECT * FROM market_index WHERE id=?", (market_id,))
        if executable and dataset["price_basis"] != "raw":
            raise ValueError("前复权价格仅供图表分析，禁止用于成交撮合")
        eligible = conn.execute(
            """SELECT path,bar_count FROM market_shards WHERE market_id=? AND first_utc_ms<=? AND last_utc_ms>=?
                         ORDER BY first_utc_ms DESC""",
            (market_id, utc_ms(end), utc_ms(start) if start else -(2**63)),
        )
        shards = []
        possible = 0
        for path, count in eligible:
            shards.append(path)
            if len(shards) > 1:
                possible += count
            if possible >= limit:
                break
    if not shards:
        if Path(dataset["path"]).suffix != ".csv":
            return []
        from collections import deque

        data = (row for row in input_rows(Path(dataset["path"])) if start <= row["timestamp"] <= end)
        return list(deque(data, maxlen=limit))
    with duckdb.connect(config={"threads": 2}) as conn:
        data = conn.execute(
            """SELECT * FROM read_parquet(?) WHERE timestamp>=? AND timestamp<=?
                   ORDER BY timestamp DESC LIMIT ?""",
            (shards, start, end, limit),
        ).fetchall()
    return [dict(zip(COLUMNS, row)) for row in reversed(data)]


def chronological(store, market_id, start, end, *, executable=False, task=None):
    task = task or Task()
    start, end = utc(start), utc(end)
    with store.db.read() as conn:
        dataset = get(conn, "SELECT * FROM market_index WHERE id=?", (market_id,))
        if executable and (not dataset["feed_verified"] or dataset["price_basis"] != "raw"):
            raise ValueError("回放或撮合需要经验证的真实原始行情")
        shards = conn.execute(
            """SELECT path FROM market_shards WHERE market_id=? AND first_utc_ms<=? AND last_utc_ms>=?
                              ORDER BY first_utc_ms""",
            (market_id, utc_ms(end), utc_ms(start)),
        ).fetchall()
    with duckdb.connect(config={"threads": 2}) as conn:
        for (path,) in shards:
            task.check()
            batch = conn.execute(
                """SELECT * FROM read_parquet(?) WHERE timestamp>=? AND timestamp<=?
                                   ORDER BY timestamp""",
                (path, start, end),
            ).fetchall()
            for row in batch:
                task.check()
                yield dict(zip(COLUMNS, row))


def indexed(store):
    with store.db.read() as conn:
        return rows(conn.execute("SELECT * FROM market_index ORDER BY id DESC"))
