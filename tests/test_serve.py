import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from haversack.api.app import app_factory, create_app, plan_servers
from haversack.cli import app as cli_app
from haversack.config import AccessConfig, Config

ACCESS = AccessConfig(team_domain="team.example.cloudflareaccess.com", audience="aud-test")


def cfg(tmp_path, **kw):
    return Config(data_dir=tmp_path / "data", roots=[], leftover_patterns=[], **kw)


def test_plan_tunnel_and_lan(tmp_path):
    c = cfg(tmp_path, access=ACCESS, lan_owner_port=8081)
    assert plan_servers(c, 8080) == [("tunnel", 8080), ("lan", 8081)]


def test_plan_lan_only_without_access(tmp_path):
    assert plan_servers(cfg(tmp_path, lan_owner_port=8081), 8080) == [("lan", 8081)]


def test_plan_tunnel_only(tmp_path):
    assert plan_servers(cfg(tmp_path, access=ACCESS), 8080) == [("tunnel", 8080)]


def test_plan_nothing_errors(tmp_path):
    with pytest.raises(ValueError, match="nothing to serve"):
        plan_servers(cfg(tmp_path), 8080)


def test_plan_same_port_errors(tmp_path):
    with pytest.raises(ValueError):
        plan_servers(cfg(tmp_path, access=ACCESS, lan_owner_port=8080), 8080)


def test_create_app_tunnel_needs_access(tmp_path):
    with pytest.raises(ValueError, match="tunnel port needs"):
        create_app(cfg(tmp_path), "tunnel")


def test_create_app_modes(tmp_path):
    lan = create_app(cfg(tmp_path), "lan")
    assert lan.state.mode == "lan"
    tunnel = create_app(cfg(tmp_path, access=ACCESS), "tunnel")
    assert tunnel.state.mode == "tunnel" and tunnel.state.verifier is not None


def write_config(tmp_path, extra=""):
    p = tmp_path / "haversack.toml"
    p.write_text(f'data_dir = "{(tmp_path / "data").as_posix()}"\n{extra}', encoding="utf-8")
    return p


def test_cli_serve_nothing_exits_1(tmp_path):
    r = CliRunner().invoke(cli_app, ["serve", "--config", str(write_config(tmp_path))])
    assert r.exit_code == 1
    assert "nothing to serve" in r.output


def test_cli_serve_reload_needs_single_port(tmp_path):
    extra = (
        "lan_owner_port = 8081\n[access]\n"
        'team_domain = "team.example.cloudflareaccess.com"\naudience = "aud-test"\n'
    )
    r = CliRunner().invoke(cli_app, ["serve", "--reload", "--config", str(write_config(tmp_path, extra))])
    assert r.exit_code == 1
    assert "--reload needs a single port" in r.output


def test_plan_lan_port_equal_tunnel_port_errors_without_access(tmp_path):
    with pytest.raises(ValueError, match="must differ"):
        plan_servers(cfg(tmp_path, lan_owner_port=8080), 8080)


def test_tunnel_app_has_no_docs_lan_app_does(tmp_path, monkeypatch):
    monkeypatch.setenv("HAVERSACK_FRONTEND_DIST", str(tmp_path / "nodist"))
    tunnel = TestClient(create_app(cfg(tmp_path, access=ACCESS), "tunnel"))
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert tunnel.get(path).status_code == 404, path
    lan = TestClient(create_app(cfg(tmp_path), "lan"), base_url="http://127.0.0.1")
    assert lan.get("/openapi.json").status_code == 200


def test_app_factory_lan_needs_port(tmp_path, monkeypatch):
    toml = tmp_path / "haversack.toml"
    toml.write_text(f'data_dir = "{(tmp_path / "data").as_posix()}"\n')
    monkeypatch.setenv("HAVERSACK_CONFIG", str(toml))
    monkeypatch.setenv("HAVERSACK_MODE", "lan")
    with pytest.raises(ValueError, match="lan_owner_port"):
        app_factory()
