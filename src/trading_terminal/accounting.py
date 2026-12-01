import json
from collections import deque
from datetime import date, time

from .finance import ZERO, calculate, number
from .timebase import in_zone, project_instants, utc_ms


def currency_code(code):
    code = code.strip().upper()
    if len(code) != 3 or not code.isascii() or not code.isalpha():
        raise ValueError("请输入三字母货币代码")
    return code


def dated_rate(conn, source, target, day):
    if day is None:
        return None
    day = date.fromisoformat(day) if isinstance(day, str) else day
    row = conn.execute(
        """SELECT source,rate FROM fx_rates
        WHERE ((source=? AND target=?) OR (source=? AND target=?)) AND day<=?
        ORDER BY day DESC, source=? DESC LIMIT 1""",
        (source, target, target, source, day.isoformat(), source),
    ).fetchone()
    if row:
        rate = number(row[1])
        if rate <= 0:
            raise ValueError(f"历史汇率无效 {source}/{target}")
        return rate if row[0] == source else 1 / rate
    return None


def convert_points(points, point_size, qty, factor):
    unit, quantity, contract = map(number, (point_size, qty, factor))
    if unit <= 0 or quantity <= 0 or contract <= 0:
        raise ValueError("点值单位、数量及合约系数均须为正")
    difference = number(points) * unit
    return difference, difference * quantity * contract


def monetary_cost(value, unit, qty, factor, point_size=None):
    value = number(value or 0)
    if unit == "money" or not value:
        return value
    if unit == "difference":
        return value * number(qty) * number(factor)
    if unit == "points" and point_size not in (None, ""):
        return convert_points(value, point_size, qty, factor)[1]
    raise ValueError("Points 换算需要在品种设置填写每 Point 的价格差")


def configured_costs(specs, default_fee, data, factor, earlier, session_day):
    qty, price = number(data["qty"]), number(data["price"])
    fee = specs.get("fee_per_execution")
    if fee in (None, ""):
        fee = default_fee or 0
    commission = number(specs.get("commission_per_unit") or 0) * qty
    tax = ZERO
    if data["side"] == "close":
        tax = number(specs.get("tax_on_close") or 0) * price * qty * number(factor)
        today, prior = specs.get("close_today_fee"), specs.get("close_prior_fee")
        if today not in (None, "") or prior not in (None, ""):
            closed_on = session_day(data["timestamp"])
            lots = deque()

            def take(count):
                while count and lots:
                    volume, opened = lots.popleft()
                    used = min(count, volume)
                    count -= used
                    if volume > used:
                        lots.appendleft((volume - used, opened))
                    yield used, opened

            for leg in earlier:
                if leg["side"] == "open":
                    lots.append((number(leg["qty"]), session_day(leg["timestamp"])))
                else:
                    list(take(number(leg["qty"])))
            default_per_unit = number(fee) / qty
            fee = sum(
                (
                    used
                    * (
                        number(selected)
                        if (selected := today if opened == closed_on else prior) not in (None, "")
                        else default_per_unit
                    )
                    for used, opened in take(qty)
                ),
                ZERO,
            )
    return {"fee": fee, "commission": commission, "tax": tax}


def opening_equity(conn, trade, opened, rate):
    """Use realized equity only when the account had no other outstanding position."""
    account = trade["account_id"]
    opened = utc_ms(opened)
    if conn.execute(
        """SELECT 1 FROM cash WHERE account_id=? AND timestamp_utc_ms IS NULL
         UNION ALL SELECT 1 FROM executions e INDEXED BY executions_utc CROSS JOIN trades t ON t.id=e.trade_id
          WHERE t.account_id=? AND t.deleted=0 AND e.timestamp_utc_ms IS NULL LIMIT 1""",
        (account, account),
    ).fetchone():
        return None
    if conn.execute(
        """SELECT 1 FROM executions e INDEXED BY executions_utc CROSS JOIN trades t ON e.trade_id=t.id
        WHERE t.account_id=? AND t.id<>? AND t.deleted=0 AND e.side='open' AND e.timestamp_utc_ms<?
        AND (t.closed_utc_ms IS NULL OR t.closed_utc_ms>=?) LIMIT 1""",
        (account, trade["id"], opened, opened),
    ).fetchone():
        return None
    base = conn.execute("SELECT initial,currency,zone FROM accounts WHERE id=?", (account,)).fetchone()
    from zoneinfo import ZoneInfo

    zone = ZoneInfo(base[2])
    balance = number(base[0])
    for (amount,) in conn.execute(
        "SELECT amount FROM cash WHERE account_id=? AND timestamp_utc_ms<?", (account, opened)
    ):
        balance += number(amount)
    for key, raw, currency, direction, factor in conn.execute(
        """SELECT id,result,currency,direction,factor FROM trades
               WHERE account_id=? AND deleted=0 AND closed_utc_ms<?""",
        (account, opened),
    ):
        try:
            if currency == base[1]:
                balance += number(json.loads(raw)["net"])
                continue
            cursor = conn.execute(
                "SELECT * FROM executions WHERE trade_id=? ORDER BY timestamp_utc_ms,id", (key,)
            )
            names = [column[0] for column in cursor.description]
            legs = [project_instants(dict(zip(names, row))) for row in cursor]
            for leg in legs:
                leg["manual_slippage"] = leg["execution_type"].endswith("|手动滑点")

            def exchange(stamp):
                return rate(currency, base[1], in_zone(stamp, zone).date(), conn=conn)

            cash, _ = calculate(legs, direction, factor, exchange=exchange)
            balance += cash.net
        except ValueError:
            return None
    return balance


def disposition(row, result):
    if row["closed"]:
        return "已清仓"
    if row["disposition"] != "正常" and not result.get("opened"):
        return row["disposition"]
    if not result.get("opened"):
        return "待成交"
    if row["requested_qty"] and number(result.get("opened_qty", 0)) < number(row["requested_qty"]):
        return "部分成交"
    return "持仓中"


def market_day(timestamp, zone, specs):
    from zoneinfo import ZoneInfo

    moment = in_zone(timestamp, ZoneInfo(specs["zone"]) if specs.get("zone") else zone)
    night = specs.get("night_start")
    if not night:
        return moment.date()
    from datetime import timedelta

    end = time.fromisoformat(specs.get("night_end") or "03:00")
    if moment.time() >= time.fromisoformat(night):
        day = moment.date() + timedelta(days=1)
    elif moment.time() < end:
        day = moment.date()
    else:
        return moment.date()
    import exchange_calendars

    cal = exchange_calendars.get_calendar(specs["calendar"])
    return cal.date_to_session(day.isoformat(), direction="next").date()
