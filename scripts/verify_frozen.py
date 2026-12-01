"""Exercise the actual frozen Qt app in an isolated workspace via a test-only external MOD."""

import argparse
import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
EXE = ROOT / "dist" / "v1.1.0" / "TradingReviewTerminal" / "TradingReviewTerminal.exe"


def invoke(exe, workspace, *flags):
    completed = subprocess.run([str(exe), "--workspace", str(workspace), *flags], timeout=100)
    if completed.returncode:
        logfile = workspace / "logs" / "terminal.log"
        error = logfile.read_text(encoding="utf-8") if logfile.exists() else ""
        trace = workspace / "verify-error.txt"
        if trace.is_file():
            error += "\n" + trace.read_text(encoding="utf-8")
        raise RuntimeError(f"Frozen app failed ({completed.returncode})\n{error}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--exe", type=Path, default=EXE)
    exe = parser.parse_args().exe.resolve()
    workspace = ROOT / "build" / ("verify-frozen-" + uuid4().hex[:8])
    workspace.mkdir(parents=True)
    invoke(exe, workspace, "--smoke")
    assert (exe.parent / "_internal" / "translations" / "qtbase_zh_CN.qm").is_file()
    assert len(list((workspace / "backups" / "automatic").glob("*.sqlite3"))) == 1
    location = workspace / "mods" / "frozen_verifier"
    location.mkdir(parents=True)
    manifest = {
        "id": "frozen_verifier",
        "name": "Frozen verification",
        "version": "1.0.0",
        "description": "Disposable local GUI verification",
        "author": "Project tests",
        "entrypoint": "main.py",
        "api_version": "1.0",
        "min_app_version": "1.0.0",
        "dependencies": [],
        "permissions": [],
    }
    metadata = json.dumps(manifest).encode("utf-8")
    (location / "manifest.json").write_bytes(metadata)
    script = ROOT / "scripts" / "frozen_fixture.py"
    entry = location / "main.py"
    shutil.copyfile(script, entry)
    digest = hashlib.sha256(metadata + b"\0" + entry.read_bytes()).hexdigest()
    shutil.copytree(
        ROOT / "mods" / "example_mod",
        workspace / "mods" / "example_mod",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    with sqlite3.connect(workspace / "data" / "terminal.sqlite3") as conn:
        conn.execute("INSERT INTO settings VALUES(?,?)", ("mod/frozen_verifier", json.dumps(digest)))
    for stage in ("first", "second"):
        invoke(exe, workspace)
        marker = workspace / f"{stage}.json"
        if not marker.exists():
            error = workspace / "verify-error.txt"
            raise RuntimeError(error.read_text(encoding="utf-8") if error.exists() else f"Missing {marker}")
        print(marker.read_text(encoding="utf-8"))
    invoke(exe, workspace, "--safe-mode", "--smoke")
    print(
        "Windows EXE startup, account, trade, XLSX, restart, outside MOD page/metric, Parquet, replay gate and strategy subprocess: passed"
    )
    print(workspace)


if __name__ == "__main__":
    sys.exit(main())
