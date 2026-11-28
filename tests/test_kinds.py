from haversack.kinds import kind_for_ext


def test_kind_for_ext():
    assert kind_for_ext("stl") == "mesh"
    assert kind_for_ext("LYS") == "slicer_project"
    assert kind_for_ext("ctb") == "sliced"
    assert kind_for_ext("7z") == "archive"
    assert kind_for_ext("jpeg") == "image"
    assert kind_for_ext("pdf") == "doc"
    assert kind_for_ext("exe") == "other"
    assert kind_for_ext("") == "other"
