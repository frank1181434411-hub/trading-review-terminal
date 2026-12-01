import json

from trading_terminal.extensions import Extensions
from trading_terminal.plugins import PluginAPI, Plugins
from test_store import TIME


def test_registry_and_permission_scopes(ledger):
    store, account, _, asset = ledger
    plugins = Plugins(store)
    api = PluginAPI(store, "testing", [])
    api.register_trade_field("Note", {"type": "文本", "stage": 2})
    api.register_label("Clear", "正确标签")
    api.register_period_template("Test", {"summary": "Template"})
    api.register_chart("Chart", lambda plot, records: None)
    api.register_importer("Reader", lambda path: [])
    api.register_exporter("Writer", lambda stream, records: stream.write(b"test"))
    api.register_validator(
        "Custom", lambda actual, target, tolerance, direction: "一致" if actual == target else "矛盾"
    )
    plugins.loaded["testing"] = ("已加载", api)
    assert set(k for k, values in api.registrations.items() if values) == {
        "trade_field",
        "label",
        "period_template",
        "chart",
        "importer",
        "exporter",
        "validator",
    }
    ((name, _, context),) = plugins.analysis_handlers("chart", [{"id": 5, "net": 20, "事后总结": "secret"}])
    assert name == "Chart" and context[0]["net"] == 20 and "事后总结" not in context[0]
    ext = Extensions(store)
    definition = ext.define("数值检定", "MOD", {"plugin": "Custom", "field": "entry"})
    key = store.trade(account, asset, 1)
    store.execution(key, {"timestamp": TIME, "side": "open", "qty": 1, "price": 20})
    ext.assign(key, definition, {"target": 20})
    record, legs = store.details(key)
    assert json.loads(record["result"])["entry"] == "20"
    assert ext.rule_result(record, legs, ext.values(key)[definition])[1] == "一致"
    plugins.loaded.clear()
    assert ext.rule_result(record, legs, ext.values(key)[definition])[1] == "数据不足"
