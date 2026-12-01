import sqlite3
import re
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from .paths import persistent


SCREENSHOT = re.compile(r"[a-f0-9]{32}\.png\Z", re.IGNORECASE)


def check(conn):
    if conn.execute("PRAGMA quick_check").fetchone() != ("ok",):
        raise ValueError("SQLite 完整性检查失败")
    if conn.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("SQLite 外键检查失败")


def backup(database, directory):
    directory = persistent(directory)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
    path = directory / f"terminal-{stamp}-{uuid4().hex[:8]}.sqlite3"
    staged = path.with_suffix(".tmp")
    try:
        with database.read() as source:
            with closing(sqlite3.connect(staged)) as target:
                source.backup(target)
                check(target)
        staged.rename(path)
    finally:
        staged.unlink(missing_ok=True)
    return path


def restore(database, path):
    path = persistent(path)
    if path == database.path:
        raise ValueError("请选择独立的备份文件")
    with TemporaryDirectory(prefix=".restore-", dir=database.path.parent) as scratch:
        staged = Path(scratch) / "staged.sqlite3"
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as source:
            source.execute("PRAGMA trusted_schema=OFF")
            check(source)
            with closing(sqlite3.connect(staged)) as working:
                source.backup(working)
        from .database import Database

        upgrade = Database(staged)
        upgrade.close()

        def publish(target):
            with closing(sqlite3.connect(staged)) as working:
                working.execute("PRAGMA trusted_schema=OFF")
                expected = "SELECT name,sql FROM sqlite_master WHERE type IN ('view','trigger') ORDER BY name"
                if working.execute(expected).fetchall() != target.execute(expected).fetchall():
                    raise ValueError("备份数据库包含不兼容的视图或触发器")
                filenames = working.execute("SELECT filename FROM screenshots").fetchall()
                if any(not isinstance(name, str) or not SCREENSHOT.fullmatch(name) for (name,) in filenames):
                    raise ValueError("备份包含不受支持的截图文件名")
                permissions = target.execute(
                    "SELECT key,value FROM settings WHERE key='mods' OR key LIKE 'mod/%'"
                ).fetchall()
                working.execute("DELETE FROM settings WHERE key='mods' OR key LIKE 'mod/%'")
                working.executemany("INSERT INTO settings VALUES(?,?)", permissions)
                working.commit()
                check(working)
                recovery = backup(database, database.path.parent / "before-restore")
                working.backup(target)
                return recovery

        return database.maintenance(publish)


def automatic(database, directory, keep=7, interval=86400):
    directory = Path(directory)
    files = sorted(directory.glob("terminal-*.sqlite3"), reverse=True)
    age = datetime.now(timezone.utc).timestamp() - files[0].stat().st_mtime if files else interval
    if age < interval:
        return None
    path = backup(database, directory)
    for stale in files[max(0, keep - 1) :]:
        stale.unlink(missing_ok=True)
    return path


def migrate_database(database, path):
    path = persistent(path)
    if path.exists():
        raise FileExistsError(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    staged = path.parent / f".migration-{uuid4().hex}.sqlite3"
    try:
        with database.read() as source:
            with closing(sqlite3.connect(staged)) as target:
                source.backup(target)
                check(target)
        staged.rename(path)
    finally:
        staged.unlink(missing_ok=True)
    return path
