import pytest
from fastapi.testclient import TestClient

from haversack.api.app import create_app
from haversack.api.guards import host_allowed
from haversack.config import Config, load_config
from test_auth import build, hdr


@pytest.mark.parametrize(
    ("host", "extra", "expected"),
    [
        ("192.168.1.5:8081", (), True),
        ("[::1]:8081", (), True),
        ("localhost", (), True),
        ("nas.local", (), True),
        ("media.example.com", ("media.example.com",), True),
        ("Media.Example.com:8081", ("media.example.com",), True),
        ("evil.example.com", (), False),
        ("192.168.1.5.evil.com", (), False),
        ("", (), False),
    ],
)
def test_host_allowed(host, extra, expected):
    assert host_allowed(host, extra) is expected


@pytest.fixture
def lan_client(tmp_path):
    cfg = Config(data_dir=tmp_path / "data", roots=[], leftover_patterns=[])
    with TestClient(create_app(cfg, "lan"), base_url="http://127.0.0.1") as c:
        yield c


def test_lan_rejects_rebound_host(lan_client):
    r = lan_client.get("/api/roots", headers={"Host": "evil.example.com"})
    assert r.status_code == 403
    assert r.json() == {"detail": "Host not allowed"}
    assert lan_client.get("/api/roots", headers={"Host": "127.0.0.1:8081"}).status_code == 200


def test_cross_site_post_blocked(lan_client):
    url = "/api/roots/x/scan"
    r = lan_client.post(url, headers={"Origin": "https://evil.example.com", "Host": "127.0.0.1"})
    assert r.status_code == 403
    assert r.json() == {"detail": "Cross-site request blocked"}
    same = lan_client.post(url, headers={"Origin": "http://127.0.0.1", "Host": "127.0.0.1"})
    assert same.status_code != 403
    assert lan_client.post(url, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert lan_client.post(url, headers={"Sec-Fetch-Site": "same-origin"}).status_code != 403
    assert lan_client.post(url).status_code != 403


def test_tunnel_cross_site_post_blocked(tmp_path):
    with TestClient(build(tmp_path)) as c:
        h = {**hdr(), "Origin": "https://evil.example.com"}
        r = c.post("/api/roots/x/scan", headers=h)
        assert r.status_code == 403
        assert r.json() == {"detail": "Cross-site request blocked"}


def test_get_not_blocked_by_origin(tmp_path):
    with TestClient(build(tmp_path)) as c:
        h = {**hdr(), "Origin": "https://evil.example.com", "Sec-Fetch-Site": "cross-site"}
        assert c.get("/api/roots", headers=h).status_code == 200


def test_lan_allowed_hosts_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HAVERSACK_LAN_ALLOWED_HOSTS", "a.example.com, B.example.com")
    monkeypatch.setenv("HAVERSACK_CONFIG", str(tmp_path / "missing.toml"))
    toml = tmp_path / "haversack.toml"
    toml.write_text(f'data_dir = "{(tmp_path / "data").as_posix()}"\n')
    cfg = load_config(toml)
    assert cfg.lan_allowed_hosts == ("a.example.com", "b.example.com")


def test_lan_allowed_hosts_extend_allowlist(tmp_path):
    cfg = Config(data_dir=tmp_path / "data", roots=[], leftover_patterns=[], lan_allowed_hosts=("media.example.com",))
    with TestClient(create_app(cfg, "lan"), base_url="http://media.example.com:8081") as c:
        assert c.get("/api/health").status_code == 200
