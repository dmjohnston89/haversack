"""The only code that writes to the consolidation target.

Everything here is guarded by `tests/test_readonly.py::test_only_writer_writes_outside_data_dir`.
Files are streamed from the source (read-only) into `<dest>.haversack-partial`, fsync'd, then moved
to their final name, so a file under its final name is always complete. An existing destination file
is never overwritten.
"""

import contextlib
import hashlib
import json
import os
import sys
from pathlib import Path, PurePosixPath, PureWindowsPath

from haversack.config import Config
from haversack.scan.hashing import CHUNK, full_hash
from haversack.sources.readonly import fs_path, open_ro

PARTIAL_SUFFIX = ".haversack-partial"
_ERROR_CONNECTION_UNAVAIL = 1201


class TargetError(Exception):
    """The consolidation target is missing, unusable, or aliases a source root."""


class ConflictError(Exception):
    """A different file already exists at the destination."""


class SourceChangedError(Exception):
    """The source file differs from the plan, or changed while it was being copied."""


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
    if rc not in (0, _ERROR_CONNECTION_UNAVAIL) or not buf.value:  # 1201: remembered but disconnected
        return path
    return buf.value.rstrip("\\") + path[2:]


_EXT = "\\" * 2 + "?" + "\\"  # extended-length prefix


def _norm(path: str) -> str:
    path = str(path)
    if path.startswith(_EXT + "UNC" + "\\"):
        path = "\\" + path[len(_EXT) + 3:]
    elif path.startswith(_EXT):
        path = path[len(_EXT):]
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
        if _within(root_resolved, resolved):
            raise TargetError(f"root {root.name!r} ({str(root.path)!r}) is inside the target {str(target)!r}")
        root_unc = resolve_unc(root_resolved)
        if _within(root_unc, resolved_unc):
            raise TargetError(
                f"root {root.name!r} ({root_unc!r}) is inside the target ({resolved_unc!r}, same share)"
            )
        if _within(resolved_unc, root_unc):
            raise TargetError(
                f"target {str(target)!r} is on the same share as root {root.name!r} "
                f"({root_unc!r}); it must not alias a source"
            )
    return target


def plan_paths(config: Config) -> dict:
    """The resolved target and source root paths a plan is built against (stored in its summary)."""
    if config.consolidate is None:
        raise TargetError("no [consolidate] section in the config")
    wanted = {s.root for s in config.consolidate.sources}
    return {
        "target": os.path.realpath(config.consolidate.target),
        "roots": {r.name: os.path.realpath(r.path) for r in config.roots if r.name in wanted},
    }


def check_plan_paths(plan, config: Config) -> None:
    """Refuse (TargetError) when the config's target or source roots differ from those the plan was built with."""
    try:
        recorded = json.loads(plan.summary or "{}").get("paths")
    except ValueError:
        recorded = None
    if not recorded or "target" not in recorded:
        raise TargetError(f"plan {plan.id} has no recorded target/root paths; re-plan it")
    now = plan_paths(config)
    if _norm(recorded["target"]) != _norm(now["target"]):
        raise TargetError(
            f"the target is {now['target']!r} but plan {plan.id} was made for {recorded['target']!r}; "
            "re-plan (and re-approve) after changing the config"
        )
    for name, path in recorded.get("roots", {}).items():
        current = now["roots"].get(name)
        if current is None or _norm(current) != _norm(path):
            raise TargetError(
                f"root {name!r} is {current!r} but plan {plan.id} was made for {path!r}; "
                "re-plan (and re-approve) after changing the config"
            )


def _check_inside_target(target: Path, folder: Path, dest_rel: str) -> None:
    """Refuse (TargetError) when `folder` resolves (links followed) to somewhere outside `target`."""
    real_target = os.path.realpath(target)
    real = os.path.realpath(fs_path(folder, force=True))
    if not _within(real, real_target):
        raise TargetError(f"{dest_rel}: {str(folder)!r} resolves to {real!r}, outside the target (a link?)")


def _dest_path(target: Path, dest_rel: str) -> Path:
    if not dest_rel or PurePosixPath(dest_rel).is_absolute() or PureWindowsPath(dest_rel).anchor:
        raise ValueError(f"destination {dest_rel!r} is not a relative path")
    parts = dest_rel.replace("\\", "/").split("/")
    if any(p == ".." or ":" in p for p in parts):
        raise ValueError(f"destination {dest_rel!r} escapes the target")
    return Path(target).joinpath(*[p for p in parts if p not in ("", ".")])


def _partial(dest: Path) -> str:
    return fs_path(str(dest) + PARTIAL_SUFFIX, force=True)


def remove_stale_partial(target: Path, dest_rel: str) -> bool:
    """Delete a leftover `<dest>.haversack-partial` from an interrupted run. True if one was removed."""
    partial = _partial(_dest_path(target, dest_rel))
    if os.path.isfile(partial):
        os.remove(partial)
        return True
    return False


def _write_chunk(fout, data: bytes) -> None:
    fout.write(data)


def copy_file(src: Path, target: Path, dest_rel: str, expect: tuple[int, int] | None = None) -> tuple[str, bool]:
    """Copy `src` to `<target>/<dest_rel>`. Returns (blake2b-256 hex of the source bytes, created).

    Raises TargetError when the destination folder resolves outside `target` (a link).
    `created` is False when an identical file was already there. Raises ConflictError when a
    different file is, ValueError when `dest_rel` would leave `target`, and SourceChangedError when
    `expect` (size, mtime_ns) does not match the source before, or after, streaming it.
    """
    dest = _dest_path(target, dest_rel)
    fs_dest = fs_path(dest, force=True)
    _check_inside_target(target, dest.parent, dest_rel)
    if os.path.lexists(fs_dest):
        if not os.path.isfile(fs_dest):
            raise ConflictError(f"{dest_rel}: destination exists and is not a file")
        digest = full_hash(src)
        if digest == full_hash(dest):
            return digest, False
        raise ConflictError(f"{dest_rel}: a different file already exists")
    os.makedirs(fs_path(dest.parent, force=True), exist_ok=True)
    _check_inside_target(target, dest.parent, dest_rel)
    partial = _partial(dest)
    if os.path.isfile(partial):  # our own leftover from an interrupted run
        os.remove(partial)
    h = hashlib.blake2b(digest_size=32)
    try:
        with open_ro(src) as fin, open(partial, "xb") as fout:
            st = os.fstat(fin.fileno())
            if expect is not None and (st.st_size, st.st_mtime_ns) != expect:
                raise SourceChangedError(f"{dest_rel}: source differs from the plan")
            n = 0
            while data := fin.read(CHUNK):
                n += len(data)
                h.update(data)
                _write_chunk(fout, data)
            if expect is not None:
                st2 = os.fstat(fin.fileno())
                if n != expect[0] or (st2.st_size, st2.st_mtime_ns) != expect:
                    raise SourceChangedError(f"{dest_rel}: source changed while copying")
            fout.flush()
            os.fsync(fout.fileno())
        os.utime(partial, ns=(st.st_atime_ns, st.st_mtime_ns))
        if os.path.lexists(fs_dest):  # appeared while copying
            raise ConflictError(f"{dest_rel}: destination appeared during the copy")
        try:
            if sys.platform == "win32":
                os.rename(partial, fs_dest)  # fails if the destination exists: never overwrites
            else:
                os.link(partial, fs_dest)  # fails if the destination exists: never overwrites
                with contextlib.suppress(OSError):
                    os.remove(partial)
        except FileExistsError as exc:
            raise ConflictError(f"{dest_rel}: destination appeared during the copy") from exc
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(partial)
        raise
    return h.hexdigest(), True
