"""Previews embedded in 3MF project files: extraction, thumbnail suggestion, serving."""

import io
import zipfile

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from haversack.api.app import create_app
from haversack.db.models import Location
from haversack.intake.preview3mf import MAX_PREVIEW_BYTES, embedded_preview
from test_intake_group import Env, _zip_bytes

PNG = b"\x89PNG\r\n\x1a\n" + b"preview" * 40
JPG = b"\xff\xd8\xff\xe0" + b"jpeg" * 40
GEOMETRY = b"<model>" + b"v" * 400 + b"</model>"


def _3mf(members: dict[str, bytes]) -> bytes:
    return _zip_bytes({"3D/3dmodel.model": GEOMETRY, **members})


@pytest.mark.parametrize("members, want", [
    ({"Metadata/plate_1.png": b"plate" + PNG, "Auxiliaries/.thumbnails/thumbnail_3mf.png": PNG}, PNG),  # Bambu/Orca
    ({"Metadata/thumbnail.png": PNG, "Metadata/plate_1.png": b"plate" + PNG}, PNG),  # 3MF package thumbnail
    ({"Metadata/plate_1.png": PNG, "Metadata/top_1.png": b"top" + PNG}, PNG),
    ({"Metadata/thumbnail.jpg": JPG}, JPG),
])
def test_embedded_preview_prefers_the_package_thumbnail(members, want):
    got = embedded_preview(io.BytesIO(_3mf(members)))
    assert got is not None and got[1] == want


def test_embedded_preview_none_without_an_image_or_for_a_non_zip():
    assert embedded_preview(io.BytesIO(_3mf({}))) is None
    assert embedded_preview(io.BytesIO(b"solid stl\nendsolid")) is None


def test_embedded_preview_refuses_an_oversized_member():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("3D/3dmodel.model", GEOMETRY)
        zf.writestr("Metadata/thumbnail.png", b"\0" * (MAX_PREVIEW_BYTES + 1))  # compresses to almost nothing
    buf.seek(0)
    assert embedded_preview(buf) is None


@pytest.fixture
def env(tmp_path):
    e = Env(tmp_path)
    yield e
    e.session.close()
    e.engine.dispose()


def _file_id(env, rel):
    return env.session.scalars(select(Location.file_id).where(Location.rel_path == rel)).one()


def test_a_3mf_preview_is_suggested_when_no_image_exists(env):
    env.add({
        "Spacers.3mf": _3mf({"Metadata/thumbnail.png": PNG}),
        "Box/Box.3mf": _3mf({"Metadata/thumbnail.png": PNG + b"box"}),
        "Box/Box.png": PNG + b"real-image",
    }).index()
    env.group()
    by_name = {m.name: m for m in env.models()}
    thumb = env.suggestion(by_name["Spacers"], "thumbnail")
    assert thumb.value == _file_id(env, "Spacers.3mf")
    assert "3MF" in thumb.explanation and "Spacers.3mf" in thumb.explanation
    assert thumb.rule_id is not None
    assert env.suggestion(by_name["Box"], "thumbnail").value == _file_id(env, "Box/Box.png")  # an image wins


def test_content_route_serves_the_embedded_preview(env):
    env.add({
        "Spacers.3mf": _3mf({"Metadata/thumbnail.png": PNG}),
        "Bare.3mf": _3mf({}),
        "Goblin.stl": 100,
    }).index()
    with TestClient(create_app(env.cfg, "lan"), base_url="http://127.0.0.1") as c:
        r = c.get(f"/api/files/{_file_id(env, 'Spacers.3mf')}/content")
        assert r.status_code == 200 and r.content == PNG
        assert r.headers["content-type"] == "image/png"
        assert r.headers["x-content-type-options"] == "nosniff"
        assert c.get(f"/api/files/{_file_id(env, 'Bare.3mf')}/content").status_code == 404
        assert c.get(f"/api/files/{_file_id(env, 'Goblin.stl')}/content").status_code == 404


def _accepted_layout(env):
    env.add({
        "Spacers.3mf": _3mf({"Metadata/thumbnail.png": PNG}),
        "Bare.3mf": _3mf({}),
        "Box/Box.3mf": _3mf({"Metadata/thumbnail.png": PNG + b"box"}),
        "Box/Box.png": PNG + b"real-image",
        "Waiting.3mf": _3mf({"Metadata/thumbnail.png": PNG + b"wait"}),
    }).index()
    env.group()
    by_name = {m.name: m for m in env.models()}
    for name in ("Spacers", "Bare", "Box"):
        model = by_name[name]
        model.status = "accepted"
        model.thumbnail_file_id = _file_id(env, "Box/Box.png") if name == "Box" else None
    env.session.commit()
    return by_name


def test_fill_thumbnails_sets_only_empty_accepted_and_undoes(env):
    from haversack.intake import actions
    by_name = _accepted_layout(env)
    spacers = _file_id(env, "Spacers.3mf")
    picks = {by_name["Spacers"].id: spacers, by_name["Box"].id: _file_id(env, "Box/Box.3mf"),
             by_name["Waiting"].id: _file_id(env, "Waiting.3mf")}
    batch, n = actions.fill_thumbnails(env.session, picks)
    env.session.commit()
    assert n == 1 and batch is not None
    assert by_name["Spacers"].thumbnail_file_id == spacers
    assert by_name["Box"].thumbnail_file_id == _file_id(env, "Box/Box.png")  # kept
    assert by_name["Waiting"].thumbnail_file_id is None  # a candidate: suggestions handle it
    actions.undo_last(env.session)
    env.session.commit()
    env.session.refresh(by_name["Spacers"])
    assert by_name["Spacers"].thumbnail_file_id is None
    assert actions.fill_thumbnails(env.session, {}) == (None, 0)


def test_cli_fill_thumbnails_uses_only_3mfs_with_a_preview(env, tmp_path):
    from typer.testing import CliRunner

    from haversack.cli import app as cli_app
    by_name = _accepted_layout(env)
    env.session.close()
    cfg = tmp_path / "haversack.toml"
    cfg.write_text(
        f'data_dir = "{env.cfg.data_dir.as_posix()}"\n'
        f'[[roots]]\nname = "imp"\npath = "{env.src.as_posix()}"\nkind = "import"\n'
    )
    result = CliRunner().invoke(cli_app, ["inbox", "fill-thumbnails", "--config", str(cfg)])
    assert result.exit_code == 0, result.output
    assert "Backup:" in result.output and "Filled 1 thumbnail(s)" in result.output
    env.session.expire_all()
    assert env.session.get(type(by_name["Spacers"]), by_name["Spacers"].id).thumbnail_file_id == _file_id(env, "Spacers.3mf")
    assert env.session.get(type(by_name["Bare"]), by_name["Bare"].id).thumbnail_file_id is None
    again = CliRunner().invoke(cli_app, ["inbox", "fill-thumbnails", "--config", str(cfg)])
    assert "Filled 0 thumbnail(s)" in again.output
