import calendar
import json
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from .accounting import market_day
from .daily_valuations import period_summary
from .extensions import Extensions
from .execution_terms import specs_for_trade
from .finance import ZERO, drawdown, number, post_executions, ratio, sharpe, summarize, translated
from .ledger_finance import AccountLedger, account_result
from .store import get, rows
from .timebase import in_zone, utc_ms

PERIODS = ("日", "周", "月", "年")
RULE_STATUS = {
    "一致": "通过",
    "通过": "通过",
    "矛盾": "矛盾",
    "数据不足": "无法检定",
    "不适用": "无法检定",
    "无法检定": "无法检定",
}


def bounds(day, kind):
    if kind == "日":
        return day, day
    if kind == "周":
        monday = day - timedelta(days=day.weekday())
        return monday, monday + timedelta(days=6)
    if kind == "月":
        return day.replace(day=1), day.replace(day=calendar.monthrange(day.year, day.month)[1])
    if kind == "年":
        return date(day.year, 1, 1), date(day.year, 12, 31)
    raise ValueError("周期无效")


def matches(candidate, filters):
    for key, expected in filters.items():
        if expected in ("", None):
            continue
        value = candidate["扩展字段"].get(key[6:]) if key.startswith("field/") else candidate.get(key)
        if isinstance(value, list):
            if key == "检定":
                expected = RULE_STATUS.get(expected, expected)
            if str(expected).casefold() not in {str(item).casefold() for item in value}:
                return False
        elif key in {"执行评分", "direction"}:
            try:
                if value in ("", None) or number(value) != number(expected):
                    return False
            except ValueError:
                return False
        elif key == "code":
            if str(expected).casefold() not in str(value or "").casefold():
                return False
        elif str(value or "").casefold() != str(expected).casefold():
            return False
    return True


def local_day(timestamp, zone):
    return in_zone(timestamp, zone).date()


def campaign_day(timestamp, zone, specs):
    return market_day(timestamp, zone, specs) if specs.get("night_start") else local_day(timestamp, zone)


def require_confirmed_times(conn, account, *, include_cash=False):
    unknown = conn.execute(
        """SELECT 1 FROM trades t WHERE t.account_id=? AND t.deleted=0
        AND ((t.closed IS NOT NULL AND t.closed_utc_ms IS NULL)
            OR EXISTS (SELECT 1 FROM executions e WHERE e.trade_id=t.id AND e.timestamp_utc_ms IS NULL))
        LIMIT 1""",
        (account,),
    ).fetchone()
    if unknown or (
        include_cash
        and conn.execute(
            "SELECT 1 FROM cash WHERE account_id=? AND timestamp_utc_ms IS NULL LIMIT 1", (account,)
        ).fetchone()
    ):
        raise ValueError("该账户有未确认的历史时区，金额统计已暂停。请在系统设置查看历史时间问题。")


class Reporting:
    def __init__(self, store):
        self.store = store
        self.db = store.db

    def large_scope(self, accounts):
        if not accounts:
            return False
        marks = ",".join("?" for _ in accounts)
        with self.db.read() as conn:
            return bool(
                conn.execute(
                    f"SELECT 1 FROM trades WHERE account_id IN ({marks}) AND deleted=0 LIMIT 1 OFFSET 250",
                    accounts,
                ).fetchone()
                or conn.execute(
                    f"""SELECT 1 FROM trades t JOIN executions e ON t.id=e.trade_id
                    WHERE t.account_id IN ({marks}) AND t.deleted=0 LIMIT 1 OFFSET 1000""",
                    accounts,
                ).fetchone()
            )

    def period(self, account, kind, day, values=None):
        start, _ = bounds(day, kind)
        key = (account, kind, start.isoformat())
        if values is None:
            with self.db.read() as conn:
                found = rows(
                    conn.execute("SELECT * FROM periods WHERE account_id=? AND kind=? AND start=?", key)
                )
                return found[0] if found else {}
        with self.db.write() as conn:
            existing = rows(
                conn.execute("SELECT * FROM periods WHERE account_id=? AND kind=? AND start=?", key)
            )
            previous = existing[0] if existing else {}
            values = {**previous, **values}
            archived = bool(values.get("archived"))
            conn.execute(
                """INSERT OR REPLACE INTO periods VALUES(?,?,?,?,?,?,?,?)""",
                (
                    *key,
                    int(archived),
                    *(values.get(k, "") for k in ("summary", "notes", "issues", "improvement")),
                ),
            )
        if archived != bool(previous.get("archived")):
            self.store.emit(
                "period_archived" if archived else "period_reopened",
                account=account,
                kind=kind,
                date=start.isoformat(),
            )

    def campaign_rows(self, accounts, start=None, end=None, target=None, filters=None):
        filters = filters or {}
        extension = Extensions(self.store)
        found = []
        with self.db.read() as conn:
            definitions = {r["id"]: r for r in rows(conn.execute("SELECT * FROM definitions"))}
            for account_id in accounts:
                account = get(conn, "SELECT * FROM accounts WHERE id=?", (account_id,))
                zone = ZoneInfo(account["zone"])
                currency = target or account["currency"]
                require_confirmed_times(conn, account_id)
                sql = "t.account_id=? AND t.deleted=0 AND t.closed_utc_ms IS NOT NULL"
                args = [account_id]
                if start and (start - date.min).days > 8:
                    # Allow a weekend/holiday night-session rollover. Exact filtering below uses the frozen calendar.
                    has_night = conn.execute(
                        """SELECT 1 FROM trades WHERE account_id=?
                        AND json_extract(finance_terms,'$.session.night_start') IS NOT NULL LIMIT 1""",
                        (account_id,),
                    ).fetchone()
                    if not has_night:
                        sql += " AND t.closed_utc_ms>=?"
                        args.append(utc_ms(datetime.combine(start - timedelta(days=1), time.min, UTC)))
                if end and end < date.max:
                    sql += " AND t.closed_utc_ms<?"
                    tail = min(2, (date.max - end).days)
                    args.append(utc_ms(datetime.combine(end + timedelta(days=tail), time.min, UTC)))
                metadata = defaultdict(dict)
                for item in conn.execute(
                    f"""SELECT r.trade_id,r.stage,r.fields FROM reviews r
                             JOIN trades t ON r.trade_id=t.id WHERE {sql}""",
                    args,
                ):
                    metadata[item[0]].update(json.loads(item[2]))
                custom = defaultdict(dict)
                for key, definition, value in conn.execute(
                    f"""SELECT v.trade_id,v.definition_id,v.value
                         FROM trade_values v JOIN trades t ON t.id=v.trade_id WHERE {sql}""",
                    args,
                ):
                    custom[key][definition] = json.loads(value)
                query = f"""SELECT t.*,i.code,i.market,i.specs FROM trades t JOIN instruments i ON t.instrument_id=i.id
                          WHERE {sql} ORDER BY t.closed_utc_ms,t.id"""
                for row in rows(conn.execute(query, args)):
                    day = campaign_day(row["closed"], zone, specs_for_trade(row))
                    if (start and day < start) or (end and day > end):
                        continue
                    key = row["id"]
                    result = json.loads(row["result"])
                    labels = defaultdict(list)
                    logical = []
                    fields = {}
                    rule_legs = None
                    for definition, value in custom[key].items():
                        d = definitions[definition]
                        if d["kind"] == "数值检定":
                            if rule_legs is None:
                                _, rule_legs = self.store.details(key, conn)
                            logical.append(extension.rule_detail(row, rule_legs, value, d["name"]).status)
                        elif d["kind"] in {"错误标签", "正确标签"} and value:
                            labels[d["kind"]].append(d["name"])
                        elif d["kind"] == "字段":
                            fields[d["name"]] = value
                    candidate = {
                        **row,
                        **metadata[key],
                        "扩展字段": fields,
                        "错误标签": labels["错误标签"],
                        "正确标签": labels["正确标签"],
                        "检定": logical,
                    }
                    if not matches(candidate, filters):
                        continue
                    amounts = result
                    base = account["currency"]
                    if row["currency"] != currency:
                        _, legs = self.store.details(key, conn)
                        native, events = post_executions(legs, row["direction"], row["factor"])
                        if currency == base:
                            amounts = account_result(row, legs, base, native, events).payload()
                        else:
                            from .execution_terms import booked_rate

                            by_id = {leg["id"]: leg for leg in legs}

                            def presentation(event):
                                return self.store.rate(
                                    base,
                                    currency,
                                    local_day(event.timestamp, zone),
                                    conn=conn,
                                    require_history=True,
                                )

                            amounts = translated(
                                native,
                                events,
                                lambda event: booked_rate(by_id[event.execution_id], row["currency"], base),
                                base,
                                presentation,
                            ).payload()
                    for field in (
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
                    ):
                        result[field] = number(amounts.get(field, 0))
                    found.append(
                        {
                            **candidate,
                            **result,
                            "date": day,
                            "account": account["name"],
                            "closed": row["closed"],
                            "currency": currency,
                        }
                    )
        return sorted(found, key=lambda r: (r["closed"], r["id"]))

    def report(self, campaigns):
        report = summarize(campaigns)
        labels = Counter(tag for row in campaigns for tag in row["错误标签"])
        rules = Counter(RULE_STATUS.get(value, value) for row in campaigns for value in row["检定"])
        completed = rules["通过"] + rules["矛盾"]
        maximum = [number(row["max_r"]) for row in campaigns if row.get("max_r") is not None]
        scores = [number(row["执行评分"]) for row in campaigns if row.get("执行评分")]
        report["逻辑一致率"] = ratio(number(rules["通过"]), completed)
        report["检定通过"] = rules["通过"]
        report["检定矛盾"] = rules["矛盾"]
        report["无法检定"] = rules["无法检定"]
        report["平均 R（最大敞口）"] = ratio(sum(maximum, ZERO), len(maximum))
        report["平均执行评分"] = ratio(sum(scores, ZERO), len(scores))
        report["问题前五"] = "、".join(f"{tag} ({count})" for tag, count in labels.most_common(5))
        return report

    def archive_entries(self, account, start, end):
        """Return a navigation projection, independent of whether financial reports can be valued."""
        with self.db.read() as conn:
            zone = ZoneInfo(get(conn, "SELECT zone FROM accounts WHERE id=?", (account,))["zone"])
            lower = utc_ms(datetime.combine(start, time.min, tzinfo=zone))
            upper = (
                utc_ms(datetime.combine(end + timedelta(days=1), time.min, tzinfo=zone))
                if end < date.max
                else 2**63 - 1
            )
            entries = {}
            trades = rows(
                conn.execute(
                    """SELECT t.id,t.closed,t.finance_terms,i.code FROM trades t JOIN instruments i ON i.id=t.instrument_id
                   WHERE t.account_id=? AND t.deleted=0 AND t.closed_utc_ms IS NOT NULL
                   AND (t.closed_utc_ms>=? OR json_extract(t.finance_terms,'$.session.night_start') IS NOT NULL)
                   AND t.closed_utc_ms<?""",
                    (account, lower, upper),
                )
            )
            for trade in trades:
                day = campaign_day(trade["closed"], zone, specs_for_trade(trade))
                if start <= day <= end:
                    entries[day, trade["id"]] = (day, trade["id"], trade["code"], True, [])
            for key, code, leg, stamp in conn.execute(
                """SELECT t.id,i.code,e.id,e.timestamp FROM executions e
                   JOIN trades t ON t.id=e.trade_id JOIN instruments i ON i.id=t.instrument_id
                   WHERE t.account_id=? AND t.deleted=0 AND e.timestamp_utc_ms>=? AND e.timestamp_utc_ms<?
                   ORDER BY e.timestamp_utc_ms,e.id""",
                (account, lower, upper),
            ):
                day = local_day(stamp, zone)
                item = entries.setdefault((day, key), (day, key, code, False, []))
                item[-1].append(leg)
            saved = []
            for record in rows(
                conn.execute(
                    "SELECT * FROM periods WHERE account_id=? AND start<=?", (account, end.isoformat())
                )
            ):
                first = date.fromisoformat(record["start"])
                _, last = bounds(first, record["kind"])
                if last >= start:
                    saved.append({**record, "first": first, "last": last})
        return [entries[key] for key in sorted(entries)], saved

    def activity_days(self, conn, accounts, start, end, before):
        """Locate booked days for which the monetary series could not be produced."""
        days = set()
        for account in accounts:
            zone = ZoneInfo(get(conn, "SELECT zone FROM accounts WHERE id=?", (account,))["zone"])
            lower = utc_ms(datetime.combine(start, time.min, tzinfo=zone)) if start else -(2**63)
            for (stamp,) in conn.execute(
                """SELECT DISTINCT e.timestamp_utc_ms FROM executions e JOIN trades t ON t.id=e.trade_id
                   WHERE t.account_id=? AND t.deleted=0 AND e.timestamp_utc_ms>=? AND e.timestamp_utc_ms<?""",
                (account, lower, before),
            ):
                day = local_day(stamp, zone)
                if end is None or day <= end:
                    days.add(day)
        return days

    def valuations(self, accounts, start=None, end=None, target=None, *, conn=None):
        items = self.store.daily.range(accounts, start, end, target, conn=conn)
        return (items, period_summary(items)) if items is not None else ([], period_summary([]))

    def daily_snapshot(self, account, day):
        items, _ = self.valuations([account], day, day)
        if not items:
            raise ValueError("请选择已经结束的自然日")
        row = items[0]
        return row["closing_balance"], row["closing_unrealized"], row["closing_equity"]

    def curves(self, accounts, target=None, start=None, end=None, *, before=None):
        latest = utc_ms(before) if before is not None else None
        balances = defaultdict(lambda: [ZERO, ZERO])
        initial = ZERO
        with self.db.read() as conn:
            for account_id in accounts:
                acct = get(conn, "SELECT * FROM accounts WHERE id=?", (account_id,))
                zone = ZoneInfo(acct["zone"])
                currency = target or acct["currency"]
                require_confirmed_times(conn, account_id, include_cash=True)
                basis_day = start or (
                    local_day(acct["created"], zone) if acct["currency"] != currency else None
                )
                fx = self.store.rate(acct["currency"], currency, basis_day, conn=conn, require_history=True)
                initial += number(acct["initial"]) * fx
                cash = rows(
                    conn.execute(
                        "SELECT * FROM cash WHERE account_id=? AND (? IS NULL OR timestamp_utc_ms<?)",
                        (account_id, latest, latest),
                    )
                )
                transfers = {
                    item["transfer"]
                    for item in cash
                    if item["transfer"]
                    and conn.execute(
                        "SELECT 1 FROM cash WHERE transfer=? AND account_id IN ("
                        + ",".join("?" for _ in accounts)
                        + ") AND account_id<>?",
                        (item["transfer"], *accounts, account_id),
                    ).fetchone()
                }
                for item in cash:
                    if item["transfer"] not in transfers:
                        day = local_day(item["timestamp"], zone)
                        if end and day > end:
                            continue
                        conversion = self.store.rate(
                            acct["currency"], currency, day, conn=conn, require_history=True
                        )
                        balances[day][0] += number(item["amount"]) * conversion
                ledger = AccountLedger(self.store)
                cutoff = (
                    datetime.combine(end + timedelta(days=1), time.min, tzinfo=zone)
                    if end and end < date.max
                    else None
                )
                if latest is not None:
                    cutoff = min(latest, utc_ms(cutoff)) if cutoff is not None else latest
                for trade, legs, _, activity in ledger.positions(conn, account_id, cutoff):
                    for leg, event in zip(legs, activity, strict=True):
                        day = local_day(event.timestamp, zone)
                        if end and day > end:
                            continue
                        value = ledger.base_net(trade, leg, event, acct["currency"])
                        if value is None:
                            raise ValueError("缺少有效历史汇率，请核实并更正成交快照")
                        if value:
                            conversion = self.store.rate(
                                acct["currency"], currency, day, conn=conn, require_history=True
                            )
                            balances[day][1] += value * conversion
        money = initial
        pnl = ZERO
        performance = []
        returns = []
        for day, (cash, trade) in sorted(balances.items()):
            if end and day > end:
                break
            if start and day < start:
                money += cash + trade
                continue
            if not performance:
                beginning = money
            if money > 0:
                returns.append(trade / money)
            money += cash + trade
            pnl += trade
            performance.append((day, money, pnl))
        if not performance:
            beginning = money
        return (
            beginning,
            performance,
            drawdown([beginning, *(beginning + row[2] for row in performance)]),
            sharpe(returns),
        )
