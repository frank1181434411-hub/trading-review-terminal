from threading import Event


class Cancelled(Exception):
    pass


class Task:
    def __init__(self, progress=lambda *_: None):
        self._cancelled = Event()
        self._progress = progress

    @property
    def cancelled(self):
        return self._cancelled.is_set()

    def cancel(self):
        self._cancelled.set()

    def check(self):
        if self.cancelled:
            raise Cancelled("操作已取消")

    def report(self, current, total, message):
        self.check()
        self._progress(current, total, message)
