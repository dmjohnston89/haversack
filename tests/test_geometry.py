import dataclasses
import io
import struct

import numpy as np
import pytest

from haversack.support.geometry import (
    GEOMETRY_EXTS,
    Signals,
    Thresholds,
    classify_stl,
    compute_signals,
    decide,
    read_stl,
)


# ---------- synthetic mesh helpers ----------

def _box(x0, y0, z0, x1, y1, z1):
    """12 triangles of an axis-aligned box."""
    c = np.array([[x, y, z] for x in (x0, x1) for y in (y0, y1) for z in (z0, z1)], dtype=np.float32)
    # corner index = 4*ix + 2*iy + iz
    faces = [
        (0, 2, 6), (0, 6, 4),  # bottom z0
        (1, 5, 7), (1, 7, 3),  # top z1
        (0, 1, 3), (0, 3, 2),  # x0
        (4, 6, 7), (4, 7, 5),  # x1
        (0, 4, 5), (0, 5, 1),  # y0
        (2, 3, 7), (2, 7, 6),  # y1
    ]
    return c[np.array(faces)]


def _diamond(cx, cy, z0, half, height):
    """An octahedron standing on its lower tip at z0: no flat bottom."""
    zm = z0 + height / 2
    bot = np.array([cx, cy, z0])
    top = np.array([cx, cy, z0 + height])
    ring = [np.array([cx + half, cy, zm]), np.array([cx, cy + half, zm]),
            np.array([cx - half, cy, zm]), np.array([cx, cy - half, zm])]
    tris = []
    for i in range(4):
        a, b = ring[i], ring[(i + 1) % 4]
        tris.append([bot, b, a])
        tris.append([top, a, b])
    return np.array(tris, dtype=np.float32)


def _body(z0=0.0):
    return _diamond(10.0, 10.0, z0, 10.0, 20.0)


def _supported():
    raft = _box(-5, -5, 0, 25, 25, 1)
    struts = []
    for i in range(6):
        for j in range(5):
            x = 2.0 + i * 3.2
            y = 2.0 + j * 4.0
            struts.append(_box(x, y, 1, x + 0.6, y + 0.6, 11))
    return np.concatenate([raft, *struts, _body(11.0)])


def _flat_bottomed():
    pedestal = _box(0, 0, 0, 20, 20, 2)
    return np.concatenate([pedestal, _body(2.0)])


def _binary_stl(tris, count=None):
    tris = np.asarray(tris, dtype=np.float32).reshape(-1, 9)
    n = len(tris) if count is None else count
    buf = io.BytesIO()
    buf.write(b"generic test mesh".ljust(80, b" "))
    buf.write(struct.pack("<I", n))
    for t in tris:
        buf.write(struct.pack("<3f", 0.0, 0.0, 0.0))
        buf.write(struct.pack("<9f", *t))
        buf.write(b"\x00\x00")
    return buf.getvalue()


def _ascii_stl(tris):
    lines = ["solid generic"]
    for t in np.asarray(tris).reshape(-1, 3, 3):
        lines.append("  facet normal 0 0 0")
        lines.append("    outer loop")
        for v in t:
            lines.append(f"      vertex {v[0]:.6e} {v[1]:.6e} {v[2]:.6e}")
        lines.append("    endloop")
        lines.append("  endfacet")
    lines.append("endsolid generic")
    return ("\n".join(lines) + "\n").encode("ascii")


def _fh(data):
    return io.BytesIO(data)


# ---------- classification ----------

def test_supported_mesh_is_presupported():
    label, s, n = classify_stl(_fh(_binary_stl(_supported())))
    assert label == "presupported", s
    assert n == len(_supported())


def test_bare_mesh_is_unsupported():
    label, s, _ = classify_stl(_fh(_binary_stl(_body())))
    assert label == "unsupported", s


def test_flat_bottomed_body_is_not_presupported():
    label, s, _ = classify_stl(_fh(_binary_stl(_flat_bottomed())))
    assert label in {"unsupported", "unsure"}, s


def test_signal_values_separate_with_margin():
    t = Thresholds()
    sup = compute_signals(_supported())
    bare = compute_signals(_body())
    assert sup.raft_area_ratio >= 2 * t.min_raft_area
    assert sup.strut_count >= 2 * t.min_struts
    assert sup.strut_fill <= t.max_strut_fill / 2
    assert sup.low_tri_share >= 2 * t.min_low_share
    assert bare.raft_area_ratio == 0.0
    assert bare.strut_count == 1.0
    assert sup.height_mm == pytest.approx(31.0)


def test_solid_cross_section_is_filled_as_one_blob():
    s = compute_signals(_box(0, 0, 0, 20, 20, 20))
    assert s.strut_count == 1.0
    assert s.strut_fill == pytest.approx(1.0)
    # a hollow ring (tube) is one blob and its hole is filled too
    ring = np.concatenate([_box(0, 0, 0, 20, 2, 20), _box(0, 18, 0, 20, 20, 20),
                           _box(0, 0, 0, 2, 20, 20), _box(18, 0, 0, 20, 20, 20)])
    s = compute_signals(ring)
    assert s.strut_count == 1.0


def test_large_mesh_is_sampled():
    rng = np.random.default_rng(1)
    tris = rng.uniform(0, 50, size=(50_000, 3, 3)).astype(np.float32)
    arr, count = read_stl(_fh(_binary_stl(tris)), max_triangles=5_000)
    assert arr.shape == (5_000, 3, 3)
    assert arr.dtype == np.float32
    assert count == 50_000
    # sampled rows are genuine records
    flat = {tuple(r) for r in tris.reshape(-1, 9)[:50_000]}
    assert all(tuple(r) in flat for r in arr.reshape(-1, 9)[:50])


def test_ascii_large_mesh_is_reservoir_sampled():
    rng = np.random.default_rng(2)
    tris = rng.uniform(0, 50, size=(300, 3, 3)).astype(np.float32)
    arr, count = read_stl(_fh(_ascii_stl(tris)), max_triangles=100)
    assert arr.shape == (100, 3, 3)
    assert count == 300


def test_read_stl_unsampled_roundtrip():
    tris = _supported()
    arr, count = read_stl(_fh(_binary_stl(tris)))
    assert count == len(tris)
    np.testing.assert_array_equal(arr, tris)


def test_ascii_stl_parses():
    tris = _body()
    arr, count = read_stl(_fh(_ascii_stl(tris)))
    assert count == len(tris)
    np.testing.assert_allclose(arr, tris, rtol=1e-5)
    assert classify_stl(_fh(_ascii_stl(tris)))[0] == classify_stl(_fh(_binary_stl(tris)))[0] == "unsupported"


def test_binary_with_solid_header_is_read_as_binary():
    data = bytearray(_binary_stl(_body()))
    data[:5] = b"solid"
    arr, count = read_stl(_fh(bytes(data)))
    assert count == len(_body())
    np.testing.assert_array_equal(arr, _body())


# ---------- bad inputs (Review Focus 3) ----------

def test_bad_inputs_never_raise_from_classify():
    # zero triangles
    label, s, n = classify_stl(_fh(_binary_stl(np.zeros((0, 3, 3)))))
    assert (label, s, n) == ("unsure", None, 0)

    # header count disagrees with size: use (size-84)//50 records
    body = _body()
    data = _binary_stl(body, count=1000)
    arr, n = read_stl(_fh(data))
    assert n == len(body)
    np.testing.assert_array_equal(arr, body)
    label, s, n = classify_stl(_fh(data))
    assert label == "unsupported"
    assert n == len(body)

    # header count larger than the records, plus a stray partial record
    label, _, n = classify_stl(_fh(_binary_stl(body, count=3) + b"\x00" * 20))
    assert label in {"presupported", "unsupported", "unsure"}
    assert n == len(body)

    # flat (zero-height) mesh
    flat = np.array([[[0, 0, 0], [10, 0, 0], [0, 10, 0]], [[10, 0, 0], [10, 10, 0], [0, 10, 0]]],
                    dtype=np.float32)
    assert compute_signals(flat) is None
    assert classify_stl(_fh(_binary_stl(flat)))[0] == "unsure"
    assert classify_stl(_fh(_ascii_stl(flat)))[0] == "unsure"

    # non-finite coordinates are ignored, not fatal
    nan = np.full((1, 3, 3), np.nan, dtype=np.float32)
    assert classify_stl(_fh(_binary_stl(np.concatenate([body, nan]))))[0] == "unsupported"

    # garbage
    for junk in [b"", b"not an stl", b"solid x\n  facet normal 0 0 0\n vertex a b c\n"]:
        with pytest.raises(ValueError):
            read_stl(_fh(junk))
        assert classify_stl(_fh(junk)) == ("unsure", None, 0)


def test_classify_never_raises_on_broken_file_object():
    class Broken(io.BytesIO):
        def read(self, *a):
            raise OSError("boom")

    assert classify_stl(Broken(b"x" * 200)) == ("unsure", None, 0)


def test_decide_rules():
    t = Thresholds()
    assert decide(None, t) == "unsure"
    base = dict(raft_area_ratio=1.0, low_tri_share=0.5, strut_count=30.0, strut_fill=0.02, height_mm=30.0)
    assert decide(Signals(**base), t) == "presupported"
    assert decide(Signals(**{**base, "strut_fill": 0.9}), t) == "unsure"
    assert decide(Signals(**{**base, "low_tri_share": 0.0}), t) == "unsure"
    assert decide(Signals(**{**base, "raft_area_ratio": 0.0, "strut_count": 1.0}), t) == "unsupported"
    assert decide(Signals(**{**base, "raft_area_ratio": 0.0, "strut_count": 3.0}), t) == "unsure"


def test_constants():
    assert GEOMETRY_EXTS == ("stl",)
    with pytest.raises(dataclasses.FrozenInstanceError):
        Thresholds().min_struts = 1  # frozen
