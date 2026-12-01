from threading import get_ident

from trading_terminal.ui.app import Window


def test_large_reports_are_background_jobs(qtbot, tmp_path, monkeypatch):
    window = Window(tmp_path)
    qtbot.addWidget(window)
    window.show()
    account = window.store.account("后台统计", "模拟", 1000, "CNY", "Asia/Shanghai")
    ui_thread = get_ident()
    called = []
    original = window.reporting.campaign_rows

    def collect(*args, **kwargs):
        called.append(get_ident())
        return original(*args, **kwargs)

    monkeypatch.setattr(window.reporting, "large_scope", lambda _: True)
    monkeypatch.setattr(window.reporting, "campaign_rows", collect)
    window.reload_accounts(account)
    qtbot.waitUntil(lambda: bool(called) and not window.workers, timeout=4000)
    assert all(thread != ui_thread for thread in called)
    assert "已关闭交易 0 笔" in window.dashboard.heading.text()
    window.close()
