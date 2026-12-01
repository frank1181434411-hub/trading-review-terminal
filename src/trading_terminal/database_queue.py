"""Serialize SQLite write leases and keep the writer connection on its owner thread."""

import os
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing
from queue import Queue
from threading import Lock, get_ident, local


class BufferedCursor:
    def __init__(self, cursor):
        self.description = cursor.description
        self.rowcount = cursor.rowcount
        self.lastrowid = cursor.lastrowid
        self._rows = iter(cursor.fetchall() if cursor.description else ())
        cursor.close()

    def fetchone(self):
        return next(self._rows, None)

    def fetchall(self):
        return list(self._rows)

    def __iter__(self):
        return self._rows


class WriteLease:
    def __init__(self):
        self.requests = Queue()
        self.ready = Future()
        self.finished = None
        self.active = True

    def call(self, action):
        if not self.active:
            raise RuntimeError("数据库事务已经结束")
        result = Future()
        self.requests.put((action, result))
        return result.result()

    def execute(self, sql, parameters=()):
        return self.call(lambda conn: BufferedCursor(conn.execute(sql, parameters)))

    def executemany(self, sql, parameters):
        return self.call(lambda conn: BufferedCursor(conn.executemany(sql, parameters)))

    def serve(self, connect):
        try:
            with closing(connect()) as conn:
                conn.execute("BEGIN IMMEDIATE")
                self.ready.set_result(None)
                while True:
                    action, result = self.requests.get()
                    if result is None:
                        conn.commit() if action else conn.rollback()
                        return
                    try:
                        result.set_result(action(conn))
                    except BaseException as exc:
                        result.set_exception(exc)
        except BaseException as exc:
            if not self.ready.done():
                self.ready.set_exception(exc)
            raise

    def finish(self, commit):
        self.active = False
        self.requests.put((commit, None))
        self.finished.result()


class WriteCoordinator:
    def __init__(self, path):
        self.path = path
        self.pid = os.getpid()
        self.references = 0
        self.session = local()
        self.owner = path.with_name("." + path.name + ".owner").open("a+b")
        try:
            self.owner.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(self.owner.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.owner.close()
            raise RuntimeError("账本已由其他进程打开，无法获得写入权限") from exc
        self.thread_id = None
        self.executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="sqlite-writer", initializer=self.identify
        )

    def identify(self):
        self.thread_id = get_ident()

    def submit(self, action, *args):
        if os.getpid() != self.pid:
            raise RuntimeError("子进程只能返回结果，由主进程写入账本")
        if get_ident() == self.thread_id or getattr(self.session, "lease", None) is not None:
            raise RuntimeError("当前写事务不能再次排队，请使用已有连接")
        return self.executor.submit(action, *args)

    def start(self, connect):
        lease = WriteLease()
        lease.finished = self.submit(lease.serve, connect)
        lease.ready.result()
        return lease

    def close(self):
        self.executor.shutdown(wait=True)
        self.owner.close()


_registry = {}
_registry_lock = Lock()


def attach(path):
    with _registry_lock:
        writer = _registry.get(path)
        if writer is None:
            writer = _registry[path] = WriteCoordinator(path)
        writer.references += 1
        return writer


def detach(writer):
    with _registry_lock:
        writer.references -= 1
        if not writer.references:
            writer.close()
            del _registry[writer.path]
