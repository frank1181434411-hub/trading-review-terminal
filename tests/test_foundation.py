from trading_terminal.database import Database


def test_migration_and_rollback(tmp_path):
    path = tmp_path / "test.sqlite3"
    db = Database(path)
    with db.read() as conn:
        assert conn.execute("select version_num from alembic_version").fetchone() == ("0007",)
        assert conn.execute("pragma foreign_keys").fetchone() == (1,)
    try:
        with db.write() as conn:
            conn.execute("insert into settings values ('test','1')")
            raise RuntimeError
    except RuntimeError:
        pass
    with Database(path).read() as conn:
        assert conn.execute("select count(*) from settings").fetchone() == (0,)
