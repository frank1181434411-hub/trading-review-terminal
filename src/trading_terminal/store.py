import json
import logging
from collections import defaultdict
from contextlib import contextmanager
from datetime import date, time
from decimal import Decimal
from uuid import uuid4
from zoneinfo import ZoneInfo

from .accounting import configured_costs, currency_code, dated_rate, market_day, monetary_cost, opening_equity
from .daily_valuations import DailyBook
from .execution_terms import booked_rate, contract, historical_fx, snapshot, validated_fx
from .finance import ZERO, number, planned_risk, post_executions, rounded, set_risk_ratios
from .ledger_finance import AccountLedger, maximum_exposure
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
        self.daily = DailyBook(self)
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
                basis_changed = (
                    number(current[0]) != number(initial)
                    or current[1] != zone
                    or previous["currency"] != currency
                )
                conn.execute(
                    """UPDATE accounts SET name=?,kind=?,initial=?,currency=?,zone=?,
                               platform=?,fee=?,risk=?,notes=? WHERE id=?""",
                    (*values, key),
                )
                if basis_changed:
                    self.refresh_valuations(conn, key)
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
        rounded(ZERO, specs)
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
            self.audit_finance(conn, trade, "确认开仓净值", None, {"opening_equity": str(value)})
            self.recalculate(trade, conn)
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
            leg["snapshot"] = json.loads(leg["finance_snapshot"]) if leg["finance_snapshot"] else None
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
        effective = number(record["locked_risk"] or 0) or None
        try:
            for leg in legs:
                utc_ms(leg["timestamp"])
        except FieldError as exc:
            raise FieldError("timestamp", "该主单含未确认的历史时区，请先更正历史时间") from exc
        result, postings = post_executions(legs, record["direction"], record["factor"])
        base = conn.execute("SELECT currency FROM accounts WHERE id=?", (record["account_id"],)).fetchone()[0]
        equity = record["opening_equity"]
        basis_time = record["basis_time"]
        if result.opened and not basis_time:
            first = legs[0]
            effective = number(record["initial_risk"] or 0) or None
            if effective is None:
                if risk is None:
                    risk, _ = planned_risk(
                        record["direction"],
                        record["factor"],
                        first["price"],
                        first["stop"],
                        None,
                        first["qty"],
                    )
                fx = booked_rate(first, record["currency"], base)
                quote_fx = (first["snapshot"] or {}).get("quote_fx")
                quote_rate = number(quote_fx["rate"]) if quote_fx else 1
                effective = risk * fx * quote_rate if risk is not None and fx is not None else None
            equity = equity if equity is not None else opening_equity(conn, record, result.opened, self)
            basis_time = result.opened
        stops = rows(
            conn.execute("SELECT * FROM risk_stops WHERE trade_id=? ORDER BY timestamp_utc_ms,id", (key,))
        )
        for stop in stops:
            stop["snapshot"] = json.loads(stop["fx_snapshot"])
        maximum = maximum_exposure(record, legs, postings, stops, effective, base)
        account_amounts = [
            AccountLedger.base_net(record, leg, posting, base)
            for leg, posting in zip(legs, postings, strict=True)
        ]
        account_net = None if None in account_amounts else sum(account_amounts, ZERO)
        changes = []
        for leg, posting, converted in zip(legs, postings, account_amounts, strict=True):
            payload = packed(
                {
                    "gross": posting.gross,
                    "net": posting.net,
                    "account_net": converted,
                    "account_currency": base,
                    "remaining": posting.remaining,
                    "average": posting.average,
                    "platform_difference": posting.platform_difference,
                }
            )
            if leg["finance_result"] != payload:
                changes.append((payload, leg["id"]))
        if changes:
            conn.executemany("UPDATE executions SET finance_result=? WHERE id=?", changes)
        set_risk_ratios(result, account_net, effective, maximum)
        value = {
            **result.payload(),
            "risk": effective,
            "planned_ratio": reward,
            "account_net": account_net,
            "account_currency": base,
            "entry_equity": equity,
        }
        locked = str(effective) if effective is not None else None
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

    def refresh_valuations(self, conn, account, first=None):
        self.daily.rebuild_existing(conn, account, first)
        if first is None:
            conn.execute("DELETE FROM daily_equity WHERE account_id=?", (account,))
        else:
            conn.execute(
                "DELETE FROM daily_equity WHERE account_id=? AND day>=?", (account, first.isoformat())
            )

    def valuation_days_changed(self, conn, account, stamps, *, zone=None, batch=None):
        if not stamps:
            return
        if zone is None:
            zone = conn.execute("SELECT zone FROM accounts WHERE id=?", (account,)).fetchone()[0]
        first = (
            min(in_zone(stamp, zone).date() for stamp in stamps)
            if all(known_legacy_ms(stamp) is not None for stamp in stamps)
            else None
        )
        if batch is None:
            self.refresh_valuations(conn, account, first)
        elif account not in batch:
            batch[account] = first
        elif batch[account] is None or first is None:
            batch[account] = None
        else:
            batch[account] = min(batch[account], first)

    def execution(self, trade, data, key=None, conn=None, *, valuation_changes=None):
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
            previous_leg = (
                get(db, "SELECT * FROM executions WHERE id=? AND trade_id=?", (key, trade)) if key else None
            )
            terms = get(
                db,
                """SELECT t.*,i.specs,i.market,i.multiplier,i.currency AS instrument_currency,
                            a.fee AS account_fee,a.zone AS account_zone,a.currency AS account_currency
                            FROM trades t JOIN instruments i ON i.id=t.instrument_id
                            JOIN accounts a ON a.id=t.account_id WHERE t.id=?""",
                (trade,),
            )
            current_specs = json.loads(terms["specs"])
            fee_names = (
                "fee_per_execution",
                "commission_per_unit",
                "tax_on_close",
                "close_today_fee",
                "close_prior_fee",
            )
            fee_defaults = {
                "account_fee": terms["account_fee"],
                **{name: current_specs[name] for name in fee_names if name in current_specs},
            }
            context = json.loads(terms["finance_terms"]) if terms["finance_terms"] else None
            basis_ms = known_legacy_ms(terms["basis_time"])
            if basis_ms is not None and utc_ms(values[0]) < basis_ms:
                raise FieldError("timestamp", "早于开仓风险基准的成交需要先核实历史数据")
            if not terms["basis_time"] and previous_leg is None and terms["disposition"] != "正常":
                raise ValueError("未成交撤单或观察单需恢复为正常后才能录入成交")
            if context is None and not terms["basis_time"] and not previous_leg and data["side"] == "open":
                contract_terms = contract({**terms, "currency": terms["instrument_currency"]}, current_specs)
                session = {
                    name: current_specs[name]
                    for name in ("zone", "calendar", "night_start", "night_end")
                    if name in current_specs
                }
                context = {"contract": contract_terms, "session": session, "fee_defaults": fee_defaults}
                db.execute(
                    "UPDATE trades SET finance_terms=?,factor=?,currency=? WHERE id=?",
                    (packed(context), contract_terms["factor"], contract_terms["currency"], trade),
                )
            contract_terms = (
                context["contract"] if context else {"factor": terms["factor"], "currency": terms["currency"]}
            )
            saved = (
                json.loads(previous_leg["finance_snapshot"])
                if previous_leg and previous_leg["finance_snapshot"]
                else None
            )
            fee_specs = {
                **(context["session"] if context else {}),
                **(context.get("fee_defaults", fee_defaults) if context else fee_defaults),
            }
            if previous_leg is None:
                saved = snapshot(
                    db,
                    contract_terms,
                    fee_specs,
                    values[0],
                    terms["account_currency"],
                    terms["account_zone"],
                    verified=bool(context and values[-2] == "manual"),
                    provenance="成交录入时配置" if values[-2] == "manual" else "导入时配置，待核实",
                    platform_currency=terms["account_currency"]
                    if data.get("platform_currency") == "account"
                    else currency_code(data["platform_currency"])
                    if data.get("platform_currency")
                    else None,
                )
            elif saved and saved["fx"]["source"] != saved["fx"]["target"]:
                if (
                    in_zone(values[0], saved["account_zone"]).date().isoformat()
                    != saved["fx"]["requested_day"]
                ):
                    raise FieldError("timestamp", "跨币种成交更改记账日期须使用历史参数修正")
            if previous_leg is not None and saved and "platform_currency" in data:
                supplied = data["platform_currency"]
                saved["platform_currency"] = currency_code(supplied) if supplied else None
            if previous_leg is not None and "source" not in data:
                values = (*values[:-3], previous_leg["external_id"], previous_leg["source"], values[-1])
            if (
                previous_leg is not None
                and previous_leg["platform_pnl"] is not None
                and "platform_pnl" not in data
            ):
                values = (*values[:-1], previous_leg["platform_pnl"])
            originals = (saved or {}).get("original_costs", {}).get("amounts", {})
            if previous_leg and any(
                name in data
                and data[name] not in (None, "")
                and number(data[name]) != number(previous_leg[name])
                for name in originals
            ):
                raise ValueError("已有原币凭证的费用须通过历史参数修正")
            quote_fx = (saved or {}).get("quote_fx")
            if quote_fx and quote_fx["rate"] is None:
                raise ValueError("缺少报价币至结算币的历史汇率，无法入账")
            quote_rate = number(quote_fx["rate"]) if quote_fx else 1
            if (
                previous_leg is not None
                and quote_fx
                and in_zone(values[0], saved["account_zone"]).date().isoformat() != quote_fx["requested_day"]
            ):
                raise FieldError("timestamp", "报价币不同于结算币时，更改记账日期须修正历史汇率")
            fee_specs = saved["fees"] if saved else {}
            cost_currency = data.get("cost_currency")
            if cost_currency is not None and previous_leg is None:
                currency = (
                    terms["account_currency"] if cost_currency == "account" else currency_code(cost_currency)
                )
                source = contract_terms["currency"]
                if currency != source:
                    charges_fields = ("fee", "tax", "commission", "swap", "rebate", "adjustment")
                    original = {
                        name: number(data[name])
                        for name in charges_fields
                        if data.get(name) not in (None, "")
                    }
                    fx = historical_fx(db, currency, source, in_zone(values[0], saved["account_zone"]).date())
                    if fx["rate"] is None and any(original.values()):
                        raise ValueError(f"平台费用缺少有效历史汇率 {currency}/{source}")
                    saved["original_costs"] = {**fx, "amounts": original}
                    data = {
                        **data,
                        **{
                            name: str(value * number(fx["rate"])) if value else "0"
                            for name, value in original.items()
                        },
                    }
                    values = (
                        *values[:7],
                        str(number(data.get("swap") or 0)),
                        str(number(data.get("adjustment") or 0)),
                        *values[9:],
                    )
            auto = (
                saved
                and "account_fee" in fee_specs
                and values[-2] == "manual"
                and any(
                    data.get(k) in (None, "") if previous_leg is None else k in data and data[k] in (None, "")
                    for k in ("fee", "commission", "tax")
                )
            )
            alternate = any(data.get(k + "_unit", "money") != "money" for k in ("spread", "slippage"))
            if alternate:
                converted = list(values)
                for field, index in (("spread", 5), ("slippage", 6)):
                    try:
                        converted[index] = str(
                            monetary_cost(
                                data.get(field),
                                data.get(field + "_unit", "money"),
                                data["qty"],
                                contract_terms["factor"],
                                contract_terms.get("point"),
                                contract_terms.get("tick"),
                            )
                            * (quote_rate if data.get(field + "_unit", "money") != "money" else 1)
                        )
                    except ValueError as exc:
                        raise FieldError(field, str(exc)) from exc
                values = tuple(converted)
            if auto:
                earlier = (
                    rows(
                        db.execute(
                            """SELECT * FROM executions WHERE trade_id=?
                    AND (timestamp_utc_ms<? OR (timestamp_utc_ms=? AND id<?)) AND id IS NOT ?
                    ORDER BY timestamp_utc_ms,id""",
                            (trade, utc_ms(values[0]), utc_ms(values[0]), key or 2**63 - 1, key),
                        )
                    )
                    if data["side"] == "close"
                    and any(
                        fee_specs.get(name) not in (None, "")
                        for name in ("close_today_fee", "close_prior_fee")
                    )
                    else []
                )
                zone = ZoneInfo(saved["account_zone"])
                defaults = configured_costs(
                    fee_specs,
                    fee_specs["account_fee"],
                    {**data, "timestamp": values[0]},
                    contract_terms["factor"],
                    earlier,
                    lambda stamp: market_day(stamp, zone, fee_specs),
                )
                defaults["tax"] *= quote_rate
            else:
                defaults = previous_leg or dict.fromkeys(("fee", "tax", "commission"), 0)
            charges = tuple(
                str(
                    number(
                        data[k]
                        if data.get(k) not in (None, "")
                        else previous_leg[k]
                        if previous_leg is not None and k not in data
                        else defaults[k]
                    )
                )
                for k in ("fee", "tax", "commission")
            )
            values = (*values[:4], charges[0], *values[5:])
            rebate = number(
                data.get("rebate") or (previous_leg["rebate"] if previous_leg and "rebate" not in data else 0)
            )
            if rebate < 0:
                raise ValueError("返佣以非负收入入账")
            finance_values = (str(rebate), packed(saved) if saved is not None else None)
            if key is None:
                db.execute(
                    """INSERT INTO executions(trade_id,timestamp,side,qty,price,fee,spread,slippage,swap,adjustment,
                    stop,target,reference,execution_type,notes,external_id,source,platform_pnl,tax,commission,timestamp_utc_ms,rebate,finance_snapshot)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (trade, *values, *charges[1:], utc_ms(values[0]), *finance_values),
                )
                event = "execution_added"
            else:
                cursor = db.execute(
                    """UPDATE executions SET timestamp=?,side=?,qty=?,price=?,fee=?,spread=?,
                  slippage=?,swap=?,adjustment=?,stop=?,target=?,reference=?,execution_type=?,notes=?,
                  external_id=?,source=?,platform_pnl=?,tax=?,commission=?,timestamp_utc_ms=?,rebate=?,finance_snapshot=?
                  WHERE id=? AND trade_id=?""",
                    (*values, *charges[1:], utc_ms(values[0]), *finance_values, key, trade),
                )
                if not cursor.rowcount:
                    raise ValueError("成交不存在")
                event = "trade_updated"
            try:
                previous, closed = self.recalculate(trade, db)
                if previous_leg is not None:
                    after = get(db, "SELECT * FROM executions WHERE id=?", (key,))
                    if after != previous_leg:
                        self.audit_finance(db, trade, "编辑成交", previous_leg, after)
                stamps = [values[0]]
                if previous_leg:
                    stamps.append(previous_leg["timestamp"])
                self.valuation_days_changed(
                    db, terms["account_id"], stamps, zone=terms["account_zone"], batch=valuation_changes
                )
            except ValueError as exc:
                if "平仓数量" in str(exc):
                    raise FieldError("qty", str(exc)) from exc
                raise
        if conn is None:
            self.emit(event, id=trade)
            if closed and not previous:
                self.emit("trade_closed", id=trade)

    def audit_finance(self, conn, trade, reason, before, after):
        conn.execute(
            """INSERT INTO finance_corrections(trade_id,timestamp_utc_ms,reason,previous,revised)
               VALUES(?,?,?,?,?)""",
            (trade, utc_ms(self.timestamp()), reason, packed(before), packed(after)),
        )

    def financial_issues(self):
        with self.db.read() as conn:
            return rows(conn.execute("SELECT * FROM financial_verification_issues ORDER BY table_name,id"))

    def financial_audit(self, trade):
        with self.db.read() as conn:
            return rows(
                conn.execute("SELECT * FROM finance_corrections WHERE trade_id=? ORDER BY id", (trade,))
            )

    def correct_financial_parameters(
        self,
        trade,
        *,
        authorized=False,
        reason="",
        terms=None,
        fx=None,
        charges=None,
        timestamps=None,
        quote_fx=None,
        basis=None,
        provenance=None,
    ):
        """Apply explicit historical evidence. Mapping keys in fx/charges/timestamps are execution IDs."""
        if authorized is not True or not reason.strip():
            raise ValueError("修正历史参数需要明确授权并填写理由")
        if all(item is None for item in (terms, fx, charges, timestamps, quote_fx, basis)):
            raise ValueError("请指定要修正的历史参数")
        with self.db.write() as conn:
            record, legs = self.details(trade, conn)
            context = json.loads(record["finance_terms"]) if record["finance_terms"] else None
            prior_contract = context["contract"] if context else {}
            ids = {leg["id"] for leg in legs}
            invalid = set().union(*(mapping or {} for mapping in (fx, charges, timestamps, quote_fx))) - ids
            if not ids or invalid:
                raise ValueError("主单无成交或指定成交不存在")
            target = get(conn, "SELECT currency,zone FROM accounts WHERE id=?", (record["account_id"],))
            if terms is not None:
                if not provenance or not provenance.strip():
                    raise ValueError("确认历史合约规格须提供凭证来源")
                corrected = {**prior_contract, **terms}
                currency = currency_code(corrected.get("currency", record["currency"]))
                multiplier = positive_field("multiplier", corrected.get("multiplier"))
                size = positive_field("size", corrected.get("size"))
                for name in ("tick", "point"):
                    if corrected.get(name) not in (None, ""):
                        corrected[name] = str(positive_field(name, corrected[name]))
                if corrected.get("quote"):
                    corrected["quote"] = currency_code(corrected["quote"])
                corrected.update(
                    multiplier=str(multiplier),
                    size=str(size),
                    currency=currency,
                    factor=str(contract_factor(multiplier, size)),
                )
                rounded(ZERO, corrected)
                context = {**(context or {"session": {}}), "contract": corrected}
                conn.execute(
                    "UPDATE trades SET finance_terms=?,factor=?,currency=? WHERE id=?",
                    (packed(context), corrected["factor"], currency, trade),
                )
            else:
                corrected = prior_contract or {"currency": record["currency"], "factor": record["factor"]}
            for leg in legs:
                key = leg["id"]
                if terms is None and not any(
                    key in mapping for mapping in (fx or {}, charges or {}, timestamps or {}, quote_fx or {})
                ):
                    continue
                raw = leg["snapshot"]
                zone = raw["account_zone"] if raw else target["zone"]
                stamp = utc((timestamps or {}).get(key, leg["timestamp"]))
                if raw is None:
                    raw = {"verified": False, "fees": {}, "platform_currency": None, "account_zone": zone}
                saved_fx = raw.get("fx") or {}
                day = in_zone(stamp, zone).date().isoformat()
                source = corrected["currency"]
                if key in (fx or {}) or source == target["currency"]:
                    saved_fx = validated_fx((fx or {}).get(key, {}), source, target["currency"], day)
                elif (saved_fx.get("source"), saved_fx.get("target"), saved_fx.get("requested_day")) != (
                    source,
                    target["currency"],
                    day,
                ):
                    saved_fx = {
                        "source": source,
                        "target": target["currency"],
                        "requested_day": day,
                        "rate": None,
                    }
                quote = corrected.get("quote") or source
                saved_quote = raw.get("quote_fx") or {}
                if quote == source:
                    saved_quote = None
                elif key in (quote_fx or {}):
                    saved_quote = validated_fx(quote_fx[key], quote, source, day)
                elif (
                    saved_quote.get("source"),
                    saved_quote.get("target"),
                    saved_quote.get("requested_day"),
                ) != (quote, source, day):
                    raise ValueError("报价币修正需要提供该笔成交的历史换汇凭证")
                raw = {**raw, "contract": corrected, "fx": saved_fx, "quote_fx": saved_quote}
                if raw.get("original_costs"):
                    if source != (leg["snapshot"] or {}).get("contract", {}).get("currency"):
                        raise ValueError("有平台原币费用的成交暂不能修正结算币种")
                    affected = (charges or {}).get(key, {})
                    original = raw["original_costs"]
                    raw["original_costs"] = {
                        **original,
                        "amounts": {
                            name: value for name, value in original["amounts"].items() if name not in affected
                        },
                    }
                if terms is not None:
                    raw.update(verified=True, provenance=provenance.strip())
                monetary = charges.get(key, {}) if charges else {}
                names = ("fee", "tax", "commission", "swap", "rebate", "adjustment")
                if set(monetary) - set(names):
                    raise ValueError("历史费用字段无效")
                values = [str(number(monetary.get(name, leg[name]))) for name in names]
                if number(values[4]) < 0:
                    raise ValueError("返佣以非负收入入账")
                conn.execute(
                    """UPDATE executions SET fee=?,tax=?,commission=?,swap=?,rebate=?,adjustment=?,
                       timestamp=?,timestamp_utc_ms=?,finance_snapshot=? WHERE id=?""",
                    (*values, stamp, utc_ms(stamp), packed(raw), key),
                )
            if basis is not None:
                if not set(basis) <= {"initial_risk", "opening_equity"}:
                    raise ValueError("风险或净值修正字段无效")
                initial = basis.get("initial_risk", record["locked_risk"])
                equity = basis.get("opening_equity", record["opening_equity"])
                initial = number(initial) if initial is not None else None
                equity = number(equity) if equity is not None else None
                if initial is not None and initial <= 0:
                    raise ValueError("Initial 1R 必须为正")
                conn.execute(
                    "UPDATE trades SET initial_risk=?,locked_risk=?,opening_equity=? WHERE id=?",
                    (
                        None if initial is None else str(initial),
                        None if initial is None else str(initial),
                        None if equity is None else str(equity),
                        trade,
                    ),
                )
            self.recalculate(trade, conn)
            self.audit_finance(
                conn,
                trade,
                reason.strip(),
                dict(zip(("trade", "executions"), (record, legs))),
                dict(zip(("trade", "executions"), self.details(trade, conn))),
            )
            affected = (
                ids
                if terms is not None
                else set().union(*(mapping or {} for mapping in (fx, charges, timestamps, quote_fx)))
            )
            stamps = [leg["timestamp"] for leg in legs if leg["id"] in affected]
            stamps.extend(utc(stamp) for stamp in (timestamps or {}).values())
            self.valuation_days_changed(conn, record["account_id"], stamps)
        self.emit("trade_updated", id=trade)

    def record_stop(self, trade, timestamp, price=None):
        stamp = utc(timestamp)
        if price is not None and number(price) <= 0:
            raise ValueError("止损必须为正")
        if utc_ms(stamp) > utc_ms(self.timestamp()):
            raise ValueError("止损变更不得晚于当前时间")
        with self.db.write() as conn:
            record, legs = self.details(trade, conn)
            if (
                not legs
                or utc_ms(stamp) < utc_ms(legs[0]["timestamp"])
                or (record["closed"] is not None and utc_ms(stamp) >= utc_ms(record["closed"]))
            ):
                raise ValueError("止损变更须发生在持仓期间")
            account = get(conn, "SELECT currency,zone FROM accounts WHERE id=?", (record["account_id"],))
            day = in_zone(stamp, account["zone"]).date()
            terms = json.loads(record["finance_terms"])["contract"] if record["finance_terms"] else {}
            quote = terms.get("quote") or record["currency"]
            fx = {
                "fx": historical_fx(conn, record["currency"], account["currency"], day),
                "quote_fx": historical_fx(conn, quote, record["currency"], day)
                if quote != record["currency"]
                else None,
            }
            conn.execute(
                "INSERT INTO risk_stops(trade_id,timestamp,timestamp_utc_ms,price,fx_snapshot) VALUES(?,?,?,?,?)",
                (trade, stamp, utc_ms(stamp), str(number(price)) if price is not None else None, packed(fx)),
            )
            self.recalculate(trade, conn)
        self.emit("trade_updated", id=trade)

    def reverse(self, trade, data):
        """Apply one explicit opposite fill, splitting transaction amounts by quantity."""
        with self.db.write() as conn:
            record, legs = self.details(trade, conn)
            live = number(json.loads(record["result"]).get("qty", 0))
            quantity = number(data["qty"])
            if record["deleted"] or not legs or live <= 0 or quantity <= live:
                raise ValueError("反向成交数量必须超过当前未平持仓")
            if utc_ms(data["timestamp"]) < utc_ms(legs[-1]["timestamp"]):
                raise ValueError("反向成交不得早于最近成交")
            closing = {**data, "qty": live, "side": "close", "stop": None, "execution_type": "反向平仓"}
            opening = {
                **data,
                "qty": quantity - live,
                "side": "open",
                "platform_pnl": None,
                "execution_type": "反向开仓",
            }
            amount_fields = ["fee", "tax", "commission", "swap", "rebate", "adjustment"]
            amount_fields.extend(
                field for field in ("spread", "slippage") if data.get(field + "_unit", "money") == "money"
            )
            for field in amount_fields:
                if data.get(field) not in (None, ""):
                    value = number(data[field])
                    closing[field] = value * live / quantity
                    opening[field] = value - closing[field]
            changed = {}
            self.execution(trade, closing, conn=conn, valuation_changes=changed)
            account = get(conn, "SELECT * FROM accounts WHERE id=?", (record["account_id"],))
            local = in_zone(data["timestamp"], account["zone"])
            day_start = utc_ms(local.replace(hour=0, minute=0, second=0, microsecond=0))
            cutoff = utc_ms(data["timestamp"]) + 1
            try:
                balance, floating = AccountLedger(self)._valuation(conn, account, cutoff, day_start)
                equity = balance + floating if balance is not None and floating is not None else None
            except ValueError:
                equity = None
            reverse_trade = self.trade(
                record["account_id"],
                record["instrument_id"],
                -record["direction"],
                conn=conn,
                opening_equity_value=equity,
            )
            self.execution(reverse_trade, opening, conn=conn, valuation_changes=changed)
            for key, start in changed.items():
                self.refresh_valuations(conn, key, start)
        self.emit("trade_closed", id=trade)
        self.emit("trade_created", id=reverse_trade)
        self.emit("execution_added", id=reverse_trade)
        return reverse_trade

    def remove_execution(self, trade, leg):
        with self.db.write() as conn:
            previous = get(conn, "SELECT * FROM executions WHERE id=? AND trade_id=?", (leg, trade))
            conn.execute("DELETE FROM executions WHERE id=? AND trade_id=?", (leg, trade))
            self.recalculate(trade, conn)
            self.audit_finance(conn, trade, "删除成交", previous, None)
            account = get(conn, "SELECT account_id FROM trades WHERE id=?", (trade,))["account_id"]
            self.valuation_days_changed(conn, account, [previous["timestamp"]])
        self.emit("trade_updated", id=trade)

    def set_risk(self, trade, risk, added):
        values = [str(number(v)) if v not in ("", None) else None for v in (risk, added)]
        if any(number(v) < 0 for v in values if v is not None):
            raise ValueError("风险金额不能为负")
        with self.db.write() as conn:
            conn.execute(
                """UPDATE trades SET initial_risk=CASE WHEN basis_time IS NULL THEN ? ELSE initial_risk END,
                         added_risk=? WHERE id=?""",
                (*values, trade),
            )
            self.recalculate(trade, conn)
        self.emit("trade_updated", id=trade)

    def delete(self, trade, deleted=True):
        with self.db.write() as conn:
            conn.execute("UPDATE trades SET deleted=? WHERE id=?", (int(deleted), trade))
            record, legs = self.details(trade, conn)
            self.valuation_days_changed(conn, record["account_id"], [leg["timestamp"] for leg in legs])
        self.emit("trade_deleted" if deleted else "trade_updated", id=trade)

    def review(self, trade, stage, data, *, conn=None, templates=None):
        if stage not in STAGES or set(data) - set(STAGES[stage]):
            raise ValueError("复盘字段无效")
        for key in ("事前评级", "事后评级"):
            if data.get(key) and data[key] not in tuple("ABCDEFG"):
                raise ValueError("评级必须在 A–G 之间")
        for key in ("目标开仓价格", "预设止损", "预设止盈", "计划仓位"):
            if data.get(key) not in (None, "") and number(data[key]) <= 0:
                raise ValueError(f"{key}必须为正")
        score = data.get("执行评分")
        if score not in (None, "") and not 1 <= number(score) <= 10:
            raise ValueError("执行评分必须在 1–10 之间")
        with self.using(conn) as db:
            if templates is None:
                previous = self.reviews(trade, db).get(stage, {})
                templates = {key: previous[key] for key in ("_checklist", "_rating") if key in previous}
            db.execute(
                """INSERT INTO reviews VALUES (?,?,?) ON CONFLICT(trade_id,stage)
                            DO UPDATE SET fields=excluded.fields""",
                (trade, stage, packed({**data, **templates})),
            )
            if stage == 2:
                existing = db.execute(
                    "SELECT finance_terms,basis_time FROM trades WHERE id=?", (trade,)
                ).fetchone()
                if existing[0] or not existing[1]:
                    self.recalculate(trade, db)
        if conn is None:
            self.emit("trade_updated", id=trade)

    def reviews(self, trade, conn=None):
        if conn is None:
            with self.db.read() as db:
                return self.reviews(trade, db)
        return {
            stage: json.loads(fields)
            for stage, fields in conn.execute("SELECT stage,fields FROM reviews WHERE trade_id=?", (trade,))
        }

    def mark(self, trade, price=None, timestamp=None):
        if price is None:
            with self.db.read() as conn:
                result = rows(conn.execute("SELECT * FROM marks WHERE trade_id=?", (trade,)))
            return result[0] if result else {}
        price, timestamp = number(price), utc(timestamp)
        with self.db.write() as conn:
            record, legs = self.details(trade, conn)
            instant = utc_ms(timestamp)
            if instant > utc_ms(self.timestamp()) or any(
                known_legacy_ms(leg["timestamp"]) is None for leg in legs
            ):
                raise FieldError("timestamp", "标记时间不能晚于现在，旧成交需有可信时间")
            earlier = [leg for leg in legs if utc_ms(leg["timestamp"]) <= instant]
            position, _ = post_executions(earlier, record["direction"], record["factor"])
            if not position.qty or record["deleted"]:
                raise FieldError("timestamp", "标记时间必须有未平持仓")
            if price <= 0:
                raise ValueError("估值价格必须为正")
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
            self.valuation_days_changed(conn, record["account_id"], [timestamp])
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
            affected = conn.execute(
                "SELECT DISTINCT account_id FROM daily_valuations WHERE day>=?", (day.isoformat(),)
            ).fetchall()
            for (account,) in affected:
                self.refresh_valuations(conn, account, day)
        self.emit("valuation_changed")

    def rate(self, source, target, day=None, *, conn=None, require_history=False):
        if source == target:
            return Decimal(1)
        if conn is None:
            with self.db.read() as db:
                return self.rate(source, target, day, conn=db, require_history=require_history)
        historical = dated_rate(conn, source, target, day)
        if historical is not None:
            return historical
        if require_history:
            raise ValueError(f"缺少有效历史汇率 {source}/{target}")
        row = conn.execute("SELECT value FROM settings WHERE key='rates'").fetchone()
        rates = json.loads(row[0]) if row else {}
        direct = rates.get(f"{source}/{target}")
        inverse = rates.get(f"{target}/{source}")
        inverse = number(inverse) if inverse else ZERO
        rate = number(direct) if direct else (Decimal(1) / inverse if inverse > 0 else ZERO)
        if rate <= 0:
            raise ValueError(f"缺少有效汇率 {source}/{target}")
        return rate

    def cash(
        self, account, timestamp, kind, amount, notes="", recipient=None, incoming=None, *, currency=None
    ):
        amount = number(amount)
        timestamp = utc(timestamp)
        if kind in {"入金", "出金", "划转"} and amount <= 0:
            raise FieldError("amount", "请以正数输入入金、出金或转出金额")
        if kind not in {"入金", "出金", "划转", "利息", "分红", "其他"}:
            raise ValueError("资金类型无效")
        with self.db.write() as conn:
            origin = get(conn, "SELECT currency,zone FROM accounts WHERE id=?", (account,))
            base = origin["currency"]
            source = currency_code(currency) if currency else base
            day = in_zone(timestamp, origin["zone"]).date()
            transfer = None
            if kind != "划转":
                original = -amount if kind == "出金" else amount
                fx = historical_fx(conn, source, base, day)
                if fx["rate"] is None:
                    raise ValueError(f"缺少有效历史汇率 {source}/{base}")
                entries = [(account, original * number(fx["rate"]), {**fx, "original": original}, day)]
            else:
                if recipient == account or recipient is None or source != base:
                    raise FieldError("recipient", "请指定另一收款账户，转出金额使用付款账户币种")
                target = get(conn, "SELECT currency,zone FROM accounts WHERE id=?", (recipient,))
                fx = historical_fx(conn, base, target["currency"], day)
                if incoming not in (None, ""):
                    received = number(incoming)
                    if received <= 0 or (target["currency"] == base and received != amount):
                        raise FieldError("incoming", "到账金额无效")
                    fx.update(rate=str(received / amount), day=day.isoformat(), provenance="用户确认到账金额")
                elif fx["rate"] is None:
                    raise ValueError(f"缺少有效历史汇率 {base}/{target['currency']}")
                else:
                    received = amount * number(fx["rate"])
                transfer = uuid4().hex
                target_day = in_zone(timestamp, target["zone"]).date()
                entries = [
                    (account, -amount, {**fx, "original": -amount, "role": "out"}, day),
                    (recipient, received, {**fx, "original": amount, "role": "in"}, target_day),
                ]
            for identity, value, evidence, local_day in entries:
                conn.execute(
                    """INSERT INTO cash(account_id,timestamp,kind,amount,transfer,notes,timestamp_utc_ms,fx_snapshot)
                       VALUES(?,?,?,?,?,?,?,?)""",
                    (
                        identity,
                        timestamp,
                        kind,
                        str(value),
                        transfer,
                        notes,
                        utc_ms(timestamp),
                        packed(evidence),
                    ),
                )
                self.refresh_valuations(conn, identity, local_day)
        self.emit("valuation_changed", account=account)

    def change_cash(
        self,
        account,
        key,
        *,
        authorized=False,
        reason="",
        remove=False,
        timestamp=None,
        amount=None,
        currency=None,
        evidence=None,
    ):
        """Correct an individual flow, or revoke both entries of a linked transfer."""
        if authorized is not True or not reason.strip():
            raise ValueError("历史资金更正需要授权及理由")
        with self.db.write() as conn:
            old = get(conn, "SELECT * FROM cash WHERE id=? AND account_id=?", (key, account))
            previous = [old]
            revised = []
            stamp = None
            if old["transfer"]:
                if not remove:
                    raise ValueError("划转需撤销两端后重新登记")
                previous = rows(
                    conn.execute("SELECT * FROM cash WHERE transfer=? ORDER BY id", (old["transfer"],))
                )
            if remove:
                conn.executemany("DELETE FROM cash WHERE id=?", [(row["id"],) for row in previous])
            else:
                acct = get(conn, "SELECT currency,zone FROM accounts WHERE id=?", (account,))
                saved = json.loads(old["fx_snapshot"] or "{}")
                stamp = utc(timestamp if timestamp is not None else old["timestamp"])
                day = in_zone(stamp, acct["zone"]).date()
                source = currency_code(currency) if currency else saved.get("source", acct["currency"])
                original = number(saved.get("original", old["amount"])) if amount is None else number(amount)
                if old["kind"] in {"入金", "出金"}:
                    if amount is not None and original <= 0:
                        raise ValueError("入金或出金更正请输入正数")
                    original = abs(original) if old["kind"] == "入金" else -abs(original)
                if evidence is not None:
                    booking = validated_fx(evidence, source, acct["currency"], day.isoformat())
                elif saved.get("source") == source and saved.get("requested_day") == day.isoformat():
                    booking = saved
                else:
                    booking = historical_fx(conn, source, acct["currency"], day)
                if booking.get("rate") is None:
                    raise ValueError("缺少有效资金流水历史汇率")
                conn.execute(
                    "UPDATE cash SET timestamp=?,timestamp_utc_ms=?,amount=?,fx_snapshot=? WHERE id=?",
                    (
                        stamp,
                        utc_ms(stamp),
                        str(original * number(booking["rate"])),
                        packed({**booking, "original": original}),
                        key,
                    ),
                )
                revised = [get(conn, "SELECT * FROM cash WHERE id=?", (key,))]
            conn.execute(
                "INSERT INTO cash_corrections(timestamp_utc_ms,reason,previous,revised) VALUES(?,?,?,?)",
                (utc_ms(self.timestamp()), reason.strip(), packed(previous), packed(revised)),
            )
            for row in previous:
                stamps = [row["timestamp"]]
                if stamp is not None:
                    stamps.append(stamp)
                self.valuation_days_changed(conn, row["account_id"], stamps)
        self.emit("valuation_changed", account=account)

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
