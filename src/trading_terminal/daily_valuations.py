"""Materialize natural-day statistics from the single-writer ledger."""

import json
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal, getcontext
from zoneinfo import ZoneInfo

from .execution_terms import historical_fx
from .finance import ZERO, number, ratio
from .ledger_finance import AccountLedger, mark_value, mtm_performance
from .timebase import in_zone, known_legacy_ms, utc_ms

ONE_DAY = timedelta(days=1)
FLOW_KINDS = {"入金", "出金", "划转"}
MONEY = (
    "opening_balance",
    "closing_balance",
    "opening_unrealized",
    "closing_unrealized",
    "opening_equity",
    "closing_equity",
    "realized",
    "mtm",
    "net_cash",
    "other_equity",
    "reconciliation",
)


def midnight(day, zone):
    return utc_ms(datetime.combine(day, time.min, tzinfo=zone))


def days(start, end):
    for offset in range((end - start).days + 1):
        yield start + timedelta(days=offset)


def total(values):
    result = ZERO
    for value in values:
        if value is None:
            return None
        result += value
    return result


def equity(balance, floating):
    return total((balance, floating))


def finish(row, issues):
    start, end = row["opening_equity"], row["closing_equity"]
    floating_open, floating_close = row["opening_unrealized"], row["closing_unrealized"]
    row["mtm"] = total(
        (row["realized"], floating_close, -floating_open if floating_open is not None else None)
    )
    expected = total((row["mtm"], row["net_cash"], row["other_equity"]))
    row["reconciliation"] = end - start - expected if None not in (start, end, expected) else None
    if difference := row["reconciliation"]:
        # Independent Decimal sums may differ by an arithmetic rounding tail after FX conversion.
        magnitude = max(abs(start), abs(end), abs(expected)).adjusted()
        precision_tail = Decimal(1).scaleb(magnitude - getcontext().prec + 1)
        if abs(difference) <= precision_tail:
            row["reconciliation"] = ZERO
        else:
            issues.add("净值变动未完全对账")
    row["issues"] = sorted(issues)
    return row


def period_summary(items):
    if not items:
        return {
            key: None
            for key in (
                "realized",
                "mtm",
                "net_cash",
                "other_equity",
                "opening_equity",
                "closing_equity",
                "mtm_return",
                "realized_return",
                "reconciliation",
            )
        } | {"count": 0, "incomplete": 0}
    first, last = items[0], items[-1]
    issues = sum(bool(row["issues"]) for row in items)
    realized = total(row["realized"] for row in items)
    opening_balance = first["opening_balance"]
    performance, _ = (
        mtm_performance(
            first["opening_equity"],
            ((row["closing_equity"], total((row["net_cash"], row["other_equity"]))) for row in items),
        )
        if not issues
        else (None, (None, None))
    )
    return {
        "count": len(items),
        "incomplete": issues,
        "realized": realized,
        "mtm": total(row["mtm"] for row in items),
        "net_cash": total(row["net_cash"] for row in items),
        "other_equity": total(row["other_equity"] for row in items),
        "opening_equity": first["opening_equity"],
        "closing_equity": last["closing_equity"],
        "mtm_return": performance,
        "realized_return": ratio(realized, opening_balance)
        if realized is not None and opening_balance is not None and opening_balance > 0
        else None,
        "reconciliation": total(row["reconciliation"] for row in items),
    }


class DailyBook:
    def __init__(self, store):
        self.store = store

    @staticmethod
    def account(conn, account):
        from .store import get

        return get(conn, "SELECT * FROM accounts WHERE id=?", (account,))

    def last_closed(self, acct):
        return in_zone(self.store.timestamp(), acct["zone"]).date() - ONE_DAY

    @staticmethod
    def anchor(conn, acct):
        earliest = conn.execute(
            """SELECT min(stamp) FROM (
              SELECT min(c.timestamp_utc_ms) AS stamp FROM cash c WHERE c.account_id=?
              UNION ALL SELECT min(e.timestamp_utc_ms) FROM executions e JOIN trades t ON t.id=e.trade_id
                        WHERE t.account_id=? AND t.deleted=0)""",
            (acct["id"], acct["id"]),
        ).fetchone()[0]
        values = [value for value in (earliest, known_legacy_ms(acct["created"])) if value is not None]
        return in_zone(min(values), acct["zone"]).date() if values else None

    def compute(self, conn, acct, start, end):
        account, currency = acct["id"], acct["currency"]
        zone = ZoneInfo(acct["zone"])
        basis = self.anchor(conn, acct)
        warmup = start - ONE_DAY if start > date.min else start
        anchor_ms, end_ms = midnight(warmup, zone), midnight(end + ONE_DAY, zone)
        unknown_times = conn.execute(
            """SELECT EXISTS(SELECT 1 FROM cash WHERE account_id=? AND timestamp_utc_ms IS NULL)
             OR EXISTS(SELECT 1 FROM executions e JOIN trades t ON t.id=e.trade_id
                       WHERE t.account_id=? AND t.deleted=0 AND e.timestamp_utc_ms IS NULL)""",
            (account, account),
        ).fetchone()[0]
        marks = {
            (trade, in_zone(stamp, zone).date()): (number(price), stamp)
            for trade, price, stamp in conn.execute(
                """SELECT m.trade_id,m.price,m.timestamp_utc_ms FROM mark_history m
                      JOIN trades t ON t.id=m.trade_id WHERE t.account_id=? AND t.deleted=0
                      AND m.timestamp_utc_ms>=? AND m.timestamp_utc_ms<?
                      ORDER BY m.timestamp_utc_ms,m.timestamp""",
                (account, anchor_ms, end_ms),
            )
        }
        active = {}
        cash, realized, positions = defaultdict(list), defaultdict(list), defaultdict(list)
        balance = number(acct["initial"]) if not unknown_times else None
        for kind, amount, stamp in conn.execute(
            "SELECT kind,amount,timestamp_utc_ms FROM cash WHERE account_id=? AND timestamp_utc_ms<?",
            (account, end_ms),
        ):
            amount = number(amount)
            if stamp < anchor_ms:
                balance = total((balance, amount))
            else:
                day = in_zone(stamp, zone).date()
                cash[day].append((kind, amount))
        ledger = AccountLedger(self.store)
        for trade, legs, _, postings in ledger.positions(conn, account, end_ms, skip_unconfirmed=True):
            for leg, event in zip(legs, postings, strict=True):
                moment = utc_ms(event.timestamp)
                value = ledger.base_net(trade, leg, event, currency)
                position = (trade, event, moment)
                if moment < anchor_ms:
                    balance = total((balance, value))
                    active[trade["id"]] = position
                else:
                    day = in_zone(moment, zone).date()
                    realized[day].append(value)
                    positions[day].append(position)
        active = {key: position for key, position in active.items() if position[1].remaining}

        previous_unrealized = ZERO if not active else None
        previous_issues = set()
        for day in days(warmup, end):
            prior = balance
            daily_realized = total(realized[day]) if not unknown_times else None
            external = (
                total(amount for kind, amount in cash[day] if kind in FLOW_KINDS)
                if not unknown_times
                else None
            )
            other = (
                total(amount for kind, amount in cash[day] if kind not in FLOW_KINDS)
                if not unknown_times
                else None
            )
            balance = total((prior, daily_realized, external, other))
            for trade, event, stamp in positions[day]:
                if event.remaining:
                    active[trade["id"]] = (trade, event, stamp)
                else:
                    active.pop(trade["id"], None)
            current_issues = set()
            floating = ZERO
            for key, (trade, event, latest) in active.items():
                mark = marks.get((key, day))
                if mark is None or mark[1] < latest:
                    current_issues.add("缺少当日有效标价")
                    continue
                value = mark_value(conn, trade, acct, event.remaining, event.average, mark[0], day)
                if value is None:
                    current_issues.add("缺少估值汇率")
                else:
                    floating += value
            if unknown_times:
                current_issues.add("成交或流水时间待核实")
            if current_issues:
                floating = None
            opening_equity = equity(prior, previous_unrealized)
            closing_equity = equity(balance, floating)
            issues = {*current_issues, *previous_issues}
            if basis is None or day < basis:
                issues.add("缺少账本期初基准")
                opening_equity = closing_equity = None
            if balance is None and not unknown_times:
                issues.add("缺少成交入账汇率")
            if day >= start:
                yield finish(
                    {
                        "account_id": account,
                        "day": day,
                        "currency": currency,
                        "zone": acct["zone"],
                        "start_ms": midnight(day, zone),
                        "end_ms": midnight(day + ONE_DAY, zone),
                        "opening_balance": prior if basis is not None and day >= basis else None,
                        "closing_balance": balance if basis is not None and day >= basis else None,
                        "opening_equity": opening_equity,
                        "closing_equity": closing_equity,
                        "opening_unrealized": previous_unrealized,
                        "closing_unrealized": floating,
                        "realized": daily_realized,
                        "net_cash": external,
                        "other_equity": other,
                    },
                    issues,
                )
            previous_unrealized = floating
            previous_issues = current_issues

    @staticmethod
    def cached(conn, account, start, end):
        from .store import rows

        result = rows(
            conn.execute(
                "SELECT * FROM daily_valuations WHERE account_id=? AND day BETWEEN ? AND ? ORDER BY day",
                (account, start.isoformat(), end.isoformat()),
            )
        )
        for item in result:
            item["day"] = date.fromisoformat(item["day"])
            item["issues"] = json.loads(item["issues"])
            for key in MONEY:
                if item[key] is not None:
                    item[key] = number(item[key])
        return result

    def save(self, conn, acct, start, end):
        values = list(self.compute(conn, acct, start, end))
        fields = ("account_id", "day", "currency", "zone", "start_ms", "end_ms", *MONEY, "issues")
        conn.executemany(
            f"INSERT OR REPLACE INTO daily_valuations ({','.join(fields)}) VALUES ({','.join('?' for _ in fields)})",
            [
                tuple(
                    json.dumps(value, ensure_ascii=False)
                    if key == "issues"
                    else str(value)
                    if value is not None and key in ("day", *MONEY)
                    else value
                    for key in fields
                    for value in [item[key]]
                )
                for item in values
            ],
        )
        return values

    def rebuild_existing(self, conn, account, first=None):
        bounds = conn.execute(
            "SELECT min(day),max(day) FROM daily_valuations WHERE account_id=?", (account,)
        ).fetchone()
        if bounds[1] is None or (first and bounds[1] < first.isoformat()):
            return
        acct = self.account(conn, account)
        stored_first = date.fromisoformat(bounds[0])
        start = stored_first if first is None else max(stored_first, first)
        end = date.fromisoformat(bounds[1])
        last = self.last_closed(acct)
        if end > last:
            conn.execute(
                "DELETE FROM daily_valuations WHERE account_id=? AND day>?", (account, last.isoformat())
            )
            end = last
        if start <= end:
            self.save(conn, acct, start, end)

    def range(self, accounts, start=None, end=None, target=None, *, conn=None):
        accounts = tuple(dict.fromkeys(accounts))
        if not accounts:
            return []

        def collect(conn, write=False):
            configs = [self.account(conn, key) for key in accounts]
            first = start or min((self.anchor(conn, acct) or self.last_closed(acct) for acct in configs))
            last = min(end or date.max, *(self.last_closed(acct) for acct in configs))
            if last < first:
                return []
            snapshots = []
            for acct in configs:
                stored = self.cached(conn, acct["id"], first, last)
                if len(stored) != (last - first).days + 1:
                    if not write:
                        return None
                    stored = self.save(conn, acct, first, last)
                snapshots.append(stored)
            if len(configs) == 1 and (not target or target == configs[0]["currency"]):
                return snapshots[0]
            if not target:
                if len({account["currency"] for account in configs}) != 1:
                    raise ValueError("联合盯市需要统一计价币种")
                return self.combine(conn, accounts, snapshots, configs[0]["currency"])
            return self.combine(conn, accounts, snapshots, target)

        if conn is not None:
            return collect(conn)
        with self.store.db.read() as reader:
            data = collect(reader)
        return data if data is not None else self.store.db.transaction(lambda conn: collect(conn, True))

    def combine(self, conn, accounts, snapshots, target):
        marks = ",".join("?" for _ in accounts)
        transfers = defaultdict(list)
        currencies = {key: rows[0]["currency"] for key, rows in zip(accounts, snapshots, strict=True)}
        zones = {key: rows[0]["zone"] for key, rows in zip(accounts, snapshots, strict=True)}
        for account, stamp, amount in conn.execute(
            f"""SELECT c.account_id,c.timestamp_utc_ms,c.amount FROM cash c WHERE c.transfer IS NOT NULL
                 AND c.account_id IN ({marks}) AND EXISTS(SELECT 1 FROM cash other
                    WHERE c.transfer=other.transfer AND c.account_id<>other.account_id
                    AND other.account_id IN ({marks}))""",
            (*accounts, *accounts),
        ):
            if stamp is not None:
                transfers[in_zone(stamp, zones[account]).date()].append((currencies[account], number(amount)))

        def translate(source, day, value):
            rate = historical_fx(conn, source, target, day)["rate"] if value not in (None, ZERO) else "1"
            return value * number(rate) if value is not None and rate is not None else None

        result = []
        for batch in zip(*snapshots, strict=True):
            day = batch[0]["day"]
            row = {"day": day, "currency": target, "zone": "各账户统计时区"}
            issues = {issue for item in batch for issue in item["issues"]}
            for key in (
                "opening_balance",
                "closing_balance",
                "opening_equity",
                "closing_equity",
                "opening_unrealized",
                "closing_unrealized",
                "realized",
                "other_equity",
                "net_cash",
            ):
                pricing = day - ONE_DAY if key.startswith("opening_") else day
                row[key] = total(translate(item["currency"], pricing, item[key]) for item in batch)
                if row[key] is None and all(item[key] is not None for item in batch):
                    issues.add("缺少联合计价汇率")
            internal = total(translate(source, day, amount) for source, amount in transfers[day])
            # Internal transfers are removed from external flows. Any booked FX/timing difference stays in other equity.
            row["net_cash"] = total((row["net_cash"], -internal if internal is not None else None))
            fx_balance = total(
                total(
                    (
                        translate(item["currency"], day, item["opening_balance"]),
                        -opening
                        if (opening := translate(item["currency"], day - ONE_DAY, item["opening_balance"]))
                        is not None
                        else None,
                    )
                )
                for item in batch
            )
            row["other_equity"] = total((row["other_equity"], fx_balance, internal))
            if internal is None or fx_balance is None:
                issues.add("联合计价或内部划转对账数据不全")
            result.append(finish(row, issues))
        return result
