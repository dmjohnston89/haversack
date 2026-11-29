import pytest
from conftest import make_tree
from fastapi.testclient import TestClient

from haversack import __version__
from haversack.config import Config, RootConfig
from haversack.db.engine import init_db, session_factory
from haversack.scan.hasher import hash_pending
from haversack.scan.scanner import scan_root, sync_roots

DUP = b"x" * 5000


@pytest.fixture
def client(tmp_path, lan_app):
    a = make_tree(tmp_path / "a", {"m/one.stl": DUP, "m/two.stl": b"unique-a" * 10})
    b = make_tree(tmp_path / "b", {"n/one.stl": DUP, "n/three.stl": b"unique-b" * 10})
    c = make_tree(tmp_path / "c", {"z.stl": b"zzz"})
    cfg = Config(
        data_dir=tmp_path / "data",
        roots=[
            RootConfig(name="a", path=a, kind="library", priority=60),
            RootConfig(name="b", path=b, kind="import", priority=40),
            RootConfig(name="off", path=c, kind="import", enabled=False),
        ],
        leftover_patterns=[],
    )
    engine = init_db(cfg)
    with session_factory(engine)() as s:
        sync_roots(s, cfg)
        scan_root(s, cfg, "a")
        scan_root(s, cfg, "b")
        hash_pending(s, cfg, mode="candidates")
    engine.dispose()
    with TestClient(lan_app(cfg), base_url="http://127.0.0.1") as c:
        yield c


def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "version": __version__}


def test_roots_counts(client):
    roots = {r["name"]: r for r in client.get("/api/roots").json()}
    assert set(roots) == {"a", "b", "off"}
    a = roots["a"]
    assert a["kind"] == "library" and a["priority"] == 60 and a["enabled"] is True
    assert a["location_count"] == 2 and a["missing_count"] == 0 and a["hashed_count"] == 1
    assert a["last_scan_at"] is not None and a["last_scan_status"]
    assert roots["off"]["enabled"] is False and roots["off"]["last_scan_at"] is None
    assert roots["off"]["location_count"] == 0


def test_scan_enqueues_job(client):
    r = client.post("/api/roots/a/scan")
    assert r.status_code == 202
    body = r.json()
    assert body["kind"] == "scan" and body["payload"] == {"root": "a"} and body["status"] == "queued"
    jobs = client.get("/api/jobs").json()
    assert [j["id"] for j in jobs] == [body["id"]]
    assert client.get("/api/jobs", params={"status": "queued"}).json()[0]["kind"] == "scan"
    assert client.get("/api/jobs", params={"status": "done"}).json() == []


def test_scan_unknown_root_404(client):
    assert client.post("/api/roots/nope/scan").status_code == 404


def test_scan_disabled_root_409(client):
    assert client.post("/api/roots/off/scan").status_code == 409


def test_summary(client):
    s = client.get("/api/dupes/summary").json()
    assert s["groups"] == 1 and s["extra_copies"] == 1 and s["wasted_bytes"] == len(DUP)
    assert s["by_root_combo"] == [{"combo": "a+b", "groups": 1, "wasted_bytes": len(DUP)}]


def test_groups_shape_and_limit(client):
    r = client.get("/api/dupes/groups")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 1
    g = body["items"][0]
    assert g["size"] == len(DUP) and g["wasted_bytes"] == len(DUP) and len(g["locations"]) == 2
    assert sum(lo["is_primary"] for lo in g["locations"]) == 1
    assert client.get("/api/dupes/groups", params={"limit": 501}).status_code == 422
    assert client.get("/api/dupes/groups", params={"offset": -1}).status_code == 422
    assert client.get("/api/dupes/groups", params={"sort": "bogus"}).status_code == 422
    assert client.get("/api/dupes/groups", params={"pair_a": "a:m"}).status_code == 422
    ok = client.get("/api/dupes/groups", params={"pair_a": "a:m", "pair_b": "b:n"}).json()
    assert ok["total"] == 1


def test_folder_pairs(client):
    pairs = client.get("/api/dupes/folder-pairs").json()
    assert pairs == [{"a": "a:m", "b": "b:n", "groups": 1, "wasted_bytes": len(DUP)}]


def test_export_csv_content_type(client):
    r = client.get("/api/dupes/export.csv")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    assert 'attachment; filename="haversack-duplicates.csv"' in r.headers["content-disposition"]
    assert r.text.splitlines()[0] == "hash,size,ext,root,rel_path,is_primary,is_leftover"
    assert len(r.text.splitlines()) == 3


def test_unknown_api_path_is_json_404(client):
    r = client.get("/api/nope")
    assert r.status_code == 404 and r.json()["detail"]


def test_spa_fallback(tmp_path, monkeypatch, lan_app):
    dist = tmp_path / "dist"
    make_tree(dist, {"index.html": b"<html>app</html>", "assets/app.js": b"console.log(1)"})
    monkeypatch.setenv("HAVERSACK_FRONTEND_DIST", str(dist))
    cfg = Config(data_dir=tmp_path / "data", roots=[], leftover_patterns=[])
    with TestClient(lan_app(cfg), base_url="http://127.0.0.1") as c:
        assert c.get("/").text == "<html>app</html>"
        assert c.get("/some/route").text == "<html>app</html>"
        assert c.get("/assets/app.js").text == "console.log(1)"
        assert c.get("/api/nope").status_code == 404
        assert c.get("/api/nope").json()["detail"]


def test_report_uses_config_min_dup_size(client):
    client.app.state.config.min_dup_size = len(DUP) + 1
    assert client.get("/api/dupes/summary").json()["groups"] == 0
    assert client.get("/api/dupes/groups").json()["total"] == 0
    assert client.get("/api/dupes/folder-pairs").json() == []
    assert len(client.get("/api/dupes/export.csv").text.splitlines()) == 1


def test_job_timing_fields(client):
    body = client.post("/api/roots/a/scan").json()
    assert (body["started_at"], body["finished_at"], body["attempts"]) == (None, None, 0)
    assert client.get("/api/jobs").json()[0]["created_at"].endswith("Z")
