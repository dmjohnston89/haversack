"""Static checks on the container deploy files (the image itself is built and smoke-tested in CI)."""

import os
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
    assert len(mounts) == 6  # three mounts in each of web and worker
    assert all(ln.strip().rstrip('"').endswith(":ro") for ln in mounts)


def test_compose_no_personal_values():
    for path in (COMPOSE, DOCKER_TOML, DEPLOY_MD):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"(?<![A-Za-z0-9_])[A-Z]:[\\/]", text), path
        for m in re.finditer(r"\S*@\S*", text):
            assert "example.com" in m.group(0), (path, m.group(0))


def test_docker_config_loads():
    config = load_config(DOCKER_TOML)
    if os.name == "posix":
        assert config.data_dir == Path("/data")
    else:
        assert config.data_dir.as_posix().endswith("/data")
    assert {r.name for r in config.roots} == {"nas", "consolidated", "import"}
    assert config.access is None
    assert [(s.root, s.prefix) for s in config.all_inbox_scopes()] == [("consolidated", "Downloads"), ("import", "")]


def test_import_mount_on_both_services():
    text = COMPOSE.read_text(encoding="utf-8")
    line = "- CHANGE_ME_HAVERSACK_SHARE_HOST_PATH/Import:/sources/import:ro"
    web, worker = text.split("\n  worker:")
    assert line in web and line in worker
    assert "CHANGE_ME_HAVERSACK_SHARE_HOST_PATH/Import:/sources/import:ro" in DEPLOY_MD.read_text(encoding="utf-8")
    smoke = (ROOT / "deploy" / "smoke.sh").read_text(encoding="utf-8")
    assert '"$TMP/import:/sources/import:ro"' in smoke and '"/sources/import is mounted read-only"' in smoke


def test_tunnel_target_warning():
    assert "never 8081" in DEPLOY_MD.read_text(encoding="utf-8")


def test_compose_placeholders_only():
    lines = _lines(COMPOSE)
    assert not any("${" in ln for ln in lines)
    for key in ("image:", "user:", "HAVERSACK_ACCESS_TEAM_DOMAIN", "HAVERSACK_ACCESS_AUDIENCE", "HAVERSACK_OWNER_EMAILS"):
        matching = [ln for ln in lines if key in ln]
        assert matching, key
        assert all("CHANGE_ME" in ln for ln in matching), key
    lan_port = [ln for ln in lines if "8081:8081" in ln and ln.lstrip().startswith("- ")]
    assert lan_port and all("CHANGE_ME" in ln for ln in lan_port)
    for ln in lines:
        if "/sources/" in ln:
            assert "CHANGE_ME" in ln.split(":/sources/")[0], ln


def test_dockerfile_rulings():
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert 'CMD ["haversack", "serve", "--host", "0.0.0.0", "--port", "8080"]' in text
    assert "CMD python /app/deploy/healthcheck.py" in text and "HEALTHCHECK" in text
    assert re.search(r"^USER haversack$", text, re.M)
    assert "useradd --uid 1000 --gid 1000" in text
    assert "mkdir /data" in text and "chown 1000:1000 /data" in text
    assert "FROM --platform=$BUILDPLATFORM node:24-slim" in text
    assert "ghcr.io/astral-sh/uv:latest" not in text
    assert re.search(r"^    UV_NO_CACHE=1 \\$", text, re.M)
    assert not [ln for ln in text.splitlines() if "\\n" in ln]  # no literal backslash-n


def test_compose_worker_healthcheck_disabled():
    text = COMPOSE.read_text(encoding="utf-8")
    worker = text[text.index("\n  worker:") :]
    assert re.search(r"healthcheck:\s*\n\s+disable: true", worker)
    assert '"ionice", "-t", "-c3"' in worker


RAR5_CODEC_CHECK = """awk '/^Codecs:/{c=1} c&&/Rar5/{f=1} END{exit !f}'"""


def test_image_installs_7zip_with_rar5_codec():
    """The gate checks the Codecs section for Rar5 (the Formats section lists Rar even without the codec),
    tries 7zz then the plugin-capable 7z with non-free 7zip-rar, and points HAVERSACK_7Z_BIN at the winner."""
    docker = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "install -y --no-install-recommends 7zip;" in docker
    assert "install -y --no-install-recommends 7zip-rar" in docker
    assert RAR5_CODEC_CHECK in docker and "grep -q Rar" not in docker
    assert 'has_rar5 7zz' in docker and 'has_rar5 7z;' in docker
    assert '7zz i || true' in docker and '7z i || true' in docker  # full output in the build log
    assert "exit 1" in docker  # neither binary decodes Rar5: the build fails
    assert "ENV HAVERSACK_7Z_BIN=/usr/local/bin/haversack-7z" in docker
    # checked again through the symlink the app uses, so a lost plugin fails the build
    assert docker.index("has_rar5 /usr/local/bin/haversack-7z") > docker.index("ln -s ")
    smoke = (ROOT / "deploy" / "smoke.sh").read_text(encoding="utf-8")
    assert '"$HAVERSACK_7Z_BIN" i' in smoke and RAR5_CODEC_CHECK in smoke and "grep -q Rar" not in smoke
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "apt-get install -y 7zip" in ci
    assert '"$bin" i' in ci and "head -n 30" not in ci
    # the 7z tests must run, not skip: CI finds the runner's binary and points the app at it
    assert "command -v 7zz || command -v 7z" in ci and "HAVERSACK_7Z_BIN=$bin" in ci


def test_image_sets_utf8_locale():
    assert "LANG=C.UTF-8" in (ROOT / "Dockerfile").read_text(encoding="utf-8")
