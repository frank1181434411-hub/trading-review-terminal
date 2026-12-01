from datetime import date

import pytest

from trading_terminal.backup import migrate_database
from trading_terminal.calendars import describe_session
from trading_terminal.database import Database
from trading_terminal.extensions import Extensions
from trading_terminal.market import cache_bars, indexed
from trading_terminal.periods import Reporting
from test_store import NEXT, TIME


def test_exchange_calendar():
    assert describe_session(date(2025, 7, 3), "XNYS", {}) == "提前收盘"
    assert describe_session(date(2025, 7, 4), "XNYS", {}) == "休市（以交易所日历为准）"
    assert describe_session(date(2025, 7, 5), "XNYS", {}) == "周末休市"


def test_market_cache_and_migration(ledger, tmp_path):
    store, _, _, _ = ledger
    source = tmp_path / "bars.csv"
    source.write_text(
        "timestamp,open,high,low,close\n2026-01-01T10:00:00Z,12,13,11,12\n2026-01-01T10:02:00Z,12,14,10,11\n",
        encoding="utf-8",
    )
    assert cache_bars(store, source, "QA", "测试夹具", "1m") == (2, 1)
    assert indexed(store)[0]["resolution"] == "1m"
    source.write_text("timestamp,open,high,low,close\n2026-01-01T10:00:00Z,12,9,11,12\n", encoding="utf-8")
    with pytest.raises(ValueError, match="OHLC"):
        cache_bars(store, source, "QA", "测试夹具", "1m")
    assert len(indexed(store)) == 1
    target = migrate_database(store.db, tmp_path / "migrated" / "terminal.sqlite3")
    with Database(target).read() as conn:
        assert conn.execute("SELECT count(*) FROM market_index").fetchone() == (1,)


def test_direction_filter_and_custom_field_namespace(ledger):
    store, account, _, instrument = ledger
    trade = store.trade(account, instrument, -1)
    store.execution(trade, dict(timestamp=TIME, side="open", qty=1, price=101))
    store.execution(trade, dict(timestamp=NEXT, side="close", qty=1, price=100))
    ext = Extensions(store)
    field = ext.define("字段", "id", {"type": "文本", "stage": 1})
    ext.assign(trade, field, "custom id")
    report = Reporting(store)
    assert not report.campaign_rows([account], filters={"direction": 1})
    results = report.campaign_rows([account], filters={"direction": -1, "field/id": "custom id"})
    assert [record["id"] for record in results] == [trade]
