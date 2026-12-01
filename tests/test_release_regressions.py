import json
from datetime import date
from pathlib import Path
from urllib.request import Request

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine
from PIL import Image
from PySide6.QtNetwork import QHostAddress, QTcpServer

from trading_terminal.backup import backup, restore
from trading_terminal.database import Database
from trading_terminal.extensions import Extensions
from trading_terminal.periods import Reporting
from trading_terminal.providers import import_executions, read_file
from trading_terminal.ui.network import NetworkRequest
from test_store import TIME


def test_mt4_reimport_preserves_manual_content(ledger, tmp_path):
    store, account, _, _ = ledger
    path = tmp_path / "statement.htm"
    headers = [
        "Ticket",
        "Open Time",
        "Type",
        "Size",
        "Item",
        "Price",
        "S/L",
        "T/P",
        "Close Time",
        "Price",
        "Commission",
        "Taxes",
        "Swap",
        "Profit",
    ]
    fills = [
        "123",
        "2025.12.31 09:00:00",
        "buy",
        "2",
        "TEST",
        "100",
        "",
        "",
        "2025.12.31 10:00:00",
        "103",
        "-2",
        "-1",
        "-1",
        "60",
    ]
    path.write_text(
        "<table>"
        + "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in (headers, fills))
        + "</table>",
        encoding="utf-8",
    )
    data = read_file(path, zone="Asia/Shanghai")
    assert import_executions(store, account, path, "MT4", data) == 2
    trade = store.trades(account)[0]
    assert json.loads(trade["result"])["net"] == "56"
    store.review(trade["id"], 4, {"事后总结": "保留", "执行评分": "8"})
    source = tmp_path / "image.png"
    Image.new("RGB", (32, 24)).save(source)
    ext = Extensions(store)
    ext.add_image(trade["id"], 4, source)
    definition = ext.define("正确标签", "保留标签", {})
    ext.assign(trade["id"], definition, True)
    assert import_executions(store, account, path, "MT4", data) == 0
    assert store.reviews(trade["id"])[4]["执行评分"] == "8"
    assert len(ext.images(trade["id"])) == 1 and ext.values(trade["id"])[definition]
    assert len(store.details(trade["id"])[1]) == 2


def test_legacy_migration_preserves_basis_and_mod_settings(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    engine = create_engine(f"sqlite:///{path.as_posix()}")
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "migrations"))
    with engine.begin() as db:
        config.attributes["connection"] = db
        command.upgrade(config, "0002")
        db.exec_driver_sql(
            "INSERT INTO accounts VALUES(1,'旧账户','模拟','1000','CNY','Asia/Shanghai','','0','0','','2025-01-01')"
        )
        db.exec_driver_sql("INSERT INTO instruments VALUES(1,'TEST','样本','股票','CNY','1','{}')")
        db.exec_driver_sql(
            "INSERT INTO trades(id,account_id,instrument_id,direction,created,factor,currency,result)"
            " VALUES(1,1,1,1,'2025-01-01','1','CNY',?)",
            (json.dumps({"risk": "80", "opened": TIME}),),
        )
        db.exec_driver_sql("INSERT INTO reviews VALUES(1,4,?)", (json.dumps({"事后总结": "保留"}),))
        db.exec_driver_sql("INSERT INTO plugin_data VALUES('example','key','3')")
    engine.dispose()
    new = Database(path)
    with new.read() as db:
        assert db.execute("SELECT version_num FROM alembic_version").fetchone() == ("0005",)
        assert db.execute("SELECT locked_risk, basis_time FROM trades").fetchone() == ("80", TIME)
        assert json.loads(db.execute("SELECT fields FROM reviews").fetchone()[0])["事后总结"] == "保留"
        assert db.execute("SELECT key,value FROM plugin_data").fetchone() == ("key", "3")


def test_restore_keeps_local_mod_authorization(ledger, tmp_path):
    import sqlite3

    store, *_ = ledger
    store.setting("mod/local", value="confirmed-local")
    saved = backup(store.db, tmp_path / "backup")
    with sqlite3.connect(saved) as connection:
        connection.execute("INSERT OR REPLACE INTO settings VALUES('mod/unknown','true')")
        connection.execute("INSERT OR REPLACE INTO settings VALUES('mods',?)", (json.dumps("untrusted"),))
    restore(store.db, saved)
    assert store.setting("mod/local") == "confirmed-local"
    assert store.setting("mod/unknown") is None
    assert store.setting("mods") is None


def test_daily_snapshot_marks_missing_float_without_creating_equity(ledger):
    store, account, _, asset = ledger
    trade = store.trade(account, asset, 1)
    store.execution(trade, {"timestamp": TIME, "side": "open", "price": 100, "qty": 1})
    assert Reporting(store).daily_snapshot(account, date(2025, 12, 31)) == (1000, None, None)


def test_network_request_aborts_a_pending_reply(qtbot):
    from PySide6.QtCore import QObject

    server = QTcpServer()
    assert server.listen(QHostAddress.SpecialAddress.LocalHost, 0)
    parent = QObject()
    request = Request(f"http://127.0.0.1:{server.serverPort()}/slow", data=b"{}")
    job = NetworkRequest(parent, request, 20)
    outcomes = []
    job.completed.connect(outcomes.append)
    job.failed.connect(outcomes.append)
    qtbot.waitUntil(server.hasPendingConnections)
    peer = server.nextPendingConnection()
    with qtbot.waitSignal(peer.disconnected, timeout=3000):
        job.cancel()
    assert outcomes == []
