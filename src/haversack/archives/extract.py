"""Safe extraction of zip / 7z / rar archives into a cache folder.

Output goes to `<dest>.partial` and is renamed to `dest` only on success; every failure removes it.
Sources are only read (`open_ro`, or `7zz` reading the path). Nothing is ever written outside `dest`'s
parent: unsafe entries (traversal, absolute paths, drive letters, links) are skipped or reject the archive.
"""

import os
import re
import shutil
import stat
import subprocess
import tempfile
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path

from haversack.sources.readonly import open_ro

SEVENZIP = "7zz"
CHUNK = 1024 * 1024
_POLL_SECONDS = 0.5
_DRIVE = re.compile(r"^[A-Za-z]:")
_LINK_ATTR = re.compile(r"(?:^|\s)l[rwxsStT-]{9}(?:\s|$)")
_LATER_PART_RAR = re.compile(r"\.part0*([2-9]|[1-9]\d+)\.rar$", re.I)
_FIRST_PART_RAR = re.compile(r"\.part0*1\.rar$", re.I)
_SPLIT_VOLUME = re.compile(r"\.(?:7z|zip|rar)\.(\d{3,})$", re.I)


class ArchiveError(Exception):
    """Corrupt, password-protected or unreadable archive, or `7zz` is missing."""


class ArchiveTooLarge(ArchiveError):
    """Extraction would exceed `max_bytes` or leave less than `min_free` bytes free."""


@dataclass(frozen=True)
class MemberInfo:
    member_path: str
    size: int
    mtime_ns: int


@dataclass
class ExtractResult:
    members: list[MemberInfo] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)
    bytes_written: int = 0


@dataclass(frozen=True)
class _Entry:
    path: str
    is_dir: bool
    is_link: bool
    encrypted: bool
    size: int


def volume_role(name: str) -> str:
    """"first", "later" or "single": only a multi-part set's first volume is opened."""
    if _LATER_PART_RAR.search(name):
        return "later"
    if _FIRST_PART_RAR.search(name):
        return "first"
    m = _SPLIT_VOLUME.search(name)
    if m:
        return "first" if int(m.group(1)) == 1 else "later"
    return "single"


def _unsafe_reason(name: str) -> str | None:
    n = name.replace("\\", "/")
    if "\x00" in n:
        return "invalid name"
    if n.startswith("/"):
        return "absolute path"
    if _DRIVE.match(n):
        return "drive letter"
    if ".." in n.split("/"):
        return "path traversal"
    return None


def _normalise(name: str) -> str:
    return "/".join(c for c in name.replace("\\", "/").split("/") if c not in ("", "."))


def _inside(path: str, root_real: str) -> bool:
    real = os.path.realpath(path)
    return real == root_real or real.startswith(root_real + os.sep)


def _walk(root: Path) -> tuple[list[MemberInfo], list[str]]:
    """Members (regular files) under `root`, and the relative paths of symlinks. Never follows links."""
    root_real = os.path.realpath(root)
    members: list[MemberInfo] = []
    links: list[str] = []
    stack = [""]
    while stack:
        rel_dir = stack.pop()
        with os.scandir(root / rel_dir if rel_dir else root) as it:
            for de in it:
                rel = f"{rel_dir}/{de.name}" if rel_dir else de.name
                if de.is_symlink():
                    links.append(rel)
                elif de.is_dir(follow_symlinks=False):
                    stack.append(rel)
                elif de.is_file(follow_symlinks=False):
                    if not _inside(de.path, root_real):
                        raise ArchiveError(f"extracted file escapes the cache folder: {rel}")
                    st = de.stat(follow_symlinks=False)
                    members.append(MemberInfo(rel, st.st_size, st.st_mtime_ns))
    members.sort(key=lambda m: m.member_path)
    links.sort()
    return members, links


def list_members(folder: Path) -> list[MemberInfo]:
    """Members of an already-extracted cache folder."""
    return _walk(folder)[0]


def _check_budget(total: int, dest_parent: Path, max_bytes: int, min_free: int) -> None:
    if total > max_bytes:
        raise ArchiveTooLarge(f"archive too large: {total} bytes exceeds the limit of {max_bytes}")
    free = shutil.disk_usage(dest_parent).free
    if free - total < min_free:
        raise ArchiveTooLarge(f"not enough free space: {free} bytes free, {total} needed, {min_free} must stay free")


def extract_archive(src: Path, dest: Path, *, max_bytes: int, min_free: int) -> ExtractResult:
    src, dest = Path(src), Path(dest)
    if dest.exists():
        raise ArchiveError(f"destination already exists: {dest.name}")
    tmp = dest.with_suffix(".partial")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if tmp.exists():
        shutil.rmtree(tmp, ignore_errors=True)
    try:
        tmp.mkdir()
        if src.suffix.lower() == ".zip":
            result = _extract_zip(src, tmp, max_bytes, min_free)
        else:
            result = _extract_7z(src, tmp, max_bytes, min_free)
        os.replace(tmp, dest)
        return result
    except BaseException as exc:
        shutil.rmtree(tmp, ignore_errors=True)
        if isinstance(exc, OSError):
            raise ArchiveError(f"{type(exc).__name__}: {exc}") from exc
        raise


# ---------------------------------------------------------------- zip


def _extract_zip(src: Path, tmp: Path, max_bytes: int, min_free: int) -> ExtractResult:
    result = ExtractResult()
    tmp_real = os.path.realpath(tmp)
    try:
        with open_ro(src) as fh, zipfile.ZipFile(fh) as zf:
            work: list[tuple[zipfile.ZipInfo, str]] = []
            for info in zf.infolist():
                name = info.filename
                if name.endswith("/") or info.is_dir():
                    continue
                reason = _unsafe_reason(name)
                if reason is None and stat.S_IFMT(info.external_attr >> 16) == stat.S_IFLNK:
                    reason = "symlink or link member"
                if reason is not None:
                    result.skipped.append((name, reason))
                    continue
                if info.flag_bits & 0x1:
                    raise ArchiveError("password protected archive")
                work.append((info, _normalise(name)))
            _check_budget(sum(i.file_size for i, _ in work), tmp.parent, max_bytes, min_free)
            written = 0
            for info, rel in work:
                if not rel:
                    continue
                target = tmp.joinpath(*rel.split("/"))
                target.parent.mkdir(parents=True, exist_ok=True)
                if not _inside(str(target.parent), tmp_real):
                    raise ArchiveError(f"entry escapes the cache folder: {info.filename}")
                with zf.open(info) as r, open(target, "wb") as w:
                    while chunk := r.read(CHUNK):
                        written += len(chunk)
                        if written > max_bytes:
                            raise ArchiveTooLarge(f"archive too large: more than {max_bytes} bytes when unpacked")
                        w.write(chunk)
                if shutil.disk_usage(tmp.parent).free < min_free:
                    raise ArchiveTooLarge(f"not enough free space: below {min_free} bytes while unpacking")
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError) as exc:
        raise ArchiveError(f"cannot read zip: {type(exc).__name__}: {exc}") from exc
    members, _links = _walk(tmp)
    result.members = members
    result.bytes_written = sum(m.size for m in members)
    return result


# ---------------------------------------------------------------- 7z / rar via 7zz


def _run_7zz(args: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(
        [SEVENZIP, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
        stdin=subprocess.DEVNULL, **kw,
    )


def _parse_listing(text: str) -> list[_Entry]:
    """Entries of `7zz l -slt` output (the blocks after the `----------` line)."""
    lines = text.splitlines()
    try:
        start = lines.index("----------") + 1
    except ValueError:
        return []
    entries: list[_Entry] = []
    block: dict[str, str] = {}

    def flush() -> None:
        if "Path" not in block:
            return
        attrs = block.get("Attributes", "")
        is_dir = block.get("Folder") == "+" or attrs.startswith("D")
        is_link = bool(block.get("Symbolic Link") or block.get("Hard Link") or _LINK_ATTR.search(attrs))
        size = int(block["Size"]) if block.get("Size", "").isdigit() else 0
        entries.append(_Entry(block["Path"], is_dir, is_link, block.get("Encrypted") == "+", size))

    for line in lines[start:]:
        if not line.strip():
            flush()
            block = {}
            continue
        key, sep, value = line.partition(" = ")
        if sep:
            block[key] = value
    flush()
    return entries


def _tail(text: str) -> str:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return " | ".join(lines[-3:])[:300]


def _tree_size(root: Path) -> int:
    total = 0
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            try:
                total += os.lstat(os.path.join(dirpath, name)).st_size
            except OSError:
                pass
    return total


def _list_7z(src: Path) -> list[_Entry]:
    try:
        proc = _run_7zz(["l", "-slt", "-sccUTF-8", "--", str(src)])
    except FileNotFoundError as exc:
        raise ArchiveError(f"{SEVENZIP} is not installed") from exc
    if proc.returncode not in (0, 1):
        raise ArchiveError(f"cannot list archive: {_tail(proc.stdout + proc.stderr)}")
    return _parse_listing(proc.stdout)


def _extract_7z(src: Path, tmp: Path, max_bytes: int, min_free: int) -> ExtractResult:
    entries = _list_7z(src)
    result = ExtractResult()
    for e in entries:
        reason = _unsafe_reason(e.path)
        if reason is not None:
            raise ArchiveError(f"unsafe path in archive ({reason}): {e.path}")
    if any(e.encrypted for e in entries):
        raise ArchiveError("password protected archive")
    link_paths = []
    for e in entries:
        if e.is_link:
            result.skipped.append((e.path, "symlink or link member"))
            link_paths.append(_normalise(e.path))
    _check_budget(sum(e.size for e in entries if not e.is_dir and not e.is_link), tmp.parent, max_bytes, min_free)

    with tempfile.TemporaryFile() as log:
        try:
            proc = subprocess.Popen(
                [SEVENZIP, "x", "-y", "-bd", "-aoa", "-sccUTF-8", f"-o{tmp}", "--", str(src)],
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
            )
        except FileNotFoundError as exc:
            raise ArchiveError(f"{SEVENZIP} is not installed") from exc
        try:
            while True:
                try:
                    proc.wait(timeout=_POLL_SECONDS)
                    break
                except subprocess.TimeoutExpired:
                    if _tree_size(tmp) > max_bytes:
                        raise ArchiveTooLarge(f"archive too large: more than {max_bytes} bytes when unpacked")
                    if shutil.disk_usage(tmp.parent).free < min_free:
                        raise ArchiveTooLarge(f"not enough free space: below {min_free} bytes while unpacking")
        except BaseException:
            proc.kill()
            proc.wait()
            raise
        if proc.returncode != 0:
            log.seek(0)
            raise ArchiveError(f"7zz failed ({proc.returncode}): {_tail(log.read().decode('utf-8', 'replace'))}")

    tmp_real = os.path.realpath(tmp)
    for rel in link_paths:  # listed links are never kept, even when 7zz extracted them as files
        p = tmp.joinpath(*rel.split("/")) if rel else None
        if p is not None and os.path.lexists(p) and _inside(str(p.parent), tmp_real) and not p.is_dir():
            p.unlink()
    members, links = _walk(tmp)
    for rel in links:  # symlinks never survive, wherever they point
        os.unlink(tmp.joinpath(*rel.split("/")))
        if all(rel != _normalise(s) for s, _ in result.skipped):
            result.skipped.append((rel, "symlink or link member"))
    members, _ = _walk(tmp)
    result.members = members
    result.bytes_written = sum(m.size for m in members)
    if result.bytes_written > max_bytes:
        raise ArchiveTooLarge(f"archive too large: {result.bytes_written} bytes exceeds the limit of {max_bytes}")
    return result
