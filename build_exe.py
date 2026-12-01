import shutil
import subprocess
import sys
from os import environ
from pathlib import Path
from runpy import run_path

from PySide6.QtCore import QLibraryInfo

ROOT = Path(__file__).resolve().parent
NAME = "TradingReviewTerminal"
VERSION = run_path(str(ROOT / "src" / "trading_terminal" / "__init__.py"))["__version__"]
DIST = ROOT / "dist" / f"v{VERSION}"


def main():
    translations = Path(QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath))
    zh_cn = translations / "qtbase_zh_CN.qm"
    if not zh_cn.is_file():
        raise FileNotFoundError(f"缺少 Qt 简体中文资源 {zh_cn}")
    args = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--distpath",
        str(DIST),
        "--add-data",
        f"{zh_cn}:translations",
        "--windowed",
        "--name",
        NAME,
        "--paths",
        str(ROOT / "src"),
        "--add-data",
        "migrations:migrations",
        "--collect-data",
        "tzdata",
        "--collect-data",
        "exchange_calendars",
        "--hidden-import",
        "keyring.backends.Windows",
        "main.py",
    ]
    cache = ROOT / "build" / "pyinstaller-cache"
    cache.mkdir(parents=True, exist_ok=True)
    subprocess.run(args, check=True, cwd=ROOT, env={**environ, "PYINSTALLER_CONFIG_DIR": str(cache)})
    program = DIST / NAME
    shutil.copytree(ROOT / "mods" / "example_mod", program / "examples" / "example_mod", dirs_exist_ok=True)
    shutil.copyfile(ROOT / "README.md", program / "README.md")
    shutil.copytree(ROOT / "docs", program / "docs", dirs_exist_ok=True)
    print(program / f"{NAME}.exe")


if __name__ == "__main__":
    main()
