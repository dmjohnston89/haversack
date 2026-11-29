import sys
from pathlib import Path

import pytest

from haversack.config import RootConfig, load_config

EXAMPLE = Path(__file__).resolve().parent.parent / "haversack.example.toml"


def test_example_config_loads():
    cfg = load_config(EXAMPLE)
    assert [r.name for r in cfg.roots] == ["nas", "fdm", "downloads", "onedrive"]
    by_name = {r.name: r for r in cfg.roots}
    assert by_name["downloads"].extensions == {
        "stl", "obj", "3mf", "ply", "step", "stp", "blend", "ztl", "fbx", "lys", "lyt",
        "chitubox", "ctb", "cbddlp", "goo", "pwmx", "pwma", "prz", "jxs", "photon", "pws",
        "gcode", "sl1", "pm3", "zip", "7z", "rar",
    }
    assert "Chat Exports/**" in by_name["downloads"].exclude
    assert by_name["fdm"].priority_overrides == [("Favorites", 100)]
    assert by_name["nas"].path == Path("//nas/share/Models")
    assert cfg.min_dup_size == 4096


def test_defaults_without_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    cfg = load_config(None)
    assert cfg.roots == []
    assert cfg.data_dir == tmp_path / ".haversack-data"
    assert cfg.db_path == tmp_path / ".haversack-data" / "haversack.db"
    assert cfg.min_dup_size == 4096
    assert cfg.leftover_patterns == ["_cleanup/**", "_review/**", "Uploaded/**"]


def test_env_var_path(tmp_path, monkeypatch):
    f = tmp_path / "custom.toml"
    f.write_text('data_dir = "elsewhere"\n[[roots]]\nname = "a"\npath = "p"\nkind = "import"\n')
    monkeypatch.setenv("HAVERSACK_CONFIG", str(f))
    cfg = load_config(None)
    assert [r.name for r in cfg.roots] == ["a"]
    assert cfg.data_dir == tmp_path / "elsewhere"  # relative to the config file, not the cwd


def test_unknown_root_kind_rejected(tmp_path):
    f = tmp_path / "bad.toml"
    f.write_text('[[roots]]\nname = "weird"\npath = "p"\nkind = "bogus"\n')
    with pytest.raises(ValueError, match="weird"):
        load_config(f)


def _write(tmp_path, body):
    f = tmp_path / "conf" / "haversack.toml"
    f.parent.mkdir(exist_ok=True)
    f.write_text(body)
    return f


def _root_toml(name, path):
    return f'[[roots]]\nname = "{name}"\npath = "{path}"\nkind = "library"\n'


def test_relative_paths_resolve_against_config_dir(tmp_path, monkeypatch):
    f = _write(tmp_path, 'data_dir = "data"\ndb_path = "data/sub/x.db"\nmin_dup_size = 10\n')
    monkeypatch.chdir(tmp_path)
    cfg = load_config(f)
    assert cfg.data_dir == tmp_path / "conf" / "data"
    assert cfg.db_path == tmp_path / "conf" / "data" / "sub" / "x.db"
    assert cfg.min_dup_size == 10


def test_db_path_outside_data_dir_rejected(tmp_path):
    f = _write(tmp_path, 'data_dir = "data"\ndb_path = "other/x.db"\n')
    with pytest.raises(ValueError, match="db_path .* must be inside data_dir"):
        load_config(f)


def test_data_dir_inside_root_rejected(tmp_path):
    root = (tmp_path / "lib").as_posix()
    f = _write(tmp_path, f'data_dir = "{root}/.hs"\n' + _root_toml("lib", root))
    with pytest.raises(ValueError, match="data_dir .* inside root 'lib'"):
        load_config(f)


def test_data_dir_equal_to_root_rejected(tmp_path):
    root = (tmp_path / "lib").as_posix()
    f = _write(tmp_path, f'data_dir = "{root}"\n' + _root_toml("lib", root + "/"))
    with pytest.raises(ValueError, match="inside root 'lib'"):
        load_config(f)


def test_relative_data_dir_inside_root_rejected(tmp_path):
    # "data" resolves to <tmp>/conf/data, which lies inside the root <tmp>.
    f = _write(tmp_path, 'data_dir = "data"\n' + _root_toml("all", tmp_path.as_posix()))
    with pytest.raises(ValueError, match="data_dir .* inside root 'all'"):
        load_config(f)


def test_db_path_inside_root_rejected(tmp_path):
    # data_dir itself is the root's parent, so only db_path lands inside the root.
    root = (tmp_path / "data" / "lib").as_posix()
    f = _write(tmp_path, f'data_dir = "{(tmp_path / "data").as_posix()}"\ndb_path = "{root}/x.db"\n'
               + _root_toml("lib", root))
    with pytest.raises(ValueError, match="db_path .* inside root 'lib'"):
        load_config(f)


def test_sibling_with_common_prefix_allowed(tmp_path):
    root = (tmp_path / "lib").as_posix()
    f = _write(tmp_path, f'data_dir = "{root}-data"\n' + _root_toml("lib", root))
    assert load_config(f).data_dir == tmp_path / "lib-data"


def test_unreachable_root_not_touched(tmp_path):
    f = _write(tmp_path, 'data_dir = "data"\n' + _root_toml("nas", "//no-such-host/share"))
    assert [r.name for r in load_config(f).roots] == ["nas"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows paths are case-insensitive")
def test_root_comparison_case_insensitive_on_windows(tmp_path):
    root = (tmp_path / "Lib").as_posix()
    f = _write(tmp_path, f'data_dir = "{root.upper()}/hs"\n' + _root_toml("lib", root))
    with pytest.raises(ValueError, match="inside root 'lib'"):
        load_config(f)


def _consolidate_toml(tmp_path, target="target", sources=None):
    roots = "".join(_root_toml(n, tmp_path / n) for n in ("fdm", "onedrive", "downloads"))
    if sources is None:
        sources = [
            ("fdm", "S-3D Printing", '["mesh", "slicer_project", "sliced", "archive", "image", "doc"]', ""),
            ("onedrive", "OneDrive 3D Prints", '["mesh", "slicer_project", "sliced", "archive"]', ""),
            ("downloads", "Downloads", '["mesh", "slicer_project", "sliced", "archive"]', "check_archives = true\n"),
        ]
    body = f'[consolidate]\ntarget = "{target}"\n'
    for root, dest, kinds, extra in sources:
        body += f'[[consolidate.sources]]\nroot = "{root}"\ndest = "{dest}"\nkinds = {kinds}\n{extra}'
    return roots.replace("\\", "/") + body.replace("\\", "/")


def test_consolidate_parsed(tmp_path):
    cfg = load_config(_write(tmp_path, _consolidate_toml(tmp_path)))
    assert cfg.consolidate is not None
    assert cfg.consolidate.target == tmp_path / "conf" / "target"  # relative to the config file
    srcs = cfg.consolidate.sources
    assert [s.root for s in srcs] == ["fdm", "onedrive", "downloads"]
    assert [s.dest for s in srcs] == ["S-3D Printing", "OneDrive 3D Prints", "Downloads"]
    assert all(isinstance(s.kinds, frozenset) for s in srcs)
    assert srcs[1].kinds == frozenset({"mesh", "slicer_project", "sliced", "archive"})
    assert [s.check_archives for s in srcs] == [False, False, True]


def test_consolidate_absent_is_none(tmp_path):
    cfg = load_config(_write(tmp_path, _root_toml("fdm", (tmp_path / "fdm").as_posix())))
    assert cfg.consolidate is None


def test_consolidate_unknown_root_rejected(tmp_path):
    body = _consolidate_toml(tmp_path, sources=[("nope", "A", '["mesh"]', "")])
    with pytest.raises(ValueError, match="nope"):
        load_config(_write(tmp_path, body))


def test_consolidate_unknown_kind_rejected(tmp_path):
    body = _consolidate_toml(tmp_path, sources=[("fdm", "A", '["mesh", "video"]', "")])
    with pytest.raises(ValueError, match="video"):
        load_config(_write(tmp_path, body))


def test_consolidate_target_inside_root_rejected(tmp_path):
    body = _consolidate_toml(tmp_path, target=tmp_path / "fdm" / "Consolidated")
    with pytest.raises(ValueError, match="fdm"):
        load_config(_write(tmp_path, body))


def test_consolidate_duplicate_dest_rejected(tmp_path):
    body = _consolidate_toml(
        tmp_path, sources=[("fdm", "A", '["mesh"]', ""), ("onedrive", "A", '["mesh"]', "")]
    )
    with pytest.raises(ValueError, match="A"):
        load_config(_write(tmp_path, body))


@pytest.mark.parametrize("dest", ["../x", "a/b", ""])
def test_consolidate_dest_must_be_single_segment(tmp_path, dest):
    body = _consolidate_toml(tmp_path, sources=[("fdm", dest, '["mesh"]', "")])
    with pytest.raises(ValueError, match="dest"):
        load_config(_write(tmp_path, body))


def test_example_config_consolidate_block():
    cfg = load_config(EXAMPLE)
    assert [s.dest for s in cfg.consolidate.sources] == ["S-3D Printing", "OneDrive 3D Prints", "Downloads"]


@pytest.mark.parametrize("dest", ["name.", "dir ", "a<b", "a>b", "a|b", "a?b", "a*b", "a:b"])
def test_consolidate_dest_illegal_names_rejected(tmp_path, dest):
    body = _consolidate_toml(tmp_path, sources=[("fdm", dest, '["mesh"]', "")])
    with pytest.raises(ValueError, match="dest"):
        load_config(_write(tmp_path, body))


def test_consolidate_dest_double_quote_rejected(tmp_path):
    from haversack.config import _parse_consolidate

    raw = {"target": str(tmp_path), "sources": [{"root": "fdm", "dest": 'a"b', "kinds": ["mesh"]}]}
    with pytest.raises(ValueError, match="dest"):
        _parse_consolidate(raw, str(tmp_path), [RootConfig(name="fdm", path=tmp_path / "fdm", kind="library")])


_ACCESS_ENV = (
    "HAVERSACK_OWNER_EMAILS",
    "HAVERSACK_LAN_OWNER_PORT",
    "HAVERSACK_ACCESS_TEAM_DOMAIN",
    "HAVERSACK_ACCESS_AUDIENCE",
)


@pytest.fixture(autouse=True)
def _clean_access_env(monkeypatch):
    for name in _ACCESS_ENV:
        monkeypatch.delenv(name, raising=False)


_ACCESS_TOML = """
owner_emails = ["owner@example.com"]
lan_owner_port = 8081
[access]
team_domain = "example.cloudflareaccess.com"
audience = "aud-file"
"""


def test_access_from_file(tmp_path):
    cfg = load_config(_write(tmp_path, _ACCESS_TOML))
    assert cfg.access.issuer == "https://example.cloudflareaccess.com"
    assert cfg.access.certs_url.endswith("/cdn-cgi/access/certs")
    assert cfg.access.certs_url == "https://example.cloudflareaccess.com/cdn-cgi/access/certs"
    assert cfg.access.audience == "aud-file"
    assert cfg.owner_emails == ("owner@example.com",)
    assert cfg.lan_owner_port == 8081


def test_owner_emails_normalized(tmp_path):
    cfg = load_config(_write(tmp_path, 'owner_emails = [" Owner@Example.COM "]\n'))
    assert cfg.owner_emails == ("owner@example.com",)


def test_team_domain_normalized(tmp_path):
    body = '[access]\nteam_domain = " Example.CloudflareAccess.com "\naudience = "a"\n'
    assert load_config(_write(tmp_path, body)).access.team_domain == "example.cloudflareaccess.com"


def test_access_env_overrides(tmp_path, monkeypatch):
    monkeypatch.setenv("HAVERSACK_ACCESS_TEAM_DOMAIN", "example.cloudflareaccess.com")
    monkeypatch.setenv("HAVERSACK_ACCESS_AUDIENCE", "aud-env")
    monkeypatch.setenv("HAVERSACK_OWNER_EMAILS", "a@x.com, B@x.com")
    monkeypatch.setenv("HAVERSACK_LAN_OWNER_PORT", "9001")
    cfg = load_config(_write(tmp_path, ""))
    assert cfg.access.audience == "aud-env"
    assert cfg.access.team_domain == "example.cloudflareaccess.com"
    assert cfg.owner_emails == ("a@x.com", "b@x.com")
    assert cfg.lan_owner_port == 9001


def test_env_overrides_file_and_empty_env_is_unset(tmp_path, monkeypatch):
    f = _write(tmp_path, _ACCESS_TOML)
    monkeypatch.setenv("HAVERSACK_ACCESS_AUDIENCE", "aud-env")
    monkeypatch.setenv("HAVERSACK_OWNER_EMAILS", "")
    monkeypatch.setenv("HAVERSACK_LAN_OWNER_PORT", "")
    cfg = load_config(f)
    assert cfg.access.audience == "aud-env"
    assert cfg.owner_emails == ("owner@example.com",)
    assert cfg.lan_owner_port == 8081


def test_access_requires_both(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="team_domain"):
        load_config(_write(tmp_path, '[access]\nteam_domain = "example.cloudflareaccess.com"\n'))
    monkeypatch.setenv("HAVERSACK_ACCESS_TEAM_DOMAIN", "example.cloudflareaccess.com")
    with pytest.raises(ValueError, match="team_domain"):
        load_config(_write(tmp_path, ""))
    monkeypatch.delenv("HAVERSACK_ACCESS_TEAM_DOMAIN")
    monkeypatch.setenv("HAVERSACK_ACCESS_AUDIENCE", "aud")
    with pytest.raises(ValueError, match="team_domain"):
        load_config(_write(tmp_path, ""))


@pytest.mark.parametrize("domain", ["https://x.cloudflareaccess.com", "x.cloudflareaccess.com/path", ""])
def test_team_domain_must_be_bare_hostname(tmp_path, domain):
    body = f'[access]\nteam_domain = "{domain}"\naudience = "a"\n'
    with pytest.raises(ValueError, match="team_domain"):
        load_config(_write(tmp_path, body))


@pytest.mark.parametrize("port", [0, 70000])
def test_lan_port_range(tmp_path, port):
    with pytest.raises(ValueError, match="lan_owner_port"):
        load_config(_write(tmp_path, f"lan_owner_port = {port}\n"))


def test_lan_port_env_not_integer(tmp_path, monkeypatch):
    monkeypatch.setenv("HAVERSACK_LAN_OWNER_PORT", "abc")
    with pytest.raises(ValueError, match="lan_owner_port"):
        load_config(_write(tmp_path, ""))


def test_no_access_by_default(tmp_path):
    cfg = load_config(_write(tmp_path, ""))
    assert cfg.access is None
    assert cfg.owner_emails == ()
    assert cfg.lan_owner_port is None
