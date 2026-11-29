"""Where unpacked archive members live. Pure path arithmetic plus two row lookups; nothing is touched."""

from pathlib import Path

from sqlalchemy.orm import Session

from haversack.config import Config
from haversack.db.models import File, Location


def cache_dir(config: Config, archive_hash: str) -> Path:
    return config.data_dir / "cache" / "archives" / archive_hash


def member_cache_path(session: Session, config: Config, loc: Location) -> Path | None:
    """Cache file of an archive-member Location, or None if its archive has no known hash.

    A nested member's `member_path` is prefixed by its parent archive member's path, while the
    parent's cache folder holds paths relative to itself, so that prefix is stripped.
    """
    if loc.member_path is None or loc.archive_location_id is None:
        return None
    parent = session.get(Location, loc.archive_location_id)
    if parent is None or parent.file_id is None:
        return None
    archive = session.get(File, parent.file_id)
    if archive is None:
        return None
    rel = loc.member_path
    if parent.member_path is not None:
        rel = rel[len(parent.member_path) + 1 :]
    return cache_dir(config, archive.hash).joinpath(*rel.split("/"))
