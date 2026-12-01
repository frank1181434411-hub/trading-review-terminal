import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from threading import Condition, local
from uuid import uuid4
from weakref import finalize

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine
from sqlalchemy.engine import URL
from sqlalchemy.pool import NullPool

from .backup import backup, check
from .database_queue import attach, detach
from .paths import persistent, resources

BUSY_TIMEOUT_MS = 10_000


class MigrationFailure(RuntimeError):
    pass


class Database:
    def __init__(self, path, *, migration_path=None):
        self.path = persistent(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._writer = attach(self.path)
        self._release = finalize(self, detach, self._writer)
        self._condition = Condition()
        self._callers = local()
        self._closed = False
        self._active = 0
        self.migration_backup = None
        self.engine = create_engine(
            URL.create("sqlite", database=str(self.path)), creator=self._connect, poolclass=NullPool
        )
        try:
            self._writer.submit(self._upgrade, migration_path).result()
        except BaseException:
            self.close()
            raise

    def _connect(self, *, readonly=False):
        url = self.path.as_uri() + ("?mode=ro" if readonly else "?mode=rwc")
        conn = sqlite3.connect(url, uri=True, isolation_level=None, timeout=BUSY_TIMEOUT_MS / 1000)
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        if readonly:
            conn.execute("PRAGMA query_only=ON")
        return conn

    def _upgrade(self, migration_path):
        directory = Path(migration_path or resources() / "migrations")
        config = Config()
        config.set_main_option("script_location", str(directory).replace("%", "%%"))
        head = ScriptDirectory.from_config(config).get_current_head()
        try:
            with self.engine.connect() as connection:
                mode = connection.exec_driver_sql("PRAGMA journal_mode=WAL").scalar()
                if mode != "wal":
                    raise ValueError("SQLite 无法启用 WAL")
                connection.exec_driver_sql("BEGIN IMMEDIATE")
                current = MigrationContext.configure(connection).get_current_revision()
                if current == head:
                    connection.commit()
                    return
                if current is None:
                    business = connection.exec_driver_sql("""SELECT 1 FROM sqlite_master
                        WHERE type='table' AND name NOT IN ('alembic_version','sqlite_sequence') LIMIT 1""").first()
                    if business:
                        raise ValueError("账本没有可识别的 Alembic 版本")
                else:
                    self.migration_backup = backup(self, self.path.parent / "before-upgrade")
                config.attributes["connection"] = connection
                command.upgrade(config, "head")
                check(connection.connection.driver_connection)
                connection.commit()
        except Exception as exc:
            detail = f"。升级前备份 {self.migration_backup}" if self.migration_backup else ""
            raise MigrationFailure(f"数据库升级未完成，事务已回滚{detail}。{exc}") from exc

    @contextmanager
    def activity(self):
        with self._condition:
            if self._closed:
                raise RuntimeError("账本连接已经关闭")
            self._active += 1
            self._callers.depth = getattr(self._callers, "depth", 0) + 1
        try:
            yield
        finally:
            with self._condition:
                self._active -= 1
                self._callers.depth -= 1
                self._condition.notify_all()

    @contextmanager
    def write(self):
        with self.activity():
            session = self._writer.session
            prior = getattr(session, "lease", None)
            if prior is not None:
                name = "nested_" + uuid4().hex
                prior.execute(f"SAVEPOINT {name}")
                try:
                    yield prior
                except BaseException:
                    prior.execute(f"ROLLBACK TO {name}")
                    raise
                finally:
                    prior.execute(f"RELEASE {name}")
                return
            lease = self._writer.start(self._connect)
            session.lease = lease
            try:
                yield lease
            except BaseException:
                lease.finish(False)
                raise
            else:
                lease.finish(True)
            finally:
                del session.lease

    def maintenance(self, action):
        """Run a connection-owned maintenance operation outside a SQL transaction."""
        if getattr(self._writer.session, "lease", None) is not None:
            raise RuntimeError("写事务中不能执行维护操作")

        def run():
            with closing(self._connect()) as conn:
                return action(conn)

        with self.activity():
            return self._writer.submit(run).result()

    def transaction(self, action):
        """Queue a complete bulk transaction, avoiding a queue hop per SQL statement."""

        def run(conn):
            conn.execute("BEGIN IMMEDIATE")
            try:
                result = action(conn)
                conn.commit()
                return result
            except BaseException:
                conn.rollback()
                raise

        return self.maintenance(run)

    @contextmanager
    def read(self):
        with self.activity():
            current = getattr(self._callers, "reader", None)
            if current is not None:
                yield current
                return
            with closing(self._connect(readonly=True)) as connection:
                connection.execute("BEGIN")
                self._callers.reader = connection
                try:
                    yield connection
                finally:
                    del self._callers.reader

    def close(self):
        with self._condition:
            if getattr(self._callers, "depth", 0):
                raise RuntimeError("请先结束当前的数据库操作")
            if self._closed:
                return
            self._closed = True
            self._condition.wait_for(lambda: self._active == 0)
        self.engine.dispose()
        self._release()
