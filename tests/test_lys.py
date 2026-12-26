import json
import struct

import numpy as np
import pytest

from haversack.meshdup.lys import LysError, decode_indexed_mesh, decode_legacy_mesh, read_entries, read_lys
from haversack.meshdup.signature import geometry_hash

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32

TRIS = np.array(
    [[[0, 0, 0], [1, 0, 0], [0, 1, 0]], [[1, 0, 0], [1, 1, 0], [0, 1, 0]], [[0, 0, 0], [0, 1, 0], [0, 0, 2]]],
    dtype=np.float32,
)


def _indexed(tris, version=2, header=20):
    verts, inverse = np.unique(tris.reshape(-1, 3), axis=0, return_inverse=True)
    idx = inverse.reshape(-1).astype("<u4")
    field = 12 if version == 2 else header
    head = struct.pack("<4I", version, field, len(idx), verts.size).ljust(header, b"\0")
    return head + idx.tobytes() + verts.astype("<f4").tobytes()


def _legacy(tris):
    out = struct.pack("<I", len(tris))
    for t in tris:
        n = np.cross(t[1] - t[0], t[2] - t[0])
        n = n / np.linalg.norm(n)
        out += t[:, ::-1].astype("<f4").tobytes() + n.astype("<f4").tobytes()  # stored as Z, Y, X
    return out


def _lys(blobs, string_offsets=False, pad=64):
    """A container: 16-byte binary header (with a stray brace), manifest, NUL padding, payload."""
    table, payload = {}, b""
    for name, blob in blobs.items():
        table[name] = {"offset": str(len(payload)) if string_offsets else len(payload), "size": len(blob)}
        payload += blob
    manifest = json.dumps({"version": 3, "mangoFiles": table}).encode()
    return b"LYS\0{\x0b\0\0" + b"\0" * 8 + manifest + b"\0" * pad + payload


def test_read_lys_indexed_scene():
    data = _lys({
        "abc123.bin": _indexed(TRIS),
        "abc123_hollowing.bin": _indexed(TRIS[:1]),
        "thumbnail.png": PNG,
        "scene.bin": b"\x01\x02\x03",
        "opaque.bin": b"\xff" * 40,
    })
    kinds = [e.kind for e in read_entries(data)]
    assert kinds == ["geometry", "helper", "other", "scene", "geometry"]
    c = read_lys(data)
    assert [m.name for m in c.meshes] == ["abc123.bin"]
    assert geometry_hash(c.meshes[0].triangles) == geometry_hash(TRIS)
    assert c.skipped == [("opaque.bin", "unknown mesh layout")]
    assert (c.has_scene, c.helpers, c.preview) == (True, 1, PNG)


def test_read_lys_legacy_scene_and_string_offsets():
    c = read_lys(_lys({"old.bin": _legacy(TRIS)}, string_offsets=True, pad=0))
    assert np.array_equal(c.meshes[0].triangles, TRIS)
    assert (c.has_scene, c.preview) == (False, None)


def test_version_one_header_may_be_longer():
    assert np.array_equal(decode_indexed_mesh(_indexed(TRIS, version=1, header=32)), TRIS)


@pytest.mark.parametrize("blob", [
    b"", b"\0" * 19,
    struct.pack("<4I", 3, 20, 3, 9) + b"\0" * 48,  # unknown version
    struct.pack("<4I", 2, 12, 4, 9) + b"\0" * 60,  # index count not a multiple of three
    _indexed(TRIS)[:-4],  # truncated
    struct.pack("<5I", 2, 12, 3, 9, 0) + struct.pack("<3I", 0, 1, 7) + b"\0" * 36,  # index out of range
])
def test_bad_indexed_blobs_are_refused(blob):
    with pytest.raises(LysError):
        decode_indexed_mesh(blob)


def test_legacy_needs_matching_count_and_unit_normals():
    good = _legacy(TRIS)
    with pytest.raises(LysError):
        decode_legacy_mesh(struct.pack("<I", 7) + good[4:])
    with pytest.raises(LysError):
        decode_legacy_mesh(struct.pack("<I", 3) + b"\x01" * 144)
    with pytest.raises(LysError):
        decode_legacy_mesh(good, max_triangles=2)


def test_triangle_budget_is_shared_across_meshes():
    c = read_lys(_lys({"a.bin": _indexed(TRIS), "b.bin": _indexed(TRIS)}), max_triangles=4)
    assert len(c.meshes) == 1 and c.skipped == [("b.bin", "too many triangles")]


@pytest.mark.parametrize("data", [
    b"not a scene at all",
    b"\0" * 16 + json.dumps({"mangoFiles": {}}).encode(),
    b"\0" * 16 + json.dumps({"mangoFiles": {"a.bin": {"offset": 0, "size": 10_000}}}).encode(),
    b"\0" * 16 + json.dumps({"mangoFiles": {"a.bin": {"offset": -1, "size": 1}}}).encode(),
    b"\0" * 16 + json.dumps({"mangoFiles": {"a.bin": "nope"}}).encode(),
])
def test_bad_containers_are_refused(data):
    with pytest.raises(LysError):
        read_lys(data)
