from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from itertools import groupby
from zoneinfo import ZoneInfo

from .finance import ZERO, number
from .store import utc

PERIODS = ("30s", "1m", "5m", "15m", "30m", "1h", "4h", "1D", "1W", "1M", "1Y")
SECONDS = dict(zip(PERIODS[:7], (30, 60, 300, 900, 1800, 3600, 14400)))


def eligible_datasets(store):
    from .market import indexed

    return [
        row
        for row in indexed(store)
        if row["feed_verified"] and row["price_basis"] == "raw" and row["resolution"] in {"1m", "30s"}
    ]


def available_periods(resolution):
    if resolution == "30s":
        return PERIODS
    if resolution == "1m":
        return PERIODS[1:]
    if resolution == "1D":
        return PERIODS[7:]
    raise ValueError("没有可用的真实行情精度")


def aggregate(data, resolution, period, zone="UTC"):
    if period not in available_periods(resolution):
        raise ValueError("当前数据精度不支持该周期")
    from datetime import datetime

    zone = ZoneInfo(zone)

    def key(row):
        stamp = datetime.fromisoformat(row["timestamp"]).astimezone(zone)
        if period in SECONDS:
            return int(stamp.timestamp()) // SECONDS[period]
        day = stamp.date()
        if period == "1W":
            return day - timedelta(days=day.weekday())
        if period == "1M":
            return day.replace(day=1)
        if period == "1Y":
            return day.replace(month=1, day=1)
        return day

    output = []
    for _, batch in groupby(data, key):
        first = next(batch)
        high, low = number(first["high"]), number(first["low"])
        last = first
        for row in batch:
            high, low = max(high, number(row["high"])), min(low, number(row["low"]))
            last = row
        output.append(
            dict(
                timestamp=first["timestamp"],
                open=number(first["open"]),
                high=high,
                low=low,
                close=number(last["close"]),
            )
        )
    return output


def protective_exit(bar, stop=None, target=None, direction=1):
    opening, high, low = (number(bar[key]) for key in ("open", "high", "low"))
    if direction == 1:
        if stop is not None and low <= stop:
            return min(stop, opening), "止损"
        if target is not None and high >= target:
            return target, "止盈"
    else:
        if stop is not None and high >= stop:
            return max(stop, opening), "止损"
        if target is not None and low <= target:
            return target, "止盈"
    return None


@dataclass(frozen=True)
class Rules:
    initial: Decimal
    qty: Decimal
    factor: Decimal
    step: Decimal
    minimum: Decimal
    fee: Decimal
    margin: Decimal
    t_plus_one: bool
    day_of: object
    close_today_fee: Decimal | None = None
    close_prior_fee: Decimal | None = None


def simulate(data, rules, strategy, task):
    if (
        min(rules.qty, rules.factor, rules.step, rules.minimum, rules.margin, rules.initial) <= 0
        or rules.qty < rules.minimum
        or rules.qty % rules.step
        or rules.margin > 1
    ):
        raise ValueError("初始资金、保证金比例、最小手数或交易数量步长无效")
    cash, position, previous = rules.initial, None, None
    entries = []
    for index, bar in enumerate(data):
        task.check()
        stamp = utc(bar["timestamp"])
        day = rules.day_of(stamp)
        opening = number(bar["open"])
        if opening <= 0:
            raise ValueError("当前撮合规则只支持正数价格")

        def close(price, reason):
            nonlocal cash, position
            fee = rules.close_today_fee if day == position["day"] else rules.close_prior_fee
            fee = rules.fee if fee is None else fee * rules.qty
            profit = (price - position["price"]) * rules.qty * rules.factor - fee - rules.fee
            cash += profit + rules.fee
            entries.append(
                {
                    "开仓": position["stamp"],
                    "平仓": stamp,
                    "原因": reason,
                    "净盈亏": str(profit),
                    "余额": str(cash),
                }
            )
            position = None

        can_close = position and (not rules.t_plus_one or position["day"] < day)
        if can_close and previous and previous["action"] == "sell":
            close(opening, "策略平仓")
        if not position and previous and previous["action"] == "buy":
            if opening * rules.qty * rules.factor * rules.margin + rules.fee <= cash:
                position = {
                    "price": opening,
                    "stamp": stamp,
                    "day": day,
                    "stop": previous.get("stop"),
                    "target": previous.get("target"),
                }
                cash -= rules.fee
        can_close = position and (not rules.t_plus_one or position["day"] < day)
        if can_close and (exit_signal := protective_exit(bar, position["stop"], position["target"])):
            close(*exit_signal)
        public = {key: str(value) for key, value in bar.items()}
        previous = strategy(public, {"cash": str(cash), "has_position": position is not None})
        if not isinstance(previous, dict) or previous.get("action") not in {"buy", "sell", "hold"}:
            raise ValueError("策略应返回 action 为 buy、sell 或 hold 的对象")
        for field in ("stop", "target"):
            if previous.get(field) is not None:
                previous[field] = number(previous[field])
                if previous[field] <= ZERO:
                    raise ValueError("策略止盈与止损价格须为正")
        if index % 50 == 0:
            task.report(index, 0, f"已回测 {index + 1:,} 根 K 线")
    return {"成交": entries, "余额": str(cash), "最后仍持仓": position is not None}
