import csv
import json

import pytest
from conftest import make_tree

from haversack.config import Config, RootConfig
from haversack.db.engine import init_db, session_factory
from haversack.reference.compare import compare_reference, import_reference, unconfigured_roots
from haversack.scan.hasher import hash_pending
from haversack.scan.scanner import scan_root, sync_roots


@pytest.fixture
def env(tmp_path):
    opened = []

    def _make(files, mode="all"):
        src = make_tree(tmp_path / "src", files)
        cfg = Config(
            data_dir=tmp_path / "data",
            roots=[RootConfig(name="nas", path=src, kind="library")],
            leftover_patterns=[],
        )
        engine = init_db(cfg)
        session = session_factory(engine)()
        opened.append((engine, session))
        sync_roots(session, cfg)
        scan_root(session, cfg, "nas")
        hash_pending(session, cfg, mode=mode)
        return cfg, session

    yield _make
    for engine, session in opened:
        session.close()
        engine.dispose()


def _write_ref(cfg, rows, groups=None):
    d = cfg.data_dir / "reference"
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "inventory.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["root", "rel", "size", "mtime", "ext"])
        for root, rel, size, ext in rows:
            w.writerow([root, rel, size, 0, ext])
    if groups is not None:
        (d / "dups.json").write_text(json.dumps(groups), encoding="utf-8")


def test_root_comparison_counts(env):
    cfg, session = env({"a.stl": 10, "sub/b.stl": 20, "only_idx.stl": 30})
    _write_ref(cfg, [
        ("nas", "a.stl", 10, "stl"),
        ("nas", "sub\\b.stl", 20, "stl"),
        ("nas", "only_ref.stl", 5, "stl"),
        ("nas", "sub\\Thumbs.db", 3, "db"),
        ("nas", "notes.xyz", 3, "xyz"),
        ("fdm", "elsewhere.stl", 3, "stl"),
    ])
    roots, _ = compare_reference(session, cfg)
    (r,) = roots
    assert (r.root, r.reference_files, r.reference_filtered) == ("nas", 3, 2)
    assert (r.indexed_files, r.matched, r.only_reference, r.only_indexed) == (3, 2, 1, 1)
    assert r.only_reference_samples == ["only_ref.stl"]
    assert r.only_indexed_samples == ["only_idx.stl"]
    assert unconfigured_roots(cfg) == ["fdm"]


def test_dup_confirmed_and_new(env):
    big = b"B" * 51200
    cfg, session = env({
        "d1/m.stl": b"m" * 40, "d2/m.stl": b"m" * 40,
        "x/n.stl": b"n" * 25, "y/n.stl": b"n" * 25,
        "p/big.stl": big, "q/big.stl": big, "r/big.stl": big,
    })
    _write_ref(cfg, [], [{"size": 40, "ext": "stl", "paths": ["nas|d1\\m.stl", "nas|d2\\m.stl"]}])
    _, d = compare_reference(session, cfg)
    assert (d.reference_groups, d.confirmed, d.split, d.unhashed, d.unmatched) == (1, 1, 0, 0, 0)
    assert d.new_groups == 1 and d.new_wasted_bytes == 2 * 51200  # the reference covered >= 50 KB only
    assert d.new_groups_small == 1 and d.new_wasted_bytes_small == 25
    assert d.new_group_samples == ["nas:p/big.stl"]


def test_disabled_root_ignored(env):
    from haversack.db.models import SourceRoot

    big = b"D" * 60000
    cfg, session = env({"a/big.stl": big, "b/big.stl": big})
    _write_ref(cfg, [("nas", "a/big.stl", 60000, "stl")])
    session.query(SourceRoot).update({"enabled": False})
    session.commit()
    (r,), d = compare_reference(session, cfg)
    assert (r.indexed_files, r.matched, r.only_reference) == (0, 0, 1)
    assert d.new_groups == 0 and d.new_groups_small == 0


def test_dup_split_when_content_differs(env):
    cfg, session = env({"a/p.stl": b"A" * 50, "b/p.stl": b"B" * 50})
    _write_ref(cfg, [], [{"size": 50, "ext": "stl", "paths": ["nas|a\\p.stl", "nas|b\\p.stl"]}])
    _, d = compare_reference(session, cfg)
    assert (d.split, d.confirmed, d.unhashed, d.new_groups) == (1, 0, 0, 0)
    assert d.split_samples == ["nas:a/p.stl"]


def test_dup_unhashed_and_unmatched(env):
    cfg, session = env({"a/q.stl": 10, "b/q.stl": 11}, mode="candidates")
    _write_ref(cfg, [], [
        {"size": 10, "ext": "stl", "paths": ["nas|a\\q.stl", "nas|b\\q.stl"]},
        {"size": 9, "ext": "stl", "paths": ["nas|a\\q.stl", "nas|gone.stl"]},
    ])
    _, d = compare_reference(session, cfg)
    assert (d.unhashed, d.unmatched, d.confirmed, d.split) == (1, 1, 0, 0)


def test_import_copies_into_data_dir(tmp_path):
    src = tmp_path / "ref"
    src.mkdir()
    (src / "inventory.csv").write_text("root,rel,size,mtime,ext\n", encoding="utf-8")
    cfg = Config(data_dir=tmp_path / "data", roots=[], leftover_patterns=[])
    copied = import_reference(src, cfg)
    assert [p.name for p in copied] == ["inventory.csv"]
    assert (tmp_path / "data" / "reference" / "inventory.csv").is_file()
    (src / "dups.json").write_text("[]", encoding="utf-8")
    assert [p.name for p in import_reference(src, cfg)] == ["inventory.csv", "dups.json"]
    with pytest.raises(FileNotFoundError, match="inventory.csv"):
        import_reference(tmp_path / "nowhere", cfg)


def test_cli_reference_roundtrip(env, tmp_path):
    from typer.testing import CliRunner

    from haversack.cli import app

    cfg, session = env({"a.stl": 10, "z.stl": 12})
    src = tmp_path / "ref"
    src.mkdir()
    (src / "inventory.csv").write_text(
        "root,rel,size,mtime,ext\nnas,a.stl,10,0,stl\nnas,gone.stl,4,0,stl\nfdm,x.stl,1,0,stl\n", encoding="utf-8"
    )
    cfgfile = tmp_path / "haversack.toml"
    root = cfg.roots[0]
    cfgfile.write_text(
        f'data_dir = "{cfg.data_dir.as_posix()}"\n\n[[roots]]\nname = "nas"\npath = "{root.path.as_posix()}"\nkind = "library"\n'
    )
    runner = CliRunner()
    r = runner.invoke(app, ["reference", "compare", "--config", str(cfgfile)])
    assert r.exit_code != 0 and "reference import" in r.output
    assert runner.invoke(app, ["reference", "import", str(src), "--config", str(cfgfile)]).exit_code == 0
    r = runner.invoke(app, ["reference", "compare", "--samples", "3", "--config", str(cfgfile)])
    assert r.exit_code == 0, r.output
    assert "nas" in r.output and "not configured: fdm" in r.output
    assert "gone.stl" in r.output and "z.stl" in r.output
