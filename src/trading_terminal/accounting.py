import json
from collections import deque
from datetime import date, time

from .execution_terms import historical_fx
from .finance import ZERO, number
from .timebase import in_zone, utc_ms


def currency_code(code):
    code = code.strip().upper()
    if len(code) != 3 or not code.isascii() or not code.isalpha():
        raise ValueError("请输入三字母货币代码")
    return code


def dated_rate(conn, source, target, day):
    if day is None:
        return None
    day = date.fromisoformat(day) if isinstance(day, str) else day
    rate = historical_fx(conn, source, target, day)["rate"]
    return number(rate) if rate is not None else None


def convert_points(points, point_size, qty, factor):
    unit, quantity, contract = map(number, (point_size, qty, factor))
    if unit <= 0 or quantity <= 0 or contract <= 0:
        raise ValueError("点值单位、数量及合约系数均须为正")
    difference = number(points) * unit
    return difference, difference * quantity * contract


def monetary_cost(value, unit, qty, factor, point_size=None, tick_size=None):
    value = number(value or 0)
    if unit == "money" or not value:
        return value
    if unit == "difference":
        return convert_points(value, 1, qty, factor)[1]
    if unit == "points" and point_size not in (None, ""):
        return convert_points(value, point_size, qty, factor)[1]
    if unit == "ticks" and tick_size not in (None, ""):
        return convert_points(value, tick_size, qty, factor)[1]
    raise ValueError("单位换算需要成交快照中的 Tick 或 Point 价格差")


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


def opening_equity(conn, trade, opened, store):
    """Use booked cash plus contemporaneous marks for earlier open positions."""
    from .ledger_finance import AccountLedger
    from .store import get

    account = trade["account_id"]
    instant = utc_ms(opened)
    if conn.execute(
        """SELECT 1 FROM cash WHERE account_id=? AND timestamp_utc_ms IS NULL
         UNION ALL SELECT 1 FROM executions e INDEXED BY executions_utc CROSS JOIN trades t ON t.id=e.trade_id
          WHERE t.account_id=? AND t.deleted=0 AND e.timestamp_utc_ms IS NULL LIMIT 1""",
        (account, account),
    ).fetchone():
        return None
    base = get(conn, "SELECT id,initial,currency,zone FROM accounts WHERE id=?", (account,))
    if conn.execute(
        """SELECT 1 FROM executions e INDEXED BY executions_utc CROSS JOIN trades t ON e.trade_id=t.id
        WHERE t.account_id=? AND t.id<>? AND t.deleted=0 AND e.side='open' AND e.timestamp_utc_ms<?
        AND (t.closed_utc_ms IS NULL OR t.closed_utc_ms>=?) LIMIT 1""",
        (account, trade["id"], instant, instant),
    ).fetchone():
        from datetime import datetime, time

        local = in_zone(opened, base["zone"])
        midnight = utc_ms(datetime.combine(local.date(), time.min, tzinfo=local.tzinfo))
        balance, floating = AccountLedger(store)._valuation(
            conn, base, opened, midnight, exclude_trade=trade["id"]
        )
        return balance + floating if balance is not None and floating is not None else None

    balance = number(base["initial"])
    for (amount,) in conn.execute(
        "SELECT amount FROM cash WHERE account_id=? AND timestamp_utc_ms<?", (account, instant)
    ):
        balance += number(amount)
    for raw, currency in conn.execute(
        "SELECT result,currency FROM trades WHERE account_id=? AND deleted=0 AND closed_utc_ms<? AND id<>?",
        (account, instant, trade["id"]),
    ):
        cached = json.loads(raw)
        value = cached.get("account_net", cached.get("net") if currency == base["currency"] else None)
        if value is None:
            return None
        balance += number(value)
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
