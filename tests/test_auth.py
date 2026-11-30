import base64
import hashlib
import hmac
import json
import time

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from haversack.api.app import create_app
from haversack.api.auth import AccessVerifier, AuthError, AuthUnavailable
from haversack.api.inbox import router as inbox_router
from haversack.api.routes import router as api_router
from haversack.api.seed import router as seed_router
from haversack.config import AccessConfig, Config

ACCESS = AccessConfig(team_domain="team.cloudflareaccess.com", audience="aud-test")
HEADER = "Cf-Access-Jwt-Assertion"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PUBLIC_PEM = KEY.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)


class FakeJwks:
    def __init__(self, error=None):
        self.error = error

    def get_signing_key_from_jwt(self, token):
        if self.error is not None:
            raise self.error
        return jwt.PyJWK.from_dict(json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key())))


def make_token(key=KEY, alg="RS256", secret=None, **claims):
    now = int(time.time())
    payload = {
        "aud": ["aud-test"],
        "iss": "https://team.cloudflareaccess.com",
        "email": "owner@example.com",
        "iat": now,
        "exp": now + 600,
    }
    payload.update(claims)
    payload = {k: v for k, v in payload.items() if v is not None}
    return jwt.encode(payload, secret if secret is not None else key, algorithm=alg, headers={"kid": "k1"})


def make_hs256_confusion_token():
    """PyJWT refuses a PEM as an HMAC secret, so sign by hand: the classic algorithm-confusion forgery."""

    def b64(raw):
        return base64.urlsafe_b64encode(raw).rstrip(b"=")

    now = int(time.time())
    header = b64(json.dumps({"alg": "HS256", "typ": "JWT", "kid": "k1"}).encode())
    body = b64(
        json.dumps(
            {
                "aud": ["aud-test"],
                "iss": "https://team.cloudflareaccess.com",
                "email": "owner@example.com",
                "iat": now,
                "exp": now + 600,
            }
        ).encode()
    )
    signing_input = header + b"." + body
    sig = hmac.new(PUBLIC_PEM, signing_input, hashlib.sha256).digest()
    return (signing_input + b"." + b64(sig)).decode()


def build(tmp_path, jwks=None):
    cfg = Config(
        data_dir=tmp_path / "data",
        roots=[],
        leftover_patterns=[],
        access=ACCESS,
        owner_emails=("owner@example.com",),
    )
    app = create_app(cfg, "tunnel")
    app.state.verifier = AccessVerifier(ACCESS, jwks_client=jwks or FakeJwks())
    return app


@pytest.fixture
def client(tmp_path):
    with TestClient(build(tmp_path)) as c:
        yield c


def hdr(**kw):
    return {HEADER: make_token(**kw)}


def test_owner_token_ok(client):
    assert client.get("/api/roots", headers=hdr()).status_code == 200
    assert client.get("/api/me", headers=hdr()).json() == {"email": "owner@example.com", "role": "owner"}


def test_owner_email_case_insensitive(client):
    r = client.get("/api/me", headers=hdr(email="Owner@Example.com"))
    assert r.json() == {"email": "owner@example.com", "role": "owner"}


def test_viewer_me_ok_owner_routes_forbidden(client):
    h = hdr(email="friend@example.com")
    assert client.get("/api/me", headers=h).json() == {"email": "friend@example.com", "role": "viewer"}
    assert client.get("/api/roots", headers=h).status_code == 403


def test_missing_token_401(client):
    for path in ("/api/roots", "/api/me"):
        r = client.get(path)
        assert r.status_code == 401
        assert r.json()["detail"] == "Cloudflare Access login required"


def test_plain_email_header_ignored(client):
    r = client.get("/api/me", headers={"Cf-Access-Authenticated-User-Email": "owner@example.com"})
    assert r.status_code == 401


@pytest.mark.parametrize(
    "token",
    [
        make_token(aud=["other"]),
        make_token(iss="https://evil.cloudflareaccess.com"),
        make_token(exp=int(time.time()) - 120),
        make_token(email=None),
        make_token(key=OTHER_KEY),
        make_hs256_confusion_token(),
        "not.a.jwt",
        "garbage",
    ],
    ids=["aud", "iss", "expired", "no-email", "other-key", "hs256-confusion", "dotted", "garbage"],
)
def test_bad_tokens_401(client, token):
    assert client.get("/api/me", headers={HEADER: token}).status_code == 401
    assert client.get("/api/roots", headers={HEADER: token}).status_code == 401


def test_unknown_kid_401(tmp_path):
    err = jwt.PyJWKClientError('Unable to find a signing key that matches: "k1"')
    with TestClient(build(tmp_path, FakeJwks(error=err))) as c:
        assert c.get("/api/me", headers=hdr()).status_code == 401


def test_keys_unavailable_503(tmp_path):
    err = jwt.PyJWKClientError("Fail to fetch data from the url, err: boom")
    with TestClient(build(tmp_path, FakeJwks(error=err))) as c:
        assert c.get("/api/me", headers=hdr()).status_code == 503


def test_network_error_503(tmp_path):
    with TestClient(build(tmp_path, FakeJwks(error=TimeoutError("slow")))) as c:
        assert c.get("/api/me", headers=hdr()).status_code == 503


def test_verifier_error_types():
    with pytest.raises(AuthError):
        AccessVerifier(ACCESS, jwks_client=FakeJwks()).verify("garbage")
    v = AccessVerifier(ACCESS, jwks_client=FakeJwks(error=jwt.PyJWKClientError("Fail to fetch")))
    with pytest.raises(AuthUnavailable):
        v.verify(make_token())


def test_health_open(client):
    assert client.get("/api/health").status_code == 200


def test_every_route_protected(tmp_path):
    app = build(tmp_path)
    viewer = hdr(email="friend@example.com")
    with TestClient(app) as c:
        checked = 0
        for route in [*api_router.routes, *inbox_router.routes, *seed_router.routes]:
            if not isinstance(route, APIRoute) or not route.path.startswith("/api/"):
                continue
            if route.path in ("/api/health", "/api/me"):
                continue
            path = route.path
            for name in route.param_convertors:
                path = path.replace("{" + name + "}", "x")
            for method in route.methods:
                assert c.request(method, path, headers=viewer).status_code == 403, path
                assert c.request(method, path).status_code == 401, path
                checked += 1
        assert checked >= 16


def test_lan_mode_owner(tmp_path):
    app = build(tmp_path)
    app.state.mode = "lan"
    with TestClient(app, base_url="http://127.0.0.1") as c:
        assert c.get("/api/me").json() == {"email": None, "role": "owner"}
        assert c.get("/api/roots").status_code == 200


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (jwt.PyJWKClientConnectionError("boom"), 503),
        (jwt.PyJWKSetError("The JWK Set did not contain any keys"), 503),
        (jwt.PyJWKClientError("something else"), 503),
        (jwt.PyJWKClientError('Unable to find a signing key that matches: "k1"'), 401),
        (jwt.InvalidTokenError("bad header"), 401),
        (jwt.DecodeError("bad token"), 401),
    ],
    ids=["connection", "empty-set", "other-client-error", "unknown-kid", "invalid-token", "decode"],
)
def test_jwks_error_classification(tmp_path, error, status):
    with TestClient(build(tmp_path, FakeJwks(error=error))) as c:
        assert c.get("/api/me", headers=hdr()).status_code == status


def test_non_string_kid_header_401(tmp_path):
    def b64(d):
        return base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()

    token = f"{b64({'alg': 'RS256', 'kid': [1]})}.{b64({'email': 'owner@example.com'})}.AAAA"
    real = jwt.PyJWKClient("https://team.cloudflareaccess.com/cdn-cgi/access/certs")
    app = build(tmp_path)
    app.state.verifier = AccessVerifier(ACCESS, jwks_client=real)
    with TestClient(app) as c:
        assert c.get("/api/me", headers={HEADER: token}).status_code == 401


def test_expiry_leeway_accepts_recent_expiry(client):
    assert client.get("/api/me", headers=hdr(exp=int(time.time()) - 10)).status_code == 200


def test_missing_iat_401(client):
    assert client.get("/api/me", headers=hdr(iat=None)).status_code == 401


def test_algorithm_pinned_to_rs256(monkeypatch):
    seen = {}
    real_decode = jwt.decode

    def spy(*args, **kwargs):
        seen.update(kwargs)
        return real_decode(*args, **kwargs)

    monkeypatch.setattr("haversack.api.auth.jwt.decode", spy)
    AccessVerifier(ACCESS, jwks_client=FakeJwks()).verify(make_token())
    assert seen["algorithms"] == ["RS256"]


def test_api_router_is_only_api_router(tmp_path):
    """Every /api route comes from the routers test_every_route_protected walks."""
    app = build(tmp_path)
    covered = {id(r) for r in [*api_router.routes, *inbox_router.routes, *seed_router.routes]}
    flat = []
    for r in app.routes:
        inner = getattr(r, "original_router", None)
        flat.extend(inner.routes if inner is not None else [r])
    api = [r for r in flat if isinstance(r, APIRoute) and r.path.startswith("/api/")]
    assert api
    assert all(id(r) in covered for r in api)
    # nothing else (e.g. a mounted sub-app) may serve under /api
    assert not [r for r in app.routes if getattr(r, "path", "").startswith("/api") and not isinstance(r, APIRoute)]
