"""Online SQLite backup into <data_dir>/backups with a fixed retention."""

import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from haversack.config import Config

KEEP = 7
PATTERN = "haversack-*.db"


def backup_db(config: Config) -> Path:
    """Copy the live database with SQLite's online backup; keep the newest KEEP copies."""
    assert config.db_path is not None
    if not config.db_path.is_file():
        raise FileNotFoundError(f"database not found: {config.db_path}")
    folder = config.data_dir / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / f"haversack-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}.db"
    if dest.exists():
        raise FileExistsError(f"backup already exists: {dest}")
    source_uri = f"{config.db_path.resolve().as_uri()}?mode=ro"
    with closing(sqlite3.connect(source_uri, uri=True)) as src, closing(sqlite3.connect(dest)) as dst:
        src.backup(dst)
    for old in sorted(folder.glob(PATTERN), key=lambda p: p.name)[:-KEEP]:
        old.unlink()
    return dest
