import hashlib
import json
import logging
import re
from pathlib import Path
from runpy import run_path

from packaging.version import Version

from . import __version__
from .store import packed

API_VERSION = "1.0"
SLOTS = (
    "page",
    "metric",
    "chart",
    "trade_field",
    "label",
    "validator",
    "strategy",
    "data_provider",
    "importer",
    "exporter",
    "period_template",
)
EVENTS = (
    "application_started",
    "application_closing",
    "account_created",
    "account_changed",
    "trade_created",
    "trade_updated",
    "trade_closed",
    "trade_deleted",
    "execution_added",
    "period_archived",
    "period_reopened",
    "statistics_updated",
    "data_imported",
    "data_exported",
)


class PluginAPI:
    def __init__(self, store, key, permissions):
        self._store = store
        self._key = key
        self._permissions = permissions
        self.registrations = {slot: {} for slot in SLOTS}
        self.subscribers = []

    def register(self, slot, name, callback):
        if (
            slot not in SLOTS
            or not isinstance(name, str)
            or not name.strip()
            or name in self.registrations[slot]
        ):
            raise ValueError("注册类型或名称无效")
        if slot not in {"trade_field", "label", "period_template"} and not callable(callback):
            raise ValueError("此注册需要可调用对象")
        self.registrations[slot][name] = callback

    def register_page(self, label, factory):
        self.register("page", label, factory)

    def register_metric(self, label, callback):
        self.register("metric", label, callback)

    def register_chart(self, label, renderer):
        self.register("chart", label, renderer)

    def register_trade_field(self, label, config):
        self.register("trade_field", label, dict(config))

    def register_label(self, label, kind):
        if kind not in {"正确标签", "错误标签"}:
            raise ValueError("标签类别无效")
        self.register("label", label, kind)

    def register_period_template(self, label, values):
        allowed = {"summary", "notes", "issues", "improvement"}
        if set(values) - allowed or not all(isinstance(value, str) for value in values.values()):
            raise ValueError("周期模板字段无效")
        self.register("period_template", label, dict(values))

    def register_validator(self, label, callback):
        self.register("validator", label, callback)

    def register_strategy(self, label, factory):
        self.register("strategy", label, factory)

    def register_data_provider(self, label, factory):
        self.register("data_provider", label, factory)

    def register_importer(self, label, reader):
        self.register("importer", label, reader)

    def register_exporter(self, label, writer):
        self.register("exporter", label, writer)

    def contribute(self, campaigns):
        if "trades:read" in self._permissions:
            from copy import deepcopy

            return tuple(deepcopy(campaigns))
        fields = (
            "initial_risk",
            "risk",
            "direction",
            "currency",
            "gross",
            "net",
            "r",
            "total_r",
            "seconds",
            "fee",
            "spread",
            "slippage",
            "swap",
        )
        return tuple({key: trade.get(key) for key in fields} for trade in campaigns)

    def subscribe_event(self, name, callback):
        if name not in EVENTS or not callable(callback):
            raise ValueError("事件或回调无效")
        self.subscribers.append((name, callback))

    def closed_trades(self, account):
        if "trades:read" not in self._permissions:
            raise PermissionError("manifest 需要声明 trades:read")
        from .periods import Reporting

        return Reporting(self._store).campaign_rows([account])

    def get(self, key, default=None):
        with self._store.db.read() as conn:
            row = conn.execute(
                "SELECT value FROM plugin_data WHERE plugin=? AND key=?", (self._key, key)
            ).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key, value):
        with self._store.db.write() as conn:
            conn.execute("INSERT OR REPLACE INTO plugin_data VALUES(?,?,?)", (self._key, key, packed(value)))


class Plugins:
    def __init__(self, store, safe=False):
        self.store = store
        self.safe = safe
        self.path = Path(store.setting("mods", str(store.root / "mods")))
        self.path.mkdir(parents=True, exist_ok=True)
        self.loaded = {}
        self.store.extensions = self

    def scan(self):
        results = []
        for location in sorted(self.path.iterdir()):
            manifest = location / "manifest.json"
            if not location.is_dir() or not manifest.is_file():
                continue
            entry = {"directory": location, "status": "兼容", "enabled": False}
            try:
                info = json.loads(manifest.read_text(encoding="utf-8"))
                fields = (
                    "id",
                    "name",
                    "version",
                    "description",
                    "author",
                    "entrypoint",
                    "api_version",
                    "min_app_version",
                )
                if any(not isinstance(info.get(k), str) or not info[k].strip() for k in fields):
                    raise ValueError("manifest 缺少文本字段")
                entry.update({k: info[k] for k in fields})
                for k in ("dependencies", "permissions"):
                    value = info[k]
                    if not isinstance(value, list) or not all(isinstance(i, str) and i for i in value):
                        raise ValueError(f"{k} 应为字符串数组")
                    entry[k] = value
                Version(info["version"])
                if not re.fullmatch(r"[a-zA-Z0-9_-]+", info["id"]):
                    raise ValueError("MOD ID 无效")
                if info["api_version"] != API_VERSION or Version(info["min_app_version"]) > Version(
                    __version__
                ):
                    raise ValueError("API 或主程序版本不兼容")
                script = (location / info["entrypoint"]).resolve()
                if (
                    not script.is_relative_to(location.resolve())
                    or script.suffix != ".py"
                    or not script.is_file()
                ):
                    raise ValueError("入口文件无效")
                digest = hashlib.sha256(manifest.read_bytes() + b"\0" + script.read_bytes()).hexdigest()
                entry.update(script=script, digest=digest)
                entry["enabled"] = self.store.setting("mod/" + info["id"]) == digest
            except Exception as exc:
                entry["status"] = str(exc)
            results.append(entry)
        for entry in results:
            key = entry.get("id")
            if key and sum(r.get("id") == key for r in results) > 1:
                entry["status"] = "MOD ID 冲突"
            if key in self.loaded and entry["status"] == "兼容":
                entry["status"] = self.loaded[key][0]
        return results

    def enable(self, entry, enabled):
        if enabled and entry["status"] not in {"兼容", "已加载"}:
            raise ValueError("此 MOD 当前无法启用")
        self.store.setting("mod/" + entry["id"], value=entry["digest"] if enabled else False)

    def load(self):
        if self.safe:
            return
        pending = {item["id"]: item for item in self.scan() if item["status"] == "兼容" and item["enabled"]}
        while pending:
            ready = [
                key
                for key, item in pending.items()
                if all(dep in self.loaded and self.loaded[dep][1] for dep in item["dependencies"])
            ]
            if not ready:
                for key in pending:
                    self.loaded[key] = ("依赖缺失、加载失败或循环依赖", None)
                return
            for key in ready:
                item = pending.pop(key)
                try:
                    api = PluginAPI(self.store, key, item["permissions"])
                    namespace = run_path(str(item["script"]))
                    namespace["register"](api)
                    for event, callback in api.subscribers:
                        self.store.events[event].append(callback)
                    self.loaded[key] = ("已加载", api)
                except Exception as exc:
                    self.loaded[key] = (f"初始化失败 {exc}", None)
                    logging.exception("MOD %s", key)

    def analysis_handlers(self, slot, trades):
        for _, api in self.loaded.values():
            if api:
                for name, callback in api.registrations[slot].items():
                    yield name, callback, api.contribute(trades)

    def registered(self, slot):
        return [
            (name, callback)
            for _, api in self.loaded.values()
            if api
            for name, callback in api.registrations[slot].items()
        ]
