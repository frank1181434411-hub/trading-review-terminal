from dataclasses import asdict, dataclass, replace
from decimal import Decimal, localcontext
from math import sqrt
from statistics import stdev

from .numeric import number as number
from .timebase import as_utc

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
    rebate: Decimal = ZERO
    maximum_risk: Decimal | None = None
    max_r: Decimal | None = None
    opened: str | None = None
    closed: str | None = None
    seconds: int | None = None
    r: Decimal | None = None
    total_r: Decimal | None = None

    def payload(self):
        return {
            key: str(value) if isinstance(value, Decimal) else value for key, value in asdict(self).items()
        }


@dataclass(frozen=True)
class Posting:
    timestamp: str
    execution_id: int | None
    gross: Decimal
    net: Decimal
    amounts: dict
    remaining: Decimal
    average: Decimal
    platform_pnl: Decimal | None
    platform_difference: Decimal | None
    original_costs: dict


class MissingHistoricalRate(ValueError):
    pass


def posting_net(amounts):
    return (
        amounts["gross"]
        - amounts["fee"]
        - amounts["commission"]
        - amounts["tax"]
        + amounts["swap"]
        + amounts["rebate"]
        + amounts["adjustment"]
    )


def round_posting(amounts, terms, original):
    return {name: value if name in original else rounded(value, terms) for name, value in amounts.items()}


def rounded(value, terms):
    digits = terms.get("money_decimals")
    if digits is None:
        return value
    mode = terms.get("money_rounding") or "ROUND_HALF_UP"
    if type(digits) is not int or not 0 <= digits <= 12 or mode not in {"ROUND_HALF_UP", "ROUND_HALF_EVEN"}:
        raise ValueError("金额舍入必须配置 0–12 位小数和受支持的舍入方式")
    with localcontext() as context:
        context.prec = max(context.prec, value.adjusted() + digits + 3)
        return value.quantize(Decimal(1).scaleb(-digits), rounding=mode)


def calculate(legs, direction, factor, initial_risk=None, added_risk=None, *, exchange=None):
    result, postings = post_executions(legs, direction, factor)
    if exchange is not None:
        result = translated(result, postings, lambda event: exchange(event.timestamp))
    set_risk_ratios(result, result.net, initial_risk, None)
    if result.r is not None:
        extra = number(added_risk or 0)
        if extra < 0:
            raise ValueError("追加风险不得为负")
        result.total_r = result.net / (number(initial_risk) + extra)
    events = []
    for event in postings:
        rate = exchange(event.timestamp) if exchange is not None and event.net else 1
        events.append((event.timestamp, event.net * rate))
    return result, events


def post_executions(legs, direction, factor):
    factor = number(factor)
    if factor <= 0 or direction not in {-1, 1}:
        raise ValueError("方向和合约数量系数无效")
    result = Result()
    postings = []
    bought = sold = in_value = out_value = basis = ZERO
    for leg in legs:
        timestamp = leg["timestamp"]
        qty, price = number(leg["qty"]), number(leg["price"])
        if qty <= 0 or price <= 0:
            raise ValueError("价格与数量必须为正")
        if result.closed:
            raise ValueError("交易已清仓，后续开仓须建立新的主交易单")
        realized = ZERO
        if leg["side"] == "open":
            if result.opened is None:
                result.opened = timestamp
                result.first_entry = price
            basis += price * qty
            result.qty += qty
            result.average = basis / result.qty
            bought += qty
            in_value += price * qty
        elif leg["side"] == "close":
            if qty > result.qty:
                raise ValueError("平仓数量超过剩余持仓")
            released = basis if qty == result.qty else basis * qty / result.qty
            realized = direction * (price * qty - released) * factor
            basis -= released
            sold += qty
            out_value += price * qty
            result.qty -= qty
            if not result.qty:
                result.closed = timestamp
                result.seconds = int((as_utc(timestamp) - as_utc(result.opened)).total_seconds())
        else:
            raise ValueError("成交类型无效")

        snapshot = leg.get("snapshot") or {}
        terms = snapshot.get("contract") or {}
        external = leg.get("platform_pnl")
        external = number(external) if external not in (None, "") else None
        difference = None
        amounts = {
            key: number(leg.get(key) or 0)
            for key in ("fee", "tax", "commission", "spread", "swap", "adjustment", "rebate")
        }
        amounts["slippage"] = execution_slippage(leg, direction, factor)
        quote_fx = snapshot.get("quote_fx")
        if quote_fx:
            if quote_fx.get("rate") is None:
                raise MissingHistoricalRate("缺少报价币至结算币的历史汇率")
            quote_rate = number(quote_fx["rate"])
            realized *= quote_rate
            if leg.get("reference") not in (None, "") and not leg.get("manual_slippage"):
                amounts["slippage"] *= quote_rate
        amounts["gross"] = realized
        original = snapshot.get("original_costs") or {}
        amounts = round_posting(amounts, terms, original.get("amounts", {}))
        if leg["side"] == "close" and external is not None and terms and snapshot.get("platform_currency"):
            if snapshot["platform_currency"] == terms["currency"]:
                difference = external - amounts["gross"]
            elif snapshot["platform_currency"] == (fx := snapshot.get("fx") or {}).get("target") and fx.get(
                "rate"
            ):
                difference = external - amounts["gross"] * number(fx["rate"])
        net = posting_net(amounts)
        for key, value in amounts.items():
            setattr(result, key, getattr(result, key) + value)
        result.net += net
        postings.append(
            Posting(
                timestamp,
                leg.get("id"),
                amounts["gross"],
                net,
                amounts,
                result.qty,
                result.average,
                external,
                difference,
                original,
            )
        )
    result.entry = ratio(in_value, bought) or ZERO
    result.opened_qty = bought
    result.exit = ratio(out_value, sold) or ZERO
    return result, postings


def converted_amounts(event, rate, base=None):
    original = event.original_costs
    exact = original.get("amounts", {}) if original.get("source") == base else {}
    return {
        name: number(exact[name]) if name in exact else amount * rate
        for name, amount in event.amounts.items()
    }


def translated(result, postings, rate_for, base=None, presentation_for=None):
    amounts = (
        "gross",
        "net",
        "fee",
        "tax",
        "commission",
        "spread",
        "slippage",
        "swap",
        "adjustment",
        "rebate",
    )
    totals = dict.fromkeys(amounts, ZERO)
    for event in postings:
        if not any(event.amounts.values()):
            continue
        rate = rate_for(event)
        if rate is None:
            raise MissingHistoricalRate("缺少有效历史汇率，请核实并更正成交快照")
        rate = number(rate)
        if rate <= 0:
            raise ValueError("历史汇率必须为正")
        converted = converted_amounts(event, rate, base)
        presentation = presentation_for(event) if presentation_for else 1
        for key in amounts:
            totals[key] += (posting_net(converted) if key == "net" else converted[key]) * presentation
    return replace(result, **totals)


def set_risk_ratios(result, net, initial, maximum):
    initial = number(initial) if initial is not None else ZERO
    result.r = ratio(net, initial) if initial > 0 and net is not None else None
    result.maximum_risk = maximum
    result.max_r = ratio(net, maximum) if maximum is not None and maximum > 0 and net is not None else None
    result.total_r = result.max_r


def stop_exposure(direction, factor, average, qty, stop):
    if stop in (None, "") or not qty:
        return None
    level = number(stop)
    if level <= 0:
        raise ValueError("止损必须为正")
    return max(ZERO, direction * (average - level)) * qty * number(factor)


def return_on_equity(net, opening_equity):
    if net is None or opening_equity in (None, ""):
        return None
    denominator = number(opening_equity)
    return number(net) / denominator if denominator > 0 else None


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
