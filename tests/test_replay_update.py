from datetime import UTC, datetime, timedelta
from decimal import Decimal
from threading import Thread
from time import monotonic, sleep

import pytest

from trading_terminal.market import cache_rows
from trading_terminal.market_sync import fetch_history
from trading_terminal.replay import Rules, aggregate, available_periods, eligible_datasets, simulate
from trading_terminal.reports_import import aware_local
from trading_terminal.strategy_worker import run_strategy
from trading_terminal.tasks import Cancelled, Task


START = datetime(2025, 5, 29, tzinfo=UTC)


def time_row(moment, opening=10, low=9, high=13):
    return dict(timestamp=moment.isoformat(), open=opening, low=low, high=high, close=11)


def rule(t1=False):
    return Rules(*(Decimal(v) for v in (100, 1, 1, 1, 1, 0, 1)), t1, lambda stamp: stamp[:10])


def test_tick_fallback_without_interpolation():
    class Provider:
        def ticks(self, symbol, start, end):
            return []

        def bars(self, symbol, start, end):
            return [
                dict(time=int(start.timestamp()) + i * 60, open=10, high=11, low=9, close=10)
                for i in range(3)
            ]

    end = START + timedelta(minutes=3)
    precision, data = fetch_history(Provider(), "TEST", START, end, Task(), "bid")
    assert precision == "1m" and len(list(data)) == 3
    assert "30s" not in available_periods(precision)


def test_tick_sample_and_no_lookahead():
    class Provider:
        def ticks(self, symbol, start, end):
            stamp = int(start.timestamp() * 1000)
            return [
                {"time_msc": stamp + interval, "bid": price}
                for interval, price in ((1, 10), (1000, 12), (30001, 13))
            ]

    precision, bars = fetch_history(Provider(), "TEST", START, START + timedelta(minutes=1), Task(), "bid")
    materialized = [{**row, "timestamp": row["timestamp"].isoformat()} for row in bars]
    assert precision == "30s" and len(materialized) == 2
    assert aggregate(materialized[:1], precision, "1m")[0]["high"] == 12
    assert aggregate(materialized, precision, "1m")[0]["high"] == 13


def test_replay_gate_and_conservative_fills(ledger):
    store, *_ = ledger
    bars = [time_row(START), time_row(START + timedelta(minutes=1)), time_row(START + timedelta(days=1))]
    cache_rows(store, bars[:2], "TEST", "MT5", "1m")
    assert eligible_datasets(store) == []

    def strategy(bar, portfolio):
        return {"action": "buy", "stop": 9, "target": 12}

    assert simulate(bars[:2], rule(), strategy, Task())["成交"][0]["原因"] == "止损"
    assert not simulate(bars[:2], rule(t1=True), strategy, Task())["成交"]
    assert len(simulate(bars, rule(t1=True), strategy, Task())["成交"]) == 1


def test_strategy_child_and_forced_cancellation(tmp_path):
    script = tmp_path / "strategy.py"
    script.write_text("def on_bar(bar, portfolio):\n    return {'action':'buy'}\n", encoding="utf-8")
    result = run_strategy(script, [time_row(START)], rule(), Task())
    assert not result["最后仍持仓"]
    marker = tmp_path / "entered"
    script.write_text(
        "import time\nfrom pathlib import Path\ndef on_bar(bar, state):\n"
        f"    Path({str(marker)!r}).touch()\n    time.sleep(60)\n",
        encoding="utf-8",
    )
    task = Task()

    def cancel():
        deadline = monotonic() + 10
        while not marker.exists() and monotonic() < deadline:
            sleep(0.02)
        task.cancel()

    trigger = Thread(target=cancel)
    trigger.start()
    started = monotonic()
    try:
        with pytest.raises(Cancelled):
            run_strategy(script, [time_row(START)], rule(), task)
    finally:
        trigger.join()
    assert marker.exists() and monotonic() - started < 8


def test_dst_refuses_ambiguous_import_time():
    with pytest.raises(ValueError, match="夏令时"):
        aware_local("2025-11-02T01:30:00", "America/New_York")
    assert aware_local("2025-11-02T01:30:00-04:00", "America/New_York").endswith("+00:00")
