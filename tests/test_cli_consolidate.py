import shutil

import pytest
from conftest import make_tree
from sqlalchemy import select
from typer.testing import CliRunner

from haversack.cli import app
from haversack.config import load_config
from haversack.db.engine import init_db, session_factory
from haversack.db.models import ConsolidationItem, ConsolidationPlan

runner = CliRunner()
FILES = {"a.stl": 100, "sub/b.3mf": 200, "sub/c.stl": 300}


@pytest.fixture
def env(tmp_path):
    src = tmp_path / "fdm"
    make_tree(src, FILES)
    (tmp_path / "target").mkdir()
    cfg = tmp_path / "haversack.toml"
    cfg.write_text(
        f'data_dir = "{(tmp_path / "data").as_posix()}"\n'
        f'[[roots]]\nname = "fdm"\npath = "{src.as_posix()}"\nkind = "library"\n'
        f'[consolidate]\ntarget = "{(tmp_path / "target").as_posix()}"\n'
        '[[consolidate.sources]]\nroot = "fdm"\ndest = "S-3D Printing"\nkinds = ["mesh", "slicer_project"]\n'
    )
    return tmp_path, cfg


def run(cfg, *args, **kw):
    return runner.invoke(app, ["consolidate", *args, "--config", str(cfg)], **kw)


def _snapshot(base):
    return {str(p.relative_to(base)): p.read_bytes() for p in base.rglob("*") if p.is_file()}


def _db(cfg_path):
    cfg = load_config(cfg_path)
    engine = init_db(cfg)
    return engine, session_factory(engine)()


def test_cli_full_flow(env):
    tmp, cfg = env
    before = _snapshot(tmp / "fdm")
    r = run(cfg, "plan")
    assert r.exit_code == 0, r.output
    assert "plan-1.csv" in r.output
    assert "fdm" in r.output
    assert run(cfg, "approve", "1", "--yes").exit_code == 0
    r = run(cfg, "copy", "1")
    assert r.exit_code == 0, r.output
    assert "copied=3" in r.output
    r = run(cfg, "verify", "1")
    assert r.exit_code == 0, r.output
    assert "verified=3" in r.output
    assert "verify-1.md" in r.output
    r = run(cfg, "status", "1")
    assert r.exit_code == 0
    assert "verified" in r.output and "3" in r.output
    assert _snapshot(tmp / "fdm") == before
    assert (tmp / "target" / "S-3D Printing" / "sub" / "b.3mf").exists()


def test_cli_copy_unapproved_exit_2(env):
    tmp, cfg = env
    assert run(cfg, "plan").exit_code == 0
    r = run(cfg, "copy", "1")
    assert r.exit_code == 2
    assert list((tmp / "target").iterdir()) == []


def test_cli_approve_prompts(env):
    _, cfg = env
    run(cfg, "plan")
    r = run(cfg, "approve", "1", input="n\n")
    assert "Approve plan 1 for copying? [y/N]" in r.output
    engine, session = _db(cfg)
    try:
        assert session.get(ConsolidationPlan, 1).status == "draft"
    finally:
        session.close()
        engine.dispose()
    assert run(cfg, "approve", "1", input="y\n").exit_code == 0
    engine, session = _db(cfg)
    try:
        plan = session.get(ConsolidationPlan, 1)
        assert plan.status == "approved" and plan.approved_at is not None
    finally:
        session.close()
        engine.dispose()
    r = run(cfg, "approve", "1", "--yes")
    assert r.exit_code == 0 and "already approved" in r.output


def test_cli_approve_refuses_superseded_and_unknown(env):
    _, cfg = env
    run(cfg, "plan")
    run(cfg, "plan")
    r = run(cfg, "approve", "1", "--yes")
    assert r.exit_code == 1 and "superseded" in r.output
    assert run(cfg, "approve", "99", "--yes").exit_code == 1
    assert run(cfg, "copy", "99").exit_code == 1


def test_cli_copy_bad_target_exit_3(env):
    tmp, cfg = env
    run(cfg, "plan")
    run(cfg, "approve", "1", "--yes")
    shutil.rmtree(tmp / "target")
    r = run(cfg, "copy", "1")
    assert r.exit_code == 3
    assert "target" in r.output
    assert run(cfg, "verify", "1").exit_code == 3


def test_cli_plan_without_section_exit_1(tmp_path):
    src = tmp_path / "fdm"
    make_tree(src, {"a.stl": 10})
    cfg = tmp_path / "haversack.toml"
    cfg.write_text(
        f'data_dir = "{(tmp_path / "data").as_posix()}"\n'
        f'[[roots]]\nname = "fdm"\npath = "{src.as_posix()}"\nkind = "library"\n'
    )
    r = run(cfg, "plan")
    assert r.exit_code == 1
    assert "haversack.example.toml" in r.output


def test_cli_plan_root_unavailable_exit_1(env):
    tmp, cfg = env
    shutil.rmtree(tmp / "fdm")
    r = run(cfg, "plan")
    assert r.exit_code == 1 and "fdm" in r.output


def test_cli_status_defaults(env):
    tmp, cfg = env
    r = run(cfg, "status")
    assert r.exit_code == 0 and "No consolidation plans yet." in r.output
    run(cfg, "plan")
    run(cfg, "plan")
    r = run(cfg, "status")
    assert r.exit_code == 0 and "Plan 2" in r.output and "planned" in r.output
    assert run(cfg, "status", "42").exit_code == 1


def test_cli_copy_limit(env):
    tmp, cfg = env
    run(cfg, "plan")
    run(cfg, "approve", "1", "--yes")
    r = run(cfg, "copy", "1", "--limit", "1")
    assert r.exit_code == 0 and "copied=1" in r.output
    engine, session = _db(cfg)
    try:
        n = len(list(session.scalars(select(ConsolidationItem).where(ConsolidationItem.status == "planned"))))
        assert n == 2
    finally:
        session.close()
        engine.dispose()


def test_cli_status_skips_building_plan(env):
    tmp, cfg = env
    run(cfg, "plan")
    engine, session = _db(cfg)
    try:
        session.add(ConsolidationPlan(status="building", target="T", summary="{}"))
        session.commit()
    finally:
        session.close()
        engine.dispose()
    r = run(cfg, "status")
    assert r.exit_code == 0 and "Plan 1:" in r.output and "Plan 2" not in r.output


def test_cli_status_only_building_falls_back(env):
    tmp, cfg = env
    engine, session = _db(cfg)
    try:
        session.add(ConsolidationPlan(status="building", target="T", summary="{}"))
        session.commit()
    finally:
        session.close()
        engine.dispose()
    r = run(cfg, "status")
    assert r.exit_code == 0 and "Plan 1: building" in r.output


def test_cli_copy_exit_4_when_root_unavailable(env):
    tmp, cfg = env
    run(cfg, "plan")
    run(cfg, "approve", "1", "--yes")
    shutil.rmtree(tmp / "fdm")
    r = run(cfg, "copy", "1")
    assert r.exit_code == 4, r.output
    assert "roots unavailable" in r.output


def test_cli_copy_exit_4_when_target_lost(env, monkeypatch):
    from haversack.consolidate import copier

    tmp, cfg = env
    run(cfg, "plan")
    run(cfg, "approve", "1", "--yes")

    def lose(*a, **kw):
        (tmp / "target").rename(tmp / "gone")
        raise OSError(5, "gone")

    monkeypatch.setattr(copier, "copy_file", lose)
    r = run(cfg, "copy", "1")
    assert r.exit_code == 4, r.output
    assert "stopped early" in r.output


def test_cli_copy_conflict_is_exit_0_with_warning(env):
    tmp, cfg = env
    run(cfg, "plan")
    run(cfg, "approve", "1", "--yes")
    (tmp / "target" / "S-3D Printing").mkdir()
    (tmp / "target" / "S-3D Printing" / "a.stl").write_bytes(b"different")
    r = run(cfg, "copy", "1")
    assert r.exit_code == 0, r.output
    assert "WARNING" in r.output and "conflict" in r.output


def test_cli_copy_help_documents_exit_codes(env):
    tmp, cfg = env
    r = runner.invoke(app, ["consolidate", "copy", "--help"])
    assert "4" in r.output and "stopped early" in r.output


def test_progress_shows_gb_and_rate(monkeypatch, capsys):
    from haversack import cli
    from haversack.consolidate.copier import CopyStats

    monkeypatch.setattr(cli, "PROGRESS_SECONDS", 0.0)
    cli._progress("items")(CopyStats(bytes=3 * 1024**3), 1, 2)
    out = capsys.readouterr().out
    assert "1/2" in out and "3.00 GB" in out and "GB/s" in out
