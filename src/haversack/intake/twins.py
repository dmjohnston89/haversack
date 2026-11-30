"""Twin matching: infer an unlabelled file's support state from a twin in the same model (pure).

Two files are twins when they share a key (model stem, part, scale, edition), i.e. they differ only
in support markers, version and folder prefixes. A lone unlabelled file next to labelled twins that
agree takes the opposite state.
"""

from collections import defaultdict
from dataclasses import dataclass

from haversack.intake.analyze import PathInfo
from haversack.intake.rules import RuleSet
from haversack.intake.tokens import model_stem

TwinKey = tuple[str, str | None, int | None, str]  # (model_stem, part, scale_mm, edition)


def twin_key(info: PathInfo, ext: str, rules: RuleSet) -> TwinKey:
    t = info.tokens
    return (model_stem(info.filename, rules, ext), t.part, t.scale_mm, t.edition)


@dataclass(frozen=True)
class TwinFile:
    ref: int  # caller's id (a location id)
    file_id: int
    key: TwinKey
    label: str | None  # presupported | unsupported | None
    source: bool  # False: a twin-derived label that must not feed others


@dataclass(frozen=True)
class TwinResult:
    support: str
    rule: str  # "support_twin" | "support_twin_mirror"
    twin_ref: int


def infer_twin_support(files: list[TwinFile]) -> dict[int, TwinResult]:
    """Labels for unlabelled files, keyed by `ref`; files left out stay unknown."""
    groups: dict[TwinKey, list[TwinFile]] = defaultdict(list)
    for f in files:
        groups[f.key].append(f)
    out: dict[int, TwinResult] = {}
    for group in groups.values():
        targets = [f for f in group if f.label is None]
        if len({f.file_id for f in targets}) != 1:
            continue
        for target in targets:
            sources = [f for f in group if f.label is not None and f.source and f.file_id != target.file_id]
            labels = {f.label for f in sources}
            if len(labels) != 1:
                continue
            label = labels.pop()
            twin_ref = min(f.ref for f in sources)
            if label == "presupported":
                out[target.ref] = TwinResult("unsupported", "support_twin", twin_ref)
            elif label == "unsupported":
                out[target.ref] = TwinResult("presupported", "support_twin_mirror", twin_ref)
    return out
