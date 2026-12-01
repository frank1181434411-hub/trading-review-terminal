import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp
from zipfile import ZIP_DEFLATED, ZipFile

from .backup import SCREENSHOT, backup, check, restore
from .extensions import Extensions
from .paths import persistent
from .store import packed
from .tasks import Task

DATABASE = "database.sqlite3"
MAX_BACKUP_BYTES = 16 * 1024**3


def attachments(database):
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as conn:
        check(conn)
        names = [name for (name,) in conn.execute("SELECT filename FROM screenshots")]
    if any(not SCREENSHOT.fullmatch(name) for name in names):
        raise ValueError("备份包含不受支持的截图文件名")
    return names


def create_bundle(store, destination, task=None):
    task = task or Task()
    destination = persistent(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise FileExistsError("已存在同名 ZIP 文件")
    with TemporaryDirectory(prefix=".backup-", dir=destination.parent) as folder:
        task.report(0, 0, "正在生成一致的 SQLite 快照")
        db = backup(store.db, folder)
        screenshot_dir = Extensions(store).screenshot_dir()
        names = attachments(db)
        staged_zip = Path(folder) / "backup.zip"
        with ZipFile(staged_zip, "x", compression=ZIP_DEFLATED, compresslevel=4) as archive:
            archive.write(db, DATABASE)
            for index, name in enumerate(names):
                task.report(index, len(names) + 1, "正在压缩数据库与截图")
                image = screenshot_dir / name
                if not image.is_file() or not image.resolve().is_relative_to(screenshot_dir.resolve()):
                    raise ValueError(f"截图缺失或位于截图目录之外 {name}")
                archive.write(image, "screenshots/" + name)
        task.commit_boundary()
        staged_zip.rename(destination)
    return destination


def restore_bundle(store, source, task=None):
    task = task or Task()
    with ZipFile(source, "r") as archive:
        files = archive.infolist()
        names = [entry.filename for entry in files]
        if (
            len(set(names)) != len(names)
            or DATABASE not in names
            or sum(entry.file_size for entry in files) > MAX_BACKUP_BYTES
            or any(
                name != DATABASE
                and not (
                    name.startswith("screenshots/")
                    and SCREENSHOT.fullmatch(name.removeprefix("screenshots/"))
                )
                for name in names
            )
        ):
            raise ValueError("ZIP 备份包含非法路径、重复项目或超出大小限制")
        root = Extensions(store).screenshot_dir().resolve().parent
        root.mkdir(parents=True, exist_ok=True)
        staged = Path(mkdtemp(prefix="restored-screenshots-", dir=root))
        keep = False
        try:
            with TemporaryDirectory(prefix="restore-db-", dir=store.db.path.parent) as scratch:
                db = Path(scratch) / DATABASE
                with archive.open(DATABASE) as item, db.open("xb") as output:
                    shutil.copyfileobj(item, output)
                expected = attachments(db)
                if (set(names) - {DATABASE}) != {"screenshots/" + name for name in expected}:
                    raise ValueError("ZIP 内截图与数据库索引不一致")
                for index, name in enumerate(expected):
                    task.report(index, len(expected) + 1, "正在校验并还原截图")
                    with archive.open("screenshots/" + name) as item, (staged / name).open("xb") as output:
                        shutil.copyfileobj(item, output)
                with closing(sqlite3.connect(db)) as conn:
                    conn.execute(
                        "INSERT OR REPLACE INTO settings VALUES('screenshots',?)", (packed(str(staged)),)
                    )
                    conn.commit()
                task.report(len(expected), len(expected) + 1, "正在切换数据库快照")
                task.commit_boundary()
                recovery = restore(store.db, db)
                keep = True
                return recovery
        finally:
            if not keep:
                for path in staged.iterdir():
                    path.unlink()
                staged.rmdir()
