"""Account-currency postings, historical risk, and independently queryable valuations."""

import json
from datetime import date, datetime, time, timedelta

from .execution_terms import booked_rate, historical_fx, risk_rate
from .finance import (
    ZERO,
    converted_amounts,
    drawdown,
    number,
    post_executions,
    posting_net,
    ratio,
    stop_exposure,
    translated,
    unrealized,
)
from .timebase import in_zone, known_legacy_ms, utc_ms


def account_result(record, legs, base, result=None, postings=None):
    if result is None:
        result, postings = post_executions(legs, record["direction"], record["factor"])
    if record["currency"] == base:
        return result
    by_id = {leg["id"]: leg for leg in legs}
    return translated(
        result, postings, lambda item: booked_rate(by_id[item.execution_id], record["currency"], base), base
    )


def maximum_exposure(record, legs, postings, stops, initial, base):
    if not legs:
        return None
    terms = json.loads(record["finance_terms"])["contract"] if record["finance_terms"] else {}
    currency = record["currency"]
    quote = terms.get("quote") or currency
    current = None
    average = qty = ZERO
    highest = initial
    index = 0
    known_stop = False

    def observe(rate):
        nonlocal highest, known_stop
        risk = stop_exposure(record["direction"], record["factor"], average, qty, current)
        if risk is not None and (rate is not None or risk == ZERO):
            known_stop = True
            base_risk = risk * (rate or 1)
            highest = base_risk if highest is None else max(highest, base_risk)

    for leg, posting in zip(legs, postings, strict=True):
        while index < len(stops) and utc_ms(stops[index]["timestamp"]) < utc_ms(leg["timestamp"]):
            update = stops[index]
            current = update["price"]
            observe(risk_rate(update, currency, base, quote))
            index += 1
        qty, average = posting.remaining, posting.average
        if leg["side"] == "open" and leg["stop"] is not None:
            current = leg["stop"]
        observe(risk_rate(leg, currency, base, quote))
    for update in stops[index:]:
        current = update["price"]
        observe(risk_rate(update, currency, base, quote))
    return highest if known_stop else None


def mark_value(conn, trade, account, qty, average, price, day):
    value = unrealized({"qty": qty, "average": average}, price, trade["direction"], trade["factor"])
    if value in (None, ZERO):
        return value
    currency = trade["currency"]
    terms = json.loads(trade["finance_terms"])["contract"] if trade["finance_terms"] else {}
    quote = terms.get("quote") or currency
    quote_fx = historical_fx(conn, quote, currency, day)["rate"]
    base_fx = historical_fx(conn, currency, account["currency"], day)["rate"]
    return (
        value * number(quote_fx) * number(base_fx) if quote_fx is not None and base_fx is not None else None
    )


class AccountLedger:
    def __init__(self, store):
        self.store = store

    def realized_postings(self, account, *, cutoff=None):
        """Return fills before the exclusive cutoff, with native and account-currency amounts."""
        from .periods import require_confirmed_times
        from .store import get

        with self.store.db.read() as conn:
            require_confirmed_times(conn, account)
            acct = get(conn, "SELECT * FROM accounts WHERE id=?", (account,))
            return sorted(
                (
                    (trade["id"], event, self.base_net(trade, leg, event, acct["currency"]))
                    for trade, legs, _, postings in self.positions(conn, account, cutoff)
                    for leg, event in zip(legs, postings, strict=True)
                ),
                key=lambda item: (utc_ms(item[1].timestamp), item[1].execution_id),
            )

    @staticmethod
    def base_net(trade, leg, event, base):
        if not any(
            event.amounts[name]
            for name in ("gross", "fee", "commission", "tax", "swap", "rebate", "adjustment")
        ):
            return ZERO
        rate = booked_rate(leg, trade["currency"], base)
        if rate is None:
            return None
        return posting_net(converted_amounts(event, rate, base)) if event.original_costs else event.net * rate

    def positions(self, conn, account, cutoff=None, *, skip_unconfirmed=False):
        from .store import rows

        instant = utc_ms(cutoff) if cutoff is not None else None
        for trade in rows(
            conn.execute(
                """SELECT t.* FROM trades t WHERE t.account_id=? AND t.deleted=0
            AND EXISTS(SELECT 1 FROM executions e WHERE e.trade_id=t.id
                       AND (? IS NULL OR e.timestamp_utc_ms<?))""",
                (account, instant, instant),
            )
        ):
            _, legs = self.store.details(trade["id"], conn)
            if skip_unconfirmed and any(known_legacy_ms(leg["timestamp"]) is None for leg in legs):
                continue
            if instant is not None:
                legs = [leg for leg in legs if utc_ms(leg["timestamp"]) < instant]
            result, postings = post_executions(legs, trade["direction"], trade["factor"])
            yield trade, legs, result, postings

    def _valuation(self, conn, acct, cutoff, mark_since=None, *, exclude_trade=None, floating=True):
        from .periods import require_confirmed_times

        account = acct["id"]
        require_confirmed_times(conn, account, include_cash=True)
        instant = utc_ms(cutoff)
        balance = number(acct["initial"])
        floating_total = ZERO
        balance_known = floating_known = True
        for (amount,) in conn.execute(
            "SELECT amount FROM cash WHERE account_id=? AND timestamp_utc_ms<?", (account, instant)
        ):
            balance += number(amount)
        for trade, legs, result, events in self.positions(conn, account, cutoff):
            if trade["id"] == exclude_trade:
                continue
            for leg, posting in zip(legs, events, strict=True):
                converted = self.base_net(trade, leg, posting, acct["currency"])
                if converted is None:
                    balance_known = False
                else:
                    balance += converted
            if not floating or not result.qty:
                continue
            mark = conn.execute(
                """SELECT price,timestamp FROM mark_history WHERE trade_id=? AND timestamp_utc_ms>=?
                AND timestamp_utc_ms<? ORDER BY timestamp_utc_ms DESC LIMIT 1""",
                (
                    trade["id"],
                    max(mark_since or 0, utc_ms(legs[-1]["timestamp"]))
                    if mark_since is not None
                    else utc_ms(legs[-1]["timestamp"]),
                    instant,
                ),
            ).fetchone()
            if mark:
                day = in_zone(mark[1], acct["zone"]).date()
                value = mark_value(conn, trade, acct, result.qty, result.average, mark[0], day)
                if value is not None:
                    floating_total += value
                    continue
            floating_known = False
        return balance if balance_known else None, floating_total if floating_known else None

    def _as_of(self, account, cutoff, *, mark_since=None, floating=True):
        from .store import get

        with self.store.db.read() as conn:
            acct = get(conn, "SELECT * FROM accounts WHERE id=?", (account,))
            return self._valuation(conn, acct, cutoff, mark_since, floating=floating)

    def balance(self, account, cutoff):
        return self._as_of(account, cutoff, floating=False)[0]

    def floating(self, account, cutoff, *, mark_since):
        return self._as_of(account, cutoff, mark_since=utc_ms(mark_since))[1]

    def mtm(self, account, day):
        """Return the day's closing balance, floating P/L and equity; missing values stay None."""
        from zoneinfo import ZoneInfo

        from .store import get

        if type(day) is not date:
            raise ValueError("盯市日期必须是自然日")
        with self.store.db.read() as conn:
            acct = get(conn, "SELECT * FROM accounts WHERE id=?", (account,))
            zone = ZoneInfo(acct["zone"])
            if day >= in_zone(self.store.timestamp(), zone).date():
                raise ValueError("请选择已经结束的自然日")
            start = datetime.combine(day, time.min, tzinfo=zone)
            cutoff = datetime.combine(day + timedelta(days=1), time.min, tzinfo=zone)
            balance, floating = self._valuation(conn, acct, cutoff, utc_ms(start))
            equity = balance + floating if balance is not None and floating is not None else None
            return balance, floating, equity


def mtm_performance(opening_equity, periods):
    """Link consecutive closing valuations with external cash flows booked at period end."""
    if opening_equity is None:
        return None, (None, None)
    prior = number(opening_equity)
    index = number(1)
    series = [index]
    for closing, external_cash in periods:
        if closing is None or prior <= 0:
            return None, (None, None)
        closing = number(closing)
        index *= (closing - number(external_cash)) / prior
        series.append(index)
        prior = closing
    return (index - 1, drawdown(series)) if len(series) > 1 else (None, (None, None))


def realized_return(net, beginning):
    return ratio(net, beginning) if beginning > 0 else None
