"""Separate packaged resources from writable workspace paths."""

import json
import os
import sys
from pathlib import Path
from uuid import uuid4

SOURCE = Path(__file__).resolve().parents[2]


def resources():
    return Path(getattr(sys, "_MEIPASS", SOURCE)).resolve()


def persistent(path, bundle=None):
    resolved = Path(path).resolve()
    if bundle is None and getattr(sys, "frozen", False):
        bundle = getattr(sys, "_MEIPASS", None)
    if bundle and resolved.is_relative_to(Path(bundle).resolve()):
        raise ValueError("数据路径不能位于程序资源或临时解压目录")
    return resolved


def find_workspace(explicit=None, *, executable=None, bundle=None, source=SOURCE):
    if bundle is None and getattr(sys, "frozen", False):
        bundle = getattr(sys, "_MEIPASS", None)
    if explicit is not None:
        return persistent(explicit, bundle)
    exe = executable or (sys.executable if getattr(sys, "frozen", False) else None)
    if exe is None:
        return persistent(source, bundle)
    folder = Path(exe).resolve().parent
    for directory in folder.parents:
        if (directory / "AGENTS.md").is_file() and (directory / "dist") in folder.parents:
            return persistent(directory, bundle)
    if bundle and folder.is_relative_to(Path(bundle).resolve()):
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local" / "share"))
        return persistent(base / "TradingReviewTerminal", bundle)
    return persistent(folder, bundle)


def write_json(path, value):
    path = persistent(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.parent / (".workspace-" + uuid4().hex + ".tmp")
    try:
        with pending.open("x", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


class WorkspacePaths:
    def __init__(self, root):
        self.root = persistent(root)
        self.config = self.resolve("config/workspace.json")

    def resolve(self, path):
        return persistent(self.root / Path(path))

    def load_config(self):
        if not self.config.exists():
            return {}
        result = json.loads(self.config.read_text(encoding="utf-8"))
        if not isinstance(result, dict):
            raise ValueError("工作区配置必须为 JSON 对象")
        return result

    def database(self):
        return self.resolve(self.load_config().get("database") or "data/terminal.sqlite3")

    def choose_database(self, path):
        target = self.resolve(path)
        config = {**self.load_config(), "database": str(target)}
        write_json(self.config, config)
