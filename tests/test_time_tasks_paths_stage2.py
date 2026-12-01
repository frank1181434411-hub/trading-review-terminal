import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from trading_terminal.ntp_clock import NetworkClock, ntp_packet, offset_from_reply
from trading_terminal.numeric import FieldError
from trading_terminal.paths import WorkspacePaths, find_workspace
from trading_terminal.tasks import Cancelled, Status, Task, process_task
from trading_terminal.timebase import broker_time_to_utc, in_zone, utc, utc_ms


def test_exact_utc_milliseconds_and_calendar_boundaries():
    assert utc_ms("1969-12-31T23:59:59.999999Z") == -1
    assert utc(-1) == "1969-12-31T23:59:59.999000+00:00"
    trade = "2025-12-31T17:00:00.456+00:00"
    assert in_zone(utc_ms(trade), "Asia/Shanghai").date().isoformat() == "2026-01-01"
    assert in_zone(trade, "America/New_York").date().isoformat() == "2025-12-31"
    assert utc("2025-12-31T19:00:00-05:00") == "2026-01-01T00:00:00.000000+00:00"
    with pytest.raises(FieldError, match="UTC 偏移"):
        utc_ms("2026-01-01 12:00")


def test_broker_zone_dst_uses_history_and_handles_folds():
    winter = broker_time_to_utc("2025.01.15 09:30:00", "America/New_York")
    summer = broker_time_to_utc("2025.07.15 09:30:00", "America/New_York")
    assert winter[11:16] == "14:30" and summer[11:16] == "13:30"
    seam = "2025-11-02T01:30:00"
    with pytest.raises(FieldError, match="重复"):
        broker_time_to_utc(seam, "America/New_York")
    first = broker_time_to_utc(seam, "America/New_York", fold=0)
    second = broker_time_to_utc(seam, "America/New_York", fold=1)
    assert utc_ms(second) - utc_ms(first) == 3_600_000
    with pytest.raises(FieldError, match="跳过"):
        broker_time_to_utc("2025-03-09T02:30:00", "America/New_York")


def test_ntp_sample_cache_and_failure_fallback(tmp_path):
    clock_time = datetime(2025, 12, 23, tzinfo=UTC)
    cache = tmp_path / "clock.json"
    provider = NetworkClock(cache, system=lambda: clock_time)
    assert provider.synchronize(lambda: 250_000) == 250_000
    assert provider.utcnow() == clock_time + timedelta(microseconds=250_000)
    next_start = NetworkClock(cache, system=lambda: clock_time)
    next_start.read_cache()
    assert next_start.offset() == 250_000

    def offline():
        raise TimeoutError("offline")

    assert next_start.synchronize(offline) is None
    assert next_start.utcnow() == clock_time
    expired = NetworkClock(cache, system=lambda: clock_time + timedelta(hours=13))
    expired.read_cache()
    assert expired.offset() is None


def test_ntp_reply_origin_and_fixed_point():
    sent = 1_770_000_000_000_000_000
    request = ntp_packet(sent)
    reply = bytearray(48)
    reply[0], reply[1] = 0x24, 2
    reply[24:32] = request[40:48]
    reply[32:40] = ntp_packet(sent + 120_000_000)[40:48]
    reply[40:48] = ntp_packet(sent + 122_000_000)[40:48]
    assert abs(offset_from_reply(reply, request, sent, sent + 42_000_000) - 100_000) <= 1
    reply[24] ^= 1
    with pytest.raises(ValueError, match="不匹配"):
        offset_from_reply(reply, request, sent, sent + 42_000_000)


def test_async_lifecycle_and_process_interface():
    events = []
    task = Task(lambda *update: events.append(update))

    def work(active):
        assert active.state.status == Status.RUNNING
        active.report(1, 2, "处理中")
        return 12

    assert task.run(work) == 12
    assert task.state.status == Status.SUCCEEDED and events == [(1, 2, "处理中")]
    cancelled = Task()
    cancelled.cancel()
    assert cancelled.state.status == Status.CANCELLING
    with pytest.raises(Cancelled):
        cancelled.run(work)
    assert cancelled.state.status == Status.CANCELLED
    failed = Task()
    with pytest.raises(ValueError, match="故障"):
        failed.run(lambda _: int("故障"))
    assert failed.state.status == Status.FAILED and "故障" in failed.state.error
    assert process_task([sys.executable, "-c", "print(42)"], Task()).strip() == b"42"


def test_paths_for_source_build_and_extraction(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    (source / "AGENTS.md").touch()
    app = source / "dist" / "v1" / "terminal.exe"
    assert find_workspace(source=source) == source
    assert find_workspace(executable=app, bundle=app.parent / "_internal") == source
    portable = tmp_path / "portable"
    assert find_workspace(executable=portable / "terminal.exe", bundle=portable / "_internal") == portable
    bundle = tmp_path / "_MEI0001"
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "appdata"))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)
    assert (
        find_workspace(executable=bundle / "terminal.exe", bundle=bundle)
        == tmp_path / "appdata" / "TradingReviewTerminal"
    )
    with pytest.raises(ValueError, match="临时解压"):
        WorkspacePaths(bundle / "user")
    paths = WorkspacePaths(source)
    with pytest.raises(ValueError, match="临时解压"):
        paths.choose_database(bundle / "book.sqlite3")
    paths.choose_database(Path("moved/book.sqlite3"))
    assert paths.database() == source / "moved" / "book.sqlite3"
