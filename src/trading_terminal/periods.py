import calendar
import json
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from .accounting import market_day
from .extensions import Extensions
from .finance import ZERO, calculate, drawdown, number, ratio, sharpe, summarize, unrealized
from .store import get, rows, utc
from .timebase import in_zone, utc_ms

PERIODS = ("日", "周", "月", "年")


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
            existing = conn.execute(
                "SELECT archived FROM periods WHERE account_id=? AND kind=? AND start=?", key
            ).fetchone()
            conn.execute(
                """INSERT OR REPLACE INTO periods VALUES(?,?,?,?,?,?,?,?)""",
                (
                    *key,
                    int(values["archived"]),
                    *(values[k] for k in ("summary", "notes", "issues", "improvement")),
                ),
            )
        before = bool(existing and existing[0])
        if values["archived"] != before:
            self.store.emit(
                "period_archived" if values["archived"] else "period_reopened",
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
                has_night = conn.execute(
                    """SELECT 1 FROM trades t JOIN instruments i ON i.id=t.instrument_id
                   WHERE t.account_id=? AND json_extract(i.specs,'$.night_start') != '' LIMIT 1""",
                    (account_id,),
                ).fetchone()
                if start and start > date.min and not has_night:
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
                    day = campaign_day(row["closed"], zone, json.loads(row["specs"]))
                    if (start and day < start) or (end and day > end):
                        continue
                    key = row["id"]
                    result = json.loads(row["result"])
                    labels = defaultdict(list)
                    logical = []
                    fields = {}
                    for definition, value in custom[key].items():
                        d = definitions[definition]
                        if d["kind"] == "数值检定":
                            _, legs = self.store.details(key, conn)
                            logical.append(extension.rule_result(row, legs, value)[1])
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
                    if row["currency"] != currency:
                        _, legs = self.store.details(key, conn)

                        def exchange(stamp):
                            return self.store.rate(
                                row["currency"], currency, local_day(stamp, zone), conn=conn
                            )

                        converted, _ = calculate(legs, row["direction"], row["factor"], exchange=exchange)
                        amounts = converted.payload()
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
        results = [value for row in campaigns for value in row["检定"] if value in {"一致", "矛盾"}]
        scores = [number(row["执行评分"]) for row in campaigns if row.get("执行评分")]
        report["逻辑一致率"] = ratio(number(results.count("一致")), len(results))
        report["平均执行评分"] = ratio(sum(scores, ZERO), len(scores))
        report["问题前五"] = "、".join(f"{tag} ({count})" for tag, count in labels.most_common(5))
        return report

    def daily_snapshot(self, account, day):
        with self.db.read() as conn:
            acct = get(conn, "SELECT * FROM accounts WHERE id=?", (account,))
            require_confirmed_times(conn, account, include_cash=True)
            zone = ZoneInfo(acct["zone"])
            if day >= datetime.now(zone).date():
                raise ValueError("请选择已经结束的自然日")
            cutoff = utc_ms(datetime.combine(day + timedelta(days=1), time.min, tzinfo=zone))
            start = utc_ms(datetime.combine(day, time.min, tzinfo=zone))
            balance = number(acct["initial"])
            floating = ZERO
            complete = True
            for (amount,) in conn.execute(
                "SELECT amount FROM cash WHERE account_id=? AND timestamp_utc_ms<?", (account, cutoff)
            ):
                balance += number(amount)
            for record in rows(
                conn.execute(
                    """SELECT t.* FROM trades t WHERE t.account_id=? AND t.deleted=0
                    AND EXISTS(SELECT 1 FROM executions e WHERE e.trade_id=t.id AND e.timestamp_utc_ms<?)""",
                    (account, cutoff),
                )
            ):
                _, all_legs = self.store.details(record["id"], conn)
                legs = [leg for leg in all_legs if utc_ms(leg["timestamp"]) < cutoff]
                result, events = calculate(legs, record["direction"], record["factor"])
                for stamp, delta in events:
                    if delta:
                        balance += delta * self.store.rate(
                            record["currency"], acct["currency"], local_day(stamp, zone), conn=conn
                        )
                if not result.qty:
                    continue
                mark = conn.execute(
                    """SELECT price FROM mark_history WHERE trade_id=? AND timestamp_utc_ms>=? AND timestamp_utc_ms<?
                                    ORDER BY timestamp_utc_ms DESC LIMIT 1""",
                    (record["id"], max(start, utc_ms(legs[-1]["timestamp"])), cutoff),
                ).fetchone()
                if not mark:
                    complete = False
                    continue
                floating += unrealized(
                    result.payload(), mark[0], record["direction"], record["factor"]
                ) * self.store.rate(record["currency"], acct["currency"], day, conn=conn)
            values = [
                account,
                day.isoformat(),
                acct["currency"],
                str(balance),
                str(floating) if complete else None,
                str(balance + floating) if complete else None,
                utc(cutoff),
                cutoff,
            ]
        with self.db.write() as conn:
            current = get(conn, "SELECT initial, currency, zone FROM accounts WHERE id=?", (account,))
            if any(current[key] != acct[key] for key in ("initial", "currency", "zone")):
                raise ValueError("账户设置已变更，请重新生成资金快照")
            conn.execute(
                """INSERT OR REPLACE INTO daily_equity(account_id,day,currency,balance,floating,equity,cutoff,cutoff_utc_ms)
                            VALUES(?,?,?,?,?,?,?,?)""",
                values,
            )
            return balance, floating if complete else None, balance + floating if complete else None

    def curves(self, accounts, target=None, start=None, end=None):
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
                fx = self.store.rate(acct["currency"], currency, basis_day, conn=conn)
                initial += number(acct["initial"]) * fx
                cash = rows(conn.execute("SELECT * FROM cash WHERE account_id=?", (account_id,)))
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
                        conversion = self.store.rate(acct["currency"], currency, day, conn=conn)
                        balances[day][0] += number(item["amount"]) * conversion
                history = rows(
                    conn.execute(
                        """SELECT e.*,t.currency,t.factor,t.direction FROM executions e
                     JOIN trades t ON e.trade_id=t.id WHERE t.account_id=? AND t.deleted=0
                     ORDER BY e.trade_id,e.timestamp_utc_ms,e.id""",
                        (account_id,),
                    )
                )
                groups = defaultdict(list)
                for leg in history:
                    leg["manual_slippage"] = leg["execution_type"].endswith("|手动滑点")
                    groups[leg["trade_id"]].append(leg)
                for legs in groups.values():
                    first = legs[0]
                    _, activity = calculate(legs, first["direction"], first["factor"])
                    for timestamp, value in activity:
                        day = local_day(timestamp, zone)
                        if (end and day > end) or not value:
                            continue
                        conversion = self.store.rate(first["currency"], currency, day, conn=conn)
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
            drawdown([beginning, *(row[1] for row in performance)]),
            sharpe(returns),
        )
