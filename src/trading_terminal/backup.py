import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


def check(conn):
    if conn.execute("PRAGMA quick_check").fetchone() != ("ok",):
        raise ValueError("SQLite 完整性检查失败")
    if conn.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("SQLite 外键检查失败")


def backup(database, directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
    path = directory / f"terminal-{stamp}.sqlite3"
    try:
        with database.read() as source:
            with closing(sqlite3.connect(path)) as target:
                source.backup(target)
                check(target)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path


def restore(database, path):
    path = Path(path).resolve(strict=True)
    if path == database.path:
        raise ValueError("请选择独立的备份文件")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as source:
        check(source)
        version = source.execute("SELECT version_num FROM alembic_version").fetchone()
        with database.read() as current:
            target_version = current.execute("SELECT version_num FROM alembic_version").fetchone()
            if version != target_version:
                raise ValueError("备份数据库版本与当前版本不同")
        recovery = backup(database, database.path.parent / "before-restore")
        with database.read() as target:
            source.backup(target)
            check(target)
    return recovery


def automatic(database, directory, keep=14, interval=86400):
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
    path = Path(path).resolve()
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
