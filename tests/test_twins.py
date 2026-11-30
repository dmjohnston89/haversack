"""Twin matching: infer an unlabelled file's support state from its twin (spec: support detectors)."""

import pytest
from test_intake_group import Env

from haversack.db.models import Location
from haversack.intake.analyze import Analyzer
from haversack.intake.rules import active_rules
from haversack.intake.twins import TwinFile, TwinResult, infer_twin_support, twin_key


@pytest.fixture
def env(tmp_path):
    e = Env(tmp_path)
    yield e
    e.session.close()
    e.engine.dispose()


def _keys(env, names):
    env.add({n: 100 + i for i, n in enumerate(names)}).index()
    analyzer = Analyzer(active_rules(env.session), lambda i: env.session.get(Location, i))
    rules = analyzer.rules
    out = []
    for n in names:
        loc = next(l for l in env.session.query(Location) if l.rel_path == n)
        info = analyzer.analyze(loc)
        out.append(twin_key(info, loc.ext, rules))
    return out


def test_twin_key_ignores_support_folder_prefix_and_version(env):
    a, b, c = _keys(env, [
        "Supported/STL_Behir_Body_v02_Supported.stl",
        "Unsupported/Behir_Body_v02.stl",
        "Unsupported/Behir_Head.stl",
    ])
    assert a == b
    assert a != c


def test_twin_key_keeps_scale_and_edition(env):
    a, b = _keys(env, ["Behir_32mm.stl", "Behir_75mm.stl"])
    assert a != b


KEY = ("behir", None, None, "full")


def _f(ref, file_id, label, source=True, key=KEY):
    return TwinFile(ref=ref, file_id=file_id, key=key, label=label, source=source)


def test_supported_twin_makes_unsupported():
    assert infer_twin_support([_f(1, 1, None), _f(2, 2, "presupported")]) == {
        1: TwinResult("unsupported", "support_twin", 2)}


def test_mirror_case():
    assert infer_twin_support([_f(1, 1, None), _f(2, 2, "unsupported")]) == {
        1: TwinResult("presupported", "support_twin_mirror", 2)}


def test_lowest_ref_among_agreeing_sources():
    r = infer_twin_support([_f(1, 1, None), _f(9, 2, "presupported"), _f(5, 3, "presupported")])
    assert r[1].twin_ref == 5


def test_disagreeing_twins_leave_unknown():
    assert infer_twin_support([_f(1, 1, None), _f(2, 2, "presupported"), _f(3, 3, "unsupported")]) == {}


def test_no_source_leaves_unknown():
    assert infer_twin_support([_f(1, 1, None)]) == {}


def test_two_unlabelled_twins_leave_unknown():
    assert infer_twin_support([_f(1, 1, None), _f(2, 2, None), _f(3, 3, "presupported")]) == {}


def test_same_file_is_not_its_own_twin():
    assert infer_twin_support([_f(1, 1, None), _f(2, 1, "presupported")]) == {}


def test_two_locations_of_one_unlabelled_file_both_resolve():
    r = infer_twin_support([_f(1, 1, None), _f(2, 1, None), _f(3, 3, "presupported")])
    assert set(r) == {1, 2}


def test_non_source_labels_do_not_chain():
    assert infer_twin_support([_f(1, 1, None), _f(2, 2, "presupported", source=False)]) == {}


def test_different_keys_never_match():
    other = ("behir", "Head", None, "full")
    assert infer_twin_support([_f(1, 1, None), _f(2, 2, "presupported", key=other)]) == {}
