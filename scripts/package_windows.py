"""Build a clean portable ZIP from the already packaged Windows output."""

import argparse
import hashlib
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from runpy import run_path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
VERSION = run_path(str(ROOT / "src" / "trading_terminal" / "__init__.py"))["__version__"]
TITLE = "TradingReviewTerminal"
DIST = ROOT / "dist"
RUNTIME = DIST / f"v{VERSION}" / TITLE
ZIP_NAME = f"{TITLE}-{VERSION}-win-x64.zip"
PRIVATE = {"data", "config", "logs", "screenshots", "backups", "exports", "market_data", "mods"}
GUIDE = """# 交易复盘终端 Windows 64 位

完整解压后，打开 TradingReviewTerminal 文件夹并双击 TradingReviewTerminal.exe。
请保留同目录的 _internal 文件夹。程序首次启动在解压目录内创建工作区。
中文使用指南位于 docs/USER_GUIDE.md。
"""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--verify-only", action="store_true")
    opts = parser.parse_args()
    assets = [path for path in sorted(RUNTIME.rglob("*")) if path.is_file()]
    if not (RUNTIME / f"{TITLE}.exe").is_file() or not (RUNTIME / "_internal").is_dir():
        raise FileNotFoundError("请先运行 build.bat 生成完整 Windows 运行目录")
    archive = DIST / ZIP_NAME
    with TemporaryDirectory(dir=DIST, prefix="portable-") as folder:
        stage = Path(folder) / ZIP_NAME
        if not opts.verify_only:
            with ZipFile(stage, "x", compression=ZIP_DEFLATED, compresslevel=6) as output:
                for asset in assets:
                    relative = asset.relative_to(RUNTIME)
                    if relative.parts[0] in PRIVATE or asset.suffix.lower() in {
                        ".sqlite",
                        ".sqlite3",
                        ".db",
                        ".xlsx",
                    }:
                        raise ValueError(f"拒绝打包工作区文件 {relative}")
                    output.write(asset, (Path(TITLE) / relative).as_posix())
                output.writestr(TITLE + "/解压后先读.md", GUIDE)
        with ZipFile(archive if opts.verify_only else stage) as output:
            bad = output.testzip()
            if bad:
                raise ValueError(f"ZIP 校验失败 {bad}")
            # Extract outside dist so the application uses the portable workspace rule.
            qa_root = ROOT / "build"
            qa_root.mkdir(exist_ok=True)
            with TemporaryDirectory(prefix="trading-terminal-qa-", dir=qa_root) as test_root:
                output.extractall(test_root)
                portable = Path(test_root) / TITLE
                subprocess.run(
                    [str(portable / f"{TITLE}.exe"), "--smoke"], cwd=portable, timeout=45, check=True
                )
                database = portable / "data" / "terminal.sqlite3"
                if not database.is_file():
                    raise ValueError("解压运行后没有在便携目录创建数据库")
                with closing(sqlite3.connect(database)) as conn:
                    assert conn.execute("SELECT count(*) FROM accounts").fetchone() == (0,)
                assert (portable / "mods").is_dir()
        if not opts.verify_only:
            stage.rename(archive)
    with archive.open("rb") as handle:
        print(f"SHA-256 {hashlib.file_digest(handle, 'sha256').hexdigest()}")
    print(f"{archive} ({archive.stat().st_size / 1024**2:.1f} MiB)")


if __name__ == "__main__":
    main()
