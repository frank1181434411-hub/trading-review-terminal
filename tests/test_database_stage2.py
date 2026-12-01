import json
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier, Event, get_ident

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine

from trading_terminal.backup import backup, restore
from trading_terminal.database import Database, MigrationFailure
from trading_terminal.periods import Reporting
from trading_terminal.store import Store
from trading_terminal.timebase import utc_ms

ROOT = Path(__file__).resolve().parents[1]
KNOWN = "2025-12-31T19:00:00.123456-05:00"
NAIVE = "2026-01-02 09:30:00"


def test_serialized_writer_snapshot_and_savepoints(tmp_path):
    path = tmp_path / "concurrent.sqlite3"
    db = Database(path)
    peer = Database(path)
    try:
        with db.write() as conn:
            conn.execute("INSERT INTO settings VALUES ('counter','0')")
        with db.read() as reader:
            assert reader.execute("PRAGMA journal_mode").fetchone() == ("wal",)
            assert reader.execute("PRAGMA busy_timeout").fetchone() == (10000,)
            with pytest.raises(sqlite3.OperationalError, match="readonly"):
                reader.execute("DELETE FROM settings")
            assert reader.execute("SELECT value FROM settings").fetchone() == ("0",)
            entered = Barrier(6)

            def increment(index):
                entered.wait(8)
                threads = set()
                accessor = db if index % 2 else peer
                for _ in range(6):
                    with accessor.write() as tx:
                        threads.add(tx.call(lambda raw: get_ident()))
                        value = int(tx.execute("SELECT value FROM settings").fetchone()[0])
                        with pytest.raises(ValueError):
                            with accessor.write() as nested:
                                nested.execute("UPDATE settings SET value='999'")
                                raise ValueError("回滚内部保存点")
                        tx.execute("UPDATE settings SET value=?", (str(value + 1),))
                return threads

            with ThreadPoolExecutor(max_workers=6) as pool:
                workers = set().union(*pool.map(increment, range(6)))
            assert len(workers) == 1 and get_ident() not in workers
            assert reader.execute("SELECT value FROM settings").fetchone() == ("0",)
        with db.read() as fresh:
            assert fresh.execute("SELECT value FROM settings").fetchone() == ("36",)
    finally:
        peer.close()
        db.close()


def test_close_drains_active_writer_and_releases_owner(tmp_path):
    db = Database(tmp_path / "drain.sqlite3")
    active, release, requested = Event(), Event(), Event()

    def write():
        with db.write() as tx:
            tx.execute("INSERT INTO settings VALUES ('drained','yes')")
            active.set()
            assert release.wait(5)

    def close():
        requested.set()
        db.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        writer = pool.submit(write)
        assert active.wait(5)
        closer = pool.submit(close)
        try:
            assert requested.wait(5)
            assert not closer.done()
        finally:
            release.set()
        writer.result(5)
        closer.result(5)
    with pytest.raises(RuntimeError, match="已经关闭"):
        with db.read():
            pass
    reopened = Database(db.path)
    with reopened.read() as conn:
        assert conn.execute("SELECT value FROM settings").fetchone() == ("yes",)
    reopened.close()


def test_second_process_cannot_open_writer(tmp_path):
    db = Database(tmp_path / "owner.sqlite3")
    program = (
        f"import sys; sys.path.insert(0,{str(ROOT / 'src')!r}); "
        "from trading_terminal.database import Database; "
        f"Database({str(db.path)!r}).close()"
    )
    try:
        result = subprocess.run(
            [sys.executable, "-X", "utf8", "-c", program], capture_output=True, timeout=10
        )
        assert result.returncode != 0 and "其他进程".encode() in result.stderr
    finally:
        db.close()
    result = subprocess.run([sys.executable, "-c", program], capture_output=True, timeout=10)
    assert result.returncode == 0


def make_legacy(path):
    engine = create_engine(f"sqlite:///{path.as_posix()}")
    config = Config()
    config.set_main_option("script_location", str(ROOT / "migrations"))
    with engine.begin() as conn:
        config.attributes["connection"] = conn
        command.upgrade(config, "0005")
        conn.exec_driver_sql(
            "INSERT INTO accounts VALUES (1,'旧账号','模拟','1000','CNY','Asia/Shanghai','','0','0','原始备注',?)",
            (KNOWN,),
        )
        conn.exec_driver_sql("INSERT INTO instruments VALUES (1,'OLD','旧品种','股票','CNY','1','{}')")
        conn.exec_driver_sql(
            "INSERT INTO trades(id,account_id,instrument_id,direction,created,factor,currency) VALUES (1,1,1,1,?,'1','CNY')",
            (KNOWN,),
        )
        conn.exec_driver_sql(
            """INSERT INTO executions(id,trade_id,timestamp,side,qty,price,fee,spread,slippage,swap,
                adjustment,execution_type,notes) VALUES(1,1,?,'open','1','10','0','0','0','0','0','开仓','原始成交')""",
            (KNOWN,),
        )
        conn.exec_driver_sql(
            "INSERT INTO cash(account_id,timestamp,kind,amount,notes) VALUES(1,?,'入金','25','旧流水')",
            (NAIVE,),
        )
        conn.exec_driver_sql("INSERT INTO reviews VALUES(1,4,?)", (json.dumps({"事后总结": "原始复盘"}),))
        conn.exec_driver_sql("INSERT INTO definitions VALUES(1,'正确标签','用户标签',1,'{}')")
        conn.exec_driver_sql("INSERT INTO trade_values VALUES(1,1,'true')")
        conn.exec_driver_sql("INSERT INTO screenshots VALUES(1,1,4,?)", ("a" * 32 + ".png",))
        conn.exec_driver_sql(
            "INSERT INTO settings VALUES('account-profile/1',?)", (json.dumps({"broker": "原券商"}),)
        )
    engine.dispose()


def test_v11_upgrade_preserves_legacy_and_repeat_start(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    make_legacy(path)
    db = Database(path)
    previous = db.migration_backup
    assert previous and previous.is_file()
    with closing(sqlite3.connect(previous)) as original:
        assert original.execute("SELECT version_num FROM alembic_version").fetchone() == ("0005",)
        assert original.execute("SELECT timestamp FROM cash").fetchone() == (NAIVE,)
    store = Store(db, tmp_path)
    with db.read() as new:
        assert new.execute(
            "SELECT timestamp,timestamp_utc_ms,typeof(timestamp_utc_ms) FROM executions"
        ).fetchone() == (
            KNOWN,
            utc_ms(KNOWN),
            "integer",
        )
        assert new.execute("SELECT timestamp,timestamp_utc_ms FROM cash").fetchone() == (NAIVE, None)
        assert new.execute("SELECT definition_id,value FROM trade_values").fetchone() == (1, "true")
        assert new.execute("SELECT trade_id,stage,filename FROM screenshots").fetchone() == (
            1,
            4,
            "a" * 32 + ".png",
        )
    assert store.list("accounts")[0]["notes"] == "原始备注"
    assert store.account_profile(1) == {"broker": "原券商"}
    assert store.reviews(1)[4]["事后总结"] == "原始复盘"
    assert store.details(1)[1][0]["timestamp"] == "2026-01-01T00:00:00.123456+00:00"
    issues = store.time_issues()
    assert len(issues) == 1 and issues[0]["original_text"] == NAIVE
    with pytest.raises(ValueError, match="未确认"):
        Reporting(store).curves([1])
    db.close()
    second = Database(path)
    assert second.migration_backup is None
    second.close()


def test_failure_rolls_back_and_copy_restore_upgrades(tmp_path, monkeypatch):
    path = tmp_path / "legacy.sqlite3"
    make_legacy(path)
    handler = command.upgrade

    def fail(config, revision):
        config.attributes["connection"].exec_driver_sql("CREATE TABLE partial_failure (value INTEGER)")
        raise RuntimeError("注入故障")

    with monkeypatch.context() as context:
        context.setattr("trading_terminal.database.command.upgrade", fail)
        with pytest.raises(MigrationFailure, match="升级前备份"):
            Database(path)
    assert command.upgrade is handler
    with closing(sqlite3.connect(path)) as original:
        assert original.execute("SELECT version_num FROM alembic_version").fetchone() == ("0005",)
        assert (
            original.execute("SELECT name FROM sqlite_master WHERE name='partial_failure'").fetchone() is None
        )
        assert original.execute("SELECT name FROM accounts").fetchone() == ("旧账号",)
    db = Database(tmp_path / "destination.sqlite3")
    try:
        recovery = restore(db, path)
        assert recovery.exists()
        with db.read() as restored:
            assert restored.execute("SELECT name FROM accounts").fetchone() == ("旧账号",)
            assert restored.execute("SELECT version_num FROM alembic_version").fetchone() == ("0006",)
        corrupt = tmp_path / "corrupt.sqlite3"
        corrupt.write_bytes(b"invalid")
        with pytest.raises(sqlite3.DatabaseError):
            restore(db, corrupt)
        good = backup(db, tmp_path / "safe")
        with closing(sqlite3.connect(good)) as copy:
            assert copy.execute("SELECT name FROM accounts").fetchone() == ("旧账号",)
    finally:
        db.close()
    with closing(sqlite3.connect(path)) as untouched:
        assert untouched.execute("SELECT version_num FROM alembic_version").fetchone() == ("0005",)
