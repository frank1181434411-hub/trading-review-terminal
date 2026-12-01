from dataclasses import asdict, dataclass
from decimal import Decimal
from math import sqrt
from statistics import stdev

from .numeric import number as number

ZERO = Decimal(0)


def ratio(a, b):
    return a / b if b else None


@dataclass
class Result:
    qty: Decimal = ZERO
    average: Decimal = ZERO
    entry: Decimal = ZERO
    first_entry: Decimal | None = None
    opened_qty: Decimal = ZERO
    exit: Decimal = ZERO
    gross: Decimal = ZERO
    net: Decimal = ZERO
    fee: Decimal = ZERO
    tax: Decimal = ZERO
    commission: Decimal = ZERO
    spread: Decimal = ZERO
    slippage: Decimal = ZERO
    swap: Decimal = ZERO
    adjustment: Decimal = ZERO
    opened: str | None = None
    closed: str | None = None
    seconds: int | None = None
    r: Decimal | None = None
    total_r: Decimal | None = None

    def payload(self):
        return {
            key: str(value) if isinstance(value, Decimal) else value for key, value in asdict(self).items()
        }


def calculate(legs, direction, factor, initial_risk=None, added_risk=None, *, exchange=None):
    from datetime import datetime

    factor = number(factor)
    if factor <= 0 or direction not in {-1, 1}:
        raise ValueError("方向和合约数量系数无效")
    result = Result()
    events = []
    bought = sold = in_value = out_value = ZERO
    for leg in legs:
        time = leg["timestamp"]
        qty, price = number(leg["qty"]), number(leg["price"])
        if qty <= 0 or price <= 0:
            raise ValueError("价格与数量必须为正")
        if result.closed:
            raise ValueError("交易已清仓，后续开仓须建立新的主交易单")
        realized = ZERO
        if leg["side"] == "open":
            if result.opened is None:
                result.opened = time
                result.first_entry = price
            result.average = (
                price if not result.qty else (result.average * result.qty + price * qty) / (result.qty + qty)
            )
            result.qty += qty
            bought += qty
            in_value += price * qty
        elif leg["side"] == "close":
            if qty > result.qty:
                raise ValueError("平仓数量超过剩余持仓")
            realized = direction * (price - result.average) * qty * factor
            sold += qty
            out_value += price * qty
            result.qty -= qty
            if not result.qty:
                result.closed = time
                result.seconds = int(
                    (datetime.fromisoformat(time) - datetime.fromisoformat(result.opened)).total_seconds()
                )
        else:
            raise ValueError("成交类型无效")

        fee, spread, swap, adjustment = (
            number(leg.get(key, 0)) for key in ("fee", "spread", "swap", "adjustment")
        )
        slip = execution_slippage(leg, direction, factor)
        tax = number(leg.get("tax") or 0)
        commission = number(leg.get("commission") or 0)
        if exchange is not None and any((realized, fee, spread, slip, swap, adjustment, tax, commission)):
            rate = exchange(time)
            realized, fee, spread, slip, swap, adjustment, tax, commission = (
                amount * rate for amount in (realized, fee, spread, slip, swap, adjustment, tax, commission)
            )
        result.fee += fee
        result.tax += tax
        result.commission += commission
        result.spread += spread
        result.slippage += slip
        result.swap += swap
        result.adjustment += adjustment
        result.gross += realized
        delta = realized - fee - tax - commission + swap + adjustment
        result.net += delta
        events.append((time, delta))
    result.entry = ratio(in_value, bought) or ZERO
    result.opened_qty = bought
    result.exit = ratio(out_value, sold) or ZERO
    if initial_risk is not None and number(initial_risk) > 0:
        result.r = result.net / number(initial_risk)
        result.total_r = result.net / (number(initial_risk) + number(added_risk or 0))
    return result, events


def unrealized(result, price, direction, factor):
    if price in (None, "") or not number(result.get("qty", 0)):
        return None
    mark = number(price)
    if mark <= 0:
        raise ValueError("估值价格必须为正")
    return direction * (mark - number(result["average"])) * number(result["qty"]) * number(factor)


def planned_risk(direction, factor, entry, stop, target, qty):
    if any(value in (None, "") for value in (entry, stop, qty)):
        return None, None
    entry, stop, qty = number(entry), number(stop), number(qty)
    adverse = (entry - stop) * direction
    if min(entry, stop, qty, adverse) <= 0:
        return None, None
    risk = adverse * qty * number(factor)
    reward = (number(target) - entry) * direction if target not in (None, "") else ZERO
    return risk, reward / adverse if reward > 0 else None


def execution_slippage(leg, direction, factor):
    if leg.get("reference") in (None, "") or leg.get("manual_slippage"):
        return number(leg.get("slippage", 0))
    sign = direction if leg["side"] == "open" else -direction
    return sign * (number(leg["price"]) - number(leg["reference"])) * number(leg["qty"]) * number(factor)


def summarize(rows):
    values = [number(row["net"]) for row in rows]
    wins = [v for v in values if v > 0]
    losses = [v for v in values if v < 0]
    total = sum(values, ZERO)
    profit, loss = sum(wins, ZERO), -sum(losses, ZERO)
    avg_win, avg_loss = ratio(profit, len(wins)), ratio(loss, len(losses))
    rs = [number(row["r"]) for row in rows if row.get("r") is not None]
    seconds = [row["seconds"] for row in rows if row.get("seconds") is not None]
    return {
        "笔数": len(values),
        "盈利": len(wins),
        "亏损": len(losses),
        "保本": len(values) - len(wins) - len(losses),
        "胜率": ratio(Decimal(len(wins)), len(values)),
        "亏损率": ratio(Decimal(len(losses)), len(values)),
        "保本率": ratio(Decimal(len(values) - len(wins) - len(losses)), len(values)),
        "净盈亏": total,
        "总盈亏比": ratio(profit, loss),
        "平均盈亏比": ratio(avg_win or ZERO, avg_loss) if avg_win is not None else None,
        "平均盈利": avg_win,
        "平均亏损金额": avg_loss,
        "期望": ratio(total, len(values)),
        "平均 R": ratio(sum(rs, ZERO), len(rs)),
        "累计 R": sum(rs, ZERO) if rs else None,
        "平均持仓秒数": ratio(sum(map(Decimal, seconds), ZERO), len(seconds)),
        **{
            label: sum((number(row.get(key, 0)) for row in rows), ZERO)
            for key, label in (
                ("fee", "手续费"),
                ("tax", "税费"),
                ("commission", "佣金"),
                ("swap", "隔夜利息"),
                ("spread", "点差"),
                ("slippage", "滑点"),
            )
        },
    }


def drawdown(values):
    peak = None
    amount = ZERO
    fraction = None
    for value in values:
        peak = value if peak is None else max(peak, value)
        amount = max(amount, peak - value)
        if peak > 0:
            fraction = max(fraction or ZERO, (peak - value) / peak)
    return amount, fraction


def sharpe(returns, periods=252):
    if len(returns) < 2:
        return None
    volatility = stdev(returns)
    return float(sum(returns) / len(returns) / volatility) * sqrt(periods) if volatility else None


def validate_rule(actual, target, operator, tolerance=0, direction=1, applicable=True):
    if not applicable:
        return "不适用"
    if actual in (None, "") or target in (None, ""):
        return "数据不足"
    diff = number(actual) - number(target)
    margin = number(tolerance)
    if margin < 0:
        raise ValueError("容差不得为负")
    conditions = {
        "接近": abs(diff) <= margin,
        "不低于": diff >= -margin,
        "不高于": diff <= margin,
        "沿方向": direction * diff >= -margin,
        "逆方向": direction * diff <= margin,
    }
    return "一致" if conditions[operator] else "矛盾"
