from dataclasses import dataclass
from enum import Enum
from subprocess import PIPE, Popen, TimeoutExpired
from threading import Event, Lock


class Cancelled(Exception):
    pass


class Status(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    CANCELLING = "cancelling"
    CANCELLED = "cancelled"
    FAILED = "failed"
    SUCCEEDED = "succeeded"


@dataclass(frozen=True)
class TaskState:
    status: Status = Status.PENDING
    current: int = 0
    total: int = 0
    message: str = ""
    error: str = ""


class Task:
    def __init__(self, progress=lambda *_: None):
        self._cancelled = Event()
        self._progress = progress
        self._gate = Lock()
        self._committing = False
        self._state = TaskState()

    @property
    def cancelled(self):
        return self._cancelled.is_set()

    @property
    def state(self):
        with self._gate:
            return self._state

    def _status(self, status, error=""):
        self._state = TaskState(status, self._state.current, self._state.total, self._state.message, error)

    def cancel(self):
        with self._gate:
            if not self._committing and self._state.status not in {
                Status.CANCELLED,
                Status.FAILED,
                Status.SUCCEEDED,
            }:
                self._cancelled.set()
                self._status(Status.CANCELLING)

    def commit_boundary(self):
        with self._gate:
            self.check()
            self._committing = True

    def check(self):
        if self.cancelled:
            raise Cancelled("操作已取消")

    def report(self, current, total, message):
        self.check()
        with self._gate:
            self._state = TaskState(self._state.status, current, total, message, self._state.error)
        self._progress(current, total, message)

    def run(self, action):
        try:
            with self._gate:
                self.check()
                self._status(Status.RUNNING)
            result = action(self)
            with self._gate:
                self.check()
                self._status(Status.SUCCEEDED)
            return result
        except Cancelled:
            with self._gate:
                self._status(Status.CANCELLED)
            raise
        except Exception as exc:
            with self._gate:
                self._status(Status.FAILED, str(exc))
            raise


def process_task(argv, task, *, cwd=None, stdin_data=None):
    """Run an explicit command without sharing an application database connection."""
    task.check()
    with Popen(argv, cwd=cwd, stdin=PIPE, stdout=PIPE, stderr=PIPE) as child:
        try:
            while True:
                task.check()
                try:
                    output, error = child.communicate(input=stdin_data, timeout=0.2)
                    break
                except TimeoutExpired:
                    stdin_data = None
            if child.returncode:
                raise RuntimeError(
                    f"子进程退出码 {child.returncode} · {error.decode('utf-8', 'replace').strip()}"
                )
            return output
        finally:
            if child.poll() is None:
                child.kill()
                child.communicate()
