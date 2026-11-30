"""Review-inbox API: owner round-trip, viewer 403s, cross-site writes, image content."""

import os

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import select
from typer.testing import CliRunner

from haversack.api.app import create_app
from haversack.api.inbox import router as inbox_router
from haversack.archives.paths import member_cache_path
from haversack.cli import app as cli_app
from haversack.db.models import Category, File, Job, Location
from test_auth import build, hdr
from test_intake_group import Env, _zip_bytes

PNG = b"\x89PNG\r\n\x1a\n" + b"synthetic-image" * 20


@pytest.fixture
def env(tmp_path):
    e = Env(tmp_path)
    e.add({
        "Behir/Supported/Behir_Body_Supported.stl": 100,
        "Behir/Behir.png": PNG,
        "Behir Extras/Behir_Head_Supported.stl": 120,
        "Ogre/Supported/Ogre_Body_Supported.stl": 130,
        "Ogre/Unsupported/Ogre_Body_Unsupported.stl": 140,
        "Packs/Imp.zip": _zip_bytes({"Imp/Imp.stl": b"imp-mesh" * 30, "Imp/Imp.png": PNG + b"zip"}),
    }).index().group()
    yield e
    e.session.close()
    e.engine.dispose()


@pytest.fixture
def client(env):
    with TestClient(create_app(env.cfg, "lan"), base_url="http://127.0.0.1") as c:
        yield c


def _rows(client, **params):
    r = client.get("/api/inbox", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def _by_name(client):
    return {row["name"]: row for row in _rows(client)["items"]}


def test_list_detail_actions_round_trip(client):
    page = _rows(client)
    assert page["total"] == 4 and page["page"] == 1
    rows = _by_name(client)
    behir = rows["Behir"]
    assert (behir["files"], behir["variants"], behir["root"], behir["prefix"]) == (1, 1, "imp", "Behir/Supported")
    assert behir["thumbnail_file_id"] is not None
    assert [r["name"] for r in _rows(client, q="behir", sort="name")["items"]] == ["Behir", "Behir Extras"]
    assert [r["name"] for r in _rows(client, prefix="Ogre")["items"]] == ["Ogre"]
    assert _rows(client, sort="files")["items"][0]["name"] == "Ogre"
    assert _rows(client, root="imp")["total"] == 4 and _rows(client, root="elsewhere")["total"] == 0
    assert _rows(client, min_conf=0.99)["total"] == 0

    detail = client.get(f"/api/inbox/{behir['id']}").json()
    assert detail["name"] == "Behir" and detail["status"] == "candidate"
    (variant,) = detail["variants"]
    assert variant["support"] == "presupported"
    assert variant["files"][0]["path"] == "imp/Behir/Supported/Behir_Body_Supported.stl"
    assert variant["files"][0]["size"] == 100 and variant["files"][0]["format"] == "stl"
    name = next(s for s in detail["suggestions"] if s["field"] == "name")
    assert name["rule_id"] is not None and name["explanation"]
    segs = {s["raw"]: s for s in detail["segments"]}
    assert segs["Behir"]["kind"] == "name" and segs["Supported"]["kind"] == "noise"
    assert segs["Supported"]["rule_ids"]
    assert client.get("/api/inbox/999999").status_code == 404

    extras = rows["Behir Extras"]
    r = client.post("/api/inbox/actions", json={"action": "merge", "ids": [extras["id"]], "into_id": behir["id"]})
    assert r.status_code == 200, r.text
    merge_batch = r.json()["batch_id"]
    assert _by_name(client)["Behir"]["files"] == 2
    assert "Behir Extras" not in _by_name(client)
    r = client.post("/api/inbox/actions", json={"action": "set_field", "ids": [behir["id"]], "field": "name",
                                                "value": "Behir Prime"})
    assert r.status_code == 200
    r = client.post("/api/inbox/actions", json={"action": "accept", "ids": [behir["id"]]})
    assert r.status_code == 200
    assert [x["name"] for x in _rows(client, status="accepted")["items"]] == ["Behir Prime"]
    stats = client.get("/api/inbox/stats").json()
    assert (stats["accepted_fixed"], stats["merged"], stats["fixed_by_field"]) == (1, 1, {"merge": 1, "name": 1})

    # a failing action changes nothing
    ogre = rows["Ogre"]
    r = client.post("/api/inbox/actions", json={"action": "accept", "ids": [ogre["id"], 999999]})
    assert r.status_code == 404
    assert _by_name(client)["Ogre"]["id"] == ogre["id"]
    r = client.post("/api/inbox/actions", json={"action": "split", "ids": [ogre["id"]]})
    assert r.status_code == 422

    # split, then undo three times walks back accept, set_field and the split... in order
    ogre_detail = client.get(f"/api/inbox/{ogre['id']}").json()
    unsup = next(v for v in ogre_detail["variants"] if v["support"] == "unsupported")
    r = client.post("/api/inbox/actions", json={"action": "split", "ids": [ogre["id"]], "variant_ids": [unsup["id"]]})
    assert r.status_code == 200 and r.json()["model_id"] is not None
    assert _rows(client, q="ogre")["total"] == 2
    assert client.post("/api/inbox/undo").json()["batch_id"] > merge_batch
    assert _rows(client, q="ogre")["total"] == 1
    client.post("/api/inbox/undo")
    client.post("/api/inbox/undo")
    assert client.post("/api/inbox/undo").json() == {"batch_id": merge_batch}
    assert set(_by_name(client)) == {"Behir", "Behir Extras", "Ogre", "Imp"}


def test_learn_preview_and_regroup(client):
    r = client.get("/api/inbox/learn/preview", params={"type": "segment", "segment_key": "Packs", "kind": "bucket"})
    assert r.status_code == 200 and r.json() == {"affected": 1}  # Imp's key loses the "packs" prefix
    r = client.get("/api/inbox/learn/preview", params={"type": "segment", "segment_key": "Nowhere", "kind": "noise"})
    assert r.json() == {"affected": 0}
    r = client.get("/api/inbox/learn/preview", params={"type": "alias", "segment_key": "Behir", "creator": "X"})
    assert r.json() == {"affected": 1}
    r = client.post("/api/inbox/learn", json={"type": "alias", "segment_key": "Behir", "creator": "X"})
    assert r.status_code == 200 and r.json()["affected"] == 1 and r.json()["rule_id"]
    assert client.post("/api/inbox/learn", json={"type": "segment", "segment_key": "x"}).status_code == 422
    r = client.post("/api/inbox/regroup")
    assert r.status_code == 202 and r.json()["kind"] == "group" and r.json()["payload"] == {}


def test_image_content(client, env):
    loose = env.session.scalars(select(Location).where(Location.rel_path == "Behir/Behir.png")).one()
    r = client.get(f"/api/files/{loose.file_id}/content")
    assert r.status_code == 200 and r.content == PNG
    assert r.headers["content-type"] == "image/png"
    member = env.session.scalars(select(Location).where(Location.member_path == "Imp/Imp.png")).one()
    r = client.get(f"/api/files/{member.file_id}/content")
    assert r.status_code == 200 and r.content == PNG + b"zip"
    mesh = env.session.scalars(select(File).where(File.kind == "mesh")).first()
    assert client.get(f"/api/files/{mesh.id}/content").status_code == 404
    assert client.get("/api/files/999999/content").status_code == 404


def test_image_content_missing_source_404(client, env):
    loose = env.session.scalars(select(Location).where(Location.rel_path == "Behir/Behir.png")).one()
    (env.src / "Behir" / "Behir.png").unlink()
    assert client.get(f"/api/files/{loose.file_id}/content").status_code == 404


def _image_location(env, rel_path, member_path=None, archive_id=None, tag="x"):
    root_id = env.session.scalars(select(Location.root_id)).first()
    f = File(hash=f"synthetic-{tag}", size=len(PNG), ext="png", kind="image")
    env.session.add(f)
    env.session.flush()
    env.session.add(Location(root_id=root_id, rel_path=rel_path, member_path=member_path,
                             archive_location_id=archive_id, size=len(PNG), mtime_ns=0, ext="png", kind="image",
                             file_id=f.id))
    env.session.commit()
    return f.id


def _symlink(link, target):
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError):
        pytest.skip("cannot create a file symlink here")


def test_image_symlink_out_of_root_404(client, env, tmp_path):
    outside = tmp_path / "outside.png"
    outside.write_bytes(PNG)
    _symlink(env.src / "Behir" / "link.png", outside)
    file_id = _image_location(env, "Behir/link.png", tag="link")
    assert client.get(f"/api/files/{file_id}/content").status_code == 404


def test_image_symlink_out_of_cache_404(client, env, tmp_path):
    member = env.session.scalars(select(Location).where(Location.member_path == "Imp/Imp.png")).one()
    cached = member_cache_path(env.session, env.cfg, member)
    outside = tmp_path / "outside.png"
    outside.write_bytes(PNG)
    cached.unlink()
    _symlink(cached, outside)
    assert client.get(f"/api/files/{member.file_id}/content").status_code == 404


def test_image_member_confined_to_its_archive_dir(client, env):
    member = env.session.scalars(select(Location).where(Location.member_path == "Imp/Imp.png")).one()
    other = env.cfg.data_dir / "cache" / "archives" / "otherhash"
    other.mkdir(parents=True)
    (other / "x.png").write_bytes(PNG)
    file_id = _image_location(env, member.rel_path, member_path="../otherhash/x.png",
                              archive_id=member.archive_location_id, tag="escape")
    assert client.get(f"/api/files/{file_id}/content").status_code == 404


def test_viewer_403_on_every_inbox_route(tmp_path):
    viewer = hdr(email="friend@example.com")
    checked = 0
    with TestClient(build(tmp_path)) as c:
        for route in inbox_router.routes:
            assert isinstance(route, APIRoute)
            path = route.path
            for name in route.param_convertors:
                path = path.replace("{" + name + "}", "1")
            for method in route.methods:
                assert c.request(method, path, headers=viewer).status_code == 403, path
                checked += 1
        assert c.get("/api/inbox", headers=hdr()).status_code == 200  # the owner gets in
    assert checked == 12


def test_cross_site_inbox_post_blocked(client):
    r = client.post("/api/inbox/actions", json={"action": "ignore", "ids": [1]},
                    headers={"Origin": "https://evil.example.com"})
    assert r.status_code == 403 and r.json() == {"detail": "Cross-site request blocked"}
    assert client.post("/api/inbox/undo", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert client.post("/api/inbox/undo").json() == {"batch_id": None}


def test_cli_inbox_stats(env, tmp_path):
    cfg = tmp_path / "haversack.toml"
    cfg.write_text(
        f'data_dir = "{env.cfg.data_dir.as_posix()}"\n'
        f'[[roots]]\nname = "imp"\npath = "{env.src.as_posix()}"\nkind = "import"\n'
    )
    result = CliRunner().invoke(cli_app, ["inbox", "stats", "--config", str(cfg)])
    assert result.exit_code == 0, result.output
    assert "candidates" in result.output and "accept_rate" in result.output
    assert env.session.scalars(select(Job)).all() == []


def test_list_rows_carry_variant_chips(client):
    rows = _by_name(client)
    assert rows["Ogre"]["variant_chips"] == [
        {"support": "presupported", "scale_mm": None, "edition": "full"},
        {"support": "unsupported", "scale_mm": None, "edition": "full"},
    ]
    assert rows["Imp"]["variant_chips"] == [{"support": "unknown", "scale_mm": None, "edition": "full"}]


def test_pending_add_files_listed_for_accepted_models(client, env):
    assert client.get("/api/inbox/add-files").json() == []
    behir = _by_name(client)["Behir"]
    assert client.post("/api/inbox/actions", json={"action": "accept", "ids": [behir["id"]]}).status_code == 200
    env.add({"Behir/Supported/Behir_Tail_Supported.stl": 150}).index().group()
    (item,) = client.get("/api/inbox/add-files").json()
    assert (item["model_id"], item["model_name"], item["files"]) == (behir["id"], "Behir", 1)
    assert item["explanation"]
    r = client.post("/api/inbox/actions", json={"action": "accept_add_files", "suggestion_id": item["suggestion_id"]})
    assert r.status_code == 200, r.text
    assert client.get("/api/inbox/add-files").json() == []


def test_reject_add_files_then_regroup_stays_dismissed(client, env):
    behir = _by_name(client)["Behir"]
    assert client.post("/api/inbox/actions", json={"action": "accept", "ids": [behir["id"]]}).status_code == 200
    env.add({"Behir/Supported/Behir_Tail_Supported.stl": 150}).index().group()
    (item,) = client.get("/api/inbox/add-files").json()
    r = client.post("/api/inbox/actions", json={"action": "reject_add_files", "suggestion_id": item["suggestion_id"]})
    assert r.status_code == 200, r.text
    assert client.get("/api/inbox/add-files").json() == []
    assert client.post("/api/inbox/regroup").status_code == 202
    from haversack.jobs.worker import run_worker

    run_worker(env.cfg, once=True)
    assert client.get("/api/inbox/add-files").json() == []
    assert client.post("/api/inbox/undo").json()["batch_id"] is not None  # the dismissal is undoable
    assert [i["suggestion_id"] for i in client.get("/api/inbox/add-files").json()] == [item["suggestion_id"]]


def test_reject_add_files_needs_suggestion_id(client):
    r = client.post("/api/inbox/actions", json={"action": "reject_add_files"})
    assert r.status_code == 422


@pytest.mark.parametrize("message", ["database is locked", "database table is busy"])
def test_locked_database_is_503_with_retry_after(client, monkeypatch, message):
    from sqlalchemy.exc import OperationalError

    from haversack.intake import actions

    def locked(*a, **k):
        raise OperationalError("BEGIN IMMEDIATE", None, Exception(message))

    monkeypatch.setattr(actions, "accept", locked)
    behir = _by_name(client)["Behir"]
    r = client.post("/api/inbox/actions", json={"action": "accept", "ids": [behir["id"]]})
    assert r.status_code == 503 and r.headers["retry-after"] == "2"
    assert "busy" in r.json()["detail"]


def test_other_operational_error_still_raises(client, monkeypatch):
    from sqlalchemy.exc import OperationalError

    from haversack.intake import actions

    def broken(*a, **k):
        raise OperationalError("SELECT", None, Exception("no such table: model"))

    monkeypatch.setattr(actions, "accept", broken)
    behir = _by_name(client)["Behir"]
    with pytest.raises(OperationalError):
        client.post("/api/inbox/actions", json={"action": "accept", "ids": [behir["id"]]})


def test_set_support_action(client):
    ogre = _by_name(client)["Ogre"]
    detail = client.get(f"/api/inbox/{ogre['id']}").json()
    unsup = next(v for v in detail["variants"] if v["support"] == "unsupported")
    body = {"action": "set_support", "ids": [ogre["id"]], "variant_ids": [unsup["id"]], "value": "unknown"}
    assert client.post("/api/inbox/actions", json=body).status_code == 200
    after = client.get(f"/api/inbox/{ogre['id']}").json()
    assert "unsupported" not in {v["support"] for v in after["variants"]}
    assert client.post("/api/inbox/actions", json={**body, "value": "bogus"}).status_code == 422
    assert client.post("/api/inbox/actions", json={**body, "value": None}).status_code == 422


def test_cli_inbox_resuggest(env, tmp_path):
    from haversack.db.models import Suggestion

    env.add({"Shield No AMS/Shield.stl": 100}).index().group()
    (model,) = [m for m in env.models() if m.name == "Shield No AMS"]
    pt = env.session.scalars(select(Suggestion).where(Suggestion.model_id == model.id,
                                                      Suggestion.field == "print_type")).one()
    pt.value = "either"  # as an older rule set suggested it
    env.session.commit()
    cfg = tmp_path / "haversack.toml"
    cfg.write_text(
        f'data_dir = "{env.cfg.data_dir.as_posix()}"\n'
        f'[[roots]]\nname = "imp"\npath = "{env.src.as_posix()}"\nkind = "import"\n'
    )
    result = CliRunner().invoke(cli_app, ["inbox", "resuggest", "--config", str(cfg)])
    assert result.exit_code == 0, result.output
    assert f"Re-suggested {len(env.models())} candidate(s)." in result.output
    env.session.expire_all()
    pending = env.session.scalars(select(Suggestion).where(Suggestion.model_id == model.id,
                                                           Suggestion.field == "print_type",
                                                           Suggestion.status == "pending")).one()
    assert pending.value == "fdm"


def test_list_rows_carry_print_type(client):
    rows = _by_name(client)
    assert rows["Behir"]["print_type"] == "resin"  # presupported files: pending resin suggestion
    behir = rows["Behir"]["id"]
    body = {"action": "set_field", "ids": [behir], "field": "print_type", "value": "fdm"}
    assert client.post("/api/inbox/actions", json=body).status_code == 200
    assert _by_name(client)["Behir"]["print_type"] == "fdm"


def test_set_support_on_files_action(client):
    ogre = _by_name(client)["Ogre"]
    detail = client.get(f"/api/inbox/{ogre['id']}").json()
    unsup = next(v for v in detail["variants"] if v["support"] == "unsupported")
    fid = unsup["files"][0]["file_id"]
    body = {"action": "set_support", "ids": [ogre["id"]], "file_ids": [fid], "value": "presupported"}
    assert client.post("/api/inbox/actions", json=body).status_code == 200
    after = client.get(f"/api/inbox/{ogre['id']}").json()
    assert {v["support"] for v in after["variants"]} == {"presupported"}
    assert client.post("/api/inbox/actions", json={**body, "variant_ids": [1]}).status_code == 422


def test_creators_list(client):
    assert client.get("/api/inbox/creators").json() == []
    rows = _by_name(client)
    for name, creator in (("Behir", "Grimforge Studio"), ("Ogre", "Grimforge Studio"), ("Imp", "Arc Minis")):
        body = {"action": "set_field", "ids": [rows[name]["id"]], "field": "creator", "value": creator}
        assert client.post("/api/inbox/actions", json=body).status_code == 200
    got = client.get("/api/inbox/creators").json()
    assert [(c["name"], c["models"]) for c in got] == [("Arc Minis", 1), ("Grimforge Studio", 2)]
    assert all(isinstance(c["id"], int) for c in got)


def test_detail_explains_twin_support(tmp_path):
    e = Env(tmp_path)
    try:
        e.add({"Behir/Supported/Behir_Body_Supported.stl": 100, "Behir/Behir_Body.stl": 110}).index().group()
        with TestClient(create_app(e.cfg, "lan"), base_url="http://127.0.0.1") as c:
            (item,) = c.get("/api/inbox").json()["items"]
            files = {
                f["path"].rsplit("/", 1)[-1]: f
                for v in c.get(f"/api/inbox/{item['id']}").json()["variants"]
                for f in v["files"]
            }
        unmarked = files["Behir_Body.stl"]
        assert unmarked["support_rule"].endswith("support-twin")
        assert unmarked["support_twin"] == "Behir_Body_Supported.stl"
        marked = files["Behir_Body_Supported.stl"]
        assert marked["support_rule"] is not None and marked["support_twin"] is None
    finally:
        e.session.close()
        e.engine.dispose()


def test_categories_endpoint_and_detail(env, client):
    monsters = Category(name="Monsters", source="seed")
    env.session.add(monsters)
    env.session.flush()
    aberrations = Category(name="Aberrations", parent_id=monsters.id, source="seed")
    env.session.add(aberrations)
    env.session.flush()
    nothic = Category(name="Nothic", parent_id=aberrations.id, source="seed")
    minis = Category(name="Minis")
    env.session.add_all([nothic, minis])
    env.session.commit()
    cats = client.get("/api/inbox/categories").json()
    assert [(c["name"], c["path"]) for c in cats] == [
        ("Minis", "Minis"), ("Monsters", "Monsters"), ("Aberrations", "Monsters › Aberrations"),
        ("Nothic", "Monsters › Aberrations › Nothic")]
    assert cats[3]["id"] == nothic.id

    behir = _by_name(client)["Behir"]
    assert behir["categories"] == []
    r = client.post("/api/inbox/actions", json={"action": "set_field", "ids": [behir["id"]], "field": "category",
                                                "value": [nothic.id, minis.id]})
    assert r.status_code == 200, r.text
    detail = client.get(f"/api/inbox/{behir['id']}").json()
    assert detail["categories"] == [
        {"id": minis.id, "name": "Minis", "path": "Minis"},
        {"id": nothic.id, "name": "Nothic", "path": "Monsters › Aberrations › Nothic"}]
    assert _by_name(client)["Behir"]["categories"] == ["Minis", "Monsters › Aberrations › Nothic"]
    r = client.post("/api/inbox/actions", json={"action": "set_field", "ids": [behir["id"]], "field": "category",
                                                "value": [999999]})
    assert r.status_code == 422
