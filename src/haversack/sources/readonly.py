"""Read-only access to source folders. The app never writes under a source root.

This module is the only place scan/hash code opens source files (`open_ro`, mode "rb").
"""

import os
import re
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import BinaryIO

from haversack.config import RootConfig
from haversack.kinds import DEFAULT_EXTENSIONS

JUNK_SEGMENTS = frozenset({"__macosx", "#recycle", ".manyfold", "@eadir"})
JUNK_NAMES = frozenset({".ds_store", "thumbs.db", "desktop.ini"})
_LONG_PATH = 240  # margin below MAX_PATH (260): scandir appends "\*" and walks add file names
_EXT_PREFIX = "\\" * 2 + "?" + "\\"  # extended-length path prefix


class RootUnavailable(Exception):
    """The root path is missing or unreadable (e.g. an unmounted drive)."""

    def __init__(self, name: str):
        super().__init__(f"root {name!r} is unavailable")
        self.name = name


@dataclass(frozen=True)
class Entry:
    rel_path: str
    abs_path: Path
    size: int
    mtime_ns: int
    ext: str


def fs_path(path: str | Path) -> str:
    """Filesystem path string, with the extended-length prefix on Windows when it is long."""
    s = str(path)
    if sys.platform == "win32" and len(s) >= _LONG_PATH and not s.startswith(_EXT_PREFIX):
        s = os.path.abspath(s)
        if s.startswith("\\\\"):
            return _EXT_PREFIX + "UNC" + s[1:]
        return _EXT_PREFIX + s
    return s


_fs = fs_path  # backwards-compatible alias


def open_ro(path: Path) -> BinaryIO:
    """Open a source file for binary reading. The only file-open used by scan/hash code."""
    return open(fs_path(Path(path).absolute()), "rb")


def is_junk(rel_path: str) -> bool:
    parts = rel_path.replace("\\", "/").split("/")
    if any(p.lower() in JUNK_SEGMENTS for p in parts[:-1]):
        return True
    return _junk_name(parts[-1])


def _junk_name(name: str) -> bool:
    low = name.lower()
    return low in JUNK_NAMES or low in JUNK_SEGMENTS or name.startswith("._")


@lru_cache(maxsize=512)
def _compile(pattern: str) -> re.Pattern[str]:
    segs = pattern.replace("\\", "/").strip("/").split("/")
    out = ""
    for i, seg in enumerate(segs):
        last = i == len(segs) - 1
        if seg == "**":
            if last:
                out = out.removesuffix("/") + ("(?:/.*)?" if i else ".*")
            else:
                out += "(?:.*/)?"
            continue
        body = "".join("[^/]*" if c == "*" else "[^/]" if c == "?" else re.escape(c) for c in seg)
        out += body + ("" if last else "/")
    return re.compile(out + r"\Z", re.IGNORECASE | re.DOTALL)


def matches_any(rel_path: str, patterns: list[str]) -> bool:
    """Case-insensitive glob match on a posix rel path. `**` spans segments, `*` does not."""
    return any(_compile(p).match(rel_path) for p in patterns)


def iter_entries(root: RootConfig, on_error: Callable[[str, Exception], None]) -> Iterator[Entry]:
    """Walk `root`, yielding indexable files. Never follows directory links; never writes."""
    allowed = DEFAULT_EXTENSIONS if root.extensions is None else root.extensions
    base = Path(root.path)
    try:
        if not base.is_dir():
            raise RootUnavailable(root.name)
        os.scandir(fs_path(base)).close()
    except OSError as exc:
        raise RootUnavailable(root.name) from exc

    def walk(rel_dir: str) -> Iterator[Entry]:
        abs_dir = base / rel_dir if rel_dir else base
        try:
            it = os.scandir(fs_path(abs_dir))
        except OSError as exc:
            if not rel_dir:
                raise RootUnavailable(root.name) from exc
            on_error(rel_dir, exc)
            return
        with it:
            while True:
                try:
                    de = next(it)
                except StopIteration:
                    break
                except OSError as exc:
                    if not rel_dir:
                        raise RootUnavailable(root.name) from exc
                    on_error(rel_dir, exc)
                    break
                rel = f"{rel_dir}/{de.name}" if rel_dir else de.name
                try:
                    if de.is_symlink() or (hasattr(de, "is_junction") and de.is_junction()):
                        if de.is_dir():
                            continue
                    if de.is_dir(follow_symlinks=False):
                        if _junk_name(de.name) or matches_any(rel, root.exclude):
                            continue
                        yield from walk(rel)
                        continue
                    if not de.is_file():
                        continue
                    if is_junk(rel) or matches_any(rel, root.exclude):
                        continue
                    ext = os.path.splitext(de.name)[1].lstrip(".").lower()
                    if ext not in allowed:
                        continue
                    if root.include and not matches_any(rel, root.include):
                        continue
                    st = de.stat()
                    entry = Entry(rel, base / rel, st.st_size, st.st_mtime_ns, ext)
                except OSError as exc:
                    on_error(rel, exc)
                    continue
                yield entry

    yield from walk("")


def list_files(
    base: Path,
    rel_dir: str,
    on_error: Callable[[str, Exception], None],
    recursive: bool = True,
) -> Iterator[tuple[str, int, int]]:
    """Yield (posix rel_path from `base`, size, mtime_ns) for EVERY regular file under base/rel_dir.

    No extension, include/exclude or junk filtering. Never follows directory links; never writes.
    With recursive=False only files directly in base/rel_dir are listed. Errors go to `on_error`.
    """
    base = Path(base)
    rel_dir = rel_dir.replace("\\", "/").strip("/")

    def walk(rel: str) -> Iterator[tuple[str, int, int]]:
        try:
            it = os.scandir(fs_path(base / rel if rel else base))
        except OSError as exc:
            on_error(rel, exc)
            return
        with it:
            while True:
                try:
                    de = next(it)
                except StopIteration:
                    break
                except OSError as exc:
                    on_error(rel, exc)
                    break
                path = f"{rel}/{de.name}" if rel else de.name
                try:
                    if de.is_symlink() or (hasattr(de, "is_junction") and de.is_junction()):
                        continue
                    if de.is_dir(follow_symlinks=False):
                        if recursive:
                            yield from walk(path)
                        continue
                    if not de.is_file(follow_symlinks=False):
                        continue
                    st = de.stat(follow_symlinks=False)
                except OSError as exc:
                    on_error(path, exc)
                    continue
                yield path, st.st_size, st.st_mtime_ns

    yield from walk(rel_dir)
