import io
import struct

import numpy as np
import pytest
from typer.testing import CliRunner

from haversack.cli import app
from haversack.config import Config
from haversack.db.engine import init_db, session_factory
from haversack.db.models import File, Location, MeshSignature, SourceRoot
from haversack.meshdup.meshio import TooManyTriangles, read_mesh
from haversack.meshdup.signature import (
    centered_hash, fingerprint, geometry_hash, histogram_distance, likely_same, shape_distance,
)
from haversack.meshdup.store import geometry_report, scan_signatures
from haversack.scan.hashing import full_hash


# ---------- synthetic meshes ----------

def _sphere(radius=10.0, rings=40, segs=80, squash=1.0, bump=0.0):
    """A UV sphere (optionally squashed in z, optionally with a bump on one side)."""
    theta = np.linspace(0, np.pi, rings + 1)
    phi = np.linspace(0, 2 * np.pi, segs, endpoint=False)
    t, p = np.meshgrid(theta, phi, indexing="ij")
    r = radius * (1 + bump * np.exp(-((t - 1.0) ** 2 + (p - 1.0) ** 2) * 8))
    pts = np.stack([r * np.sin(t) * np.cos(p), r * np.sin(t) * np.sin(p), squash * r * np.cos(t)], axis=-1)
    tris = []
    for i in range(rings):
        for j in range(segs):
            a, b = pts[i, j], pts[i, (j + 1) % segs]
            c, d = pts[i + 1, j], pts[i + 1, (j + 1) % segs]
            tris.append([a, c, b])
            tris.append([b, c, d])
    return np.array(tris, dtype=np.float32)


def _rot_z(tris, deg):
    a = np.radians(deg)
    m = np.array([[np.cos(a), -np.sin(a), 0], [np.sin(a), np.cos(a), 0], [0, 0, 1]])
    return (tris.astype(np.float64) @ m.T).astype(np.float32)


def _stl_bytes(tris, header=b""):
    out = io.BytesIO()
    out.write(header.ljust(80, b"\0"))
    out.write(struct.pack("<I", len(tris)))
    for t in tris:
        out.write(struct.pack("<12fH", 0, 0, 0, *t.reshape(9).tolist(), 0))
    return out.getvalue()


def _obj_bytes(tris):
    lines = []
    for t in tris:
        for v in t:
            lines.append(f"v {float(v[0])!r} {float(v[1])!r} {float(v[2])!r}")
    for i in range(len(tris)):
        lines.append(f"f {3 * i + 1}/1/1 {3 * i + 2}/2/2 {3 * i + 3}/3/3")
    return ("\n".join(lines) + "\n").encode()


SPHERE = _sphere()


# ---------- exact geometry hash ----------

def test_geometry_hash_ignores_order_start_vertex_and_header():
    rng = np.random.default_rng(1)
    shuffled = SPHERE[rng.permutation(len(SPHERE))]
    rolled = np.roll(shuffled, 1, axis=1)  # each triangle starts on another corner, same winding
    assert geometry_hash(SPHERE) == geometry_hash(shuffled) == geometry_hash(rolled)
    assert geometry_hash(SPHERE).startswith("g1:")


def test_geometry_hash_changes_with_shape_winding_and_position():
    base = geometry_hash(SPHERE)
    nudged = SPHERE.copy()
    nudged[0, 0, 0] += 0.01
    assert geometry_hash(nudged) != base
    assert geometry_hash(SPHERE[:, ::-1]) != base  # flipped winding is another surface
    assert geometry_hash(SPHERE + np.float32(5)) != base
    assert geometry_hash(np.delete(SPHERE, 3000, axis=0)) != base  # one mid-surface triangle fewer


def test_geometry_hash_drops_degenerate_and_bad_triangles():
    junk = np.array([[[1, 1, 1], [1, 1, 1], [2, 2, 2]], [[np.nan, 0, 0], [1, 0, 0], [0, 1, 0]]], dtype=np.float32)
    assert geometry_hash(np.concatenate([SPHERE, junk])) == geometry_hash(SPHERE)
    assert geometry_hash(junk) is None
    assert geometry_hash(np.zeros((0, 3, 3), np.float32)) is None


def test_negative_zero_hashes_like_zero():
    a = np.array([[[0.0, 0, 0], [1, 0, 0], [0, 1, 0]]], dtype=np.float32)
    b = a.copy()
    b[0, 0, 0] = -0.0
    assert geometry_hash(a) == geometry_hash(b)


def test_same_mesh_as_stl_and_obj_hashes_equal():
    stl = read_mesh(io.BytesIO(_stl_bytes(SPHERE, b"exported by A")), "stl")
    obj = read_mesh(io.BytesIO(_obj_bytes(SPHERE)), "obj")
    assert geometry_hash(stl) == geometry_hash(obj) == geometry_hash(SPHERE)


def test_centered_hash_matches_moved_copy_only():
    grid = np.round(SPHERE * 64) / np.float32(64)  # coordinates float32 can shift without rounding
    moved = grid + np.array([64.0, -32.0, 16.0], dtype=np.float32)
    assert geometry_hash(moved) != geometry_hash(grid)
    assert centered_hash(moved) == centered_hash(grid)
    assert centered_hash(_rot_z(grid, 30)) != centered_hash(grid)
    assert centered_hash(grid).startswith("c1:")


def test_centered_hash_can_miss_a_move_that_rounds_but_the_fingerprint_does_not():
    moved = SPHERE + np.array([3.3, -7.1, 12.9], dtype=np.float32)  # float32 rounds these sums
    assert centered_hash(moved) != centered_hash(SPHERE)
    assert likely_same(fingerprint(moved), fingerprint(SPHERE))


# ---------- readers ----------

def test_obj_quads_and_negative_indices():
    text = b"v 0 0 0\nv 1 0 0\nv 1 1 0\nv 0 1 0\nf -4 -3 -2 -1\n"
    tris = read_mesh(io.BytesIO(text), "obj")
    assert tris.shape == (2, 3, 3)
    assert tris[1].tolist() == [[0, 0, 0], [1, 1, 0], [0, 1, 0]]


def test_readers_refuse_bad_or_oversized_input():
    with pytest.raises(ValueError):
        read_mesh(io.BytesIO(b"v 0 0 0\nf 1 2 3\n"), "obj")
    with pytest.raises(TooManyTriangles):
        read_mesh(io.BytesIO(_stl_bytes(SPHERE)), "stl", max_triangles=10)
    with pytest.raises(TooManyTriangles):
        read_mesh(io.BytesIO(_obj_bytes(SPHERE)), "obj", max_triangles=10)
    with pytest.raises(ValueError):
        read_mesh(io.BytesIO(b""), "ply")


# ---------- fingerprint ----------

def test_fingerprint_measures():
    fp = fingerprint(SPHERE)
    assert fp.triangles == len(SPHERE)
    assert fp.size == pytest.approx((20, 20, 20), rel=0.01)
    assert fp.area == pytest.approx(4 * np.pi * 100, rel=0.01)
    assert fp.volume == pytest.approx(4 / 3 * np.pi * 1000, rel=0.01)
    assert fp.d2.sum() == pytest.approx(1) and fp.radial.sum() == pytest.approx(1)
    assert not fp.open_mesh
    assert fingerprint(np.zeros((0, 3, 3), np.float32)) is None


def test_fingerprint_is_deterministic():
    a, b = fingerprint(SPHERE), fingerprint(SPHERE.copy())
    assert np.array_equal(a.d2, b.d2) and np.array_equal(a.radial, b.radial)


def test_likely_same_survives_move_turn_reorder_and_rounding():
    base = fingerprint(_sphere(squash=0.6, bump=0.3))
    mesh = _sphere(squash=0.6, bump=0.3)
    rng = np.random.default_rng(2)
    variants = {
        "moved": mesh + np.array([3.3, -7.1, 12.9], dtype=np.float32),
        "turned": _rot_z(mesh, 37),
        "reordered": mesh[rng.permutation(len(mesh))],
        "rounded": np.round(mesh, 3),
    }
    for name, tris in variants.items():
        fp = fingerprint(tris)
        assert likely_same(base, fp), (name, shape_distance(base, fp))


def test_likely_same_rejects_other_shapes_and_sizes():
    base = fingerprint(SPHERE)
    assert not likely_same(base, fingerprint(_sphere(squash=0.6)))
    assert not likely_same(base, fingerprint(_sphere(bump=0.3)))
    scaled = fingerprint(SPHERE * np.float32(1.1))  # same shape at another scale is a variant, not a duplicate
    assert shape_distance(base, scaled) < 0.002
    assert not likely_same(base, scaled)


def test_open_mesh_is_held_to_area_and_a_closer_match():
    half = SPHERE[SPHERE[:, :, 2].mean(axis=1) > 0]
    flat = half.copy()
    flat[:, :, 2] = 0  # a flat disc: no volume at all
    fp = fingerprint(flat)
    assert fp.open_mesh
    assert likely_same(fp, fingerprint(flat + np.float32(4)))


def test_histogram_distance_bounds():
    a = np.array([1.0, 0.0])
    assert histogram_distance(a, a) == 0
    assert histogram_distance(a, np.array([0.0, 1.0])) == 1


# ---------- scan and report ----------

@pytest.fixture
def lib(tmp_path):
    root = tmp_path / "lib"
    root.mkdir()
    cfg = Config(data_dir=tmp_path / "data", roots=[], leftover_patterns=[])
    engine = init_db(cfg)
    with session_factory(engine)() as session:
        r = SourceRoot(name="lib", path=str(root), kind="library", priority=50)
        session.add(r)
        session.flush()

        def add(rel, data):
            path = root.joinpath(*rel.split("/"))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            ext = rel.rsplit(".", 1)[1].lower()
            f = File(hash=full_hash(path), size=len(data), ext=ext, kind="mesh")
            session.add(f)
            session.flush()
            session.add(Location(root_id=r.id, rel_path=rel, size=len(data), mtime_ns=1, ext=ext, kind="mesh",
                                 file_id=f.id))
            session.commit()
            return f.id

        yield session, cfg, add
    engine.dispose()


def test_scan_and_report(lib):
    session, cfg, add = lib
    rng = np.random.default_rng(3)
    knight = np.round(_sphere(squash=0.6, bump=0.3) * 64) / np.float32(64)
    a = add("a/knight.stl", _stl_bytes(knight, b"tool one"))
    b = add("b/knight copy.stl", _stl_bytes(knight[rng.permutation(len(knight))], b"tool two"))
    c = add("c/knight.obj", _obj_bytes(knight))
    moved = add("d/knight moved.stl", _stl_bytes(knight + np.array([64.0, 0, 0], dtype=np.float32)))
    turned = add("e/knight turned.stl", _stl_bytes(_rot_z(knight, 37)))
    other = add("f/ball.stl", _stl_bytes(SPHERE))
    broken = add("g/broken.obj", b"v 0 0 0\nf 1 2 3\n")

    stats = scan_signatures(session, cfg)
    assert (stats.done, stats.ok, stats.remaining) == (7, 6, 0)
    assert stats.skipped == {"unreadable": 1}
    assert session.get(MeshSignature, broken).status == "unreadable"
    assert scan_signatures(session, cfg).done == 0  # nothing left: resumable and idempotent

    rep = geometry_report(session)
    by_tier = {g.tier: sorted(f.file_id for f in g.files) for g in rep.groups}
    assert by_tier == {"same_geometry": [a, b, c], "moved": [a, moved], "likely": [a, moved, turned]}
    assert rep.by_status == {"ok": 6, "unreadable": 1} and rep.pending == 0
    assert other not in {f.file_id for g in rep.groups for f in g.files}
    same = next(g for g in rep.groups if g.tier == "same_geometry")
    assert same.files[0].path == "lib:a/knight.stl" and same.files[0].copies == 1
    assert same.spare_bytes == sum(f.size for f in same.files) - max(f.size for f in same.files)


def test_scan_skips_large_and_missing_and_resumes(lib):
    session, cfg, add = lib
    small = add("small.stl", _stl_bytes(SPHERE[:100]))
    large = add("large.stl", _stl_bytes(SPHERE))
    gone = add("gone.stl", _stl_bytes(SPHERE[:200]))
    (cfg.data_dir.parent / "lib" / "gone.stl").unlink()

    first = scan_signatures(session, cfg, limit=1, max_bytes=20_000)
    assert (first.done, first.remaining) == (1, 2)
    rest = scan_signatures(session, cfg, max_bytes=20_000)
    assert rest.done == 2 and rest.remaining == 0
    statuses = {s.file_id: s.status for s in session.query(MeshSignature)}
    assert statuses == {small: "ok", large: "too_large", gone: "unavailable"}


def test_old_version_signatures_are_recomputed(lib):
    session, cfg, add = lib
    fid = add("a.stl", _stl_bytes(SPHERE[:100]))
    scan_signatures(session, cfg)
    sig = session.get(MeshSignature, fid)
    sig.version, sig.geometry_hash = 0, "stale"
    session.commit()
    assert scan_signatures(session, cfg).done == 1
    session.refresh(sig)
    assert sig.version == 1 and sig.geometry_hash.startswith("g1:")


def test_report_ignores_files_with_no_live_copy(lib):
    session, cfg, add = lib
    a = add("a.stl", _stl_bytes(SPHERE, b"one"))
    b = add("b.stl", _stl_bytes(SPHERE, b"two"))
    scan_signatures(session, cfg)
    assert len(geometry_report(session).groups) == 1
    session.query(Location).filter_by(file_id=b).update({"missing": True})
    session.commit()
    assert geometry_report(session).groups == []
    assert a != b


def test_cli_geometry_commands(tmp_path, monkeypatch):
    root = tmp_path / "lib"
    root.mkdir()
    (root / "one.stl").write_bytes(_stl_bytes(SPHERE, b"one"))
    (root / "two.stl").write_bytes(_stl_bytes(SPHERE, b"two"))
    cfg_path = tmp_path / "haversack.toml"
    cfg_path.write_text(
        f'data_dir = "{(tmp_path / "data").as_posix()}"\nmin_dup_size = 0\n\n'
        f'[[roots]]\nname = "lib"\npath = "{root.as_posix()}"\nkind = "library"\n',
        encoding="utf-8",
    )
    runner = CliRunner()
    args = ["--config", str(cfg_path)]
    assert runner.invoke(app, ["scan", *args]).exit_code == 0
    assert runner.invoke(app, ["hash", "--all", *args]).exit_code == 0
    res = runner.invoke(app, ["geometry", "scan", *args])
    assert res.exit_code == 0 and "signed=2" in res.output
    res = runner.invoke(app, ["geometry", "report", "--csv", *args])
    assert res.exit_code == 0, res.output
    assert "Same triangles, different file: 1 group(s), 2 file(s)" in res.output
    (out,) = (tmp_path / "data" / "geometry-report").glob("*/groups.csv")
    assert out.read_text(encoding="utf-8").count("same_geometry") == 2
