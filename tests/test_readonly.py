import ast
import os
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
    assert matches_any("Chat Exports/x/y.zip", ["Chat Exports/**"])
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
        "Chat Exports/a.zip": 20,
    })
    entries, errors = _walk(_root(tmp_path, exclude=["Chat Exports/**"]))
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


FORBIDDEN_CALLS = frozenset(
    "open read_bytes read_text write write_bytes write_text unlink rename replace rmdir remove "
    "removedirs mkdir makedirs touch chmod copy copyfile copytree move rmtree truncate "
    "symlink_to hardlink_to".split()
)


def check_source(src: str, allow_open_ro: bool = False) -> list[str]:
    """Violations of the read-only boundary in `src`.

    `str.replace(a, b)` is allowed (only os/shutil receivers or one-argument Path.replace are flagged).
    With `allow_open_ro`, the single `open(..., "rb")` inside a function named open_ro is allowed.
    """
    tree = ast.parse(src)
    problems: list[str] = []
    allowed: set[int] = set()
    if allow_open_ro:
        for fn in ast.walk(tree):
            if isinstance(fn, ast.FunctionDef) and fn.name == "open_ro":
                for c in ast.walk(fn):
                    if (isinstance(c, ast.Call) and isinstance(c.func, ast.Name) and c.func.id == "open"
                            and len(c.args) == 2 and isinstance(c.args[1], ast.Constant)
                            and c.args[1].value == "rb" and not c.keywords):
                        allowed.add(id(c))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(a.name.split(".")[0] == "shutil" for a in node.names):
            problems.append(f"line {node.lineno}: import shutil")
        elif isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "shutil":
            problems.append(f"line {node.lineno}: import from shutil")
        elif isinstance(node, ast.Call) and id(node) not in allowed:
            f = node.func
            name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None
            if name not in FORBIDDEN_CALLS:
                continue
            if name == "replace" and isinstance(f, ast.Attribute):
                recv = f.value.id if isinstance(f.value, ast.Name) else None
                if recv not in ("os", "shutil") and len(node.args) == 2:
                    continue  # str.replace
            problems.append(f"line {node.lineno}: call to {name}")
    return problems


def test_only_open_ro_used():
    checked = 0
    for sub in ("scan", "sources"):
        d = SRC / sub
        if not d.exists():
            continue
        for py in d.rglob("*.py"):
            is_ro = py.name == "readonly.py" and py.parent.name == "sources"
            assert check_source(py.read_text(encoding="utf-8"), allow_open_ro=is_ro) == [], py
            checked += 1
    assert checked >= 2


def test_read_only_checker_flags_violations():
    for bad in ['p.open("rb")', "p.unlink()", "import shutil", "from shutil import copy",
                "os.replace(a, b)", "Path(x).read_bytes()", "f.write(b'x')", "open(p, 'wb')"]:
        assert check_source(bad), bad
    def fn(name, mode):
        return "def " + name + "(path):" + chr(10) + "    return open(path, " + repr(mode) + ")" + chr(10)

    assert check_source(fn("open_ro", "rb"), allow_open_ro=True) == []
    assert check_source(fn("open_ro", "rb")) != []
    assert check_source(fn("open_ro", "wb"), allow_open_ro=True) != []
    assert check_source(fn("other", "rb"), allow_open_ro=True) != []
    assert check_source('x = "a/b".replace("/", "-")') == []


def test_root_scandir_failure_raises(tmp_path, monkeypatch):
    make_tree(tmp_path, {"a.stl": 1})
    real = os.scandir
    calls = {"n": 0}

    def flaky(p):
        calls["n"] += 1
        if calls["n"] > 1:  # first call is the availability pre-check
            raise PermissionError("gone")
        return real(p)

    monkeypatch.setattr("haversack.sources.readonly.os.scandir", flaky)
    with pytest.raises(RootUnavailable):
        _walk(_root(tmp_path))


@pytest.mark.skipif(sys.platform != "win32", reason="Windows long paths")
def test_walk_dir_just_under_max_path(tmp_path):
    # scandir appends "\*", so a 258-character directory already exceeds MAX_PATH without the prefix.
    name = "d" * (258 - len(str(tmp_path)) - 1)
    deep = tmp_path / name
    assert len(str(deep)) == 258
    os.mkdir(EXT + str(deep))
    with open(EXT + str(deep / "m.stl"), "wb") as f:
        f.write(b"abc")
    entries, errors = _walk(_root(tmp_path))
    assert errors == []
    assert [e.rel_path for e in entries] == [f"{name}/m.stl"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows long paths")
def test_prefix_applied_from_240_chars():
    from haversack.sources.readonly import _fs

    assert not _fs("C:\\" + "a" * 236).startswith(EXT)  # 239 characters
    assert _fs("C:\\" + "a" * 237) == EXT + "C:\\" + "a" * 237  # 240 characters
