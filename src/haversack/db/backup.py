"""Online SQLite backup into <data_dir>/backups with a fixed retention."""

import os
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
    # Write to a name PATTERN does not match, so a failed copy never counts as a backup.
    tmp = dest.with_name(dest.name + ".tmp")
    source_uri = f"{config.db_path.resolve().as_uri()}?mode=ro"
    try:
        with closing(sqlite3.connect(source_uri, uri=True)) as src, closing(sqlite3.connect(tmp)) as dst:
            src.backup(dst)
        os.replace(tmp, dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    existing = sorted((p for p in folder.glob(PATTERN) if p.is_file()), key=lambda p: p.name)
    for old in existing[:-KEEP]:
        old.unlink()
    return dest
