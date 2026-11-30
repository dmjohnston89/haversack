"""Seed API: owner-only routes and a scan/edit/apply round trip."""

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import select

from haversack.api.app import create_app
from haversack.api.seed import router as seed_router
from haversack.db.models import Category
from test_auth import build, hdr
from test_seed_store import CREATURES, CURATED, HEROES, MINI, NAS, SKELETON, SLAAD, TREE_NODES, UNDEAD, SeedEnv


@pytest.fixture
def env(tmp_path):
    e = SeedEnv(tmp_path).add(CURATED, NAS).index()
    yield e
    e.close()


@pytest.fixture
def client(env):
    with TestClient(create_app(env.cfg, "lan"), base_url="http://127.0.0.1") as c:
        yield c


def test_seed_routes_owner_only(tmp_path):
    viewer = hdr(email="friend@example.com")
    checked = 0
    with TestClient(build(tmp_path)) as c:
        for route in seed_router.routes:
            assert isinstance(route, APIRoute)
            path = route.path
            for name in route.param_convertors:
                path = path.replace("{" + name + "}", "1")
            for method in route.methods:
                assert c.request(method, path, headers=viewer).status_code == 403, path
                checked += 1
        assert c.get("/api/seed/proposals", headers=hdr()).status_code == 200  # the owner gets in
    assert checked == 6


def test_seed_cross_site_blocked(client):
    r = client.post("/api/seed/apply", headers={"Origin": "https://evil.example.com"})
    assert r.status_code == 403


def test_seed_api_scan_edit_apply(client, env):
    r = client.post("/api/seed/scan")
    assert r.status_code == 200, r.text
    assert r.json()["categories"] == {"new": TREE_NODES + CREATURES, "kept": 0}
    assert r.json()["creators"] == {"new": 3, "kept": 0}

    cats = {p["key"]: p for p in client.get("/api/seed/proposals", params={"kind": "category"}).json()}
    assert set(cats) >= {MINI, SKELETON}
    nothic = cats[SKELETON]
    assert nothic["folders"] == ["Monsters/Undead/Skeleton A", "Monsters/Undead/Skeleton B"] and nothic["files"] == 2
    assert nothic["folder_count"] == 2
    assert nothic["status"] == "proposed" and nothic["role"] == "creature"
    assert client.get("/api/seed/proposals").status_code == 200  # folder rows included
    creators = client.get("/api/seed/proposals", params={"kind": "creator"}).json()
    a = next(p for p in creators if p["key"] == "creator a")
    assert a["spellings"] == ["Creator A"] and a["source"] == "pattern" and len(a["examples"]) == 2
    assert (a["folders"], a["folder_count"]) == ([], 2)
    assert a["files"] >= 2
    assert client.get("/api/seed/proposals", params={"kind": "other"}).status_code == 422

    monsters = cats[MINI]["id"]
    r = client.patch(f"/api/seed/proposals/{monsters}", json={"status": "confirmed"})
    assert r.status_code == 200 and r.json()["status"] == "confirmed"
    r = client.patch(f"/api/seed/proposals/{nothic['id']}", json={"name": "Skeleton Lord", "parent_id": monsters})
    assert r.status_code == 200
    assert (r.json()["status"], r.json()["parent_id"]) == ("confirmed", monsters)
    r = client.patch(f"/api/seed/proposals/{nothic['id']}", json={"parent_id": None})
    assert r.status_code == 200 and r.json()["parent_id"] is None
    r = client.patch(f"/api/seed/proposals/{nothic['id']}", json={"parent_id": monsters})
    assert client.patch(f"/api/seed/proposals/{nothic['id']}", json={"merged_into_id": a["id"]}).status_code == 422
    assert client.patch("/api/seed/proposals/999999", json={"status": "confirmed"}).status_code == 404
    assert client.patch(f"/api/seed/proposals/{a['id']}", json={"add_spelling": "CA Minis"}).json()["spellings"] == [
        "Creator A", "CA Minis"]

    r = client.post("/api/seed/categories", json={"name": "Knights", "parent_id": cats[HEROES]["id"]})
    assert r.status_code == 200 and r.json()["status"] == "confirmed"
    assert client.post("/api/seed/categories", json={"name": "", "parent_id": None}).status_code == 422

    r = client.post("/api/seed/apply")
    assert r.status_code == 200, r.text
    assert r.json() == {"categories": {"created": 3, "updated": 0}, "creators": {"created": 1, "linked": 0, "aliases": 2}, "withdrawn": {"categories": 0, "aliases": 0, "rules": 0}}
    env.session.expire_all()
    names = {c.name for c in env.session.scalars(select(Category))}
    assert names == {"Miniatures", "Skeleton Lord", "Knights"}  # Knights: under Miniatures, its nearest confirmed ancestor

    rep = client.get("/api/seed/report").json()
    assert rep["categories"]["confirmed"] == 3 and rep["curated_files"]["with_nas_copy"] == 1
    assert [t["path"] for t in rep["categories"]["tree"]] == [
        "Miniatures", "Miniatures › Knights", "Miniatures › Skeleton Lord"]


def test_seed_api_folders_and_keywords(client):
    scan = client.post("/api/seed/scan").json()
    assert scan["folders"] == {"mapped": 12, "unsorted": 1}
    folders = {p["key"]: p for p in client.get("/api/seed/proposals", params={"kind": "folder"}).json()}
    assert len(folders) == 13
    odd = folders["Minis/Odd Thing"]
    assert odd["kind"] == "folder" and odd["parent_id"] is None and odd["pick"] is None
    assert odd["files"] == 1 and odd["spellings"] == [] and odd["status"] == "proposed"
    assert folders["Monsters"]["pick"] is not None

    cats = {p["key"]: p for p in client.get("/api/seed/proposals", params={"kind": "category"}).json()}
    heroes = cats[HEROES]
    assert heroes["keywords"] and cats[SKELETON]["folder_count"] == 2

    r = client.patch(f"/api/seed/proposals/{odd['id']}", json={"parent_id": heroes["id"]})
    assert r.status_code == 200 and r.json()["parent_id"] == heroes["id"] and r.json()["status"] == "proposed"
    again = {p["key"]: p for p in client.get("/api/seed/proposals", params={"kind": "category"}).json()}
    assert "Minis/Odd Thing" in again[HEROES]["folders"] and again[HEROES]["files"] >= 2

    creator = client.get("/api/seed/proposals", params={"kind": "creator"}).json()[0]
    assert client.patch(f"/api/seed/proposals/{odd['id']}", json={"parent_id": creator["id"]}).status_code == 422
    for body in ({"status": "confirmed"}, {"name": "X"}, {"add_keyword": "x"}, {"role": "set"}, {"add_spelling": "x"}):
        assert client.patch(f"/api/seed/proposals/{odd['id']}", json=body).status_code == 422, body

    r = client.patch(f"/api/seed/proposals/{heroes['id']}", json={"add_keyword": "Zork Knights"})
    assert r.status_code == 200 and "Zork Knights" in r.json()["keywords"]
    word = heroes["keywords"][0]
    r = client.patch(f"/api/seed/proposals/{heroes['id']}", json={"remove_keyword": word})
    assert word not in r.json()["keywords"] and "Zork Knights" in r.json()["keywords"]


def test_seed_api_folders_of_merged_and_dropped_categories(client):
    assert client.post("/api/seed/scan").json()["keywords_file"] is None
    cats = {p["key"]: p for p in client.get("/api/seed/proposals", params={"kind": "category"}).json()}
    skeleton, undead, slaad = cats[SKELETON], cats[UNDEAD], cats[SLAAD]
    assert client.patch(f"/api/seed/proposals/{skeleton['id']}", json={"merged_into_id": undead["id"]}).status_code == 200
    assert client.patch(f"/api/seed/proposals/{slaad['id']}", json={"status": "dropped"}).status_code == 200

    folders = {p["key"]: p for p in client.get("/api/seed/proposals", params={"kind": "folder"}).json()}
    a = folders["Monsters/Undead/Skeleton A"]
    assert (a["parent_id"], a["mapped_to"], a["remap"]) == (skeleton["id"], undead["id"], None)
    blue = folders["Monsters/Blue Slaad"]
    assert (blue["parent_id"], blue["mapped_to"], blue["remap"]) == (slaad["id"], None, "Blue Slaad")
    odd = folders["Minis/Odd Thing"]
    assert (odd["mapped_to"], odd["remap"]) == (None, None)

    cats = {p["key"]: p for p in client.get("/api/seed/proposals", params={"kind": "category"}).json()}
    assert {"Monsters/Undead", "Monsters/Undead/Skeleton A", "Monsters/Undead/Skeleton B"} <= set(cats[UNDEAD]["folders"])
    assert cats[UNDEAD]["folder_count"] == len(cats[UNDEAD]["folders"])
    assert cats[SKELETON]["folders"] == [] and cats[SLAAD]["folders"] == []

    # a folder cannot be mapped to a dropped or merged category
    for target in (skeleton, slaad):
        assert client.patch(f"/api/seed/proposals/{odd['id']}", json={"parent_id": target["id"]}).status_code == 422
    r = client.patch(f"/api/seed/proposals/{blue['id']}", json={"parent_id": undead["id"]})
    assert r.status_code == 200 and (r.json()["mapped_to"], r.json()["remap"]) == (undead["id"], None)

    client.patch(f"/api/seed/proposals/{undead['id']}", json={"status": "confirmed"})
    tree = {t["proposal_id"]: t for t in client.get("/api/seed/report").json()["categories"]["tree"]}
    assert "Monsters/Undead/Skeleton A" in tree[undead["id"]]["folders"]
    assert tree[undead["id"]]["keywords"] == len(cats[UNDEAD]["keywords"])
