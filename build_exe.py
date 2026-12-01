import shutil
import subprocess
import sys
from os import environ
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NAME = "TradingReviewTerminal"


def main():
    args = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--onedir",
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
    program = ROOT / "dist" / NAME
    shutil.copytree(ROOT / "mods" / "example_mod", program / "examples" / "example_mod", dirs_exist_ok=True)
    shutil.copyfile(ROOT / "README.md", program / "README.md")
    shutil.copytree(ROOT / "docs", program / "docs", dirs_exist_ok=True)
    print(program / f"{NAME}.exe")


if __name__ == "__main__":
    main()
