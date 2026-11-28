import sys
from pathlib import Path

import pytest

from haversack.config import load_config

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
