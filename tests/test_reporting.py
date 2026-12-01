from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from openpyxl import load_workbook

from trading_terminal.calendars import archive_path, describe_session
from trading_terminal.excel import export_xlsx
from trading_terminal.periods import Reporting, bounds, local_day
from trading_terminal.providers import import_executions
from test_store import TIME, NEXT


def test_calendar_edges():
    assert bounds(date(2026, 1, 1), "周") == (date(2025, 12, 29), date(2026, 1, 4))
    assert bounds(date(2024, 2, 17), "月")[1] == date(2024, 2, 29)
    assert bounds(date(2026, 12, 30), "年")[0] == date(2026, 1, 1)
    assert archive_path(date(2025, 12, 31))[2] == "2025-12-29 至 2025-12-31"
    assert describe_session(date(2025, 12, 31), "", {}) == "未知"
    assert describe_session(date(2025, 12, 31), "", {"2025-12-31": "提前收盘"}) == "提前收盘"
    ny = ZoneInfo("America/New_York")
    assert local_day("2025-07-01T04:30:00Z", ny) == date(2025, 7, 1)
    assert local_day("2025-01-01T04:30:00Z", ny) == date(2024, 12, 31)
    assert datetime.fromisoformat("2025-12-31T15:59:00Z") < datetime.fromisoformat(NEXT)


def test_reporting_export_and_import(ledger, tmp_path):
    store, account, other, asset = ledger
    path = tmp_path / "in.csv"
    fill = [
        dict(
            external_id="T1",
            execution_id="start",
            code="TEST",
            direction=1,
            timestamp=TIME,
            side="open",
            qty=2,
            price=100,
        ),
        dict(
            external_id="T1",
            execution_id="partial",
            code="TEST",
            direction=1,
            timestamp=TIME,
            side="close",
            qty=1,
            price=105,
        ),
        dict(
            external_id="T1",
            execution_id="end",
            code="TEST",
            direction=1,
            timestamp=NEXT,
            side="close",
            qty=1,
            price=110,
        ),
    ]
    assert import_executions(store, account, path, "report", fill) == 3
    assert import_executions(store, account, path, "report", fill) == 0
    store.cash(account, TIME, "入金", 100)
    report = Reporting(store)
    december, january = date(2025, 12, 31), date(2026, 1, 1)
    assert report.campaign_rows([account], december, december) == []
    assert report.campaign_rows([account], january, january)[0]["net"] == 150
    assert not report.campaign_rows([other])
    assert report.curves([account])[1] == [
        (december, Decimal(1150), Decimal(50)),
        (january, Decimal(1250), Decimal(150)),
    ]
    note = dict(archived=True, summary="复盘总结", notes="笔记", issues="", improvement="")
    report.period(account, "日", january, note)
    report.period(account, "日", january, {**note, "archived": False})
    assert report.period(account, "日", january)["archived"] == 0
    with pytest.raises(ValueError, match="第 3 行"):
        import_executions(store, account, path, "other", [fill[0], {**fill[1], "qty": 999}])
    assert len(store.trades(account)) == 1
    output = tmp_path / "out.xlsx"
    assert export_xlsx(output, report, [account]) == 1
    with pytest.raises(FileExistsError):
        export_xlsx(output, report, [account])
    workbook = load_workbook(output)
    assert len(workbook.worksheets) == 6
    assert workbook.worksheets[-1]["H2"].value == 150
    assert workbook.worksheets[-1]["H3"].value is None
    assert any("复盘总结" in str(cell.value) for cell in workbook.worksheets[4][2])
    trade = store.trades(account)[0]["id"]
    _, legs = store.details(trade)
    store.execution(trade, {**legs[-1], "price": 111}, key=legs[-1]["id"])
    for kind in ("日", "周", "月", "年"):
        assert report.report(report.campaign_rows([account], *bounds(january, kind)))["净盈亏"] == 160
