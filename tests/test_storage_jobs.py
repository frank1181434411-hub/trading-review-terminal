from datetime import datetime, timedelta, UTC
from pathlib import Path
from zipfile import ZipFile

from PIL import Image
from PySide6.QtCore import QThread

import pytest

from trading_terminal.backup import automatic
from trading_terminal.bundle_backup import create_bundle, restore_bundle
from trading_terminal.excel import export_xlsx
from trading_terminal.extensions import Extensions
from trading_terminal.market import cache_rows, indexed, viewport
from trading_terminal.periods import Reporting
from trading_terminal.tasks import Cancelled, Task
from trading_terminal.ui.app import Window
from test_store import TIME, NEXT


def test_parquet_shard_limit_and_price_basis(ledger):
    store, *_ = ledger
    first = datetime(2025, 1, 1, tzinfo=UTC)

    def rows(count, period):
        return (
            dict(timestamp=first + index * period, open=10, high=11, low=9, close=10)
            for index in range(count)
        )

    assert cache_rows(store, rows(5100, timedelta(minutes=1)), "TEST", "测试", "1m") == (5100, 0)
    key = indexed(store)[0]["id"]
    with store.db.read() as conn:
        assert conn.execute("SELECT count(*) FROM market_shards WHERE market_id=?", (key,)).fetchone() == (2,)
    data = viewport(store, key, first + timedelta(minutes=5100))
    assert len(data) == 5000 and data[0]["timestamp"].startswith("2025-01-01T01:40")
    assert (
        len(viewport(store, key, first + timedelta(minutes=5099), start=first + timedelta(minutes=5090)))
        == 10
    )
    cache_rows(store, rows(2, timedelta(days=1)), "TEST", "测试", "1D", "qfq")
    with pytest.raises(ValueError, match="禁止"):
        viewport(store, indexed(store)[0]["id"], first + timedelta(days=1), executable=True)


def test_bundle_restore_and_retention(ledger, tmp_path):
    store, account, _, asset = ledger
    trade = store.trade(account, asset, 1)
    image = tmp_path / "sample.png"
    Image.new("RGB", (1200, 800), "#aae5de").save(image)
    ext = Extensions(store)
    image_id = ext.add_image(trade, 1, image)
    dest = create_bundle(store, tmp_path / "archive.zip")
    ext.remove_image(trade, image_id)
    restore_bundle(store, dest)
    assert (ext.screenshot_dir() / ext.images(trade)[0]["filename"]).is_file()
    with ZipFile(tmp_path / "malformed.zip", "w") as zip_file:
        zip_file.writestr("../bad", b"invalid")
    with pytest.raises(ValueError, match="非法"):
        restore_bundle(store, tmp_path / "malformed.zip")
    for _ in range(9):
        automatic(store.db, tmp_path / "rolling", interval=0)
    assert len(list((tmp_path / "rolling").glob("terminal-*.sqlite3"))) == 7


def test_export_thumbnails_links_and_cancel(ledger, tmp_path):
    store, account, _, asset = ledger
    trade = store.trade(account, asset, 1)
    store.execution(trade, dict(timestamp=TIME, side="open", qty=1, price=10))
    store.execution(trade, dict(timestamp=NEXT, side="close", qty=1, price=20))
    image = tmp_path / "test.png"
    Image.new("RGB", (1200, 800), "#e1be54").save(image)
    ext = Extensions(store)
    ext.add_image(trade, 1, image)
    report = Reporting(store)
    workbook = tmp_path / "report.xlsx"
    export_xlsx(workbook, report, [account])
    with ZipFile(workbook) as archive:
        file = next(name for name in archive.namelist() if name.startswith("xl/media/"))
        with archive.open(file) as stream, Image.open(stream) as thumbnail:
            assert thumbnail.width <= 260 and thumbnail.height <= 150
    links = tmp_path / "links.xlsx"
    export_xlsx(links, report, [account], image_mode="link")
    with ZipFile(links) as archive:
        assert not any(name.startswith("xl/media/") for name in archive.namelist())
        assert b"file:" in archive.read("xl/worksheets/_rels/sheet6.xml.rels")
    cancelled = tmp_path / "cancelled.xlsx"
    task = Task()
    task.cancel()
    with pytest.raises(Cancelled):
        export_xlsx(cancelled, report, [account], task=task)
    assert not cancelled.exists()


def test_worker_progress_and_callback_on_main_thread(qtbot, tmp_path):
    window = Window(Path(tmp_path))
    qtbot.addWidget(window)
    window.show()
    received = []

    def work(task):
        assert QThread.currentThread() != window.thread()
        task.report(1, 2, "进度测试")
        return 4

    window.background(
        "测试",
        work,
        lambda value: received.append((value, QThread.currentThread())),
        cancellable=True,
        with_task=True,
    )
    qtbot.waitUntil(lambda: bool(received))
    assert received == [(4, window.thread())]
