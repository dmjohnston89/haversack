import pytest


@pytest.fixture(autouse=True)
def _clean_config_env(monkeypatch):
    monkeypatch.delenv("HAVERSACK_CONFIG", raising=False)


@pytest.fixture
def lan_app():
    """Build an owner-mode (LAN) app: lan_app(config)."""
    from haversack.api.app import create_app

    return lambda config: create_app(config, "lan")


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


def make_dir_link(link, target):
    """Create a directory symlink (or, on Windows, a junction) `link` -> `target`; skip the test if impossible."""
    import os
    import sys

    import pytest

    try:
        os.symlink(str(target), str(link), target_is_directory=True)
        return
    except (OSError, NotImplementedError):
        pass
    if sys.platform == "win32":
        try:
            import _winapi

            _winapi.CreateJunction(str(target), str(link))
            return
        except OSError:
            pass
    pytest.skip("cannot create a directory link here")


def make_raw_file(path, data=b"x"):
    """Create a file (and its parents) without Windows path normalisation, so awkward names survive."""
    import os
    import sys

    def raw(q):
        return "\\" * 2 + "?" + "\\" + q if sys.platform == "win32" else q

    p = os.path.normpath(str(path))  # abspath would strip a trailing dot or space
    missing = []
    d = os.path.dirname(p)
    while not os.path.isdir(raw(d)):
        missing.append(d)
        d = os.path.dirname(d)
    for d in reversed(missing):
        os.mkdir(raw(d))
    with open(raw(p), "wb") as f:
        f.write(data)
