import pytest

from trading_terminal.database import Database
from trading_terminal.store import Store


@pytest.fixture
def ledger(tmp_path):
    store = Store(Database(tmp_path / "trades.sqlite3"), tmp_path)
    account = store.account("主账户", "模拟", 1000, "CNY", "Asia/Shanghai")
    other = store.account("备账户", "实盘", 2000, "USD", "America/New_York")
    asset = store.instrument("TEST", "测试", "期货", "CNY", 10)
    return store, account, other, asset
