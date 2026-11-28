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
