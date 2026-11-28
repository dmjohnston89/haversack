import pytest


@pytest.fixture(autouse=True)
def _clean_config_env(monkeypatch):
    monkeypatch.delenv("HAVERSACK_CONFIG", raising=False)


def make_tree(base, files):
    """Create files under `base`. An int value is that many deterministic pseudo-random bytes."""
    import random
    import zlib
    from pathlib import Path

    base = Path(base)
    for rel, content in files.items():
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, int):
            content = random.Random(zlib.crc32(rel.encode("utf-8"))).randbytes(content)
        p.write_bytes(content)
    return base


def try_concurrent_write(db_path) -> str | None:
    """Insert a Job through a separate connection with a short busy timeout; return the error, if any."""
    import sqlite3

    conn = sqlite3.connect(str(db_path), timeout=0.2)
    try:
        conn.execute(
            "INSERT INTO job (kind, payload, status, attempts, created_at) "
            "VALUES ('probe', '{}', 'done', 0, '2026-01-01 00:00:00.000000')"
        )
        conn.commit()
        return None
    except sqlite3.OperationalError as exc:
        return str(exc)
    finally:
        conn.close()
