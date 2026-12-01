import json
import os
import runpy
import secrets
import socket
import subprocess
import sys
from pathlib import Path
from time import monotonic

from .replay import simulate
from .tasks import Task

MAX_LINE = 262144


def send(sock, payload):
    data = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
    if len(data) > MAX_LINE:
        raise ValueError("策略消息过大")
    sock.sendall(data)


class Channel:
    def __init__(self, connection):
        self.sock = connection
        self.pending = b""

    def receive(self, task, timeout=10):
        deadline = monotonic() + timeout
        while b"\n" not in self.pending:
            task.check()
            if monotonic() > deadline:
                raise TimeoutError("策略脚本响应超时")
            try:
                data = self.sock.recv(16384)
            except TimeoutError:
                continue
            if not data or len(self.pending) + len(data) > MAX_LINE:
                raise ValueError("策略进程已退出或消息无效")
            self.pending += data
        msg, self.pending = self.pending.split(b"\n", 1)
        return json.loads(msg)


def runtime(port, token, script):
    # Strategy scripts run as the signed-in user after explicit selection.
    with socket.create_connection(("127.0.0.1", port), timeout=10) as connection:
        connection.settimeout(0.2)
        channel = Channel(connection)
        send(connection, {"token": token})
        task = Task()
        try:
            strategy = runpy.run_path(script)["on_bar"]
            send(connection, {"ready": True})
            while True:
                message = channel.receive(task, timeout=3600)
                if message.get("finish"):
                    return 0
                answer = strategy(message["bar"], message["portfolio"])
                send(connection, {"signal": answer})
        except Exception as exc:
            send(connection, {"error": f"策略脚本运行失败（{type(exc).__name__}）"})
            return 1


def run_strategy(script, data, rules, task):
    script = Path(script).resolve(strict=True)
    if script.suffix.lower() != ".py":
        raise ValueError("请选择本地 Python 策略脚本")
    token = secrets.token_hex(32)
    command = [sys.executable]
    if not getattr(sys, "frozen", False):
        command.append(str(Path(__file__).resolve().parents[2] / "main.py"))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(0.2)
        command += ["--strategy-worker", str(listener.getsockname()[1]), token, str(script)]
        child = subprocess.Popen(
            command,
            cwd=script.parent,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"},
        )
        try:
            deadline = monotonic() + 20
            while True:
                task.check()
                if child.poll() is not None or monotonic() > deadline:
                    raise RuntimeError("无法连接策略子进程")
                try:
                    connection, _ = listener.accept()
                    break
                except TimeoutError:
                    continue
            with connection:
                connection.settimeout(0.2)
                channel = Channel(connection)
                if channel.receive(task).get("token") != token:
                    raise ValueError("策略子进程握手失败")
                ready = channel.receive(task)
                if not ready.get("ready"):
                    raise ValueError(ready.get("error", "策略无法加载"))

                def strategy(bar, portfolio):
                    task.check()
                    send(connection, {"bar": bar, "portfolio": portfolio})
                    result = channel.receive(task)
                    if "error" in result:
                        raise ValueError(result["error"])
                    return result["signal"]

                result = simulate(data, rules, strategy, task)
                send(connection, {"finish": True})
                return result
        finally:
            try:
                child.wait(timeout=0.25)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)
