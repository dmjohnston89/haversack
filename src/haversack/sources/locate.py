"""Where a File's bytes can be read: its live source copies, or an archive member's cache file."""

import os
from collections.abc import Iterator
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from haversack.archives.paths import cache_dir, member_cache_path
from haversack.config import Config
from haversack.db.models import File, Location, SourceRoot
from haversack.sources.readonly import fs_path


def _inside(path: Path, base: Path) -> Path | None:
    """`path` resolved (symlinks followed) if it is a regular file inside `base`, else None."""
    try:
        real = Path(os.path.realpath(path))
        base_real = Path(os.path.realpath(base))
    except OSError:
        return None
    if not real.is_relative_to(base_real) or not os.path.isfile(fs_path(real)):
        return None
    return real


def location_path(session: Session, config: Config, loc: Location) -> Path | None:
    """The readable path of one Location, confined to its root (or its archive's cache folder)."""
    if loc.member_path is not None:
        cached = member_cache_path(session, config, loc)
        parent = session.get(Location, loc.archive_location_id) if loc.archive_location_id else None
        archive = session.get(File, parent.file_id) if parent is not None and parent.file_id else None
        if cached is None or archive is None:
            return None
        return _inside(cached, cache_dir(config, archive.hash))
    root = session.get(SourceRoot, loc.root_id)
    if root is None or not root.enabled:
        return None
    base = Path(root.path)
    return _inside(base.joinpath(*loc.rel_path.split("/")), base)


def file_paths(session: Session, config: Config, f: File) -> Iterator[Path]:
    """Readable paths of a File's live copies, best copy first."""
    locs = session.scalars(
        select(Location)
        .where(Location.file_id == f.id, Location.missing.is_(False))
        .order_by(Location.is_leftover, Location.priority.desc(), Location.id)
    ).all()
    for loc in locs:
        path = location_path(session, config, loc)
        if path is not None:
            yield path
