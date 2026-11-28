"""The only code that writes to the consolidation target.

Everything here is guarded by `tests/test_readonly.py::test_only_writer_writes_outside_data_dir`.
Files are streamed from the source (read-only) into `<dest>.haversack-partial`, fsync'd, then moved
to their final name, so a file under its final name is always complete. An existing destination file
is never overwritten.
"""

import contextlib
import hashlib
import os
import sys
from pathlib import Path, PurePosixPath, PureWindowsPath

from haversack.config import Config
from haversack.scan.hashing import CHUNK, full_hash
from haversack.sources.readonly import fs_path, open_ro

PARTIAL_SUFFIX = ".haversack-partial"


class TargetError(Exception):
    """The consolidation target is missing, unusable, or aliases a source root."""


class ConflictError(Exception):
    """A different file already exists at the destination."""


def resolve_unc(path: str) -> str:
    """Replace a mapped drive letter by its UNC share (Windows). Unchanged otherwise or on failure."""
    path = str(path)
    if sys.platform != "win32" or len(path) < 2 or path[1] != ":":
        return path
    try:
        import ctypes
        from ctypes import wintypes

        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buf))
        rc = ctypes.windll.mpr.WNetGetConnectionW(path[:2], buf, ctypes.byref(size))
    except Exception:
        return path
    if rc != 0 or not buf.value:
        return path
    return buf.value.rstrip("\\") + path[2:]


def _norm(path: str) -> str:
    return os.path.normcase(path.replace("/", "\\")).rstrip("\\")


def _within(child: str, parent: str) -> bool:
    c, p = _norm(child), _norm(parent)
    return c == p or c.startswith(p + "\\")


def check_target(config: Config) -> Path:
    """Validate the consolidation target; refuse (TargetError) before anything is written."""
    if config.consolidate is None:
        raise TargetError("no [consolidate] section in the config")
    target = Path(config.consolidate.target)
    if not target.is_dir():
        raise TargetError(f"target {str(target)!r} does not exist or is not a folder (not mounted?)")
    resolved = os.path.realpath(target)
    resolved_unc = resolve_unc(resolved)
    for root in config.roots:
        root_resolved = os.path.realpath(root.path)
        if _within(resolved, root_resolved):
            raise TargetError(f"target {str(target)!r} is inside root {root.name!r} ({str(root.path)!r})")
        root_unc = resolve_unc(root_resolved)
        if _within(resolved_unc, root_unc):
            raise TargetError(
                f"target {str(target)!r} is on the same share as root {root.name!r} "
                f"({root_unc!r}); it must not alias a source"
            )
    return target


def _dest_path(target: Path, dest_rel: str) -> Path:
    if not dest_rel or PurePosixPath(dest_rel).is_absolute() or PureWindowsPath(dest_rel).anchor:
        raise ValueError(f"destination {dest_rel!r} is not a relative path")
    parts = dest_rel.replace("\\", "/").split("/")
    if any(p == ".." or ":" in p for p in parts):
        raise ValueError(f"destination {dest_rel!r} escapes the target")
    return Path(target).joinpath(*[p for p in parts if p not in ("", ".")])


def _partial(dest: Path) -> str:
    return fs_path(str(dest) + PARTIAL_SUFFIX)


def remove_stale_partial(target: Path, dest_rel: str) -> bool:
    """Delete a leftover `<dest>.haversack-partial` from an interrupted run. True if one was removed."""
    partial = _partial(_dest_path(target, dest_rel))
    if os.path.isfile(partial):
        os.remove(partial)
        return True
    return False


def _write_chunk(fout, data: bytes) -> None:
    fout.write(data)


def copy_file(src: Path, target: Path, dest_rel: str) -> tuple[str, bool]:
    """Copy `src` to `<target>/<dest_rel>`. Returns (blake2b-256 hex of the source bytes, created).

    `created` is False when an identical file was already there. Raises ConflictError when a
    different file is, and ValueError when `dest_rel` would leave `target`.
    """
    dest = _dest_path(target, dest_rel)
    fs_dest = fs_path(dest)
    if os.path.lexists(fs_dest):
        if not os.path.isfile(fs_dest):
            raise ConflictError(f"{dest_rel}: destination exists and is not a file")
        digest = full_hash(src)
        if digest == full_hash(dest):
            return digest, False
        raise ConflictError(f"{dest_rel}: a different file already exists")
    os.makedirs(fs_path(dest.parent), exist_ok=True)
    partial = _partial(dest)
    h = hashlib.blake2b(digest_size=32)
    try:
        with open_ro(src) as fin, open(partial, "wb") as fout:
            st = os.fstat(fin.fileno())
            while data := fin.read(CHUNK):
                h.update(data)
                _write_chunk(fout, data)
            fout.flush()
            os.fsync(fout.fileno())
        os.utime(partial, ns=(st.st_atime_ns, st.st_mtime_ns))
        if os.path.lexists(fs_dest):  # appeared while copying: never overwrite
            raise ConflictError(f"{dest_rel}: destination appeared during the copy")
        os.replace(partial, fs_dest)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(partial)
        raise
    return h.hexdigest(), True
