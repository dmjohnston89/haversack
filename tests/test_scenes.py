"""Lychee scenes: signing the meshes inside them, matching them to mesh files, and their preview."""

import io

import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from typer.testing import CliRunner

from haversack.api.app import create_app
from haversack.cli import app
from haversack.db.models import Location, SceneMesh, SceneSignature
from haversack.intake.previews import project_preview
from haversack.meshdup.lys import MAX_PREVIEW_BYTES, embedded_preview
from haversack.meshdup.scenes import SCENE_VERSION, scan_scenes, scene_report
from haversack.meshdup.store import scan_signatures
from test_intake_group import Env, _zip_bytes
from test_lys import PNG, TRIS, _indexed, _legacy, _lys
from test_meshdup import SPHERE, _rot_z, _sphere, _stl_bytes, lib  # noqa: F401  (lib is a fixture)

KNIGHT = np.round(_sphere(squash=0.6, bump=0.3) * 64) / np.float32(64)
BALL = np.round(np.delete(SPHERE, 3000, axis=0) * 64) / np.float32(64)  # on a grid float32 can shift exactly
ODD = _sphere(radius=4.0, squash=1.7)


# ---------- preview ----------

def test_embedded_preview_reads_only_the_png():
    data = _lys({"a.bin": _indexed(TRIS), "thumbnail.png": PNG, "scene.bin": b"\x01"})
    assert embedded_preview(io.BytesIO(data)) == ("image/png", PNG)
    assert project_preview(io.BytesIO(data), "LYS") == ("image/png", PNG)
    assert project_preview(io.BytesIO(data), "stl") is None


def test_embedded_preview_none_when_missing_fake_oversized_or_not_a_scene():
    assert embedded_preview(io.BytesIO(_lys({"a.bin": _indexed(TRIS)}))) is None
    assert embedded_preview(io.BytesIO(_lys({"thumbnail.png": b"GIF89a" + b"\0" * 30}))) is None
    assert embedded_preview(io.BytesIO(_lys({"thumbnail.png": PNG + b"\0" * MAX_PREVIEW_BYTES}))) is None
    assert embedded_preview(io.BytesIO(b"solid stl\nendsolid")) is None
    assert embedded_preview(io.BytesIO(b"")) is None


# ---------- scan and report ----------

def _scene():
    return _lys({
        "knight.bin": _indexed(KNIGHT),
        "knight_hollowing.bin": _indexed(TRIS),
        "moved.bin": _indexed(BALL + np.array([64.0, 0, 0], dtype=np.float32)),
        "turned.bin": _legacy(_rot_z(ODD, 37)),
        "stranger.bin": _indexed(_sphere(radius=7.0, squash=0.3)),
        "opaque.bin": b"\xff" * 40,
        "thumbnail.png": PNG,
        "scene.bin": b"\x01\x02",
    })


def test_scan_scenes_and_report(lib):  # noqa: F811
    session, cfg, add = lib
    knight = add("stl/knight.stl", _stl_bytes(KNIGHT, b"one"))
    knight2 = add("stl/knight again.stl", _stl_bytes(KNIGHT[::-1], b"two"))
    ball = add("stl/ball.stl", _stl_bytes(BALL))
    odd = add("stl/odd.stl", _stl_bytes(ODD))
    scene = add("scenes/party.lys", _scene())
    broken = add("scenes/broken.lys", b"not a scene at all")
    hollow = add("scenes/empty.lys", _lys({"scene.bin": b"\x01", "opaque.bin": b"\xff" * 40}))
    scan_signatures(session, cfg)

    stats = scan_scenes(session, cfg)
    assert (stats.done, stats.ok, stats.remaining) == (3, 1, 0)
    assert stats.skipped == {"unreadable": 1, "empty": 1}
    sig = session.get(SceneSignature, scene)
    assert (sig.status, sig.meshes, sig.skipped, sig.helpers, sig.has_preview) == ("ok", 4, 1, 1, True)
    assert sig.error == "unknown mesh layout"
    assert session.get(SceneSignature, broken).status == "unreadable"
    assert session.get(SceneSignature, hollow).status == "empty"
    assert scan_scenes(session, cfg).done == 0  # idempotent

    rep = scene_report(session)
    assert rep.by_status == {"ok": 1, "unreadable": 1, "empty": 1} and rep.pending == 0
    (link,) = rep.scenes
    assert (link.file_id, link.path, link.skipped, link.matched) == (scene, "lib:scenes/party.lys", 1, 3)
    found = {m.name: [(x.tier, x.file.file_id) for x in m.matches] for m in link.meshes}
    assert found == {
        "knight.bin": [("same_geometry", knight), ("same_geometry", knight2)],
        "moved.bin": [("moved", ball)],
        "turned.bin": [("likely", odd)],
        "stranger.bin": [],
    }
    assert (rep.meshes, rep.matched) == (4, 3)

    strict = scene_report(session, likely=False).scenes[0]
    assert {m.name for m in strict.meshes if m.matches} == {"knight.bin", "moved.bin"}


def test_old_scene_scans_are_redone_without_duplicating_meshes(lib):  # noqa: F811
    session, cfg, add = lib
    scene = add("party.lys", _lys({"a.bin": _indexed(KNIGHT), "b.bin": _indexed(BALL)}))
    scan_scenes(session, cfg)
    sig = session.get(SceneSignature, scene)
    sig.version = SCENE_VERSION - 1
    session.commit()
    assert scan_scenes(session, cfg).ok == 1
    assert session.get(SceneSignature, scene).version == SCENE_VERSION
    assert session.scalar(select(func.count()).select_from(SceneMesh)) == 2


def test_scan_scenes_skips_large_and_missing(lib):  # noqa: F811
    session, cfg, add = lib
    big = add("big.lys", _lys({"a.bin": _indexed(KNIGHT)}))
    gone = add("gone.lys", _lys({"a.bin": _indexed(BALL)}))
    (cfg.data_dir.parent / "lib" / "gone.lys").unlink()
    stats = scan_scenes(session, cfg, max_bytes=1000)
    assert stats.skipped == {"too_large": 2}  # the size is checked before the file is looked for
    assert session.get(SceneSignature, big).status == "too_large"
    session.query(SceneSignature).delete()
    session.commit()
    assert scan_scenes(session, cfg).skipped == {"unavailable": 1}
    assert session.get(SceneSignature, gone).status == "unavailable"
    assert scene_report(session).scenes[0].file_id == big


def test_cli_geometry_scan_and_scenes(tmp_path):
    root = tmp_path / "lib"
    root.mkdir()
    (root / "knight.stl").write_bytes(_stl_bytes(KNIGHT))
    (root / "knight.lys").write_bytes(_lys({"k.bin": _indexed(KNIGHT), "x.bin": _indexed(BALL)}))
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
    res = runner.invoke(app, ["geometry", "scan", "--no-scenes", *args])
    assert res.exit_code == 0 and "mesh files: signed=1" in res.output and "Lychee" not in res.output
    res = runner.invoke(app, ["geometry", "scan", *args])
    assert res.exit_code == 0 and "Lychee scenes: signed=1" in res.output, res.output
    res = runner.invoke(app, ["geometry", "scenes", "--csv", *args])
    assert res.exit_code == 0, res.output
    assert "meshes inside scenes: 2; matched to a mesh file: 1 (1 of 1 scenes have a match)" in res.output
    assert "lib:knight.stl" in res.output and "(1/2 matched)" in res.output
    (out,) = (tmp_path / "data" / "geometry-report").glob("*/scenes.csv")
    text = out.read_text(encoding="utf-8")
    assert text.count("same_geometry") == 1 and len(text.strip().splitlines()) == 3


# ---------- thumbnails ----------

@pytest.fixture
def env(tmp_path):
    e = Env(tmp_path)
    yield e
    e.session.close()
    e.engine.dispose()


def _file_id(env, rel):
    return env.session.scalars(select(Location.file_id).where(Location.rel_path == rel)).one()


def _scene_file(tag=b""):
    return _lys({"a.bin": _indexed(TRIS), "thumbnail.png": PNG + tag})


def _3mf(tag=b""):
    return _zip_bytes({"3D/3dmodel.model": b"<model/>" * 20, "Metadata/thumbnail.png": PNG + tag})


def test_a_scene_preview_is_suggested_after_an_image_and_a_3mf(env):
    env.add({
        "Wraith/Wraith.lys": _scene_file(),
        "Box/Box.lys": _scene_file(b"box"),
        "Box/Box.3mf": _3mf(b"box"),
        "Lamp/Lamp.lys": _scene_file(b"lamp"),
        "Lamp/Lamp.png": PNG + b"real-image",
    }).index()
    env.group()
    by_name = {m.name: m for m in env.models()}
    thumb = env.suggestion(by_name["Wraith"], "thumbnail")
    assert thumb.value == _file_id(env, "Wraith/Wraith.lys")
    assert "Lychee scene" in thumb.explanation and thumb.rule_id is not None
    assert env.suggestion(by_name["Box"], "thumbnail").value == _file_id(env, "Box/Box.3mf")
    assert env.suggestion(by_name["Lamp"], "thumbnail").value == _file_id(env, "Lamp/Lamp.png")


def test_content_route_serves_a_scene_preview(env):
    env.add({"Wraith.lys": _scene_file(), "Bare.lys": _lys({"a.bin": _indexed(TRIS)})}).index()
    with TestClient(create_app(env.cfg, "lan"), base_url="http://127.0.0.1") as c:
        r = c.get(f"/api/files/{_file_id(env, 'Wraith.lys')}/content")
        assert r.status_code == 200 and r.content == PNG
        assert r.headers["content-type"] == "image/png"
        assert c.get(f"/api/files/{_file_id(env, 'Bare.lys')}/content").status_code == 404


def test_cli_fill_thumbnails_uses_a_scene_when_there_is_no_3mf(env, tmp_path):
    env.add({
        "Wraith/Wraith.lys": _scene_file(),
        "Box/Box.lys": _scene_file(b"box"),
        "Box/Box.3mf": _3mf(b"box"),
    }).index()
    env.group()
    for m in env.models():
        m.status = "accepted"
        m.thumbnail_file_id = None
    env.session.commit()
    want = {"Wraith": _file_id(env, "Wraith/Wraith.lys"), "Box": _file_id(env, "Box/Box.3mf")}
    env.session.close()
    cfg = tmp_path / "haversack.toml"
    cfg.write_text(
        f'data_dir = "{env.cfg.data_dir.as_posix()}"\n'
        f'[[roots]]\nname = "imp"\npath = "{env.src.as_posix()}"\nkind = "import"\n'
    )
    result = CliRunner().invoke(app, ["inbox", "fill-thumbnails", "--config", str(cfg)])
    assert result.exit_code == 0 and "Filled 2 thumbnail(s)." in result.output, result.output
    assert {m.name: m.thumbnail_file_id for m in env.models()} == want
