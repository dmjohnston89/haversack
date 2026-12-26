"""Mesh signatures: an exact geometry hash, a moved-copy hash and a shape fingerprint (pure).

Every function takes an (n, 3, 3) float32 triangle array; nothing here opens files.

Three tiers, strongest first:

- ``geometry_hash``: equal for files holding the same triangles, whatever the format, the
  triangle order, the vertex each triangle starts on, or the header. Not equal after a move,
  a turn or a rescale.
- ``centered_hash``: the same hash after moving the bounding-box centre to the origin, so a
  copy that was only translated matches. Float rounding during the move can still break it.
- ``Fingerprint``: sizes plus two distance histograms. It survives moves, turns, re-meshing
  noise and float rounding, and is compared with a tolerance, so a match is "likely the same
  shape", for a person to confirm. Never a reason to drop a file on its own.

Bump SIGNATURE_VERSION whenever any of the three would give a different answer for the same
mesh; stored signatures of an older version are then recomputed.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

import numpy as np

SIGNATURE_VERSION = 1

QUANTUM = 1e-6  # mm; finer than float32 spacing above ~8 mm, so distinct float32 values stay distinct
HIST_BINS = 64
SAMPLE_PAIRS = 131_072
_SEED = 0x4861_7665  # fixed: the same triangles in the same order always sample the same points

# Matching thresholds (see `likely_same`).
MAX_HIST_DISTANCE = 0.002
MAX_HIST_DISTANCE_OPEN = 0.001  # for meshes whose volume means little
MAX_SIZE_DIFF = 0.005  # relative difference allowed in volume and in area
OPEN_VOLUME_RATIO = 1e-4  # |volume| below this share of area^1.5 marks an open or flat mesh

_MIX_A = np.uint64(0x9E3779B97F4A7C15)
_MIX_B = np.uint64(0xC2B2AE3D27D4EB4F)
_SHIFT = np.uint64(32)


def _finite(tris: np.ndarray) -> np.ndarray:
    t = np.asarray(tris, dtype=np.float32).reshape(-1, 3, 3)
    return t[np.isfinite(t).all(axis=(1, 2))]


def _canonical(tris: np.ndarray) -> np.ndarray:
    """Quantized int64 triangles (n, 9) in an order that depends only on the set of triangles.

    Each triangle starts on its smallest vertex (x, then y, then z) with its winding kept;
    triangles with two equal corners are dropped.
    """
    q = np.rint(tris.astype(np.float64) / QUANTUM).astype(np.int64)  # also folds -0.0 into 0
    a, b, c = q[:, 0], q[:, 1], q[:, 2]
    keep = ~((a == b).all(axis=1) | (b == c).all(axis=1) | (a == c).all(axis=1))
    q = q[keep]
    if len(q) == 0:
        return q.reshape(0, 9)

    first = np.zeros(len(q), dtype=np.int64)
    best = np.array(q[:, 0])  # a copy: updated in place below
    for i in (1, 2):
        cand = q[:, i]
        less = (cand[:, 0] < best[:, 0]) | (
            (cand[:, 0] == best[:, 0])
            & ((cand[:, 1] < best[:, 1]) | ((cand[:, 1] == best[:, 1]) & (cand[:, 2] < best[:, 2])))
        )
        first[less] = i
        best[less] = cand[less]
    order = (first[:, None] + np.arange(3)[None, :]) % 3
    rows = np.take_along_axis(q, order[:, :, None], axis=1).reshape(-1, 9)

    # Sort by two independent 64-bit mixes of each row: fast, and only identical rows can tie on both.
    u = rows.view(np.uint64)
    k1 = np.zeros(len(rows), dtype=np.uint64)
    k2 = np.full(len(rows), _MIX_B, dtype=np.uint64)
    for col in range(9):
        k1 = (k1 ^ u[:, col]) * _MIX_A
        k1 ^= k1 >> _SHIFT
        k2 = (k2 ^ u[:, col]) * _MIX_B
        k2 ^= k2 >> _SHIFT
    return rows[np.lexsort((k2, k1))]


def _digest(tag: str, rows: np.ndarray) -> str:
    h = hashlib.blake2b(digest_size=16)
    h.update(f"{tag}:{QUANTUM!r}:{len(rows)}\n".encode())
    h.update(np.ascontiguousarray(rows, dtype="<i8").tobytes())
    return f"{tag}:{h.hexdigest()}"


def geometry_hash(tris: np.ndarray) -> str | None:
    """Hash of the triangle set; None when no usable triangle is left."""
    rows = _canonical(_finite(tris))
    return _digest("g1", rows) if len(rows) else None


def centered_hash(tris: np.ndarray) -> str | None:
    """`geometry_hash` of the mesh moved so its bounding-box centre sits on the origin."""
    t = _finite(tris)
    if len(t) == 0:
        return None
    pts = t.reshape(-1, 3).astype(np.float64)
    centre = (pts.min(axis=0) + pts.max(axis=0)) / 2
    moved = (t.astype(np.float64) - centre).astype(np.float32)  # back through float32, as a re-export would
    rows = _canonical(moved)
    return _digest("c1", rows) if len(rows) else None


@dataclass(frozen=True)
class Fingerprint:
    triangles: int
    size: tuple[float, float, float]  # bounding box, mm, in the file's own axes
    area: float
    volume: float  # absolute enclosed volume; meaningless for an open mesh
    d2: np.ndarray  # (HIST_BINS,) float32, sums to 1: distances between random surface point pairs
    radial: np.ndarray  # (HIST_BINS,) float32, sums to 1: distances of surface points from the centroid

    @property
    def open_mesh(self) -> bool:
        return self.volume < OPEN_VOLUME_RATIO * self.area**1.5


def fingerprint(tris: np.ndarray) -> Fingerprint | None:
    """Shape fingerprint; None for an empty mesh or one with no surface."""
    t = _finite(tris).astype(np.float64)
    if len(t) == 0:
        return None
    pts = t.reshape(-1, 3)
    size = pts.max(axis=0) - pts.min(axis=0)
    cross = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    tri_area = 0.5 * np.linalg.norm(cross, axis=1)
    area = float(tri_area.sum())
    if not area > 0:
        return None
    centroid = (t.mean(axis=1) * tri_area[:, None]).sum(axis=0) / area
    t = t - centroid
    volume = abs(float(np.einsum("ij,ij->i", t[:, 0], np.cross(t[:, 1], t[:, 2])).sum()) / 6.0)
    reach = float(np.sqrt((t.reshape(-1, 3) ** 2).sum(axis=1).max()))
    if not reach > 0:
        return None
    unit = t * (0.5 / reach)  # every point now lies within 0.5 of the centroid

    rng = np.random.default_rng(_SEED)
    cum = np.cumsum(tri_area)
    picks = np.searchsorted(cum, rng.random(2 * SAMPLE_PAIRS) * cum[-1], side="right")
    picks = np.minimum(picks, len(unit) - 1)
    r1 = np.sqrt(rng.random(2 * SAMPLE_PAIRS))
    r2 = rng.random(2 * SAMPLE_PAIRS)
    chosen = unit[picks]
    points = (
        (1 - r1)[:, None] * chosen[:, 0]
        + (r1 * (1 - r2))[:, None] * chosen[:, 1]
        + (r1 * r2)[:, None] * chosen[:, 2]
    )
    pair = np.linalg.norm(points[:SAMPLE_PAIRS] - points[SAMPLE_PAIRS:], axis=1)
    from_centre = np.linalg.norm(points, axis=1)
    d2 = np.histogram(pair, bins=HIST_BINS, range=(0.0, 1.0))[0]
    radial = np.histogram(from_centre, bins=HIST_BINS, range=(0.0, 0.5))[0]
    return Fingerprint(
        triangles=len(t),
        size=(float(size[0]), float(size[1]), float(size[2])),
        area=area,
        volume=volume,
        d2=(d2 / d2.sum()).astype(np.float32),
        radial=(radial / radial.sum()).astype(np.float32),
    )


def histogram_distance(p: np.ndarray, q: np.ndarray) -> float:
    """Chi-squared distance between two histograms that each sum to 1 (0 = identical, 1 = disjoint)."""
    p = np.asarray(p, dtype=np.float64)
    q = np.asarray(q, dtype=np.float64)
    total = p + q
    ok = total > 0
    return float(0.5 * ((p[ok] - q[ok]) ** 2 / total[ok]).sum())


def _rel_diff(a: float, b: float) -> float:
    top = max(abs(a), abs(b))
    return abs(a - b) / top if top > 0 else 0.0


def shape_distance(a: Fingerprint, b: Fingerprint) -> float:
    return histogram_distance(a.d2, b.d2) + histogram_distance(a.radial, b.radial)


def likely_same(a: Fingerprint, b: Fingerprint) -> bool:
    """True when two fingerprints are close enough to show a person as a likely duplicate.

    The size guard matters: the histograms ignore scale, and plain shapes (round bases, plinths)
    look alike at different sizes. Open meshes have no trustworthy volume, so they need a closer
    histogram match and are held to their area alone.
    """
    if _rel_diff(a.area, b.area) > MAX_SIZE_DIFF:
        return False
    loose = a.open_mesh or b.open_mesh
    if not loose and _rel_diff(a.volume, b.volume) > MAX_SIZE_DIFF:
        return False
    return shape_distance(a, b) < (MAX_HIST_DISTANCE_OPEN if loose else MAX_HIST_DISTANCE)
