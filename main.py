import argparse
import sys
from pathlib import Path

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--safe-mode", action="store_true")
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()

    from trading_terminal.ui.app import run

    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
