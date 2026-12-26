"""Read every triangle of a mesh file into an (n, 3, 3) float32 array (pure: takes open files).

STL (binary and ASCII) and OBJ. Coordinates go through float32 whatever the format, so the same
mesh saved as STL and as OBJ gives the same triangles.
"""

from __future__ import annotations

from typing import BinaryIO

import numpy as np

from haversack.support.geometry import read_stl

MESH_EXTS = ("stl", "obj")
DEFAULT_MAX_TRIANGLES = 8_000_000


class TooManyTriangles(ValueError):
    pass


def read_mesh(fh: BinaryIO, ext: str, max_triangles: int = DEFAULT_MAX_TRIANGLES) -> np.ndarray:
    """All triangles of the mesh. ValueError if unreadable, TooManyTriangles if over the cap."""
    ext = ext.lower().lstrip(".")
    if ext == "stl":
        tris, count = read_stl(fh, max_triangles=max_triangles)
        if count > len(tris):  # read_stl samples above its cap; a signature needs every triangle
            raise TooManyTriangles(f"{count} triangles (cap {max_triangles})")
        return tris
    if ext == "obj":
        return _read_obj(fh, max_triangles)
    raise ValueError(f"unsupported mesh format: {ext}")


def _read_obj(fh: BinaryIO, max_triangles: int) -> np.ndarray:
    verts: list[tuple[float, float, float]] = []
    faces: list[tuple[int, int, int]] = []
    for raw in fh:
        if raw[:2] == b"v ":
            parts = raw.split()
            try:
                verts.append((float(parts[1]), float(parts[2]), float(parts[3])))
            except (IndexError, ValueError):
                raise ValueError("bad OBJ vertex line") from None
        elif raw[:2] == b"f ":
            try:
                idx = [int(p.split(b"/", 1)[0]) for p in raw.split()[1:]]
            except ValueError:
                raise ValueError("bad OBJ face line") from None
            n = len(verts)
            idx = [i - 1 if i > 0 else n + i for i in idx]  # negative indices count back from here
            if any(i < 0 or i >= n for i in idx):
                raise ValueError("OBJ face refers to a missing vertex")
            for k in range(1, len(idx) - 1):  # fan: a quad or polygon becomes triangles
                faces.append((idx[0], idx[k], idx[k + 1]))
            if len(faces) > max_triangles:
                raise TooManyTriangles(f"more than {max_triangles} triangles")
    if not faces:
        return np.zeros((0, 3, 3), np.float32)
    v = np.asarray(verts, dtype=np.float32)
    return v[np.asarray(faces, dtype=np.int64)]
