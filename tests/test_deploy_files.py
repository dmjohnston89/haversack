"""Static checks on the container deploy files (the image itself is built and smoke-tested in CI)."""

import re
from pathlib import Path

from haversack.config import load_config

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "deploy" / "compose.yaml"
DOCKER_TOML = ROOT / "deploy" / "haversack.docker.toml"
DEPLOY_MD = ROOT / "docs" / "deploy.md"


def _lines(path: Path) -> list[str]:
    return [ln for ln in path.read_text(encoding="utf-8").splitlines() if not ln.lstrip().startswith("#")]


def test_compose_sources_read_only():
    mounts = [ln for ln in _lines(COMPOSE) if "/sources/" in ln]
    assert len(mounts) == 4  # two mounts in each of web and worker
    assert all(ln.strip().rstrip('"').endswith(":ro") for ln in mounts)


def test_compose_no_personal_values():
    for path in (COMPOSE, DOCKER_TOML, DEPLOY_MD):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"(?<![A-Za-z0-9_])[A-Z]:[\\/]", text), path
        for m in re.finditer(r"\S*@\S*", text):
            assert "example.com" in m.group(0), (path, m.group(0))


def test_docker_config_loads():
    config = load_config(DOCKER_TOML)
    assert config.data_dir.as_posix().endswith("/data")
    assert {r.name for r in config.roots} == {"nas", "consolidated"}
    assert config.access is None


def test_tunnel_target_warning():
    assert "never 8081" in DEPLOY_MD.read_text(encoding="utf-8")


def test_compose_placeholders_only():
    lines = _lines(COMPOSE)
    assert not any("${" in ln for ln in lines)
    for key in ("image:", "user:", "HAVERSACK_ACCESS_TEAM_DOMAIN", "HAVERSACK_ACCESS_AUDIENCE", "HAVERSACK_OWNER_EMAILS"):
        matching = [ln for ln in lines if key in ln]
        assert matching, key
        assert all("CHANGE_ME" in ln for ln in matching), key
    for ln in lines:
        if "/sources/" in ln:
            assert "CHANGE_ME" in ln.split(":/sources/")[0], ln
