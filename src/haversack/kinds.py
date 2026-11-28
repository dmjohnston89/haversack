"""File kinds by extension. Single source of truth for kinds and the default allowlist."""

KIND_EXTENSIONS: dict[str, frozenset[str]] = {
    "mesh": frozenset("stl obj 3mf ply step stp blend ztl fbx".split()),
    "slicer_project": frozenset("lys lyt chitubox".split()),
    "sliced": frozenset("ctb cbddlp goo pwmx pwma prz jxs photon pws gcode sl1 pm3".split()),
    "archive": frozenset("zip 7z rar".split()),
    "image": frozenset("png jpg jpeg gif webp bmp".split()),
    "doc": frozenset("pdf txt".split()),
}

_EXT_TO_KIND = {ext: kind for kind, exts in KIND_EXTENSIONS.items() for ext in exts}

# All kinds except "other".
DEFAULT_EXTENSIONS: frozenset[str] = frozenset(_EXT_TO_KIND)


def kind_for_ext(ext: str) -> str:
    """Kind for an extension (any case, leading dot tolerated); unknown -> "other"."""
    return _EXT_TO_KIND.get(ext.lower().lstrip("."), "other")
