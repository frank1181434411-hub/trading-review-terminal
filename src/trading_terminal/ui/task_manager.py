from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, Signal

from ..tasks import Cancelled, Task


class WorkerSignals(QObject):
    done = Signal(object)
    failed = Signal(str)
    progress = Signal(int, int, str)
    cancelled = Signal()


class Worker(QRunnable):
    def __init__(self, action, with_task=False):
        super().__init__()
        self.action = action if with_task else lambda _: action()
        self.signals = WorkerSignals()
        self.task = Task(self.signals.progress.emit)

    def run(self):
        try:
            self.signals.done.emit(self.task.run(self.action))
        except Cancelled:
            self.signals.cancelled.emit()
        except Exception as exc:
            self.signals.failed.emit(str(exc))


class TaskManager(QObject):
    idle = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.pool = QThreadPool(self)
        self._workers = set()
        self._closing = False

    def start(self, worker, *, done, failed, cancelled, progress):
        if self._closing:
            raise RuntimeError("后台任务管理器已在关闭")
        self._workers.add(worker)

        def complete(callback, *args):
            self._workers.discard(worker)
            try:
                callback(*args)
            finally:
                if not self._workers:
                    self.idle.emit()

        queued = Qt.ConnectionType.QueuedConnection
        worker.signals.done.connect(lambda value: complete(done, value), queued)
        worker.signals.failed.connect(lambda error: complete(failed, error), queued)
        worker.signals.cancelled.connect(lambda: complete(cancelled), queued)
        worker.signals.progress.connect(progress, queued)
        self.pool.start(worker)
        return worker.task

    def shutdown(self):
        self._closing = True
        for worker in tuple(self._workers):
            worker.task.cancel()

    def wait(self):
        self.pool.waitForDone()
