"""`haversack support measure`: twin and geometry accuracy against labels from file names."""

import io
import json
import shutil
import zipfile

import numpy as np
import pytest
from conftest import make_tree
from sqlalchemy import select
from test_geometry import _binary_stl, _body, _supported

from haversack.archives.paths import cache_dir
from haversack.archives.unpack import unpack_pending
from haversack.config import Config, RootConfig, load_config
from haversack.db.engine import init_db, session_factory
from haversack.db.models import File, Location
from haversack.scan.hasher import hash_pending
from haversack.scan.scanner import scan_root, sync_roots
from haversack.support import measure as measure_mod
from haversack.support.geometry import Thresholds
from haversack.support.measure import (
    GeometryReport,
    Labelled,
    TwinReport,
    ground_truth,
    measure_geometry,
    measure_twins,
    sample_geometry,
)


class Env:
    def __init__(self, tmp_path):
        self.lib = tmp_path / "lib"
        self.imp = tmp_path / "imp"
        self.lib.mkdir()
        self.imp.mkdir()
        self.cfg = Config(
            data_dir=tmp_path / "data",
            roots=[
                RootConfig(name="lib", path=self.lib, kind="library", priority=50),
                RootConfig(name="imp", path=self.imp, kind="import", priority=50),
            ],
            leftover_patterns=["_cleanup/**"],
            min_dup_size=0,
            min_free_bytes=0,
        )
        self.engine = init_db(self.cfg)
        self.session = session_factory(self.engine)()

    def add(self, files: dict, root="lib"):
        make_tree(self.lib if root == "lib" else self.imp, files)
        return self

    def index(self):
        sync_roots(self.session, self.cfg)
        for name in ("lib", "imp"):
            scan_root(self.session, self.cfg, name)
        unpack_pending(self.session, self.cfg)
        hash_pending(self.session, self.cfg, mode="all")
        return self

    def truth(self):
        return ground_truth(self.session, self.cfg)


@pytest.fixture
def env(tmp_path):
    e = Env(tmp_path)
    yield e
    e.session.close()
    e.engine.dispose()


def _by_name(items: list[Labelled], session) -> dict[str, Labelled]:
    out = {}
    for it in items:
        loc = session.get(Location, it.location_id)
        out[(loc.member_path or loc.rel_path).rsplit("/", 1)[-1]] = it
    return out


def _zip_bytes(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


# ---------- ground truth ----------

def test_ground_truth_labels_from_paths(env):
    env.add({
        "Ogre/Supported/Ogre_Body_Supported.stl": 100,
        "Ogre/Unsupported/Ogre_Body_Unsupported.stl": 110,
        "Ogre/Ogre_Base.stl": 120,
        "_cleanup/Ogre/Ogre_Arm_Supported.stl": 130,
        "Pack/Pack.zip": _zip_bytes({"Troll/Troll_Body_Supported.stl": b"x" * 140}),
    })
    env.add({"Goblin/Goblin_Supported.stl": 150}, root="imp")
    env.index()
    items = env.truth()
    by = _by_name(items, env.session)
    assert set(by) == {
        "Ogre_Body_Supported.stl", "Ogre_Body_Unsupported.stl", "Ogre_Base.stl", "Troll_Body_Supported.stl",
    }
    assert by["Ogre_Body_Supported.stl"].label == "presupported"
    assert by["Ogre_Body_Unsupported.stl"].label == "unsupported"
    assert by["Ogre_Base.stl"].label is None
    assert by["Troll_Body_Supported.stl"].label == "presupported"  # archive members count
    ogre = by["Ogre_Body_Supported.stl"]
    assert ogre.model_key == by["Ogre_Body_Unsupported.stl"].model_key == by["Ogre_Base.stl"].model_key
    assert ogre.model_key.startswith("lib|")
    assert ogre.ext == "stl" and ogre.size == 100
    assert ogre.key == by["Ogre_Body_Unsupported.stl"].key


def test_ground_truth_includes_unhashed_locations_with_negative_identities(env):
    env.add({
        "Ogre/Ogre_Body_Supported.stl": 100,
        "Ogre/Ogre_Body_Unsupported.stl": 110,
        "Troll/Troll_Body_Supported.stl": 120,
    }).index()
    unhashed = env.session.scalars(
        select(Location).where(Location.rel_path.in_(["Ogre/Ogre_Body_Supported.stl", "Ogre/Ogre_Body_Unsupported.stl"]))
    ).all()
    for loc in unhashed:
        loc.file_id = None
    env.session.flush()
    by = _by_name(env.truth(), env.session)
    assert set(by) == {"Ogre_Body_Supported.stl", "Ogre_Body_Unsupported.stl", "Troll_Body_Supported.stl"}
    a, b = by["Ogre_Body_Supported.stl"], by["Ogre_Body_Unsupported.stl"]
    assert a.file_id == -a.location_id < 0 and b.file_id == -b.location_id < 0
    assert a.file_id != b.file_id
    assert by["Troll_Body_Supported.stl"].file_id > 0
    assert a.size == 100 and a.label == "presupported" and b.label == "unsupported"


# ---------- twins ----------

def test_measure_twins_counts_correct_and_wrong(env):
    env.add({
        "A/Supported/A_Body_Supported.stl": 100,
        "A/Unsupported/A_Body_Unsupported.stl": 101,
        "B/B_Body_Supported.stl": 102,
        "B/B_Body_Presupported_v2.stl": 103,
        "C/C_Body_Supported.stl": 104,
        "C/C_Body.stl": 105,
    }).index()
    report = measure_twins(env.truth())
    assert isinstance(report, TwinReport)
    assert report.labelled == 5 and report.unlabelled == 1
    twin = report.per_rule["support_twin"]
    mirror = report.per_rule["support_twin_mirror"]
    assert (twin["predicted"], twin["correct"]) == (3, 1)
    assert twin["precision"] == pytest.approx(1 / 3)
    assert (mirror["predicted"], mirror["correct"]) == (1, 1)
    assert mirror["precision"] == pytest.approx(1.0)
    assert report.coverage == pytest.approx(4 / 5)
    assert report.would_label == 1
    # A is a true supported/unsupported pair, B is two copies carrying the same label, C predicts nothing
    assert report.opposite_pairs == {"predicted": 2, "correct": 2, "precision": pytest.approx(1.0)}
    assert report.same_label_copies == 2


def test_measure_twins_empty_rule_has_no_precision():
    report = measure_twins([])
    assert report.per_rule["support_twin"] == {"predicted": 0, "correct": 0, "precision": None}
    assert report.coverage == 0.0 and report.would_label == 0


# ---------- sampling ----------

def _item(i, label, size=1000, ext="stl"):
    return Labelled(location_id=i, file_id=i, model_key=f"lib||m{i}", key=(f"m{i}", None, None, "full"),
                    label=label, ext=ext, size=size)


def test_sample_is_stratified_and_skips_large():
    items = [_item(i, "presupported") for i in range(6)]
    items += [_item(10 + i, "unsupported") for i in range(6)]
    items.append(_item(99, "presupported", size=10_000))
    items.append(_item(98, None))
    items.append(_item(97, "unsupported", ext="obj"))
    for seed in range(5):
        sample = sample_geometry(items, n=8, seed=seed, max_bytes=5000)
        assert sorted(it.label for it in sample) == ["presupported"] * 4 + ["unsupported"] * 4
        assert all(it.location_id not in (99, 98, 97) for it in sample)
        assert sample.too_large == 1
    assert [it.location_id for it in sample_geometry(items, 8, 3, 5000)] == \
        [it.location_id for it in sample_geometry(items, 8, 3, 5000)]


def test_sample_runs_short_and_says_so():
    items = [_item(i, "presupported") for i in range(6)] + [_item(10 + i, "unsupported") for i in range(2)]
    sample = sample_geometry(items, n=8, seed=1, max_bytes=5000)
    assert sorted(it.label for it in sample) == ["presupported"] * 4 + ["unsupported"] * 2
    assert sample.short == {"unsupported": 2}


def test_sample_takes_each_file_once():
    a, b = _item(1, "presupported"), _item(2, "presupported")
    b.file_id = a.file_id
    sample = sample_geometry([a, b], n=8, seed=1, max_bytes=5000)
    assert len(sample) == 1


# ---------- geometry ----------

def _geometry_env(env, n=8):
    files = {}
    for i in range(n):
        files[f"S{i}/S{i}_Body_Supported.stl"] = _binary_stl(_supported() + np.float32(i))
        files[f"U{i}/U{i}_Body_Unsupported.stl"] = _binary_stl(_body() + np.float32(i))
    env.add(files).index()
    return env.truth()


def test_measure_geometry_scores_and_skips_unreadable(env):
    items = _geometry_env(env)
    (env.lib / "S0" / "S0_Body_Supported.stl").unlink()  # deleted after indexing
    samples = sample_geometry(items, n=100, seed=1, max_bytes=300 * 1024**2)
    assert len(samples) == 16
    report = measure_geometry(env.session, env.cfg, samples, seed=1, prevalence_pre=0.9)
    assert isinstance(report, GeometryReport)
    assert report.skipped["missing"] == 1
    assert report.skipped["unreadable"] == report.skipped["not_cached"] == report.skipped["too_large"] == 0
    assert report.sampled == 15
    assert isinstance(report.test["precision_pre"], float)
    assert isinstance(report.test["precision_pre_weighted"], float)
    assert isinstance(report.ships, bool)
    assert isinstance(report.thresholds, Thresholds)
    assert sum(report.test["confusion"].values()) == report.test_size
    assert report.train_size + report.test_size == 15
    # the synthetic meshes separate cleanly, so the tuned thresholds call every test mesh right
    assert report.test["precision_pre"] == 1.0
    assert report.test["calls_pre"] < measure_mod.MIN_SHIP_CALLS and report.ships is False  # too few calls to ship
    # the split keeps each model whole
    halves: dict[str, set[str]] = {}
    for r in report.rows:
        if r["split"]:
            halves.setdefault(r["split"], set()).add(next(i.model_key for i in items if i.location_id == r["location_id"]))
    assert not halves["train"] & halves["test"]
    assert report.thresholds == Thresholds()  # ties go to the grid point closest to the defaults
    assert report.seconds_median >= 0 and report.seconds_p95 >= report.seconds_median
    assert report.peak_rss_mb > 0
    rows = {r["location_id"]: r for r in report.rows}
    assert len(rows) == 16
    assert sum(1 for r in rows.values() if r["status"] == "missing") == 1


def test_measure_geometry_reads_an_unhashed_labelled_stl(env):
    items = _geometry_env(env, n=3)
    loc = env.session.scalars(select(Location).where(Location.rel_path == "S1/S1_Body_Supported.stl")).one()
    loc.file_id = None
    env.session.flush()
    items = env.truth()
    (unhashed,) = [it for it in items if it.location_id == loc.id]
    assert unhashed.file_id < 0
    samples = sample_geometry(items, n=100, seed=1, max_bytes=300 * 1024**2)
    assert unhashed in samples and len(samples) == 6
    report = measure_geometry(env.session, env.cfg, samples, seed=1, prevalence_pre=0.5)
    assert sum(report.skipped.values()) == 0 and report.sampled == 6
    (row,) = [r for r in report.rows if r["location_id"] == loc.id]
    assert row["status"] == "ok" and row["raft_area_ratio"] is not None


def test_measure_geometry_counts_unreadable_not_cached_and_too_large(env, monkeypatch):
    items = _geometry_env(env, n=3)
    env.add({"Pack/Pack.zip": _zip_bytes({"Z/Z_Body_Supported.stl": _binary_stl(_supported() + np.float32(50))})})
    env.index()
    items = env.truth()
    zip_loc = env.session.scalars(
        select(Location).where(Location.rel_path == "Pack/Pack.zip", Location.member_path.is_(None))
    ).one()
    shutil.rmtree(cache_dir(env.cfg, env.session.get(File, zip_loc.file_id).hash))  # member no longer cached
    samples = sample_geometry(items, n=100, seed=2, max_bytes=300 * 1024**2)
    assert len(samples) == 7
    real_open = measure_mod.open_ro

    def flaky_open(path):
        if path.name == "S1_Body_Supported.stl":
            raise PermissionError("denied")
        return real_open(path)

    monkeypatch.setattr(measure_mod, "open_ro", flaky_open)
    # one file grew past the cap since indexing
    cap = max(it.size for it in items)
    big = env.lib / "U2" / "U2_Body_Unsupported.stl"
    big.write_bytes(big.read_bytes() + b"\0" * (cap + 1))
    report = measure_geometry(env.session, env.cfg, samples, seed=2, prevalence_pre=0.9, max_bytes=cap)
    assert report.skipped == {"missing": 0, "too_large": 1, "unreadable": 1, "not_cached": 1}
    assert report.sampled == 4


def test_measure_geometry_unparseable_file_is_an_unsure_sample(env):
    env.add({f"S{i}/S{i}_Body_Supported.stl": _binary_stl(_supported() + np.float32(i)) for i in range(2)})
    env.add({f"U{i}/U{i}_Body_Unsupported.stl": _binary_stl(_body() + np.float32(i)) for i in range(2)})
    env.add({"X/X_Body_Supported.stl": b"\x00" * 30})  # too short to be an STL
    env.index()
    samples = sample_geometry(env.truth(), n=100, seed=1, max_bytes=10**9)
    report = measure_geometry(env.session, env.cfg, samples, seed=1, prevalence_pre=0.5)
    assert report.sampled == 5 and sum(report.skipped.values()) == 0
    (bad,) = [r for r in report.rows if r["status"] == "unparsed"]
    assert bad["predicted"] == "unsure"


def test_measure_geometry_signals_error_is_its_own_status(env, monkeypatch):
    env.add({f"S{i}/S{i}_Body_Supported.stl": _binary_stl(_supported() + np.float32(i)) for i in range(2)})
    env.add({f"U{i}/U{i}_Body_Unsupported.stl": _binary_stl(_body() + np.float32(i)) for i in range(2)})
    env.index()
    real = measure_mod.compute_signals
    calls = []

    def flaky(tris):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("pathological mesh")
        return real(tris)

    monkeypatch.setattr(measure_mod, "compute_signals", flaky)
    samples = sample_geometry(env.truth(), n=100, seed=1, max_bytes=10**9)
    report = measure_geometry(env.session, env.cfg, samples, seed=1, prevalence_pre=0.5)
    assert report.sampled == 4
    (bad,) = [r for r in report.rows if r["status"] == "signals_error"]
    assert bad["predicted"] == "unsure" and bad["raft_area_ratio"] is None
    assert sum(1 for r in report.rows if r["status"] == "ok") == 3


def test_measure_geometry_with_nothing_readable_completes(env):
    items = _geometry_env(env, n=1)
    for p in env.lib.rglob("*.stl"):
        p.unlink()
    report = measure_geometry(env.session, env.cfg, sample_geometry(items, 10, 1, 10**9), seed=1, prevalence_pre=0.9)
    assert report.sampled == 0 and report.skipped["missing"] == 2
    assert report.test["precision_pre"] is None and report.ships is False


# ---------- CLI and config ----------

def _write_cfg(env, tmp_path):
    cfg = tmp_path / "haversack.toml"
    cfg.write_text(
        f'data_dir = "{env.cfg.data_dir.as_posix()}"\n'
        "min_dup_size = 0\nmin_free_bytes = 0\n"
        'leftover_patterns = ["_cleanup/**"]\n'
        f'[[roots]]\nname = "lib"\npath = "{env.lib.as_posix()}"\nkind = "library"\n'
        f'[[roots]]\nname = "imp"\npath = "{env.imp.as_posix()}"\nkind = "import"\n'
    )
    return cfg


def test_cli_measure_writes_report(env, tmp_path):
    from typer.testing import CliRunner

    from haversack.cli import app as cli_app
    _geometry_env(env, n=4)
    env.add({"C/C_Body_Supported.stl": 104, "C/C_Body.stl": 105}).index()
    env.session.close()
    cfg = _write_cfg(env, tmp_path)
    result = CliRunner().invoke(cli_app, ["support", "measure", "--sample", "20", "--seed", "3", "--config", str(cfg)])
    assert result.exit_code == 0, result.output
    assert "Report:" in result.output
    assert "support_twin" in result.output and "Geometry ships:" in result.output
    (folder,) = (env.cfg.data_dir / "support-measure").iterdir()
    assert result.output.strip().splitlines()[-1] == f"Report: {folder}"
    report = json.loads((folder / "report.json").read_text(encoding="utf-8"))
    assert {"twins", "geometry"} <= set(report)
    assert report["twins"]["would_label"] == 1
    assert report["geometry"]["sampled"] == 9  # 8 meshes plus C_Body_Supported (unparsable bytes)
    csv_lines = (folder / "samples.csv").read_text(encoding="utf-8").splitlines()
    assert len(csv_lines) == 1 + 9


def test_cli_measure_no_geometry(env, tmp_path):
    from typer.testing import CliRunner

    from haversack.cli import app as cli_app
    env.add({"C/C_Body_Supported.stl": 104, "C/C_Body.stl": 105}).index()
    env.session.close()
    cfg = _write_cfg(env, tmp_path)
    result = CliRunner().invoke(cli_app, ["support", "measure", "--no-geometry", "--config", str(cfg)])
    assert result.exit_code == 0, result.output
    assert "Geometry: skipped" in result.output
    (folder,) = (env.cfg.data_dir / "support-measure").iterdir()
    report = json.loads((folder / "report.json").read_text(encoding="utf-8"))
    assert report["geometry"] is None


def test_config_geometry_flag_defaults_false_and_parses(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert load_config(None).geometry_support_detection is False
    p = tmp_path / "haversack.toml"
    p.write_text("geometry_support_detection = true\n")
    assert load_config(p).geometry_support_detection is True
    p.write_text('geometry_support_detection = "yes"\n')
    with pytest.raises(ValueError):
        load_config(p)


# ---------- scoring, tuning and memory internals (fix round 1) ----------

def _measured(label, raft, struts, fill, low, i=0):
    sig = measure_mod.Signals(raft_area_ratio=raft, low_tri_share=low, strut_count=struts, strut_fill=fill,
                              height_mm=20.0)
    return measure_mod._Measured(_item(i, label), sig, {})


def test_score_confusion_raw_and_weighted_precision():
    # test half: 10 presupported, 90 unsupported; 9 true and 9 false presupported calls
    confusion = {(t, p): 0 for t in measure_mod.LABELS for p in measure_mod.PREDICTIONS}
    confusion[("presupported", "presupported")] = 9
    confusion[("presupported", "unsure")] = 1
    confusion[("unsupported", "presupported")] = 9
    confusion[("unsupported", "unsupported")] = 81
    scored = measure_mod._score_confusion(confusion, prevalence=0.5)
    assert scored["precision_pre"] == pytest.approx(0.5)
    assert scored["precision_pre_weighted"] == pytest.approx(0.9)
    assert scored["recall_pre"] == pytest.approx(0.9)
    assert scored["precision_unsup"] == pytest.approx(1.0)
    assert scored["coverage"] == pytest.approx(0.99)
    assert measure_mod._ships(scored) is False  # raw precision is under the bar
    ok = {**scored, "precision_pre": 0.95, "calls_pre": 50}
    assert measure_mod._ships(ok) is True
    assert measure_mod._ships({**ok, "precision_pre_weighted": 0.89}) is False
    assert measure_mod._ships({**ok, "precision_pre": None}) is False
    assert measure_mod._ships({**ok, "calls_pre": 49}) is False


def _confusion(tp, fp, n_unsup_rest=100):
    c = {(t, p): 0 for t in measure_mod.LABELS for p in measure_mod.PREDICTIONS}
    c[("presupported", "presupported")] = tp
    c[("unsupported", "presupported")] = fp
    c[("unsupported", "unsupported")] = n_unsup_rest
    return c


def test_ships_needs_enough_presupported_calls():
    few = measure_mod._score_confusion(_confusion(49, 0), prevalence=0.5)
    assert few["precision_pre"] == 1.0 and few["calls_pre"] == 49
    assert measure_mod._ships(few) is False
    enough = measure_mod._score_confusion(_confusion(50, 0), prevalence=0.5)
    assert enough["precision_pre_weighted"] >= 0.9
    assert measure_mod._ships(enough) is True


def test_wilson_lower_bound_is_reported():
    scored = measure_mod._score_confusion(_confusion(45, 5), prevalence=0.5)
    assert scored["precision_pre"] == pytest.approx(0.9)
    assert scored["precision_pre_lower95"] == pytest.approx(0.786, abs=0.001)
    assert measure_mod._score_confusion(_confusion(0, 0), prevalence=0.5)["precision_pre_lower95"] is None


LOOSEST = Thresholds(min_raft_area=measure_mod.GRID_RAFT[0], min_struts=measure_mod.GRID_STRUTS[0],
                     max_strut_fill=measure_mod.GRID_FILL[-1], min_low_share=measure_mod.GRID_LOW[0])


def test_tune_rejects_points_under_the_presupported_precision_bar():
    train = [_measured("presupported", 0.5, 10, 0.2, 0.3, i) for i in range(5)]
    train += [_measured("unsupported", 0.1, 3, 0.5, 0.1, 10 + i) for i in range(5)]  # weak: pre only when loose
    train += [_measured("unsupported", 0.0, 1, 0.05, 0.1, 20 + i) for i in range(5)]  # bare
    arrays = measure_mod._arrays(train)
    pre, _ = measure_mod._predict(arrays, LOOSEST)
    assert int(pre.sum()) == 10  # the loosest point calls the weak ones presupported: precision 0.5
    t, score = measure_mod._tune(train)
    assert t != LOOSEST
    pre, _ = measure_mod._predict(arrays, t)
    assert pre[:5].all() and not pre[5:].any()
    assert score["precision_pre"] >= 0.9


def test_tune_rejects_points_with_wrong_unsupported_calls():
    train = [_measured("presupported", 0.5, 10, 0.2, 0.3, i) for i in range(5)]
    train += [_measured("presupported", 0.1, 1, 0.05, 0.3, 10 + i) for i in range(5)]  # odd: no clear raft
    train += [_measured("unsupported", 0.0, 1, 0.05, 0.1, 20 + i) for i in range(5)]
    arrays = measure_mod._arrays(train)
    bad = Thresholds(min_raft_area=0.5, min_struts=6.0, max_strut_fill=0.3, min_low_share=0.15)
    pre, unsup = measure_mod._predict(arrays, bad)
    assert pre[:5].all() and unsup[5:10].all()  # full coverage, but half the unsupported calls are wrong
    t, score = measure_mod._tune(train)
    pre, unsup = measure_mod._predict(arrays, t)
    assert not unsup[5:10].any()
    assert score["precision_unsup"] >= 0.9 and score["coverage"] == pytest.approx(10 / 15)


def test_rss_peak_takes_the_os_high_water_mark(monkeypatch):
    class FakeUsage:
        ru_maxrss = 4 * 1024**2  # KiB on Linux: 4 GiB

    class FakeResource:
        RUSAGE_SELF = 0

        @staticmethod
        def getrusage(_who):
            return FakeUsage

    monkeypatch.setattr(measure_mod, "resource", FakeResource)
    monkeypatch.setattr(measure_mod.sys, "platform", "linux")
    rss = measure_mod._Rss()
    rss.sample()
    assert rss.peak >= 4 * 1024**3
    monkeypatch.setattr(measure_mod, "resource", None)
    rss = measure_mod._Rss()
    rss.sample()
    assert 0 < rss.peak < 4 * 1024**3
