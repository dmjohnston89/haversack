"""Geometry support detector: does an STL mesh carry a raft and struts at minimum Z?

Pure: every function takes an already-open binary file object or an array and never
opens files itself. Memory is bounded by ``max_triangles`` float32 triangles per mesh.
Not used live yet; measured by ``haversack support measure``.
"""

from __future__ import annotations

import os
import statistics
from collections import deque
from dataclasses import dataclass
from typing import BinaryIO

import numpy as np

GEOMETRY_EXTS = ("stl",)

_HEADER = 84
_RECORD = 50
_REC_DTYPE = np.dtype([("n", "<f4", (3,)), ("v", "<f4", (9,)), ("a", "<u2")])
_WINDOW = 65_536  # records per seek-and-read window (~3.2 MB)
_ASCII_LINE_LIMIT = 4096

GRID = 128
SLICE_FRACTIONS = (0.05, 0.10, 0.15)
RAFT_BAND = 0.02
LOW_BAND = 0.20
FLAT_NZ = 0.95
_MAX_RASTER_SAMPLES = 4_000_000


# ---------------------------------------------------------------- reading

def read_stl(fh: BinaryIO, max_triangles: int = 2_000_000, seed: int = 0) -> tuple[np.ndarray, int]:
    """Read an STL (binary or ASCII) into an (n, 3, 3) float32 array plus the true triangle count.

    More than ``max_triangles`` triangles are sampled uniformly down to the cap.
    Raises ValueError only for unparseable input.
    """
    if max_triangles < 1:
        raise ValueError("max_triangles must be positive")
    fh.seek(0, os.SEEK_END)
    size = fh.tell()
    fh.seek(0)
    head = fh.read(_HEADER)
    if head[:5].lower() == b"solid":
        declared = int.from_bytes(head[80:84], "little") if len(head) == _HEADER else -1
        if size != _HEADER + _RECORD * declared:
            # Most likely ASCII; a binary file whose header starts with "solid" and whose
            # count is wrong falls back to binary when no facets turn up.
            fh.seek(0)
            got = _read_ascii(fh, max_triangles, seed)
            if got is not None:
                return got
    if size < _HEADER or len(head) < _HEADER:
        raise ValueError("not an STL: too short for a binary header")
    return _read_binary(fh, size, max_triangles, seed)


def _read_binary(fh: BinaryIO, size: int, cap: int, seed: int) -> tuple[np.ndarray, int]:
    n = (size - _HEADER) // _RECORD  # trust the size, not the header count
    if n <= 0:
        return np.zeros((0, 3, 3), np.float32), 0
    if n > cap:
        rng = np.random.default_rng(seed)
        idx = np.sort(rng.choice(n, size=cap, replace=False))
    else:
        idx = None
    k = cap if idx is not None else n
    out = np.empty((k, 9), np.float32)
    filled = 0
    for w0 in range(0, n, _WINDOW):
        w1 = min(n, w0 + _WINDOW)
        if idx is None:
            lo, hi, sel = w0, w1, None
        else:
            a, b = np.searchsorted(idx, [w0, w1])
            if a == b:
                continue
            sel = idx[a:b]
            lo, hi = int(sel[0]), int(sel[-1]) + 1
        fh.seek(_HEADER + lo * _RECORD)
        buf = fh.read((hi - lo) * _RECORD)
        recs = np.frombuffer(buf, dtype=_REC_DTYPE, count=len(buf) // _RECORD)
        if sel is not None:
            sel = sel - lo
            sel = sel[sel < len(recs)]
            recs = recs[sel]
        m = len(recs)
        out[filled:filled + m] = recs["v"]
        filled += m
        if len(buf) < (hi - lo) * _RECORD:
            break  # file shrank under us; keep what we have
    return out[:filled].reshape(-1, 3, 3), n


def _read_ascii(fh: BinaryIO, cap: int, seed: int) -> tuple[np.ndarray, int] | None:
    """Stream an ASCII STL. None if it holds no vertex lines (so the caller can try binary)."""
    rng = np.random.default_rng(seed)
    res = np.empty((min(cap, 1024), 9), np.float32)
    count = 0
    cur: list[float] = []
    saw_vertex = False
    while True:
        line = fh.readline(_ASCII_LINE_LIMIT)
        if not line:
            break
        parts = line.split()
        if not parts or parts[0].lower() != b"vertex":
            continue
        saw_vertex = True
        if len(parts) != 4:
            raise ValueError("bad ASCII STL vertex line")
        try:
            cur.extend(float(p) for p in parts[1:])
        except ValueError:
            raise ValueError("bad ASCII STL vertex coordinates") from None
        if len(cur) < 9:
            continue
        if count < cap:
            if count == len(res):
                res = np.resize(res, (min(cap, 2 * len(res)), 9))
            res[count] = cur
        else:
            j = int(rng.integers(0, count + 1))
            if j < cap:
                res[j] = cur
        count += 1
        cur = []
    if not saw_vertex:
        return None
    return np.array(res[:min(count, cap)]).reshape(-1, 3, 3), count


# ---------------------------------------------------------------- signals

@dataclass(frozen=True)
class Signals:
    raft_area_ratio: float  # flat bottom-band area / XY bounding-box area
    low_tri_share: float  # share of triangles in the bottom 20% of height
    strut_count: float  # median blobs per low slice
    strut_fill: float  # median occupied fraction per low slice
    height_mm: float


def compute_signals(tris: np.ndarray) -> Signals | None:
    """Signals in the mesh's own frame, Z up. None for empty or zero-height meshes."""
    t = np.asarray(tris, dtype=np.float32).reshape(-1, 3, 3)
    t = t[np.isfinite(t).all(axis=(1, 2))]
    if len(t) == 0:
        return None
    z = t[:, :, 2]
    zmin, zmax = float(z.min()), float(z.max())
    height = zmax - zmin
    if not height > 0:
        return None
    xmin, xmax = float(t[:, :, 0].min()), float(t[:, :, 0].max())
    ymin, ymax = float(t[:, :, 1].min()), float(t[:, :, 1].max())
    bbox_area = (xmax - xmin) * (ymax - ymin)

    cz = z.mean(axis=1)
    cross = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    norm = np.linalg.norm(cross, axis=1)
    with np.errstate(invalid="ignore", divide="ignore"):
        nz = np.where(norm > 0, np.abs(cross[:, 2]) / norm, 0.0)
    flat_low = (nz >= FLAT_NZ) & (cz <= zmin + RAFT_BAND * height)
    raft_area = 0.5 * float(np.abs(cross[flat_low, 2]).sum(dtype=np.float64))
    raft_ratio = raft_area / bbox_area if bbox_area > 0 else 0.0
    low_share = float(np.count_nonzero(cz <= zmin + LOW_BAND * height)) / len(t)
    del cross, norm, nz, cz

    tzmin, tzmax = z.min(axis=1), z.max(axis=1)
    counts, fills = [], []
    for f in SLICE_FRACTIONS:
        c, fill = _slice_blobs(t, tzmin, tzmax, zmin + f * height, xmin, xmax, ymin, ymax)
        counts.append(c)
        fills.append(fill)
    return Signals(
        raft_area_ratio=float(raft_ratio),
        low_tri_share=float(low_share),
        strut_count=float(statistics.median(counts)),
        strut_fill=float(statistics.median(fills)),
        height_mm=float(height),
    )


def _slice_blobs(t, tzmin, tzmax, zs, xmin, xmax, ymin, ymax) -> tuple[int, float]:
    """Blob count and occupied fraction of the horizontal cross-section at height zs."""
    hit = (tzmin < zs) & (tzmax >= zs)
    s = t[hit].astype(np.float64)
    occ = np.zeros((GRID + 2, GRID + 2), dtype=bool)  # one empty cell of padding all round
    if len(s):
        above = s[:, :, 2] >= zs
        a = s
        b = s[:, [1, 2, 0]]
        ab = above[:, [1, 2, 0]]
        crosses = above != ab  # exactly two edges per spanning triangle
        dz = b[:, :, 2] - a[:, :, 2]
        with np.errstate(invalid="ignore", divide="ignore"):
            u = np.where(crosses, (zs - a[:, :, 2]) / np.where(dz == 0, 1, dz), 0.0)
        pts = a[:, :, :2] + u[:, :, None] * (b[:, :, :2] - a[:, :, :2])
        seg = pts[crosses].reshape(-1, 2, 2)
        sx = GRID / max(xmax - xmin, 1e-9)
        sy = GRID / max(ymax - ymin, 1e-9)
        g = np.empty_like(seg)
        g[:, :, 0] = (seg[:, :, 0] - xmin) * sx
        g[:, :, 1] = (seg[:, :, 1] - ymin) * sy
        _raster_segments(occ, g)
        _fill_holes(occ)
    inner = occ[1:-1, 1:-1]
    fill = float(np.count_nonzero(inner)) / (GRID * GRID)
    return _count_components(occ), fill


def _raster_segments(occ: np.ndarray, g: np.ndarray) -> None:
    """Mark grid cells along segments (grid coordinates), sampling at <= half-cell steps."""
    p, q = g[:, 0], g[:, 1]
    length = np.hypot(*(q - p).T)
    k = np.ceil(length * 2).astype(np.int64) + 1
    total = int(k.sum())
    if total > _MAX_RASTER_SAMPLES:  # pathological; thin the samples rather than blow memory
        k = np.maximum(2, (k * (_MAX_RASTER_SAMPLES / total)).astype(np.int64))
        total = int(k.sum())
    seg_id = np.repeat(np.arange(len(k)), k)
    starts = np.cumsum(k) - k
    step = np.arange(total) - np.repeat(starts, k)
    denom = np.maximum(k - 1, 1)[seg_id]
    tt = (step / denom)[:, None]
    pts = p[seg_id] + tt * (q[seg_id] - p[seg_id])
    ix = np.clip(np.floor(pts[:, 0]).astype(np.int64), 0, GRID - 1) + 1
    iy = np.clip(np.floor(pts[:, 1]).astype(np.int64), 0, GRID - 1) + 1
    occ[iy, ix] = True


def _fill_holes(occ: np.ndarray) -> None:
    """Fill cells enclosed by the outline: empty cells not 4-connected to the border."""
    h, w = occ.shape
    flat = occ.ravel().tolist()
    outside = [False] * (h * w)
    q = deque([0])
    outside[0] = True
    while q:
        i = q.popleft()
        r, c = divmod(i, w)
        for j in (i - w if r else -1, i + w if r < h - 1 else -1, i - 1 if c else -1, i + 1 if c < w - 1 else -1):
            if j >= 0 and not outside[j] and not flat[j]:
                outside[j] = True
                q.append(j)
    occ[:] = ~np.array(outside, dtype=bool).reshape(h, w)


def _count_components(occ: np.ndarray) -> int:
    """Number of 8-connected occupied blobs (iterative flood fill)."""
    h, w = occ.shape
    flat = occ.ravel().tolist()
    seen = [False] * (h * w)
    blobs = 0
    for start in np.flatnonzero(occ).tolist():
        if seen[start]:
            continue
        blobs += 1
        seen[start] = True
        stack = [start]
        while stack:
            i = stack.pop()
            # the empty padding ring keeps every neighbour index in range
            for j in (i - w - 1, i - w, i - w + 1, i - 1, i + 1, i + w - 1, i + w, i + w + 1):
                if flat[j] and not seen[j]:
                    seen[j] = True
                    stack.append(j)
    return blobs


# ---------------------------------------------------------------- decision

@dataclass(frozen=True)
class Thresholds:
    min_raft_area: float = 0.30
    min_struts: float = 6.0
    max_strut_fill: float = 0.30
    min_low_share: float = 0.15


def decide(s: Signals | None, t: Thresholds) -> str:
    if s is None:
        return "unsure"
    if (s.raft_area_ratio >= t.min_raft_area and s.strut_count >= t.min_struts
            and s.strut_fill <= t.max_strut_fill and s.low_tri_share >= t.min_low_share):
        return "presupported"
    if s.raft_area_ratio < t.min_raft_area / 4 and s.strut_count <= 2:
        return "unsupported"
    return "unsure"


def classify_stl(fh: BinaryIO, t: Thresholds = Thresholds(),
                 max_triangles: int = 2_000_000) -> tuple[str, Signals | None, int]:
    """Label an open STL file object. Never raises: anything unreadable is "unsure"."""
    try:
        tris, count = read_stl(fh, max_triangles=max_triangles)
    except Exception:
        return "unsure", None, 0
    try:
        s = compute_signals(tris)
    except Exception:
        return "unsure", None, count
    return decide(s, t), s, count
