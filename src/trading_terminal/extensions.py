from contextlib import contextmanager
from dataclasses import dataclass
import json
import logging
from datetime import date, time
from uuid import uuid4

from PIL import Image

from .finance import number, validate_rule
from .store import get, packed, rows
from .presets import tag_presets
from .numeric import FieldError
from .review_fields import checklist_items, rating_criteria
from .timebase import known_legacy_ms

FIELD_TYPES = ("文本", "长文本", "数值", "百分比", "日期", "时间", "单选", "多选", "布尔", "评级", "图片关联")
DEFINITION_TYPES = ("字段", "正确标签", "错误标签", "数值检定", "策略", "Checklist", "评级标准")


RULE_FIELDS = {
    "first_entry": "首笔开仓价",
    "entry": "加权开仓均价",
    "exit": "加权平仓均价",
    "qty": "剩余持仓数量",
    "opened_qty": "累计开仓数量",
    "r": "实际 R（Initial 1R）",
    "net": "结算币净盈亏",
    "risk": "初始计划风险",
}


@dataclass(frozen=True)
class RuleDetail:
    name: str
    field: str
    actual: object
    target: object
    tolerance: object
    operator: str
    direction: int | None
    status: str
    reason: str
    applicable: bool


class Extensions:
    def __init__(self, store):
        self.store = store
        self.db = store.db

    def seed_tags(self):
        with self.db.write() as conn:
            cursor = conn.executemany(
                """INSERT INTO definitions(kind,name,active,config)
                     VALUES(?,?,1,?) ON CONFLICT(kind,name) DO NOTHING""",
                ((kind, name, packed(info)) for kind, name, info in tag_presets()),
            )
            return cursor.rowcount

    def define(self, kind, name, info, active=True, key=None):
        if kind not in DEFINITION_TYPES:
            raise FieldError("kind", "定义类别无效")
        name = name.strip()
        if not name:
            raise FieldError("name", "名称不能为空")
        if not isinstance(info, dict):
            raise FieldError("settings", "配置必须是 JSON 对象")
        if kind == "字段" and (info.get("type") not in FIELD_TYPES or info.get("stage") not in range(1, 5)):
            raise FieldError("settings", "字段类型或复盘阶段无效")
        if kind == "数值检定":
            try:
                validate_rule(0, 0, info.get("operator", "接近"), info.get("tolerance", 0))
            except (ValueError, KeyError, TypeError) as exc:
                raise FieldError("settings", "请填写有效的检定运算符及非负容差") from exc
            if info.get("field", "first_entry") not in RULE_FIELDS:
                raise FieldError("settings", "实际比对字段无效")
            if info.get("target") not in (None, ""):
                number(info["target"])
        if active and kind in {"Checklist", "评级标准"}:
            try:
                if kind == "Checklist":
                    checklist_items(info)
                else:
                    rating_criteria(info)
            except ValueError as exc:
                raise FieldError("settings", str(exc)) from exc
        with self.db.write() as conn:
            if conn.execute(
                "SELECT 1 FROM definitions WHERE kind=? AND name=? AND id IS NOT ?", (kind, name, key)
            ).fetchone():
                raise FieldError("name", "同类定义已存在")
            if key is None:
                return conn.execute(
                    "INSERT INTO definitions VALUES(NULL,?,?,?,?)", (kind, name, int(active), packed(info))
                ).lastrowid
            cursor = conn.execute(
                "UPDATE definitions SET name=?,active=?,config=? WHERE id=? AND kind=?",
                (name, int(active), packed(info), key, kind),
            )
            if not cursor.rowcount:
                raise FieldError("kind", "定义不存在或类别已改变")
            return key

    def values(self, trade):
        with self.db.read() as conn:
            return {
                key: json.loads(value)
                for key, value in conn.execute(
                    "SELECT definition_id,value FROM trade_values WHERE trade_id=?", (trade,)
                )
            }

    def assign(self, trade, definition, value, *, expected_rule=None):
        with self.db.write() as conn:
            row = get(conn, "SELECT * FROM definitions WHERE id=?", (definition,))
            info = json.loads(row["config"])
            if value is None:
                conn.execute(
                    "DELETE FROM trade_values WHERE trade_id=? AND definition_id=?", (trade, definition)
                )
                return
            previous = conn.execute(
                "SELECT value FROM trade_values WHERE trade_id=? AND definition_id=?", (trade, definition)
            ).fetchone()
            if not row["active"] and not (previous and row["kind"] == "数值检定"):
                raise ValueError("此定义已停用")
            if row["kind"] == "字段":
                field = info["type"]
                if field in {"数值", "百分比"}:
                    value = str(number(value))
                elif field in {"日期", "时间"}:
                    parser = date.fromisoformat if field == "日期" else time.fromisoformat
                    value = parser(value).isoformat()
                elif field == "评级" and value not in tuple("ABCDEFG"):
                    raise ValueError("评级必须在 A–G 之间")
                elif field == "布尔" and not isinstance(value, bool):
                    raise ValueError("请输入 JSON true 或 false")
                elif field == "单选" and value not in info.get("options", []):
                    raise ValueError("值不在选项中")
                elif field == "多选" and (
                    not isinstance(value, list) or any(v not in info.get("options", []) for v in value)
                ):
                    raise ValueError("请输入选项组成的 JSON 数组")
                elif field == "图片关联":
                    get(conn, "SELECT id FROM screenshots WHERE trade_id=? AND id=?", (trade, value))
            elif row["kind"] == "数值检定":
                if not isinstance(value, dict):
                    raise ValueError("检定输入应包含 target、applicable 及说明")
                old = json.loads(previous[0]) if previous else {}
                info = dict(old.get("rule", info))
                if value.get("target") not in ("", None):
                    value = {**value, "target": str(number(value["target"]))}
                info.setdefault("field", "first_entry")
                info.setdefault("operator", "接近")
                info.setdefault("tolerance", "0")
                info.setdefault("name", row["name"])
                if expected_rule is not None:
                    expected = {"operator": "接近", "tolerance": "0", **expected_rule}
                    if expected != info:
                        raise ValueError("检定规则已变更，请重新打开")
                if value.get("field") in {"entry", "first_entry"} and info.get("field", "first_entry") in {
                    "entry",
                    "first_entry",
                }:
                    info["field"] = value["field"]
                if value.get("tolerance") not in ("", None):
                    tolerance = number(value["tolerance"])
                    if tolerance < 0:
                        raise ValueError("容差不得为负")
                    info["tolerance"] = str(tolerance)
                value = {**old, **value, "rule": info}
            conn.execute(
                """INSERT INTO trade_values VALUES(?,?,?)
                ON CONFLICT(trade_id,definition_id) DO UPDATE SET value=excluded.value""",
                (trade, definition, packed(value)),
            )

    def rule_detail(self, record, legs, value, name=""):
        result = json.loads(record["result"])
        rule = value.get("rule") or {}
        field = rule.get("field", "first_entry")
        actual = result.get(field) if legs else None
        if field == "risk":
            actual = result.get("risk") or record.get("locked_risk") or record.get("initial_risk")
        if field == "first_entry" and actual is None:
            actual = next((leg["price"] for leg in legs if leg["side"] == "open"), None)
        if field == "exit" and not any(leg["side"] == "close" for leg in legs):
            actual = None
        if field == "opened_qty" and legs:
            actual = sum(number(leg["qty"]) for leg in legs if leg["side"] == "open")
        direction = record.get("direction")
        target = value.get("target", rule.get("target"))
        tolerance = rule.get("tolerance", "0")
        operator = rule.get("operator", "接近")
        applicable = value.get("applicable", True)
        status = "无法检定"
        reason = "缺少实际值"
        if not applicable:
            reason = "已标记不适用"
        elif not rule:
            reason = "缺少历史规则参数"
        elif any(known_legacy_ms(leg.get("timestamp")) is None for leg in legs):
            reason = "成交时间待核实"
        elif direction not in (-1, 1):
            reason = "缺少有效交易方向"
        elif target in (None, ""):
            reason = "缺少目标阈值"
        else:
            if actual not in (None, ""):
                try:
                    actual, target, tolerance = map(number, (actual, target, tolerance))
                    plugin = rule.get("plugin")
                    if plugin:
                        registry = getattr(self.store, "extensions", None)
                        validator = dict(registry.registered("validator")).get(plugin) if registry else None
                        outcome = validator(actual, target, tolerance, direction) if validator else None
                        reason = f"MOD 规则 {plugin} 未提供有效判定"
                        if outcome == "不适用":
                            applicable = False
                            reason = f"MOD 规则 {plugin} 判定不适用"
                        elif outcome in ("数据不足", "无法检定"):
                            reason = f"MOD 规则 {plugin} 缺少判定数据"
                    else:
                        outcome = validate_rule(actual, target, operator, tolerance, direction)
                        unit = direction if operator in {"沿方向", "逆方向"} else 1
                        difference = (actual - target) * unit
                        reason = f"{operator}，比较差 {difference}、容差 {tolerance}"
                    status = {"一致": "通过", "通过": "通过", "矛盾": "矛盾"}.get(outcome, status)
                    if plugin and status != "无法检定":
                        reason = f"MOD 规则 {plugin} 判定{status}"
                except (ValueError, KeyError, TypeError):
                    reason = "比较值、容差或运算符无效"
                except Exception:
                    logging.exception("MOD validator %s", rule.get("plugin"))
                    reason = "MOD 规则执行失败"
        return RuleDetail(
            rule.get("name") or name,
            field,
            actual,
            target,
            tolerance,
            operator,
            direction,
            status,
            reason,
            applicable,
        )

    def rule_result(self, record, legs, value):
        """Preserve the existing MOD-facing tuple and status vocabulary."""
        detail = self.rule_detail(record, legs, value)
        status = {"通过": "一致", "矛盾": "矛盾", "无法检定": "数据不足"}[detail.status]
        return detail.actual, status if detail.applicable else "不适用"

    def review_templates(self):
        choices = {"Checklist": [], "评级标准": [], "策略": []}
        for row in self.store.list("definitions"):
            if row["active"] and row["kind"] in choices:
                info = json.loads(row["config"])
                try:
                    if row["kind"] == "Checklist":
                        checklist_items(info)
                    elif row["kind"] == "评级标准":
                        rating_criteria(info)
                except ValueError:
                    logging.warning("Invalid review template %s", row["id"])
                    continue
                choices[row["kind"]].append({**row, "config": info})
        return choices

    @staticmethod
    def template(conn, selected, kind):
        row = get(conn, "SELECT * FROM definitions WHERE id=? AND active=1 AND kind=?", (selected, kind))
        return {"id": row["id"], "name": row["name"]}, json.loads(row["config"])

    def save_review(
        self,
        trade,
        stage,
        data,
        *,
        checklist="saved",
        checked=None,
        rating="saved",
        images=(),
        expected_items=None,
        expected_rating=None,
    ):
        with self.staged_images(images) as names:
            with self.db.write() as conn:
                saved = self.store.reviews(trade, conn)
                previous = saved.get(stage, {})
                fields = dict(data)
                snapshots = {}
                if stage == 2:
                    frozen = previous.get("_checklist") if checklist == "saved" else None
                    if checklist not in ("saved", None):
                        identity, info = self.template(conn, checklist, "Checklist")
                        items = checklist_items(info)
                        if expected_items is not None and items != expected_items:
                            raise ValueError("Checklist 模板已修改，请重开复盘")
                        frozen = {**identity, "items": [{"text": text, "checked": False} for text in items]}
                    if frozen is not None:
                        items = frozen["items"]
                        if checked is not None:
                            if len(checked) != len(items) or any(
                                type(value) is not bool for value in checked
                            ):
                                raise ValueError("Checklist 条目已变化，请重开表单")
                            items = [
                                {"text": item["text"], "checked": value}
                                for item, value in zip(items, checked, strict=True)
                            ]
                        snapshots["_checklist"] = {**frozen, "items": items}
                        fields["Checklist"] = frozen["name"]
                    elif checklist is None:
                        fields["Checklist"] = ""
                if stage in (2, 4):
                    frozen = (
                        previous.get("_rating", saved.get(2, {}).get("_rating"))
                        if rating == "saved"
                        else None
                    )
                    if rating not in ("saved", None):
                        identity, info = self.template(conn, rating, "评级标准")
                        criteria = rating_criteria(info)
                        if expected_rating is not None and criteria != expected_rating:
                            raise ValueError("评分模板已修改，请重开复盘")
                        frozen = {**identity, **criteria}
                    if frozen is not None:
                        snapshots["_rating"] = frozen
                    elif rating is None:
                        snapshots["_rating"] = None
                self.store.review(trade, stage, fields, conn=conn, templates=snapshots)
                self.link_images(conn, trade, stage, names)
        self.store.emit("trade_updated", id=trade)

    def screenshot_dir(self):
        return self.store.directory("screenshots")

    @contextmanager
    def staged_images(self, paths, task=None):
        folder = self.screenshot_dir()
        names = []
        try:
            for index, path in enumerate(paths):
                if task:
                    task.report(index, len(paths), "正在准备截图")
                folder.mkdir(parents=True, exist_ok=True)
                name = uuid4().hex + ".png"
                names.append(name)
                with Image.open(path) as image:
                    image.convert("RGBA").save(folder / name)
            yield names
        except BaseException:
            for name in names:
                (folder / name).unlink(missing_ok=True)
            raise

    @staticmethod
    def link_images(conn, trade, stage, names):
        return [
            conn.execute("INSERT INTO screenshots VALUES(NULL,?,?,?)", (trade, stage, name)).lastrowid
            for name in names
        ]

    def add_images(self, trade, stage, paths, task=None):
        with self.staged_images(paths, task) as names:
            if task:
                task.commit_boundary()
            with self.db.write() as conn:
                return self.link_images(conn, trade, stage, names)

    def add_image(self, trade, stage, path):
        return self.add_images(trade, stage, [path])[0]

    def images(self, trade):
        with self.db.read() as conn:
            return rows(conn.execute("SELECT * FROM screenshots WHERE trade_id=? ORDER BY id", (trade,)))

    def remove_image(self, trade, key):
        with self.db.write() as conn:
            row = get(conn, "SELECT filename FROM screenshots WHERE trade_id=? AND id=?", (trade, key))
            conn.execute(
                """DELETE FROM trade_values WHERE trade_id=? AND json_valid(value)
                   AND json_extract(value,'$')=? AND definition_id IN
                       (SELECT id FROM definitions WHERE kind='字段' AND json_extract(config,'$.type')='图片关联')""",
                (trade, key),
            )
            conn.execute("DELETE FROM screenshots WHERE trade_id=? AND id=?", (trade, key))
        (self.screenshot_dir() / row["filename"]).unlink(missing_ok=True)
