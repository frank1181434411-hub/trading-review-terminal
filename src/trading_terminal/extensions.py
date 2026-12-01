import json
from datetime import date, time
from pathlib import Path
from uuid import uuid4

from PIL import Image

from .finance import number, validate_rule
from .store import get, packed, rows
from .presets import tag_presets
from .numeric import FieldError

FIELD_TYPES = ("文本", "长文本", "数值", "百分比", "日期", "时间", "单选", "多选", "布尔", "评级", "图片关联")
DEFINITION_TYPES = ("字段", "正确标签", "错误标签", "数值检定", "策略", "Checklist", "评级标准")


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
            if info.get("field", "first_entry") not in {
                "entry",
                "first_entry",
                "exit",
                "qty",
                "r",
                "net",
                "risk",
                "opened_qty",
            }:
                raise FieldError("settings", "实际比对字段无效")
        with self.db.write() as conn:
            if conn.execute(
                "SELECT 1 FROM definitions WHERE kind=? AND name=? AND id IS NOT ?", (kind, name, key)
            ).fetchone():
                raise FieldError("name", "同类定义已存在")
            if key is None:
                return conn.execute(
                    "INSERT INTO definitions VALUES(NULL,?,?,?,?)", (kind, name, int(active), packed(info))
                ).lastrowid
            conn.execute(
                "UPDATE definitions SET name=?,active=?,config=? WHERE id=? AND kind=?",
                (name, int(active), packed(info), key),
            )
            return key

    def values(self, trade):
        with self.db.read() as conn:
            return {
                key: json.loads(value)
                for key, value in conn.execute(
                    "SELECT definition_id,value FROM trade_values WHERE trade_id=?", (trade,)
                )
            }

    def assign(self, trade, definition, value):
        with self.db.write() as conn:
            row = get(conn, "SELECT * FROM definitions WHERE id=?", (definition,))
            info = json.loads(row["config"])
            if value is None:
                conn.execute(
                    "DELETE FROM trade_values WHERE trade_id=? AND definition_id=?", (trade, definition)
                )
                return
            if not row["active"]:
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
                if value.get("target") not in ("", None):
                    number(value["target"])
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
                value = {**value, "rule": info}
            conn.execute(
                """INSERT INTO trade_values VALUES(?,?,?)
                ON CONFLICT(trade_id,definition_id) DO UPDATE SET value=excluded.value""",
                (trade, definition, packed(value)),
            )

    def rule_result(self, record, legs, value):
        result = json.loads(record["result"])
        rule = value["rule"]
        field = rule.get("field", "first_entry")
        actual = result.get(field) if legs else None
        if field == "first_entry" and actual is None:
            actual = next((leg["price"] for leg in legs if leg["side"] == "open"), None)
        if field == "risk":
            actual = result.get("risk") or record["initial_risk"]
        elif field == "exit" and not any(leg["side"] == "close" for leg in legs):
            actual = None
        elif field == "opened_qty" and legs:
            actual = sum(number(leg["qty"]) for leg in legs if leg["side"] == "open")
        rule_name = rule.get("plugin")
        if rule_name:
            registry = getattr(self.store, "extensions", None)
            validators = dict(registry.registered("validator")) if registry else {}
            validator = validators.get(rule_name)
            if not validator:
                return actual, "数据不足"
            if not value.get("applicable", True):
                return actual, "不适用"
            target = value.get("target", rule.get("target"))
            if actual in (None, "") or target in (None, ""):
                return actual, "数据不足"
            try:
                outcome = validator(
                    number(actual), number(target), number(rule.get("tolerance", 0)), record["direction"]
                )
                if outcome in {"一致", "矛盾", "数据不足", "不适用"}:
                    return actual, outcome
            except Exception:
                import logging

                logging.exception("MOD validator %s", rule_name)
            return actual, "数据不足"
        outcome = validate_rule(
            actual,
            value.get("target", rule.get("target")),
            rule.get("operator", "接近"),
            rule.get("tolerance", 0),
            record["direction"],
            value.get("applicable", True),
        )
        return actual, outcome

    def screenshot_dir(self):
        return Path(self.store.setting("screenshots", str(self.store.root / "screenshots")))

    def add_image(self, trade, stage, path):
        folder = self.screenshot_dir()
        folder.mkdir(parents=True, exist_ok=True)
        name = uuid4().hex + ".png"
        dest = folder / name
        try:
            with Image.open(path) as image:
                image.convert("RGBA").save(dest)
            with self.db.write() as conn:
                return conn.execute(
                    "INSERT INTO screenshots VALUES(NULL,?,?,?)", (trade, stage, name)
                ).lastrowid
        except BaseException:
            dest.unlink(missing_ok=True)
            raise

    def images(self, trade):
        with self.db.read() as conn:
            return rows(conn.execute("SELECT * FROM screenshots WHERE trade_id=? ORDER BY id", (trade,)))

    def remove_image(self, trade, key):
        with self.db.write() as conn:
            row = get(conn, "SELECT filename FROM screenshots WHERE trade_id=? AND id=?", (trade, key))
            conn.execute("DELETE FROM screenshots WHERE trade_id=? AND id=?", (trade, key))
        (self.screenshot_dir() / row["filename"]).unlink(missing_ok=True)
