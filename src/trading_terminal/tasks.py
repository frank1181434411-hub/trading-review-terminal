from threading import Event, Lock


class Cancelled(Exception):
    pass


class Task:
    def __init__(self, progress=lambda *_: None):
        self._cancelled = Event()
        self._progress = progress
        self._gate = Lock()
        self._committing = False

    @property
    def cancelled(self):
        return self._cancelled.is_set()

    def cancel(self):
        with self._gate:
            if not self._committing:
                self._cancelled.set()

    def commit_boundary(self):
        with self._gate:
            self.check()
            self._committing = True

    def check(self):
        if self.cancelled:
            raise Cancelled("操作已取消")

    def report(self, current, total, message):
        self.check()
        self._progress(current, total, message)
