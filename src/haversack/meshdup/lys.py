"""Read the meshes stored inside a Lychee Slicer scene file (.lys). Pure: takes bytes.

A .lys file is a small binary header, a JSON manifest holding a `mangoFiles` table
(`name -> {offset, size}`), NUL padding, then the payload blobs packed against the end of the
file. Blobs named `*.bin` (other than `scene.bin`) are meshes: a little-endian header, uint32
triangle indices, then float32 XYZ coordinates.

Scenes saved before Lychee 3.1 hold unindexed meshes instead: a uint32 triangle count, then 48
bytes per triangle (three float32 XYZ corners and a float32 normal), with X and Z swapped.

Only the container, the mesh blobs and the embedded PNG preview are read. `scene.bin` (placement
and supports) is stored in a protected form and is deliberately left alone here, so this module
says which models a scene holds, not where they sit or how they are supported. Blobs in any
other layout are reported as skipped.

Format layout after the MIT-licensed Open Resin Alliance project df-plugin-lys
(https://github.com/Open-Resin-Alliance/df-plugin-lys); this is an independent implementation.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import BinaryIO

import numpy as np

MANIFEST_WINDOW = 2 * 1024 * 1024
MAX_ENTRIES = 20_000
DEFAULT_MAX_TRIANGLES = 10_000_000
MAX_PREVIEW_BYTES = 8 * 1024 * 1024  # a preview is a small PNG; anything bigger is refused unread
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


class LysError(ValueError):
    pass


@dataclass(frozen=True)
class LysEntry:
    name: str
    offset: int  # absolute, in the file
    size: int

    @property
    def kind(self) -> str:
        low = self.name.rsplit("/", 1)[-1].rsplit("\\", 1)[-1].lower()
        if low == "scene.bin":
            return "scene"
        if low.endswith("_hollowing.bin"):
            return "helper"  # the cavity mesh of a hollowed model, not a model
        return "geometry" if low.endswith(".bin") else "other"


@dataclass(frozen=True)
class LysMesh:
    name: str
    triangles: np.ndarray  # (n, 3, 3) float32, in the blob's own axes


def _manifest(data: bytes) -> dict:
    """The first JSON object in the manifest window that has a `mangoFiles` table."""
    window = data[:MANIFEST_WINDOW]
    decoder = json.JSONDecoder()
    start = window.find(b"{")
    while start >= 0:
        # The binary header can hold a stray "{" byte; a real object starts with a key or closes at once.
        if window[start + 1 : start + 2] in (b'"', b"}", b" ", b"\n", b"\r", b"\t"):
            try:
                obj, _ = decoder.raw_decode(window[start:].decode("utf-8", errors="replace"))
            except ValueError:
                obj = None
            if isinstance(obj, dict) and isinstance(obj.get("mangoFiles"), dict):
                return obj["mangoFiles"]
        start = window.find(b"{", start + 1)
    raise LysError("no mangoFiles manifest found")


def read_entries(data: bytes, total: int | None = None) -> list[LysEntry]:
    """The blobs the manifest declares, in manifest order, with absolute offsets.

    `data` may be only the start of the file when `total`, the whole file's length, is given.
    """
    table = _manifest(data)
    total = len(data) if total is None else total
    if len(table) > MAX_ENTRIES:
        raise LysError("too many entries")
    spans: list[tuple[str, int, int]] = []
    for name, info in table.items():
        if not isinstance(info, dict):
            raise LysError("malformed manifest entry")
        offset, size = info.get("offset"), info.get("size")
        if isinstance(offset, str) and offset.isascii() and offset.isdigit() and len(offset) <= 16:
            offset = int(offset)
        if not (isinstance(offset, int) and isinstance(size, int)) or isinstance(offset, bool) or offset < 0 or size < 0:
            raise LysError("malformed manifest entry")
        spans.append((str(name), offset, size))
    if not spans:
        raise LysError("empty manifest")
    extent = max(offset + size for _, offset, size in spans)
    base = total - extent  # the payload is packed against the end of the file
    if base < 0:
        raise LysError("manifest describes more data than the file holds")
    return [LysEntry(name, base + offset, size) for name, offset, size in spans]


def decode_indexed_mesh(blob: bytes, max_triangles: int = DEFAULT_MAX_TRIANGLES) -> np.ndarray:
    """Triangles of one indexed mesh blob. LysError if it is not that layout."""
    if len(blob) < 20:
        raise LysError("mesh blob too short")
    version, header_field, n_index, n_coord = np.frombuffer(blob, dtype="<u4", count=4).tolist()
    if version == 1:
        header = header_field
    elif version == 2 and header_field == 12:
        header = 20
    else:
        raise LysError("unknown mesh layout")
    if header < 20 or n_index == 0 or n_coord == 0 or n_index % 3 or n_coord % 3:
        raise LysError("bad mesh header")
    if n_index // 3 > max_triangles:
        raise LysError("too many triangles")
    if header + 4 * (n_index + n_coord) > len(blob):
        raise LysError("mesh blob truncated")
    index = np.frombuffer(blob, dtype="<u4", count=n_index, offset=header).astype(np.int64)
    coords = np.frombuffer(blob, dtype="<f4", count=n_coord, offset=header + 4 * n_index).reshape(-1, 3)
    if int(index.max()) >= len(coords):
        raise LysError("mesh index out of range")
    if not np.isfinite(coords).all():
        raise LysError("mesh has non-finite coordinates")
    return coords[index.reshape(-1, 3)]


def decode_legacy_mesh(blob: bytes, max_triangles: int = DEFAULT_MAX_TRIANGLES) -> np.ndarray:
    """Triangles of one pre-3.1 mesh blob that states its own triangle count. LysError otherwise."""
    if len(blob) < 52 or (len(blob) - 4) % 48:
        raise LysError("unknown mesh layout")
    count = int.from_bytes(blob[:4], "little")
    if count != (len(blob) - 4) // 48:
        raise LysError("unknown mesh layout")
    if count > max_triangles:
        raise LysError("too many triangles")
    records = np.frombuffer(blob, dtype="<f4", offset=4).reshape(count, 12)
    # Not a mesh unless the fourth triplet of (nearly) every record is a unit normal.
    with np.errstate(invalid="ignore", over="ignore"):
        lengths = np.linalg.norm(records[: min(count, 4096), 9:].astype(np.float64), axis=1)
    if np.count_nonzero(np.abs(lengths - 1) < 1e-3) < 0.8 * len(lengths):
        raise LysError("unknown mesh layout")
    if not np.isfinite(records[:, :9]).all():  # a sliver's normal may be NaN; its corners may not
        raise LysError("mesh has non-finite coordinates")
    return np.ascontiguousarray(records[:, :9].reshape(count, 3, 3)[:, :, ::-1])  # stored as Z, Y, X


def decode_mesh(blob: bytes, max_triangles: int = DEFAULT_MAX_TRIANGLES) -> np.ndarray:
    """Triangles of a mesh blob in either layout."""
    try:
        return decode_indexed_mesh(blob, max_triangles)
    except LysError as indexed:
        try:
            return decode_legacy_mesh(blob, max_triangles)
        except LysError as legacy:
            raise (indexed if str(legacy) == "unknown mesh layout" else legacy) from None


@dataclass(frozen=True)
class LysContents:
    meshes: list[LysMesh]
    skipped: list[tuple[str, str]]  # (blob name, why) for mesh blobs that could not be read
    has_scene: bool
    helpers: int  # hollowing helper meshes, never treated as models
    preview: bytes | None  # the embedded PNG thumbnail, when the scene carries one


def read_lys(data: bytes, max_triangles: int = DEFAULT_MAX_TRIANGLES) -> LysContents:
    """The model meshes inside a .lys file. LysError when the container itself is unreadable."""
    meshes: list[LysMesh] = []
    skipped: list[tuple[str, str]] = []
    has_scene = False
    helpers = 0
    budget = max_triangles
    preview = None
    for entry in read_entries(data):
        if entry.kind == "scene":
            has_scene = True
        elif entry.kind == "helper":
            helpers += 1
        elif entry.kind == "geometry":
            try:
                tris = decode_mesh(data[entry.offset : entry.offset + entry.size], budget)
            except LysError as exc:
                skipped.append((entry.name, str(exc)))
                continue
            budget -= len(tris)
            meshes.append(LysMesh(entry.name, tris))
        elif preview is None and entry.name.lower().endswith(".png"):
            blob = data[entry.offset : entry.offset + entry.size]
            if blob[:8] == PNG_MAGIC:
                preview = blob
    return LysContents(meshes, skipped, has_scene, helpers, preview)


def embedded_preview(fh: BinaryIO) -> tuple[str, bytes] | None:
    """(media type, image bytes) of the scene's PNG preview, or None when there is none or it can't
    be read. Reads only the manifest and the preview itself, not the meshes."""
    try:
        total = fh.seek(0, 2)
        fh.seek(0)
        entries = read_entries(fh.read(MANIFEST_WINDOW), total)
        for entry in entries:
            if entry.kind != "other" or not entry.name.lower().endswith(".png"):
                continue
            if not len(PNG_MAGIC) <= entry.size <= MAX_PREVIEW_BYTES:
                continue
            fh.seek(entry.offset)
            blob = fh.read(entry.size)
            if len(blob) == entry.size and blob[:8] == PNG_MAGIC:
                return "image/png", blob
    except (LysError, OSError, ValueError):
        return None
    return None
