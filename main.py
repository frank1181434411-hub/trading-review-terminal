import argparse
import sys
from multiprocessing import freeze_support
from pathlib import Path

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--safe-mode", action="store_true")
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--strategy-worker", nargs=3, help=argparse.SUPPRESS)
    args = parser.parse_args()

    if args.strategy_worker:
        from trading_terminal.strategy_worker import runtime

        port, token, script = args.strategy_worker
        return runtime(int(port), token, script)
    from trading_terminal.ui.app import run

    return run(args)


if __name__ == "__main__":
    freeze_support()
    raise SystemExit(main())
