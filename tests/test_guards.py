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
        ("[::1]evil.com", (), False),
        ("[::1", (), False),
        ("127.0.0.1:8081@evil.com", (), False),
        ("a.local:x", (), False),
        ("a.local:", (), False),
        ("a.local:80:81", (), False),
        ("[evil.com]:80", (), False),
        ("[::1]:80x", (), False),
        ("nas.local.", (), False),
        ("2130706433", (), False),
        ("0x7f.1", (), False),
        ("localhost.evil.com", (), False),
        ("evil.local.example.com", (), False),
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


@pytest.mark.parametrize(
    "origin",
    [
        "null",
        "http://127.0.0.1/path",
        "http://127.0.0.1/?q=1",
        "http://127.0.0.1?",
        "http://127.0.0.1#frag",
        "http://user@127.0.0.1",
        "http://[::1:8081]",
        "ftp://127.0.0.1",
    ],
)
def test_odd_origins_are_cross_site(origin):
    from haversack.api.guards import is_cross_site_write

    assert is_cross_site_write("POST", {"origin": origin, "host": "[::1]:8081"})
    assert is_cross_site_write("POST", {"origin": origin, "host": "127.0.0.1"})


def test_same_origin_variants_not_cross_site():
    from haversack.api.guards import is_cross_site_write

    assert not is_cross_site_write("POST", {"origin": "http://[::1]:8081", "host": "[::1]:8081"})
    assert not is_cross_site_write("POST", {"origin": "http://NAS.local:80", "host": "nas.local"})
    assert not is_cross_site_write("POST", {"origin": "https://nas.local", "host": "nas.local:443"})


def test_lan_bad_host_blocked_everywhere(tmp_path, monkeypatch):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html>app</html>")
    monkeypatch.setenv("HAVERSACK_FRONTEND_DIST", str(dist))
    cfg = Config(data_dir=tmp_path / "data", roots=[], leftover_patterns=[])
    bad = {"Host": "evil.example.com"}
    with TestClient(create_app(cfg, "lan"), base_url="http://127.0.0.1") as c:
        assert c.get("/", headers=bad).status_code == 403
        assert c.get("/assets/x", headers=bad).status_code == 403
        assert c.post("/api/roots/x/scan", headers=bad).status_code == 403
        assert c.get("/").status_code == 200


def test_duplicate_host_rejected(tmp_path):
    raw = [(b"host", b"127.0.0.1"), (b"host", b"evil.example.com")]
    from starlette.datastructures import Headers

    from haversack.api.guards import GuardMiddleware

    seen = []

    async def inner(scope, receive, send):
        seen.append(1)

    import asyncio

    app = create_app(Config(data_dir=tmp_path / "data", roots=[], leftover_patterns=[]), "lan")
    sent = []

    async def send(m):
        sent.append(m)

    scope = {"type": "http", "method": "GET", "headers": raw, "app": app}
    asyncio.run(GuardMiddleware(inner)(scope, None, send))
    assert not seen and sent[0]["status"] == 403
    assert Headers(scope=scope).getlist("host") == ["127.0.0.1", "evil.example.com"]


def test_websocket_scopes_guarded(tmp_path):
    import asyncio

    from haversack.api.guards import GuardMiddleware

    app = create_app(Config(data_dir=tmp_path / "data", roots=[], leftover_patterns=[]), "lan")

    def run(headers):
        seen, sent = [], []

        async def inner(scope, receive, send):
            seen.append(1)

        async def send(m):
            sent.append(m)

        scope = {"type": "websocket", "headers": headers, "app": app}
        asyncio.run(GuardMiddleware(inner)(scope, None, send))
        return seen, sent

    seen, sent = run([(b"host", b"evil.example.com")])
    assert not seen and sent[0]["type"] == "websocket.close" and sent[0]["code"] == 1008
    seen, sent = run([(b"host", b"127.0.0.1"), (b"origin", b"https://evil.example.com")])
    assert not seen and sent[0]["type"] == "websocket.close"
    seen, sent = run([(b"host", b"127.0.0.1"), (b"origin", b"http://127.0.0.1")])
    assert seen and not sent
