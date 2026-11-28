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
    assert "Telegram Desktop/**" in by_name["downloads"].exclude
    assert by_name["fdm"].priority_overrides == [("D&D", 100)]
    assert by_name["nas"].path == Path("X:/")


def test_defaults_without_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    cfg = load_config(None)
    assert cfg.roots == []
    assert cfg.data_dir == Path(".haversack-data")
    assert cfg.db_path == Path(".haversack-data") / "haversack.db"
    assert cfg.leftover_patterns == ["_cleanup/**", "_review/**", "Uploaded/**"]


def test_env_var_path(tmp_path, monkeypatch):
    f = tmp_path / "custom.toml"
    f.write_text('data_dir = "elsewhere"\n[[roots]]\nname = "a"\npath = "p"\nkind = "import"\n')
    monkeypatch.setenv("HAVERSACK_CONFIG", str(f))
    cfg = load_config(None)
    assert [r.name for r in cfg.roots] == ["a"]
    assert cfg.data_dir == Path("elsewhere")


def test_unknown_root_kind_rejected(tmp_path):
    f = tmp_path / "bad.toml"
    f.write_text('[[roots]]\nname = "weird"\npath = "p"\nkind = "bogus"\n')
    with pytest.raises(ValueError, match="weird"):
        load_config(f)
