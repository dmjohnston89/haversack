"""Safe extraction of zip / 7z / rar archives into a cache folder.

Output goes to `<dest>.partial` and is renamed to `dest` only on success; every failure removes it.
Sources are only read (`open_ro`, or the 7-Zip binary reading the path). Nothing is ever written outside `dest`'s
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

SEVENZIP = os.environ.get("HAVERSACK_7Z_BIN") or "7zz"  # the 7-Zip binary; the image sets the one that reads Rar
CHUNK = 1024 * 1024
_POLL_SECONDS = 0.5
_DRIVE = re.compile(r"^[A-Za-z]:")
_WINDOWS = os.name == "nt"  # there a colon switches drives or opens a stream; elsewhere it is a plain character
# C0/C1 controls (U+0085 and \x1c-\x1e among them) and U+2028/U+2029: legal in a name, but they break lines.
_BAD_NAME_CHARS = re.compile("[\x00-\x1f\x7f-\x9f  ]")
_LINK_ATTR = re.compile(r"(?:^|\s)l[rwxsStT-]{9}(?:\s|$)")
_LATER_PART_RAR = re.compile(r"\.part0*([2-9]|[1-9]\d+)\.rar$", re.I)
_FIRST_PART_RAR = re.compile(r"\.part0*1\.rar$", re.I)
_SPLIT_VOLUME = re.compile(r"\.(?:7z|zip|rar)\.(\d{3,})$", re.I)
_OLD_RAR_VOLUME = re.compile(r"\.r\d{2,}$", re.I)  # name.r00, name.r01 ... follow name.rar
_MISSING_VOLUME = re.compile(r"cannot find volume|missing volume|unexpected end of archive|next volume", re.I)


class ArchiveError(Exception):
    """Corrupt, password-protected or unreadable archive, or `7zz` is missing.

    `retryable` marks transient causes (no free space, `7zz` missing, a volume not there yet): the next
    unpack run tries again. Everything else stays failed until the archive changes.
    """

    def __init__(self, message: str, retryable: bool = False):
        super().__init__(message)
        self.retryable = retryable


class ArchiveTooLarge(ArchiveError):
    """Extraction would exceed `max_bytes` (permanent) or leave less than `min_free` bytes free (retryable)."""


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
    if _LATER_PART_RAR.search(name) or _OLD_RAR_VOLUME.search(name):
        return "later"
    if _FIRST_PART_RAR.search(name):
        return "first"
    m = _SPLIT_VOLUME.search(name)
    if m:
        return "first" if int(m.group(1)) == 1 else "later"
    return "single"  # a plain name.rar is opened as is, whether or not name.r00 follows


def _unsafe_reason(name: str) -> str | None:
    n = name.replace("\\", "/")
    if _BAD_NAME_CHARS.search(n):
        return "invalid name"
    if n.startswith("/"):
        return "absolute path"
    parts = n.split("/")
    # "C:" at the start of any component is a drive form everywhere. On Windows any colon is rejected
    # (a mid-path "C:" switches drives, "a:b" opens a stream); elsewhere a colon in a name is ordinary.
    if any(_DRIVE.match(part) for part in parts) or (_WINDOWS and any(":" in part for part in parts)):
        return "drive letter"
    if ".." in parts:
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
        raise ArchiveTooLarge(
            f"not enough free space: {free} bytes free, {total} needed, {min_free} must stay free", retryable=True
        )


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
            try:
                result = _extract_zip(src, tmp, max_bytes, min_free)
            except _ZipUnsupported:  # Deflate64, PPMd ...: zipfile cannot decode it, 7-Zip can
                shutil.rmtree(tmp)
                tmp.mkdir()
                result = _extract_7z(src, tmp, max_bytes, min_free)
        else:
            result = _extract_7z(src, tmp, max_bytes, min_free)
        os.replace(tmp, dest)
        return result
    except BaseException as exc:
        shutil.rmtree(tmp, ignore_errors=True)
        if isinstance(exc, OSError):  # disk full, vanished volume ...: not the archive's fault
            raise ArchiveError(f"{type(exc).__name__}: {exc}", retryable=True) from exc
        raise


# ---------------------------------------------------------------- zip


class _ZipUnsupported(Exception):
    """zipfile does not implement the archive's compression method."""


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
                if not _inside(str(target), tmp_real):  # checked before anything is created
                    raise ArchiveError(f"entry escapes the cache folder: {info.filename}")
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
                    raise ArchiveTooLarge(
                        f"not enough free space: below {min_free} bytes while unpacking", retryable=True
                    )
    except NotImplementedError as exc:
        raise _ZipUnsupported(str(exc)) from exc
    except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError) as exc:
        raise ArchiveError(f"cannot read zip: {type(exc).__name__}: {exc}") from exc
    members, _links = _walk(tmp)
    result.members = members
    result.bytes_written = sum(m.size for m in members)
    return result


# ---------------------------------------------------------------- 7z / rar via the 7-Zip binary (SEVENZIP)


def _run_7zz(args: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(
        [SEVENZIP, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
        stdin=subprocess.DEVNULL, **kw,
    )


def _parse_listing(text: str) -> list[_Entry]:
    """Entries of `7zz l -slt` output (the blocks after the `----------` line).

    Lines are split on "\\n" only: str.splitlines() also breaks on characters that are legal in a name
    (U+2028, U+0085, \\x1c ...), so a crafted name could fake a block break and hide its real attributes.
    Anything not understood (a block without Path, a repeated key, a line that is not `key = value`, a
    control or line-separator character) rejects the whole archive.
    """
    lines = [ln.removesuffix("\r") for ln in text.split("\n")]
    try:
        start = lines.index("----------") + 1
    except ValueError:
        return []
    entries: list[_Entry] = []
    block: dict[str, str] = {}

    def flush() -> None:
        if not block:
            return
        if "Path" not in block:
            raise ArchiveError("cannot list archive: an entry without a Path")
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
        if _BAD_NAME_CHARS.search(line):
            raise ArchiveError(f"invalid entry name in archive: {line[:120]!r}")
        key, sep, value = line.partition(" = ")
        if not sep:
            key, sep, value = line.partition(" =")  # a key with an empty value ("Comment =")
            if not sep or value:
                raise ArchiveError(f"cannot list archive: unexpected line {line[:120]!r}")
        if key in block:
            raise ArchiveError(f"cannot list archive: {key} repeated in one entry")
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
    """Entries of the archive. Anything but a clean, fully understood listing is an error."""
    try:
        proc = _run_7zz(["l", "-slt", "-sccUTF-8", "--", str(src)])
    except FileNotFoundError as exc:
        raise ArchiveError(f"{SEVENZIP} is not installed", retryable=True) from exc
    output = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode != 0:
        raise ArchiveError(f"cannot list archive: {_tail(output)}", retryable=bool(_MISSING_VOLUME.search(output)))
    if "----------" not in [ln.removesuffix("\r") for ln in (proc.stdout or "").split("\n")]:
        raise ArchiveError(f"cannot list archive: unrecognised {SEVENZIP} output")
    entries = _parse_listing(proc.stdout)
    if not entries:
        raise ArchiveError("cannot list archive: no entries")
    return entries


def _extract_7z(src: Path, tmp: Path, max_bytes: int, min_free: int) -> ExtractResult:
    entries = _list_7z(src)
    result = ExtractResult()
    for e in entries:
        reason = _unsafe_reason(e.path)
        if reason is not None:
            raise ArchiveError(f"unsafe path in archive ({reason}): {e.path}")
    if any(e.encrypted for e in entries):
        raise ArchiveError("password protected archive")
    if any(e.is_link for e in entries):  # not left to 7-Zip's own link handling
        raise ArchiveError("archive contains links")
    listed = {_normalise(e.path) for e in entries if not e.is_dir}
    _check_budget(sum(e.size for e in entries if not e.is_dir), tmp.parent, max_bytes, min_free)

    with tempfile.TemporaryFile() as log:
        try:
            proc = subprocess.Popen(
                [SEVENZIP, "x", "-y", "-bd", "-aoa", "-sccUTF-8", f"-o{tmp}", "--", str(src)],
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
            )
        except FileNotFoundError as exc:
            raise ArchiveError(f"{SEVENZIP} is not installed", retryable=True) from exc
        try:
            while True:
                try:
                    proc.wait(timeout=_POLL_SECONDS)
                    break
                except subprocess.TimeoutExpired:
                    if _tree_size(tmp) > max_bytes:
                        raise ArchiveTooLarge(f"archive too large: more than {max_bytes} bytes when unpacked")
                    if shutil.disk_usage(tmp.parent).free < min_free:
                        raise ArchiveTooLarge(
                            f"not enough free space: below {min_free} bytes while unpacking", retryable=True
                        )
        except BaseException:
            proc.kill()
            proc.wait()
            raise
        if proc.returncode != 0:
            log.seek(0)
            output = log.read().decode("utf-8", "replace")
            raise ArchiveError(
                f"{SEVENZIP} failed ({proc.returncode}): {_tail(output)}", retryable=bool(_MISSING_VOLUME.search(output))
            )

    members, links = _walk(tmp)
    if links:  # the listing had no links, so a symlink here is not expected
        raise ArchiveError("archive contains links")
    extra = sorted(m.member_path for m in members if m.member_path not in listed)
    if extra:
        raise ArchiveError(f"extracted files not in the listing: {extra[0]}")
    result.members = members
    result.bytes_written = sum(m.size for m in members)
    if result.bytes_written > max_bytes:
        raise ArchiveTooLarge(f"archive too large: {result.bytes_written} bytes exceeds the limit of {max_bytes}")
    return result
