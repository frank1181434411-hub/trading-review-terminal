import json
import logging
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

from .finance import ZERO, calculate, number, planned_risk
from .review_fields import STAGES
from .numeric import FieldError


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def utc(value):
    try:
        value = datetime.fromisoformat(value) if isinstance(value, str) else value
    except ValueError as exc:
        raise FieldError("timestamp", "请输入含 UTC 偏移的时间，例如 2026-01-02T09:30:00+08:00") from exc
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise FieldError("timestamp", "时间必须含 UTC 偏移")
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def packed(value):
    return json.dumps(value, ensure_ascii=False, default=str)


def rows(cursor):
    keys = [column[0] for column in cursor.description]
    return [dict(zip(keys, row)) for row in cursor]


def get(conn, statement, params=()):
    result = rows(conn.execute(statement, params))
    if not result:
        raise ValueError("记录不存在")
    return result[0]


class Store:
    def __init__(self, database, root):
        self.db = database
        self.root = Path(root)
        self.events = defaultdict(list)

    def emit(self, event, **payload):
        for handler in tuple(self.events[event]):
            try:
                handler(dict(payload))
            except Exception:
                logging.exception("Exception in subscriber for %s", event)

    def list(self, table):
        if table not in {"accounts", "instruments", "definitions"}:
            raise ValueError("表无效")
        with self.db.read() as conn:
            return rows(conn.execute(f"SELECT * FROM {table} ORDER BY id"))

    def account(self, name, kind, initial, currency, zone, platform="", fee=0, risk=0, notes="", key=None):
        try:
            ZoneInfo(zone)
        except (ValueError, KeyError) as exc:
            raise FieldError("zone", "请输入有效 IANA 时区，例如 Asia/Shanghai") from exc
        currency = currency.strip().upper()
        if not name.strip():
            raise FieldError("name", "账户名称不能为空")
        if not currency.isascii() or not currency.isalpha() or len(currency) != 3:
            raise FieldError("currency", "请输入三字母货币代码")
        if kind not in {"实盘", "模拟", "回测"}:
            raise FieldError("kind", "账户类型无效")
        values = (
            name.strip(),
            kind,
            str(number(initial)),
            currency,
            zone,
            platform,
            str(number(fee)),
            str(number(risk)),
            notes,
        )
        with self.db.write() as conn:
            if key is None:
                key = conn.execute(
                    "INSERT INTO accounts VALUES (NULL,?,?,?,?,?,?,?,?,?,?)", (*values, now())
                ).lastrowid
                event = "account_created"
            else:
                previous = get(conn, "SELECT currency FROM accounts WHERE id=?", (key,))
                if (
                    previous["currency"] != currency
                    and conn.execute(
                        "SELECT 1 FROM trades WHERE account_id=? UNION ALL SELECT 1 FROM cash WHERE account_id=?",
                        (key, key),
                    ).fetchone()
                ):
                    raise FieldError("currency", "已有交易或流水的账户不能更改基础结算货币")
                conn.execute(
                    """UPDATE accounts SET name=?,kind=?,initial=?,currency=?,zone=?,
                               platform=?,fee=?,risk=?,notes=? WHERE id=?""",
                    (*values, key),
                )
                event = "account_changed"
        self.emit(event, id=key)
        return key

    def instrument(self, code, name, market, currency, multiplier, specs=None, key=None):
        code = code.strip().upper()
        currency = currency.strip().upper()
        multiplier = number(multiplier)
        specs = specs or {}
        if (
            not code
            or not name.strip()
            or len(currency) != 3
            or multiplier <= 0
            or number(specs.get("size") or 1) <= 0
        ):
            raise ValueError("请填写品种、三字母结算货币及正数合约参数")
        if specs.get("zone"):
            ZoneInfo(specs["zone"])
        values = (code, name, market, currency, str(multiplier), packed(specs))
        with self.db.write() as conn:
            if key is None:
                return conn.execute("INSERT INTO instruments VALUES (NULL,?,?,?,?,?,?)", values).lastrowid
            conn.execute(
                """UPDATE instruments SET code=?,name=?,market=?,currency=?,multiplier=?,specs=?
                            WHERE id=?""",
                (*values, key),
            )
            return key

    @contextmanager
    def using(self, conn):
        if conn is None:
            with self.db.write() as connection:
                yield connection
        else:
            yield conn

    def trade(
        self, account, instrument, direction, risk=None, added=None, source="manual", external=None, conn=None
    ):
        if direction not in {-1, 1} or any(number(v) < 0 for v in (risk, added) if v is not None):
            raise ValueError("方向或风险数据无效")
        with self.using(conn) as db:
            asset = get(db, "SELECT * FROM instruments WHERE id=?", (instrument,))
            factor = number(asset["multiplier"]) * number(json.loads(asset["specs"]).get("size") or 1)
            key = db.execute(
                """INSERT INTO trades(account_id,instrument_id,direction,created,factor,currency,
                              initial_risk,added_risk,source,external_id) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (
                    account,
                    instrument,
                    direction,
                    now(),
                    str(factor),
                    asset["currency"],
                    str(number(risk)) if risk is not None else None,
                    str(number(added)) if added is not None else None,
                    source,
                    external,
                ),
            ).lastrowid
        if conn is None:
            self.emit("trade_created", id=key)
        return key

    def details(self, trade, conn=None):
        if conn is None:
            with self.db.read() as connection:
                return self.details(trade, connection)
        record = get(conn, "SELECT * FROM trades WHERE id=?", (trade,))
        legs = rows(conn.execute("SELECT * FROM executions WHERE trade_id=? ORDER BY timestamp,id", (trade,)))
        for leg in legs:
            leg["manual_slippage"] = leg["execution_type"].endswith("|手动滑点")
        return record, legs

    def recalculate(self, key, conn):
        record, legs = self.details(key, conn)
        review = conn.execute("SELECT fields FROM reviews WHERE trade_id=? AND stage=2", (key,)).fetchone()
        plan = json.loads(review[0]) if review else {}
        risk, reward = planned_risk(
            record["direction"],
            record["factor"],
            *(plan.get(name) for name in ("目标开仓价格", "预设止损", "预设止盈", "计划仓位")),
        )
        effective = number(record["initial_risk"] or 0) or risk
        result, _ = calculate(legs, record["direction"], record["factor"], effective, record["added_risk"])
        value = {**result.payload(), "risk": effective, "planned_ratio": reward}
        conn.execute("UPDATE trades SET closed=?,result=? WHERE id=?", (result.closed, packed(value), key))
        return record["closed"], result.closed

    def execution(self, trade, data, key=None, conn=None):
        dtype = data.get("execution_type") or ("开仓" if data["side"] == "open" else "主动平仓")
        dtype = dtype.removesuffix("|手动滑点")
        if data.get("manual_slippage"):
            dtype += "|手动滑点"
        money = [
            str(number(data.get(k) or 0))
            for k in ("qty", "price", "fee", "spread", "slippage", "swap", "adjustment")
        ]
        optional = [
            str(number(data[k])) if data.get(k) not in ("", None) else None
            for k in ("stop", "target", "reference")
        ]
        if any(number(v) <= 0 for v in optional if v is not None) or number(money[3]) < 0:
            raise ValueError("止盈、止损及参考价必须为正，点差成本不得为负")
        if optional[2] is None and data["side"] == "close":
            if dtype in {"止损", "止损出场"}:
                optional[2] = optional[0]
            elif dtype in {"止盈", "止盈出场"}:
                optional[2] = optional[1]
        external_pnl = data.get("platform_pnl")
        values = (
            utc(data["timestamp"]),
            data["side"],
            *money,
            *optional,
            dtype,
            data.get("notes", ""),
            data.get("external_id"),
            data.get("source", "manual"),
            str(number(external_pnl)) if external_pnl not in (None, "") else None,
        )
        with self.using(conn) as db:
            if key is None:
                db.execute(
                    "INSERT INTO executions VALUES(NULL,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (trade, *values),
                )
                event = "execution_added"
            else:
                cursor = db.execute(
                    """UPDATE executions SET timestamp=?,side=?,qty=?,price=?,fee=?,spread=?,
                  slippage=?,swap=?,adjustment=?,stop=?,target=?,reference=?,execution_type=?,notes=?,
                  external_id=?,source=?,platform_pnl=? WHERE id=? AND trade_id=?""",
                    (*values, key, trade),
                )
                if not cursor.rowcount:
                    raise ValueError("成交不存在")
                event = "trade_updated"
            previous, closed = self.recalculate(trade, db)
        if conn is None:
            self.emit(event, id=trade)
            if closed and not previous:
                self.emit("trade_closed", id=trade)

    def remove_execution(self, trade, leg):
        with self.db.write() as conn:
            conn.execute("DELETE FROM executions WHERE id=? AND trade_id=?", (leg, trade))
            self.recalculate(trade, conn)
        self.emit("trade_updated", id=trade)

    def set_risk(self, trade, risk, added):
        values = [str(number(v)) if v not in ("", None) else None for v in (risk, added)]
        if any(number(v) < 0 for v in values if v is not None):
            raise ValueError("风险金额不能为负")
        with self.db.write() as conn:
            conn.execute("UPDATE trades SET initial_risk=?,added_risk=? WHERE id=?", (*values, trade))
            self.recalculate(trade, conn)
        self.emit("trade_updated", id=trade)

    def delete(self, trade, deleted=True):
        with self.db.write() as conn:
            conn.execute("UPDATE trades SET deleted=? WHERE id=?", (int(deleted), trade))
        self.emit("trade_deleted" if deleted else "trade_updated", id=trade)

    def review(self, trade, stage, data):
        if set(data) - set(STAGES[stage]):
            raise ValueError("复盘字段无效")
        for key in ("事前评级", "事后评级"):
            if data.get(key) and data[key] not in tuple("ABCDEFG"):
                raise ValueError("评级必须在 A–G 之间")
        for key in ("目标开仓价格", "预设止损", "预设止盈", "计划仓位"):
            if data.get(key) and number(data[key]) <= 0:
                raise ValueError(f"{key}必须为正")
        score = data.get("执行评分")
        if score and not 1 <= number(score) <= 10:
            raise ValueError("执行评分必须在 1–10 之间")
        with self.db.write() as conn:
            conn.execute(
                """INSERT INTO reviews VALUES (?,?,?) ON CONFLICT(trade_id,stage)
                            DO UPDATE SET fields=excluded.fields""",
                (trade, stage, packed(data)),
            )
            if stage == 2:
                self.recalculate(trade, conn)
        self.emit("trade_updated", id=trade)

    def reviews(self, trade):
        with self.db.read() as conn:
            return {
                stage: json.loads(fields)
                for stage, fields in conn.execute(
                    "SELECT stage,fields FROM reviews WHERE trade_id=?", (trade,)
                )
            }

    def mark(self, trade, price=None, timestamp=None):
        if price is None:
            with self.db.read() as conn:
                result = rows(conn.execute("SELECT * FROM marks WHERE trade_id=?", (trade,)))
            return result[0] if result else {}
        price, timestamp = number(price), utc(timestamp)
        with self.db.write() as conn:
            record, legs = self.details(trade, conn)
            result = json.loads(record["result"])
            if not legs or not number(result["qty"]) or record["deleted"]:
                raise ValueError("标价只能用于仍有持仓的交易")
            if timestamp < legs[-1]["timestamp"] or timestamp > now():
                raise FieldError("timestamp", "标记时间应不早于最新成交，也不能晚于现在")
            if price <= 0:
                raise ValueError("估值价格必须为正")
            conn.execute(
                """INSERT INTO marks VALUES(?,?,?)
                         ON CONFLICT(trade_id) DO UPDATE SET price=excluded.price,timestamp=excluded.timestamp""",
                (trade, str(price), timestamp),
            )
        self.emit("trade_updated", id=trade)

    def setting(self, key, default=None, *, value=None):
        if value is not None:
            with self.db.write() as conn:
                conn.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (key, packed(value)))
            return value
        with self.db.read() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
            return json.loads(row[0]) if row else default

    def rate(self, source, target):
        if source == target:
            return Decimal(1)
        rates = self.setting("rates", {})
        direct = rates.get(f"{source}/{target}")
        inverse = rates.get(f"{target}/{source}")
        rate = number(direct) if direct else (Decimal(1) / number(inverse) if inverse else ZERO)
        if rate <= 0:
            raise ValueError(f"缺少有效汇率 {source}/{target}")
        return rate

    def cash(self, account, timestamp, kind, amount, notes="", recipient=None, incoming=None):
        amount = number(amount)
        timestamp = utc(timestamp)
        if kind in {"入金", "出金", "划转"} and amount <= 0:
            raise FieldError("amount", "请以正数输入入金、出金或转出金额")
        if kind not in {"入金", "出金", "划转", "利息", "分红", "其他"}:
            raise ValueError("资金类型无效")
        with self.db.write() as conn:
            if kind != "划转":
                conn.execute(
                    "INSERT INTO cash VALUES(NULL,?,?,?,?,NULL,?)",
                    (account, timestamp, kind, str(-amount if kind == "出金" else amount), notes),
                )
                return
            if recipient == account or recipient is None:
                raise FieldError("recipient", "请指定另一收款账户")
            source = get(conn, "SELECT currency FROM accounts WHERE id=?", (account,))["currency"]
            target = get(conn, "SELECT currency FROM accounts WHERE id=?", (recipient,))["currency"]
            received = number(incoming) if incoming not in (None, "") else amount * self.rate(source, target)
            if received <= 0 or (source == target and received != amount):
                raise FieldError("incoming", "到账金额无效")
            transfer = uuid4().hex
            conn.executemany(
                "INSERT INTO cash VALUES(NULL,?,?,?,?,?,?)",
                [
                    (account, timestamp, kind, str(-amount), transfer, notes),
                    (recipient, timestamp, kind, str(received), transfer, notes),
                ],
            )

    def trades(self, account, search="", status="active", offset=0, limit=100):
        clauses = {
            "active": "t.deleted=0",
            "closed": "t.deleted=0 AND t.closed IS NOT NULL",
            "open": "t.deleted=0 AND t.closed IS NULL",
            "deleted": "t.deleted=1",
        }
        with self.db.read() as conn:
            return rows(
                conn.execute(
                    f"""SELECT t.*,i.code,i.market FROM trades t JOIN instruments i
              ON i.id=t.instrument_id WHERE t.account_id=? AND {clauses[status]}
              AND (i.code LIKE ? OR CAST(t.id AS TEXT)=?) ORDER BY t.id DESC LIMIT ? OFFSET ?""",
                    (account, f"%{search}%", search, limit, offset),
                )
            )
