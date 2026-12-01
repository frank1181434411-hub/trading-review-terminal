from datetime import UTC, datetime, timedelta
from itertools import chain
from threading import Lock

from .finance import number
from .market import cache_rows
from .providers import MetaTrader
from .tasks import Task

TERMINAL_LOCK = Lock()


def bucket_ticks(ticks, start, end, price_field):
    current = None
    for tick in ticks:
        millis = int(tick["time_msc"])
        stamp = datetime.fromtimestamp(millis / 1000, UTC)
        if stamp < start or stamp >= end:
            continue
        price = number(tick[price_field])
        if price <= 0:
            continue
        slot = stamp.replace(second=(stamp.second // 30) * 30, microsecond=0)
        if current and current["timestamp"] > slot:
            raise ValueError("MT5 Tick 时间顺序不正确")
        if current and current["timestamp"] != slot:
            yield current
            current = None
        if current is None:
            current = dict(timestamp=slot, open=price, high=price, low=price, close=price)
        else:
            current["high"] = max(current["high"], price)
            current["low"] = min(current["low"], price)
            current["close"] = price
    if current:
        yield current


def slices(start, end, length):
    while start < end:
        right = min(end, start + length)
        yield start, right
        start = right


def fetch_history(provider, symbol, start, end, task, price_field):
    def ticks():
        for left, right in slices(start, end, timedelta(hours=1)):
            task.report(
                int((left - start).total_seconds()), int((end - start).total_seconds()), "正在读取 MT5 Tick"
            )
            yield from bucket_ticks(provider.ticks(symbol, left, right), left, right, price_field)

    def minutes():
        for left, right in slices(start, end, timedelta(days=3)):
            task.report(
                int((left - start).total_seconds()), int((end - start).total_seconds()), "正在读取真实 M1"
            )
            for bar in provider.bars(symbol, left, right):
                moment = datetime.fromtimestamp(int(bar["time"]), UTC)
                if left <= moment and moment + timedelta(minutes=1) <= right:
                    yield {
                        "timestamp": moment,
                        **{key: float(bar[key]) for key in ("open", "high", "low", "close")},
                    }

    stream = iter(ticks())
    try:
        first = next(stream)
        second = next(stream)
    except (StopIteration, ConnectionError):
        return "1m", minutes()
    return "30s", chain((first, second), stream)


def synchronize(store, symbol, start, end, price_field="bid", path=None, task=None):
    task = task or Task()
    start, end = (value.astimezone(UTC) for value in (start, end))
    if start >= end or end > datetime.now(UTC) or end - start > timedelta(days=31):
        raise ValueError("请选择过去 31 天以内的有效查询跨度，结束时间不能晚于现在")
    if start.second or end.second or start.microsecond or end.microsecond:
        raise ValueError("开始和结束时间必须对齐到整分钟")
    if price_field not in {"bid", "last", "ask"} or not symbol.strip():
        raise ValueError("请填写品种及有效报价类别")
    task.report(0, 0, "正在连接本机 MT5")
    if not TERMINAL_LOCK.acquire(blocking=False):
        raise ValueError("另一项 MT5 作业仍在运行")
    try:
        with MetaTrader(path) as provider:
            api = provider.api
            if not api.symbol_select(symbol, True):
                raise ValueError("MT5 无法选择该品种，请核对品种名称")
            info = provider.request("symbol_info", symbol)
            specs = {
                key: getattr(info, key)
                for key in (
                    "trade_contract_size",
                    "point",
                    "trade_tick_size",
                    "volume_min",
                    "volume_step",
                    "currency_profit",
                    "currency_margin",
                    "spread",
                    "swap_long",
                    "swap_short",
                    "trade_calc_mode",
                )
            }
            if any(
                number(specs[key]) <= 0
                for key in ("trade_contract_size", "point", "volume_min", "volume_step")
            ):
                raise ValueError("MT5 返回的合约规格无效")
            account = provider.request("account_info")
            resolution, stream = fetch_history(provider, symbol, start, end, task, price_field)
            provenance = f"MT5 / {account.server} / {'真实 Tick · ' + price_field if resolution == '30s' else '真实分钟 K 线'}"
            count, gaps = cache_rows(
                store, stream, symbol, provenance, resolution, task=task, verified=True, source_specs=specs
            )
            return resolution, count, gaps, specs
    finally:
        TERMINAL_LOCK.release()
