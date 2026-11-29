import sqlite3

import pytest
from typer.testing import CliRunner

from haversack.cli import app
from haversack.config import Config
from haversack.db.backup import backup_db
from haversack.db.engine import init_db, session_factory
from haversack.db.models import SourceRoot


@pytest.fixture
def config(tmp_path):
    return Config(data_dir=tmp_path / "data", roots=[], leftover_patterns=[])


@pytest.fixture
def seeded(config):
    engine = init_db(config)
    with session_factory(engine)() as s:
        s.add(SourceRoot(name="r", path="/x", kind="library"))
        s.commit()
    engine.dispose()
    return config


def test_backup_copies_rows(seeded):
    path = backup_db(seeded)
    conn = sqlite3.connect(path)
    try:
        assert conn.execute("SELECT count(*) FROM source_root").fetchone()[0] == 1
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        conn.close()


def test_backup_keeps_seven(seeded):
    folder = seeded.data_dir / "backups"
    folder.mkdir()
    for i in range(8):
        (folder / f"haversack-20200101-00000{i}.db").write_bytes(b"x")
    (folder / "other.db").write_bytes(b"x")
    new = backup_db(seeded)
    kept = sorted(p.name for p in folder.glob("haversack-*.db"))
    assert kept == [f"haversack-20200101-00000{i}.db" for i in range(2, 8)] + [new.name]
    assert (folder / "other.db").exists()


def test_backup_failure_leaves_nothing(seeded, monkeypatch):
    real_connect = sqlite3.connect

    class Failing(sqlite3.Connection):
        def backup(self, target, *a, **kw):
            target.execute("CREATE TABLE partial (x)")
            raise sqlite3.OperationalError("disk full")

    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: real_connect(*a, factory=Failing, **kw))
    with pytest.raises(sqlite3.OperationalError):
        backup_db(seeded)
    folder = seeded.data_dir / "backups"
    assert list(folder.glob("haversack-*.db")) == []
    assert list(folder.glob("*.tmp")) == []


def test_backup_retention_ignores_directories(seeded):
    folder = seeded.data_dir / "backups"
    folder.mkdir()
    (folder / "haversack-00000000-000000.db").mkdir()
    for i in range(7):
        (folder / f"haversack-20200101-00000{i}.db").write_bytes(b"x")
    new = backup_db(seeded)
    assert (folder / "haversack-00000000-000000.db").is_dir()
    files = sorted(p.name for p in folder.glob("haversack-*.db") if p.is_file())
    assert files == [f"haversack-20200101-00000{i}.db" for i in range(1, 7)] + [new.name]


def test_backup_inside_data_dir(seeded):
    assert backup_db(seeded).parent == seeded.data_dir / "backups"


def test_backup_missing_db_raises(config):
    with pytest.raises(FileNotFoundError):
        backup_db(config)
    assert not (config.data_dir / "backups").exists()


def test_cli_backup(seeded, tmp_path):
    cfg = tmp_path / "haversack.toml"
    cfg.write_text(f'data_dir = "{seeded.data_dir.as_posix()}"\n')
    result = CliRunner().invoke(app, ["db", "backup", "--config", str(cfg)])
    assert result.exit_code == 0, result.output
    assert "haversack-" in result.output


def test_cli_backup_missing_db_exit_1(config, tmp_path):
    cfg = tmp_path / "haversack.toml"
    cfg.write_text(f'data_dir = "{config.data_dir.as_posix()}"\n')
    result = CliRunner().invoke(app, ["db", "backup", "--config", str(cfg)])
    assert result.exit_code == 1
