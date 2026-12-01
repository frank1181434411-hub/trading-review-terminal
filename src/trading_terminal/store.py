import json
import logging
from collections import defaultdict
from contextlib import contextmanager
from datetime import date, time
from decimal import Decimal
from uuid import uuid4
from zoneinfo import ZoneInfo

from .accounting import configured_costs, currency_code, dated_rate, market_day, monetary_cost, opening_equity
from .finance import ZERO, calculate, number, planned_risk
from .instrument_terms import contract_factor, positive_field, validate_specs
from .review_fields import STAGES
from .numeric import FieldError
from .paths import WorkspacePaths
from .timebase import in_zone, known_legacy_ms, now as now, project_instants, utc as utc, utc_ms


def packed(value):
    return json.dumps(value, ensure_ascii=False, default=str)


def rows(cursor):
    keys = [column[0] for column in cursor.description]
    return [project_instants(dict(zip(keys, row))) for row in cursor]


def get(conn, statement, params=()):
    result = rows(conn.execute(statement, params))
    if not result:
        raise ValueError("记录不存在")
    return result[0]


class Store:
    def __init__(self, database, root, *, clock=None):
        self.db = database
        self.paths = WorkspacePaths(root)
        self.root = self.paths.root
        self.events = defaultdict(list)
        self.timestamp = (lambda: utc(clock.utcnow())) if clock else now

    def directory(self, key, *, create=False):
        path = self.paths.resolve(self.setting(key) or key)
        if create:
            path.mkdir(parents=True, exist_ok=True)
        return path

    def time_issues(self):
        with self.db.read() as conn:
            return rows(
                conn.execute("SELECT * FROM legacy_time_issues ORDER BY table_name,column_name,record_key")
            )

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

    def account_profile(self, key):
        return self.setting(f"account-profile/{key}", {}) if key is not None else {}

    def account(
        self,
        name,
        kind,
        initial,
        currency,
        zone,
        platform="",
        fee=0,
        risk=0,
        notes="",
        key=None,
        *,
        profile=None,
    ):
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
            str(number(fee or 0)),
            str(number(risk or 0)),
            notes,
        )
        with self.db.write() as conn:
            if conn.execute(
                "SELECT 1 FROM accounts WHERE name=? AND id IS NOT ?", (name.strip(), key)
            ).fetchone():
                raise FieldError("name", "账户名称已存在")
            if key is None:
                created = self.timestamp()
                key = conn.execute(
                    """INSERT INTO accounts(name,kind,initial,currency,zone,platform,fee,risk,notes,created,created_utc_ms)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                    (*values, created, utc_ms(created)),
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
                current = conn.execute("SELECT initial,zone FROM accounts WHERE id=?", (key,)).fetchone()
                if number(current[0]) != number(initial) or current[1] != zone:
                    conn.execute("DELETE FROM daily_equity WHERE account_id=?", (key,))
                conn.execute(
                    """UPDATE accounts SET name=?,kind=?,initial=?,currency=?,zone=?,
                               platform=?,fee=?,risk=?,notes=? WHERE id=?""",
                    (*values, key),
                )
                event = "account_changed"
            if profile is not None:
                identity = f"account-profile/{key}"
                previous = conn.execute("SELECT value FROM settings WHERE key=?", (identity,)).fetchone()
                data = json.loads(previous[0]) if previous else {}
                conn.execute(
                    "INSERT OR REPLACE INTO settings VALUES(?,?)", (identity, packed({**data, **profile}))
                )
        self.emit(event, id=key)
        return key

    def instrument(self, code, name, market, currency, multiplier, specs=None, key=None):
        code = code.strip().upper()
        currency = currency.strip().upper()
        multiplier = positive_field("multiplier", multiplier)
        if not code:
            raise FieldError("code", "品种代码不能为空")
        if not name.strip():
            raise FieldError("name", "品种名称不能为空")
        if not market:
            raise FieldError("market", "市场类别不能为空")
        try:
            currency_code(currency)
        except ValueError as exc:
            raise FieldError("currency", str(exc)) from exc
        specs = dict(specs or {})
        if specs.get("quote"):
            try:
                specs["quote"] = currency_code(specs["quote"])
            except ValueError as exc:
                raise FieldError("quote", str(exc)) from exc
        if specs.get("zone"):
            try:
                ZoneInfo(specs["zone"])
            except (ValueError, KeyError) as exc:
                raise FieldError("zone", "请选择有效 IANA 时区") from exc
        if specs.get("night_start"):
            try:
                time.fromisoformat(specs["night_start"])
                if specs.get("night_end"):
                    time.fromisoformat(specs["night_end"])
                import exchange_calendars

                exchange_calendars.get_calendar(specs["calendar"])
            except (ValueError, KeyError) as exc:
                raise FieldError("night_start", "请输入有效夜盘开始时间和交易所日历") from exc
        for field in (
            "fee_per_execution",
            "commission_per_unit",
            "tax_on_close",
            "close_today_fee",
            "close_prior_fee",
        ):
            if specs.get(field) not in (None, ""):
                specs[field] = str(number(specs[field]))
        with self.db.write() as conn:
            if conn.execute("SELECT 1 FROM instruments WHERE code=? AND id IS NOT ?", (code, key)).fetchone():
                raise FieldError("code", "品种代码已存在，可编辑原品种或使用不同代码")
            previous = (
                get(conn, "SELECT specs FROM instruments WHERE id=?", (key,)) if key is not None else None
            )
            specs = validate_specs(specs, json.loads(previous["specs"]) if previous else None)
            contract_factor(multiplier, specs.get("size"))
            values = (code, name.strip(), market, currency, str(multiplier), packed(specs))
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
        self,
        account,
        instrument,
        direction,
        risk=None,
        added=None,
        source="manual",
        external=None,
        conn=None,
        *,
        disposition="正常",
        requested_qty=None,
        opening_equity_value=None,
    ):
        self.validate_disposition(disposition, requested_qty)
        if opening_equity_value not in (None, ""):
            opening_equity_value = str(number(opening_equity_value))
        else:
            opening_equity_value = None
        if direction not in {-1, 1} or any(number(v) < 0 for v in (risk, added) if v is not None):
            raise ValueError("方向或风险数据无效")
        with self.using(conn) as db:
            asset = get(db, "SELECT * FROM instruments WHERE id=?", (instrument,))
            factor = contract_factor(asset["multiplier"], json.loads(asset["specs"]).get("size"))
            created = self.timestamp()
            key = db.execute(
                """INSERT INTO trades(account_id,instrument_id,direction,created,factor,currency,
                              initial_risk,added_risk,source,external_id,disposition,requested_qty,opening_equity,created_utc_ms)
                              VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    account,
                    instrument,
                    direction,
                    created,
                    str(factor),
                    asset["currency"],
                    str(number(risk)) if risk is not None else None,
                    str(number(added)) if added is not None else None,
                    source,
                    external,
                    disposition,
                    str(number(requested_qty)) if requested_qty not in (None, "") else None,
                    opening_equity_value,
                    utc_ms(created),
                ),
            ).lastrowid
        if conn is None:
            self.emit("trade_created", id=key)
        return key

    @staticmethod
    def validate_disposition(disposition, qty):
        if disposition not in {"正常", "已撤单", "观察未成交"}:
            raise FieldError("disposition", "订单状态无效")
        if qty not in (None, "") and number(qty) <= 0:
            raise FieldError("requested_qty", "计划成交数量须为正")

    def set_disposition(self, trade, disposition, requested_qty=None):
        self.validate_disposition(disposition, requested_qty)
        with self.db.write() as conn:
            conn.execute(
                "UPDATE trades SET disposition=?,requested_qty=? WHERE id=?",
                (disposition, str(number(requested_qty)) if requested_qty not in (None, "") else None, trade),
            )
        self.emit("trade_updated", id=trade)

    def set_opening_equity(self, trade, value):
        value = number(value)
        with self.db.write() as conn:
            cursor = conn.execute(
                "UPDATE trades SET opening_equity=? WHERE id=? AND opening_equity IS NULL",
                (str(value), trade),
            )
            if not cursor.rowcount:
                raise FieldError("opening_equity", "开仓净值基准已经固定")
        self.emit("trade_updated", id=trade)

    def details(self, trade, conn=None):
        if conn is None:
            with self.db.read() as connection:
                return self.details(trade, connection)
        record = get(conn, "SELECT * FROM trades WHERE id=?", (trade,))
        legs = rows(
            conn.execute("SELECT * FROM executions WHERE trade_id=? ORDER BY timestamp_utc_ms,id", (trade,))
        )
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
        effective = number(record["locked_risk"] or record["initial_risk"] or 0) or risk
        try:
            for leg in legs:
                utc_ms(leg["timestamp"])
        except FieldError as exc:
            raise FieldError("timestamp", "该主单含未确认的历史时区，请先更正历史时间") from exc
        result, _ = calculate(legs, record["direction"], record["factor"], effective, record["added_risk"])
        value = {**result.payload(), "risk": effective, "planned_ratio": reward}
        equity = record["opening_equity"]
        basis_time = record["basis_time"]
        if result.opened and not basis_time:
            equity = equity if equity is not None else opening_equity(conn, record, result.opened, self.rate)
            basis_time = result.opened
        locked = record["locked_risk"] or (str(effective) if result.opened and effective else None)
        conn.execute(
            """UPDATE trades SET closed=?,result=?,locked_risk=?,opening_equity=?,basis_time=?,
               closed_utc_ms=?,basis_time_utc_ms=? WHERE id=?""",
            (
                result.closed,
                packed(value),
                locked,
                str(equity) if equity is not None else None,
                basis_time,
                utc_ms(result.closed) if result.closed else None,
                known_legacy_ms(basis_time),
                key,
            ),
        )
        return record["closed"], result.closed

    def execution(self, trade, data, key=None, conn=None):
        dtype = data.get("execution_type") or ("开仓" if data["side"] == "open" else "主动平仓")
        dtype = dtype.removesuffix("|手动滑点")
        plain_type = dtype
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
            if plain_type in {"止损", "止损出场"}:
                optional[2] = optional[0]
            elif plain_type in {"止盈", "止盈出场"}:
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
            auto = data.get("source", "manual") == "manual" and any(
                data.get(k) in (None, "") for k in ("fee", "commission", "tax")
            )
            alternate = any(data.get(k + "_unit", "money") != "money" for k in ("spread", "slippage"))
            if auto or alternate:
                terms = get(
                    db,
                    """SELECT i.specs,t.factor,a.fee,a.zone FROM trades t JOIN instruments i ON i.id=t.instrument_id
                    JOIN accounts a ON a.id=t.account_id WHERE t.id=?""",
                    (trade,),
                )
                specs = json.loads(terms["specs"])
            if alternate:
                converted = list(values)
                for field, index in (("spread", 5), ("slippage", 6)):
                    try:
                        converted[index] = str(
                            monetary_cost(
                                data.get(field),
                                data.get(field + "_unit", "money"),
                                data["qty"],
                                terms["factor"],
                                specs.get("price_point"),
                            )
                        )
                    except ValueError as exc:
                        raise FieldError(field, str(exc)) from exc
                values = tuple(converted)
            if auto:
                earlier = rows(
                    db.execute(
                        """SELECT * FROM executions WHERE trade_id=?
                    AND (timestamp_utc_ms<? OR (timestamp_utc_ms=? AND id<?)) AND id IS NOT ?
                    ORDER BY timestamp_utc_ms,id""",
                        (trade, utc_ms(values[0]), utc_ms(values[0]), key or 2**63 - 1, key),
                    )
                )
                zone = ZoneInfo(terms["zone"])
                defaults = configured_costs(
                    specs,
                    terms["fee"],
                    {**data, "timestamp": values[0]},
                    terms["factor"],
                    earlier,
                    lambda stamp: market_day(stamp, zone, specs),
                )
            else:
                defaults = dict.fromkeys(("fee", "tax", "commission"), 0)
            charges = tuple(
                str(number(data[k] if data.get(k) not in (None, "") else defaults[k]))
                for k in ("fee", "tax", "commission")
            )
            values = (*values[:4], charges[0], *values[5:])
            if key is None:
                db.execute(
                    """INSERT INTO executions(trade_id,timestamp,side,qty,price,fee,spread,slippage,swap,adjustment,
                    stop,target,reference,execution_type,notes,external_id,source,platform_pnl,tax,commission,timestamp_utc_ms)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (trade, *values, *charges[1:], utc_ms(values[0])),
                )
                event = "execution_added"
            else:
                cursor = db.execute(
                    """UPDATE executions SET timestamp=?,side=?,qty=?,price=?,fee=?,spread=?,
                  slippage=?,swap=?,adjustment=?,stop=?,target=?,reference=?,execution_type=?,notes=?,
                  external_id=?,source=?,platform_pnl=?,tax=?,commission=?,timestamp_utc_ms=? WHERE id=? AND trade_id=?""",
                    (*values, *charges[1:], utc_ms(values[0]), key, trade),
                )
                if not cursor.rowcount:
                    raise ValueError("成交不存在")
                event = "trade_updated"
            try:
                previous, closed = self.recalculate(trade, db)
            except ValueError as exc:
                if "平仓数量" in str(exc):
                    raise FieldError("qty", str(exc)) from exc
                raise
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
            conn.execute(
                """UPDATE trades SET initial_risk=CASE WHEN locked_risk IS NULL THEN ? ELSE initial_risk END,
                         added_risk=? WHERE id=?""",
                (*values, trade),
            )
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
            if utc_ms(timestamp) < utc_ms(legs[-1]["timestamp"]) or utc_ms(timestamp) > utc_ms(
                self.timestamp()
            ):
                raise FieldError("timestamp", "标记时间应不早于最新成交，也不能晚于现在")
            if price <= 0:
                raise ValueError("估值价格必须为正")
            instant = utc_ms(timestamp)
            conn.execute(
                "INSERT OR REPLACE INTO mark_history(trade_id,timestamp,price,timestamp_utc_ms) VALUES(?,?,?,?)",
                (trade, timestamp, str(price), instant),
            )
            conn.execute(
                """INSERT INTO marks(trade_id,price,timestamp,timestamp_utc_ms) VALUES(?,?,?,?)
                         ON CONFLICT(trade_id) DO UPDATE SET price=excluded.price,timestamp=excluded.timestamp,
                         timestamp_utc_ms=excluded.timestamp_utc_ms
                         WHERE marks.timestamp_utc_ms IS NULL OR excluded.timestamp_utc_ms>=marks.timestamp_utc_ms""",
                (trade, str(price), timestamp, instant),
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

    def save_rate(self, source, target, day, rate, provenance):
        source, target = currency_code(source), currency_code(target)
        day = date.fromisoformat(day) if isinstance(day, str) else day
        rate = number(rate)
        if source == target or rate <= 0 or not provenance.strip():
            raise ValueError("汇率须为不同币种、正数并填写来源")
        with self.db.write() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO fx_rates VALUES(?,?,?,?,?)",
                (source, target, day.isoformat(), str(rate), provenance.strip()),
            )

    def rate(self, source, target, day=None, *, conn=None):
        if source == target:
            return Decimal(1)
        if conn is None:
            with self.db.read() as db:
                return self.rate(source, target, day, conn=db)
        historical = dated_rate(conn, source, target, day)
        if historical is not None:
            return historical
        row = conn.execute("SELECT value FROM settings WHERE key='rates'").fetchone()
        rates = json.loads(row[0]) if row else {}
        direct = rates.get(f"{source}/{target}")
        inverse = rates.get(f"{target}/{source}")
        inverse = number(inverse) if inverse else ZERO
        rate = number(direct) if direct else (Decimal(1) / inverse if inverse > 0 else ZERO)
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
                    """INSERT INTO cash(account_id,timestamp,kind,amount,transfer,notes,timestamp_utc_ms)
                         VALUES(?,?,?,?,NULL,?,?)""",
                    (
                        account,
                        timestamp,
                        kind,
                        str(-amount if kind == "出金" else amount),
                        notes,
                        utc_ms(timestamp),
                    ),
                )
                return
            if recipient == account or recipient is None:
                raise FieldError("recipient", "请指定另一收款账户")
            origin = get(conn, "SELECT currency,zone FROM accounts WHERE id=?", (account,))
            source = origin["currency"]
            target = get(conn, "SELECT currency FROM accounts WHERE id=?", (recipient,))["currency"]
            rate_day = in_zone(timestamp, origin["zone"]).date()
            received = (
                number(incoming)
                if incoming not in (None, "")
                else amount * self.rate(source, target, rate_day, conn=conn)
            )
            if received <= 0 or (source == target and received != amount):
                raise FieldError("incoming", "到账金额无效")
            transfer = uuid4().hex
            conn.executemany(
                """INSERT INTO cash(account_id,timestamp,kind,amount,transfer,notes,timestamp_utc_ms)
                     VALUES(?,?,?,?,?,?,?)""",
                [
                    (account, timestamp, kind, str(-amount), transfer, notes, utc_ms(timestamp)),
                    (recipient, timestamp, kind, str(received), transfer, notes, utc_ms(timestamp)),
                ],
            )

    def trades(self, account, search="", status="active", offset=0, limit=100):
        clauses = {
            "active": "t.deleted=0",
            "closed": "t.deleted=0 AND t.closed IS NOT NULL",
            "open": (
                "t.deleted=0 AND t.closed IS NULL AND "
                "EXISTS (SELECT 1 FROM executions e WHERE e.trade_id=t.id)"
            ),
            "incomplete": "t.deleted=0 AND t.closed IS NULL",
            "unfilled": "t.deleted=0 AND t.closed IS NULL AND NOT EXISTS (SELECT 1 FROM executions e WHERE e.trade_id=t.id)",
            "deleted": "t.deleted=1",
        }
        with self.db.read() as conn:
            return rows(
                conn.execute(
                    f"""SELECT t.*,i.code,i.market,i.specs FROM trades t JOIN instruments i
              ON i.id=t.instrument_id WHERE t.account_id=? AND {clauses[status]}
              AND (i.code LIKE ? OR CAST(t.id AS TEXT)=?) ORDER BY t.id DESC LIMIT ? OFFSET ?""",
                    (account, f"%{search}%", search, limit, offset),
                )
            )
