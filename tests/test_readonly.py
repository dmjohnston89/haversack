import os
import re
import sys
from pathlib import Path

import pytest

from haversack.config import RootConfig
from haversack.sources.readonly import (
    RootUnavailable,
    is_junk,
    iter_entries,
    matches_any,
    open_ro,
)
from conftest import make_tree

EXT = "\\" * 2 + "?" + "\\"
SRC = Path(__file__).resolve().parent.parent / "src" / "haversack"


def _root(path, **kw):
    return RootConfig(name="r", path=Path(path), kind="library", **kw)


def _walk(root):
    errors = []
    entries = list(iter_entries(root, lambda p, e: errors.append((p, e))))
    return entries, errors


def test_is_junk():
    for p in ["a/__MACOSX/b.stl", "a/._b.stl", "x/.DS_Store", "#recycle/a.stl", ".manyfold/x.json",
              "a/@eaDir/t.jpg", "Thumbs.db", "a/desktop.ini"]:
        assert is_junk(p), p
    assert not is_junk("Behir/Supported/Behir_Body.stl")


def test_matches_any():
    assert matches_any("Telegram Desktop/x/y.zip", ["Telegram Desktop/**"])
    assert matches_any("_cleanup/a/b.stl", ["_cleanup/**"])
    assert not matches_any("Heroes/_cleanup.stl", ["_cleanup/**"])
    assert matches_any("TELEGRAM desktop/X.zip", ["telegram Desktop/**"])
    assert matches_any("a/b/c.stl", ["**/c.stl"])
    assert matches_any("c.stl", ["**/c.stl"])
    assert matches_any("a/x.stl", ["a/*.stl"])
    assert not matches_any("a/b/x.stl", ["a/*.stl"])
    assert not matches_any("a/x.stl", [])


def test_iter_entries_filters(tmp_path):
    make_tree(tmp_path, {
        "Heroes/a.stl": 100,
        "Heroes/clip.mp4": 10,
        "Heroes/.DS_Store": 5,
        "Telegram Desktop/a.zip": 20,
    })
    entries, errors = _walk(_root(tmp_path, exclude=["Telegram Desktop/**"]))
    assert errors == []
    assert [e.rel_path for e in entries] == ["Heroes/a.stl"]
    e = entries[0]
    assert e.size == 100
    assert e.ext == "stl"
    assert e.mtime_ns == (tmp_path / "Heroes" / "a.stl").stat().st_mtime_ns
    assert e.abs_path == tmp_path / "Heroes" / "a.stl"


def test_extension_override_and_include(tmp_path):
    make_tree(tmp_path, {"a/x.stl": 1, "a/y.jpg": 1, "b/z.stl": 1, "noext": 1})
    entries, _ = _walk(_root(tmp_path, extensions={"jpg"}))
    assert [e.rel_path for e in entries] == ["a/y.jpg"]
    entries, _ = _walk(_root(tmp_path, include=["b/**"]))
    assert [e.rel_path for e in entries] == ["b/z.stl"]


def test_exclude_prunes_directory(tmp_path, monkeypatch):
    make_tree(tmp_path, {"skip/deep/a.stl": 1, "keep/b.stl": 1})
    scanned = []
    real = os.scandir

    def spy(p):
        scanned.append(str(p))
        return real(p)

    monkeypatch.setattr("haversack.sources.readonly.os.scandir", spy)
    entries, _ = _walk(_root(tmp_path, exclude=["skip/**"]))
    assert [e.rel_path for e in entries] == ["keep/b.stl"]
    assert not any("skip" in s for s in scanned)


def test_awkward_names_walk(tmp_path):
    names = ["Bone+Pile+-+Skeleton#121/Ø_skull (2).stl", "Ünïcødé/模型.3mf"]
    make_tree(tmp_path, {n: 3 for n in names})
    entries, errors = _walk(_root(tmp_path))
    assert errors == []
    assert sorted(e.rel_path for e in entries) == sorted(names)


def test_does_not_follow_dir_symlinks(tmp_path):
    base = tmp_path / "root"
    make_tree(base, {"real/a.stl": 1})
    outside = make_tree(tmp_path / "outside", {"o.stl": 1})
    try:
        os.symlink(outside, base / "link", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("cannot create symlinks")
    entries, _ = _walk(_root(base))
    assert [e.rel_path for e in entries] == ["real/a.stl"]


def test_root_unavailable(tmp_path):
    with pytest.raises(RootUnavailable):
        _walk(_root(tmp_path / "nope"))


@pytest.mark.skipif(sys.platform != "win32", reason="Windows long paths")
def test_long_path_open_ro(tmp_path):
    deep = tmp_path
    for _ in range(6):
        deep = deep / ("d" * 60)
    target = deep / "model.stl"
    assert len(str(target)) > 300
    prefixed = EXT + str(target)
    cur = tmp_path
    for part in deep.relative_to(tmp_path).parts:
        cur = cur / part
        if len(str(cur)) >= 250:
            os.mkdir(EXT + str(cur))
        else:
            os.mkdir(cur)
    with open(prefixed, "wb") as f:
        f.write(b"hello")
    with open_ro(target) as f:
        assert f.read() == b"hello"
    entries, errors = _walk(_root(tmp_path))
    assert errors == []
    assert len(entries) == 1 and entries[0].size == 5
    assert entries[0].rel_path.endswith("/model.stl")


def test_only_open_ro_used():
    pattern = re.compile(r"(?<![\w.])open\(")
    for sub in ("scan", "sources"):
        d = SRC / sub
        if not d.exists():
            continue
        for py in d.rglob("*.py"):
            if py.name == "readonly.py":
                continue
            assert not pattern.search(py.read_text(encoding="utf-8")), py
    text = (SRC / "sources" / "readonly.py").read_text(encoding="utf-8")
    assert not re.search(r"""["'][rb]*[wax+][wabx+]*["']""", text.replace('"rb"', "")), "write mode in readonly.py"
    assert "os.open" not in text and "write_" not in text
